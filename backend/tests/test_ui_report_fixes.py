"""Bugs found by the functional test through the web page on 2026-12-14. Each test fails without its fix."""

import json
import sqlite3
import threading
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.pipeline.camera_runtime as runtime_module
from app.core.db import begin_write, get_connection, get_db_path
from app.core.geometry import denormalize_points
from app.core.security import create_access_token, encrypt_url
from app.core.types import TrackedFrame, TrackedObject
from app.main import app
from app.recorder.clipper import Clipper, ClipRequest, get_video_duration_ffprobe
from app.rules.engine import CompiledRule, CompiledZone
from app.rules.models import RegisteredActionSpec
from app.services.events import EventService

client = TestClient(app, raise_server_exceptions=False)
HEADERS = {"Authorization": f"Bearer {create_access_token({'sub': 'boss'})}"}
SQUARE = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
SPEC = {
    "name": "Anyone here", "subject": {"kind": "person"}, "trigger": {"template": "presence", "min_seconds": 0},
    "confirm": {"n_of_m": [1, 1], "min_confidence": 0.1}, "response": {"severity": "medium"},
}


@pytest.fixture
def db(isolate_test_db) -> sqlite3.Connection:
    """One camera with a zone, a rule, an event, its alert, a calendar entry and an assigned In-charge."""
    conn = get_connection()
    evidence = json.dumps({"zone_name": "Yard", "rule_name": "Anyone here"})
    for sql, values in [
        ("INSERT INTO users (id,username,password_hash,role,active,created_at) VALUES (?,?,'x',?,1,0)", ("boss", "boss", "owner")),
        ("INSERT INTO users (id,username,password_hash,role,active,created_at) VALUES (?,?,'x',?,1,0)", ("guard", "guard", "incharge")),
        ("INSERT INTO cameras (id,name,rtsp_url_enc,created_at) VALUES (?,?,?,0)", ("cam", "Gate", encrypt_url("rtsp://x/y"))),
        ("INSERT INTO user_cameras (user_id,camera_id) VALUES (?,?)", ("guard", "cam")),
        (("INSERT INTO zones (id,camera_id,name,kind,shape,points_json,created_at,updated_at) "
         "VALUES (?,?,'Yard','special','polygon',?,0,0)"), ("zone", "cam", json.dumps(SQUARE))),
        (("INSERT INTO registered_actions (id,zone_id,name,spec_json,severity,created_at,updated_at) "
         "VALUES (?,?,?,?,'medium',0,0)"), ("rule", "zone", "Anyone here", json.dumps(SPEC))),
        (("INSERT INTO calendar_exemptions (id,label,date_from,date_to,scope,action_id,created_at) "
         "VALUES (?,?,'2026-12-25','2026-12-25','action',?,0)"), ("holiday", "Holiday", "rule")),
        (("INSERT INTO events (id,action_id,zone_id,camera_id,severity,kind,status,started_at,subject_json,evidence_json) "
         "VALUES (?,?,?,?,'medium','presence','open',1,'{}',?)"), ("event", "rule", "zone", "cam", evidence)),
        (("INSERT INTO alerts (id,level,kind,message,target_type,target_id,event_id,status,created_at) "
         "VALUES (?,'medium','rule','m','action','rule',?,'open',1)"), ("alert", "event")),
    ]:
        conn.execute(sql, values)
    return conn


def audit(action: str) -> list[sqlite3.Row]:
    return get_connection().execute("SELECT * FROM audit_log WHERE action = ?", (action,)).fetchall()


class StoppingRuntime:
    """A running camera that, like a real one, stores an event while it stops."""

    stopped = False

    def stop(self) -> None:
        def store() -> None:  # the real analysis has its own thread and so its own database connection
            conn = sqlite3.connect(get_db_path(), timeout=5)
            conn.execute("INSERT INTO events (id,camera_id,severity,kind,status,started_at,subject_json) "
                         "VALUES ('late','cam','medium','presence','open',2,'{}')")
            conn.commit()
            conn.close()
        thread = threading.Thread(target=store)
        thread.start()
        thread.join()
        self.stopped = True


