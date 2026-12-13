"""The whole backend with scripted cameras: event loop lag, heavy-vehicle rule, clean shutdown, start-up checks."""

import asyncio
import json
import os
import sqlite3
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import main
from app.core import startup
from app.core.db import get_connection, get_db_path
from app.core.latency import percentile
from app.core.security import create_access_token, encrypt_url, get_password_hash
from app.core.types import Detection
from app.recorder.clipper import Clipper


class Camera:
    """25 frames per second; the picture number is in the first pixel."""

    width, height, fps = 640, 360, 25.0

    def __init__(self, url, clock, frozen_timeout=0, camera_id=None):
        self.online, self.n, self.begin, self.clock = True, 0, time.monotonic(), clock

    def start(self):
        pass

    def stop(self):
        self.online = False

    def get_latest(self):
        n = int((time.monotonic() - self.begin) * self.fps)
        return np.full((self.height, self.width, 3), n % 250, np.uint8), int(self.clock.now_ms() // 40 * 40)


class TruckDetector:
    """A truck that stands in the middle; every fourth frame the detector calls it a car."""

    def __init__(self):
        self.n = 0

    def detect(self, frame, conf=0.25):
        self.n += 1
        return [Detection("car" if self.n % 4 == 0 else "truck", 0.9, (250.0, 100.0, 400.0, 250.0))]


class Recorder:
    running = 0

    def __init__(self, **_):
        pass

    def start(self):
        Recorder.running += 1

    def stop(self):
        Recorder.running -= 1

    def check_health(self):
        return True


@pytest.fixture
def scripted(tmp_path, monkeypatch):
    """Two online cameras with a heavy-vehicle rule. Nothing touches the real data folder."""
    clipper = Clipper(str(tmp_path / "clips"), str(tmp_path / "continuous"))
    monkeypatch.setattr(main, "clipper", clipper)
    monkeypatch.setattr(main.event_service, "clipper", clipper)
    for name, value in (("clips_dir", clipper.clips_dir), ("continuous_dir", clipper.continuous_dir),
                        ("roots", (clipper.clips_dir, clipper.continuous_dir)), ("level", "ok")):
        monkeypatch.setattr(main.storage, name, value)
    monkeypatch.setattr(main, "RTSPSource", Camera)
    monkeypatch.setattr(main, "Detector", TruckDetector)
    monkeypatch.setattr(main, "shared_detector", None)
    monkeypatch.setattr(main, "_detector_retry_at", 0.0)
    monkeypatch.setattr(main, "FFmpegRecorder", Recorder)
    monkeypatch.setattr(main.mediamtx_service, "sync_all_cameras", lambda conn: 0)
    monkeypatch.setattr(main.plate_worker, "start", lambda: None)
    conn = get_connection()
    rule = {
        "name": "No heavy vehicles", "subject": {"kind": "vehicle", "where": [{"attr": "heavy", "op": "eq", "value": True}]},
        "trigger": {"template": "presence", "min_seconds": 0}, "confirm": {"n_of_m": [2, 3], "min_confidence": 0.5},
        "response": {"severity": "critical"},
    }
    for cam in ("c1", "c2"):
        conn.execute("INSERT INTO cameras (id,name,rtsp_url_enc,created_at) VALUES (?,?,?,0)", (cam, cam, encrypt_url("rtsp://x")))
        conn.execute("INSERT INTO zones (id,camera_id,name,kind,shape,points_json,created_at,updated_at) "
                     "VALUES (?,?,'Yard','special','polygon','[[0,0],[1,0],[1,1],[0,1]]',0,0)", (f"z{cam}", cam))
        conn.execute("INSERT INTO registered_actions (id,zone_id,name,spec_json,severity,created_at,updated_at) "
                     "VALUES (?,?,'No heavy vehicles',?,'critical',0,0)", (f"a{cam}", f"z{cam}", json.dumps(rule)))
    return conn


def test_running_app_lag_alert_and_clean_shutdown(scripted):
    before = set(threading.enumerate())

    async def run() -> list[float]:
        lags = []
        async with main.lifespan(main.app):
            while not scripted.execute("SELECT 1 FROM alerts WHERE kind = 'rule'").fetchone():
                assert len(lags) < 600, "no alert within 12 s"
                start = time.perf_counter()
                await asyncio.sleep(0.02)
                lags.append((time.perf_counter() - start - 0.02) * 1000)
            end = time.monotonic() + 3
            while time.monotonic() < end:
                start = time.perf_counter()
                await asyncio.sleep(0.02)
                lags.append((time.perf_counter() - start - 0.02) * 1000)
            assert len(main.active_runtimes_map) == 2 and Recorder.running == 2
        return lags

    lags = asyncio.run(run())
    assert percentile(lags, 0.95) < 100, "docs/09 s2: the event loop must not be blocked"

    events = scripted.execute("SELECT * FROM events").fetchall()
    assert {e["camera_id"] for e in events} == {"c1", "c2"}
    for e in events:
        attributes = json.loads(e["subject_json"])["attributes"]
        assert attributes["heavy"]["value"] is True and attributes["category"]["value"] == "truck"
        assert e["ended_at"] is not None, "shutdown ends open events"
        assert scripted.execute("SELECT status FROM clips WHERE id = ?", (e["clip_id"],)).fetchone()[0] == "pending"

    assert Recorder.running == 0 and not main.active_sources and not main.active_runtimes_map
    left = [t.name for t in set(threading.enumerate()) - before if t.is_alive() and not t.name.startswith("asyncio")]
    assert left == []


def test_missing_detector_leaves_recording_on_and_is_reported(scripted, monkeypatch):
    calls = []

    def broken():
        calls.append(1)
        raise FileNotFoundError("weights")

    monkeypatch.setattr(main, "Detector", broken)
    try:
        main.monitor_cameras()
        main.monitor_cameras()
        assert Recorder.running == 2 and len(calls) == 1, "one attempt, then a pause"
        assert main._detector_status()["status"] == "off"
    finally:
        main.stop_everything()
        monkeypatch.setattr(main, "_detector_error", "")


def test_full_disk_stops_recording_but_not_events(scripted, monkeypatch):
    main.monitor_cameras()
    assert Recorder.running == 2
    monkeypatch.setattr(main.storage, "level", "emergency")
    main.monitor_cameras()
    assert Recorder.running == 0 and len(main.active_runtimes_map) == 2
    assert main.event_service.recording_allowed() is False
    main.stop_everything()


def test_damaged_database_stops_the_start(tmp_path):
    damaged = tmp_path / "damaged.db"
    conn = sqlite3.connect(damaged)
    conn.execute("CREATE TABLE t(x)")
    conn.executemany("INSERT INTO t VALUES (?)", [("y" * 500,)] * 200)
    conn.commit()
    startup.check_database(conn)
    conn.close()
    data = bytearray(damaged.read_bytes())
    data[4096:40960] = os.urandom(40960 - 4096)
    damaged.write_bytes(bytes(data))
    conn = sqlite3.connect(damaged)
    with pytest.raises(startup.DatabaseDamagedError, match="rebuild_index"):
        startup.check_database(conn)
    conn.close()


def test_startup_checks_name_the_problem(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x")
    results = startup.run_checks([
        lambda: startup.check_folder(tmp_path / "data"), lambda: startup.check_folder(blocked),
        lambda: startup.check_program("no-such-program"),
    ])
    assert [r["status"] for r in results] == ["ok", "warning", "warning"]
    assert not list((tmp_path / "data").iterdir())


# --- pinning and missing videos through the API -----------------------------------------------------------------------

@pytest.fixture
def api(tmp_path):
    conn = get_connection()
    assert get_db_path().is_relative_to(tmp_path)
    conn.execute("INSERT INTO cameras (id,name,rtsp_url_enc,created_at) VALUES ('cam','Gate','x',0)")
    for role in ("admin", "incharge"):
        conn.execute("INSERT INTO users (id,username,password_hash,role,created_at) VALUES (?,?,?,?,0)",
                     (role, role, get_password_hash("pw"), role))
    conn.execute("INSERT INTO user_cameras VALUES ('incharge','cam')")
    for name, state in (("ready", "ready"), ("expired", "expired"), ("failed", "failed")):
        path = tmp_path / f"{name}.mp4"
        if state == "ready":
            path.write_bytes(b"0123456789")
        conn.execute("INSERT INTO clips (id,kind,camera_id,path,status,created_at) VALUES (?,'event','cam',?,?,0)",
                     (name, str(path), state))
        conn.execute("INSERT INTO events (id,camera_id,severity,kind,started_at,subject_json,clip_id) "
                     "VALUES (?,'cam','low','presence',0,'{}',?)", (f"e-{name}", name))

    client = TestClient(main.app)

    def call(method: str, url: str, user: str = "admin", headers: dict | None = None, **kwargs):
        token = create_access_token({"sub": user, "role": user})
        return client.request(method, f"/api/v1{url}", headers={"Authorization": f"Bearer {token}", **(headers or {})}, **kwargs)
    return call


def audit(action: str) -> int:
    return get_connection().execute("SELECT COUNT(*) FROM audit_log WHERE action = ?", (action,)).fetchone()[0]


def test_pin_is_for_admins_and_audited(api):
    assert api("POST", "/events/e-ready/pin", "incharge", json={"pinned": True}).status_code == 403
    assert api("POST", "/events/e-ready/pin", json={"pinned": True}).json()["clip_pinned"] == 1
    assert api("POST", "/events/e-ready/pin", json={"pinned": False}).json()["clip_pinned"] == 0
    assert api("POST", "/events/e-expired/pin", json={"pinned": True}).status_code == 409
    assert (audit("pin_clip"), audit("unpin_clip")) == (1, 1)


def test_missing_video_says_why(api):
    assert "storage time" in api("GET", "/events/e-expired/clip").json()["detail"]
    assert "recording is missing" in api("GET", "/events/e-failed/clip").json()["detail"]


def test_watching_a_clip_is_audited_once(api):
    assert api("GET", "/events/e-ready/clip", "incharge", {"Range": "bytes=0-"}).status_code == 206
    assert api("GET", "/events/e-ready/clip", "incharge", {"Range": "bytes=5-"}).content == b"56789"
    assert audit("view_clip") == 1


def test_system_health_has_measured_values_only(api):
    data = api("GET", "/system/health").json()
    assert "plate_accuracy" not in data  # it held a made-up 0.0
    assert data["plate_read_rate"]["cars_and_trucks"]["read_rate"] is None
    assert data["storage"]["clips"] == 2
    assert set(data["alert_latency_ms"]) == {"count", "p50", "p95", "max"}