def test_delete_camera_with_alerts_while_it_runs(db, monkeypatch):
    runtime = StoppingRuntime()
    monkeypatch.setitem(runtime_module.active_runtimes, "cam", runtime)
    assert client.delete("/api/v1/cameras/cam", headers=HEADERS).status_code == 200
    assert runtime.stopped and "cam" not in runtime_module.active_runtimes
    for table in ("cameras", "zones", "registered_actions", "calendar_exemptions", "user_cameras", "events", "alerts"):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert json.loads(audit("camera_deleted")[0]["detail_json"]) == {"name": "Gate"}


def test_a_failed_delete_leaves_the_camera_working(db, monkeypatch):
    runtime = StoppingRuntime()
    monkeypatch.setitem(runtime_module.active_runtimes, "cam", runtime)

    def fail(*_args) -> None:
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr("app.api.cameras._delete_camera_rows", fail)
    assert client.delete("/api/v1/cameras/cam", headers=HEADERS).status_code == 500
    assert not runtime.stopped
    assert runtime_module.active_runtimes["cam"] is runtime


def test_begin_write_after_someone_else_wrote(db):
    """Without it SQLite answers 'database is locked' at once, because the request read an older state."""
    request = sqlite3.connect(get_db_path(), isolation_level=None, timeout=5)
    other = sqlite3.connect(get_db_path(), isolation_level=None, timeout=5)
    change = "UPDATE cameras SET name = 'New' WHERE id = 'cam'"

    def read_then_other_writes() -> None:
        request.execute("BEGIN")
        request.execute("SELECT * FROM cameras").fetchall()
        other.execute("UPDATE events SET note = 'seen'")

    read_then_other_writes()
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        request.execute(change)
    request.rollback()
    read_then_other_writes()
    begin_write(request)
    request.execute(change)
    request.commit()
    assert db.execute("SELECT name FROM cameras").fetchone()["name"] == "New"
    request.close()
    other.close()


def test_login_while_a_camera_stores_an_event(db, monkeypatch):
    def verify_slowly(*_args) -> bool:
        other = sqlite3.connect(get_db_path(), isolation_level=None, timeout=5)
        other.execute("UPDATE events SET note = 'new'")
        other.close()
        return True
    monkeypatch.setattr("app.api.auth.verify_password", verify_slowly)
    answer = client.post("/api/v1/auth/login", data={"username": "boss", "password": "x"})
    assert answer.status_code == 200
    assert len(audit("login_success")) == 1


@pytest.mark.parametrize(("path", "body", "action", "detail"), [
    ("events/event/ack", None, "event_ack", None),
    ("events/event/false-alarm", {"reason": " shadow "}, "event_false_alarm", {"reason": "shadow"}),
    ("alerts/alert/ack", None, "alert_ack", None),
    ("alerts/alert/dismiss", {"reason": "test"}, "alert_dismiss", {"reason": "test"}),
])
def test_handling_events_and_alerts_is_in_the_audit_log(db, path, body, action, detail):
    assert client.post(f"/api/v1/{path}", json=body, headers=HEADERS).status_code == 200
    (entry,) = audit(action)
    assert (entry["user_id"], entry["target"]) == ("boss", path.split("/")[1])
    assert (json.loads(entry["detail_json"]) if entry["detail_json"] else None) == detail


def test_audit_log_separates_people_from_the_system(db):
    for user, action in [("boss", "event_ack"), (None, "login_failed"), (None, "delete_recordings")]:
        db.execute("INSERT INTO audit_log (ts,user_id,action,target) VALUES (1,?,?,'t')", (user, action))

    def actions(query: str) -> set[str]:
        return {e["action"] for e in client.get(f"/api/v1/audit{query}", headers=HEADERS).json()}
    assert actions("?source=people") == {"event_ack", "login_failed"}
    assert actions("?source=system") == {"delete_recordings"}
    assert len(actions("")) == 3


def test_past_events_keep_the_name_of_a_deleted_zone(db):
    assert client.delete("/api/v1/zones/zone", headers=HEADERS).status_code == 200
    assert client.get("/api/v1/events/event", headers=HEADERS).json()["zone_name"] == "Yard"
    assert client.get("/api/v1/events", headers=HEADERS).json()[0]["zone_name"] == "Yard"
    assert client.get("/api/v1/alerts", headers=HEADERS).json()[0]["zone_name"] == "Yard"


def test_system_health_lists_the_camera_features(db):
    (camera,) = client.get("/api/v1/system/health", headers=HEADERS).json()["cameras"]
    assert camera["features"]["vehicles"] is True
    assert "features_json" not in camera


def test_repeated_alert_keeps_its_first_time(db):
    service = EventService().alert_service
    common = {"level": "low", "kind": "rule", "target_type": "action", "target_id": "r9"}
    service.create_alert(db, message="a", now_ms=1000, **common)
    alert = service.create_alert(db, message="b", now_ms=5000, **common)
    assert (alert["first_at"], alert["created_at"], alert["count"]) == (1000, 5000, 2)


class FakeAnalyzer:
    def subscribe(self, _callback) -> None: ...
    def stop(self) -> None: ...


def frame(ts_ms: int) -> TrackedFrame:
    person = TrackedObject(track_id=1, cls="person", conf=0.9, xyxy=(40, 10, 60, 90), foot_point=(50, 90), ts_ms=ts_ms)
    return TrackedFrame(camera_id="cam", ts_ms=ts_ms, frame_size=(100, 100), objects=[person], image=None)


def test_pausing_a_rule_ends_its_running_event_and_spares_others(db):
    """The event of 01:53:11 stayed without an end and without a video, because its rule was paused."""
    zone = CompiledZone("zone", "Yard", "special", "polygon", denormalize_points([tuple(p) for p in SQUARE], 100, 100))
    spec = RegisteredActionSpec.model_validate(SPEC)
    paused, other = CompiledRule("rule", "zone", spec), CompiledRule("rule2", "zone", spec)
    rt = runtime_module.CameraRuntime("cam", FakeAnalyzer(), EventService(), rules=[paused], zones={"zone": zone})
    db.execute("INSERT INTO registered_actions (id,zone_id,name,spec_json,severity,created_at,updated_at) "
               "VALUES ('rule2','zone','n',?,'medium',0,0)", (json.dumps(SPEC),))
    rt.reload_rules([paused, other], {"zone": zone})
    rt.on_tracked_frame(frame(10_000))

    def running() -> set[str]:
        rows = db.execute("SELECT action_id FROM events WHERE started_at = 10000 AND ended_at IS NULL").fetchall()
        return {r["action_id"] for r in rows}
    assert running() == {"rule", "rule2"}
    rt.reload_rules([other], {"zone": zone})
    rt.on_tracked_frame(frame(10_100))
    assert running() == {"rule2"}
    assert db.execute("SELECT COUNT(*) FROM events WHERE started_at >= 10000").fetchone()[0] == 2, "no second event"


def test_trigger_image_is_taken_at_the_trigger(tmp_path: Path):
    """The picture is white only around the trigger, which is not in the middle of the video."""
    source, fps = tmp_path / "source.mp4", 25
    out = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*"mp4v"), fps, (64, 64))
    for i in range(10 * fps):
        out.write(np.full((64, 64, 3), 255 if 2.5 <= i / fps <= 3.5 else 0, dtype=np.uint8))
    out.release()
    clipper = Clipper(clips_dir=tmp_path / "clips")
    request = ClipRequest(kind="event", camera_id="cam", start_ts_ms=103_000, end_ts_ms=104_000, pre_roll_s=2, hold_s=5)
    clip = clipper.process_clip_request(request, source_file=source, source_start_ms=100_000)
    assert get_video_duration_ffprobe(Path(clip.path)) == pytest.approx(8, abs=0.2)
    images = {name.split("_key_")[1]: cv2.imread(str(Path(clip.path).with_name(name))).mean() for name in clip.key_frames}
    assert images["anchor.jpg"] > 200
    assert images["first.jpg"] < 50 and images["last.jpg"] < 50
