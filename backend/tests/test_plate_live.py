"""Step 13: live plate reading, from the frame to the event, the alert, the sidecar and the rebuilt index."""

import json
import logging
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.core.clock import SimulatedClock
from app.core.db import get_connection
from app.core.geometry import distance_to_segment
from app.core.types import Detection, TrackedFrame, TrackedObject
from app.pipeline.camera_runtime import CameraRuntime
from app.plates.detect import PlateBox
from app.plates.eligibility import build_regions
from app.plates.ocr import OcrError
from app.plates.settings import PlateSettings
from app.plates.voting import VoteResult, judge
from app.plates.worker import PlateSession, PlateWorker, load_models
from app.recorder.clipper import ClipResult, update_sidecar
from app.rules.engine import CompiledRule, CompiledZone
from app.rules.models import RegisteredActionSpec
from app.services.alerts import format_rule_alert_message
from app.services.events import EventService
from app.tools.rebuild_index import rebuild_index
from app.vision.tracker import Tracker

T0 = 1793578670000
SIZE = (1000, 1000)
PLATE = "KA05AB1234"
WAIT_S = 5.0


# --- helpers ----------------------------------------------------------------------------------------------------

class Finder:
    """Finds a plate of fixed size in every vehicle crop."""

    def detect(self, vehicle_crop):
        return PlateBox((10.0, 10.0, 110.0, 40.0), 0.9)


class Engine:
    """Returns a scripted text; can be made to wait or to fail."""

    name = "scripted"

    def __init__(self, text=PLATE):
        self.text, self.error, self.closed = text, None, False
        self.go = threading.Event()
        self.go.set()

    def read(self, image):
        assert self.go.wait(WAIT_S)
        if self.error:
            raise self.error
        return self.text, (0.95,) * len(self.text)

    def close(self):
        self.closed = True


def until(condition, what="condition"):
    end = time.monotonic() + WAIT_S
    while not condition():
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.01)


@pytest.fixture
def make_worker():
    workers = []

    def make(engine=None, load=None, **cfg):
        settings = PlateSettings(**{"finalize_wait_s": WAIT_S, "ocr_engine": "easyocr", **cfg})
        worker = PlateWorker(settings, load or (lambda _: (Finder(), engine)))
        worker.start()
        workers.append(worker)
        return worker

    yield make
    for w in workers:
        w.stop()


def vehicle_image():
    return np.random.default_rng(0).integers(0, 255, (200, 200, 3), np.uint8)


def spec(template="presence", kind="vehicle", **extra):
    trigger = {"template": template, "min_seconds": 0.0}
    return RegisteredActionSpec.model_validate({
        "name": "Any vehicle", "subject": {"kind": kind, "where": []}, "trigger": trigger,
        "confirm": {"n_of_m": [1, 1], "min_confidence": 0.5},
        "response": {"severity": "medium", "cooldown_s": 60}, **extra,
    })


def polygon(zone_id="z1", kind="special", box=(0.0, 0.0, 0.5, 1.0), read_area=False):
    x1, y1, x2, y2 = box
    return CompiledZone(zone_id, "Gate", kind, "polygon", [(x1, y1), (x2, y1), (x2, y2), (x1, y2)], None, read_area)


def line(zone_id="line"):
    return CompiledZone(zone_id, "Gate line", "special", "line", [(0.0, 0.5), (1.0, 0.5)], "both")


def car(x=200.0, y=400.0, track_id=1, cls="car", ts=T0):
    """A 200 px square box whose foot point is (x, y)."""
    return TrackedObject(track_id, cls, 0.9, (x - 100, y - 200, x + 100, y), (x, y), ts)


class FakeAnalyzer:
    def __init__(self):
        self.callbacks = []

    def subscribe(self, callback):
        self.callbacks.append(callback)

    def start(self):
        pass

    def stop(self):
        pass


class FakeClipper:
    """Writes a real sidecar and clip row without needing FFmpeg."""

    def __init__(self, folder: Path):
        self.folder = folder

    def process_clip_request(self, req, db_conn=None, **_):
        clip_id = f"clip{len(list(self.folder.glob('*.mp4'))) + 1}"
        mp4, sidecar = self.folder / f"{clip_id}.mp4", self.folder / f"{clip_id}.meta.json"
        mp4.write_bytes(b"video")
        sidecar.write_text(json.dumps({
            "id": clip_id, "kind": "event", "camera_id": req.camera_id, "path": str(mp4), "start_ts": T0,
            "end_ts": T0 + 1000, "status": "ready", "created_at": T0, "metadata": req.metadata,
        }), encoding="utf-8")
        db_conn.execute(
            "INSERT INTO clips (id, kind, camera_id, path, sidecar_path, created_at) VALUES (?, 'event', ?, ?, ?, ?)",
            (clip_id, req.camera_id, str(mp4), str(sidecar), T0),
        )
        db_conn.commit()
        return ClipResult(clip_id, "event", req.camera_id, str(mp4), str(sidecar), T0, T0 + 1000, 1.0, 5, "", "ready",
                          [], T0)


class Camera:
    """A CameraRuntime driven frame by frame, with the real worker, event service and database."""

    def __init__(self, worker, folder, zones=None, rule=None):
        self.conn = get_connection()
        self.conn.execute("INSERT INTO cameras (id, name, rtsp_url_enc, created_at) VALUES ('cam01', 'Gate', '', 1)")
        zones = zones or [polygon()]
        rule = rule or spec()
        for z in zones:
            self.conn.execute(
                "INSERT INTO zones (id, camera_id, name, kind, shape, points_json, created_at, updated_at)"
                " VALUES (?, 'cam01', ?, ?, ?, '[]', 1, 1)", (z.id, z.name, z.kind, z.shape),
            )
        self.conn.execute(
            "INSERT INTO registered_actions (id, zone_id, name, severity, spec_json, created_at, updated_at)"
            " VALUES ('r1', ?, 'Any vehicle', 'medium', '{}', 1, 1)", (zones[0].id,),
        )
        self.conn.commit()
        self.worker, self.folder, self.ts = worker, folder, T0
        self.events = EventService(
            clipper=FakeClipper(folder), clock=SimulatedClock(T0), plates_available=lambda: worker.available
        )
        self.rt = CameraRuntime(
            "cam01", FakeAnalyzer(), self.events, rules=[CompiledRule("r1", zones[0].id, rule)],
            zones={z.id: z for z in zones}, plate_worker=worker,
        )

    def frame(self, *objects, step_ms=250):
        self.ts += step_ms
        rng = np.random.default_rng(1)
        image = rng.integers(0, 255, (SIZE[1], SIZE[0], 3), np.uint8)
        frame = TrackedFrame("cam01", self.ts, SIZE, list(objects), image)
        self.rt.on_plate_frame(frame)
        self.rt.on_tracked_frame(frame)

    def settle(self):
        """Wait until every queued crop has been read."""
        until(lambda: self.worker.status()["queue_length"] == 0 and not any(
            s.pending for s in self.rt._plate_sessions.values()), "the plate queue")

    def event(self):
        rows = self.events.get_events(self.conn)
        assert len(rows) == 1
        return rows[0]

    def alert(self):
        return self.conn.execute("SELECT message FROM alerts").fetchone()["message"]


# --- pure parts --------------------------------------------------------------------------------------------------

def test_judge_flags_incomplete_plates_but_keeps_the_text():
    cfg = PlateSettings()
    ok = judge(VoteResult(PLATE, 0.9, None, 3, "ok", PLATE), cfg)
    assert (ok.status, ok.text) == ("ok", PLATE)
    bharat = judge(VoteResult("22BH1234AA", 0.9, None, 3, "ok", "22BH1234AA"), cfg)
    assert bharat.status == "ok"
    short = judge(VoteResult("KA05AB123", 0.9, None, 3, "ok", "KA05AB123"), cfg)
    assert (short.status, short.text) == ("flagged", "KA05AB123")
    odd = judge(VoteResult(None, 0.9, None, 3, "invalid_format", "X99"), cfg)
    assert (odd.status, odd.text) == ("flagged", "X99")
    for reason in ("no_reads", "too_few_reads"):
        none = judge(VoteResult(None, 0.4, None, 1, reason, "KA05"), cfg)
        assert (none.status, none.text) == ("unreadable", None)


def test_distance_to_segment():
    assert distance_to_segment((5, 3), (0, 0), (10, 0)) == 3
    assert distance_to_segment((13, 4), (0, 0), (10, 0)) == 5
    assert distance_to_segment((3, 4), (0, 0), (0, 0)) == 5


def regions(rule, *zones, ts=T0):
    return build_regions([CompiledRule("r1", zones[0].id, rule)], {z.id: z for z in zones}, SIZE, ts)


def test_reads_only_inside_zones_with_an_armed_vehicle_rule():
    inside, outside = car(x=200), car(x=800)
    r = regions(spec(), polygon())
    assert r.allow(inside, 2.0) and not r.allow(outside, 2.0)

    assert not regions(spec(kind="person"), polygon()).allow(inside, 2.0)
    expired = spec(valid={"from_date": "2020-01-01", "until_date": "2020-01-02"})
    assert not regions(expired, polygon()).allow(inside, 2.0)
    assert not build_regions([], {"z1": polygon()}, SIZE, T0).allow(inside, 2.0)
    pixels = CompiledZone("z1", "Gate", "special", "polygon", [(0, 0), (500, 0), (500, 1000), (0, 1000)])
    assert regions(spec(), pixels).allow(inside, 2.0)


def test_line_rules_read_near_the_line_and_read_areas_limit_reading():
    near, far = car(y=400), car(y=950)  # the line is at y=500 and one box diagonal is 283 px
    r = regions(spec("line_crossing"), line())
    assert r.allow(near, 1.0) and not r.allow(far, 1.0)

    area = polygon("area", "normal", (0.0, 0.9, 0.5, 1.0), read_area=True)
    r = regions(spec("line_crossing"), line(), area)
    assert r.allow(far, 1.0) and not r.allow(near, 1.0)
    r = regions(spec(), polygon(), area)
    assert r.allow(far, 1.0) and not r.allow(near, 1.0)


@pytest.mark.parametrize(("extra", "pending", "shown"), [
    ({"plate": PLATE, "plate_status": "ok"}, False, f"car {PLATE} ·"),
    ({"plate": "KA05AB12", "plate_status": "flagged"}, False, "car KA05AB12 (flagged: plate not readable) ·"),
    ({"plate": None, "plate_status": "unreadable"}, False, "car plate unreadable ·"),
    ({}, True, "car plate pending ·"),
    ({}, False, "car plate unreadable ·"),
])
def test_alert_text(extra, pending, shown):
    msg = format_rule_alert_message("R", "Gate", "Z", T0, "medium", subject_info={"cls": "car", **extra},
                                    plate_pending=pending)
    assert msg.startswith(f"[MEDIUM] {shown}")
    person = format_rule_alert_message("R", "Gate", "Z", T0, "medium", subject_info={"cls": "person"},
                                       plate_pending=True)
    assert "plate" not in person


def test_new_tracker_does_not_reuse_ids_of_other_cameras():
    image = np.zeros((200, 200, 3), np.uint8)
    first, second = Tracker(), None
    ids = set()
    for x in (10.0, 110.0):  # a second camera starts between the two vehicles of the first
        box = [Detection("car", 0.9, (x, 10.0, x + 60, 90.0))]
        for t in range(3):
            seen = first.update(box, image, t)
        ids |= {o.track_id for o in seen}
        second = second or Tracker()
    assert len(ids) == 2


# --- worker ------------------------------------------------------------------------------------------------------

def test_worker_drops_oldest_when_full(make_worker):
    engine = Engine()
    engine.go.clear()
    worker = make_worker(engine, queue_size=2)
    until(lambda: worker.status()["status"] == "ok")
    finals = []
    sessions = [PlateSession("cam01", n, lambda s, r, final: finals.append(s.track_id) if final else None)
                for n in range(5)]
    worker.submit(sessions[0], vehicle_image(), T0)
    until(lambda: worker.status()["queue_length"] == 0)  # number 0 is being read and blocks
    for s in sessions[1:]:
        worker.submit(s, vehicle_image(), T0)
    assert (worker.status()["queue_drops"], worker.status()["queue_length"]) == (2, 2)
    assert [s.attempts for s in sessions] == [1, 0, 0, 1, 1]
    worker.finish(sessions[1])
    assert finals == [1]  # its only crop was dropped, so the final result does not wait for anything
    engine.go.set()
    until(lambda: worker.status()["reads"] == 3)
    assert [len(s.reads) for s in sessions] == [1, 0, 0, 1, 1]


def test_missing_weights_disable_reading_without_crash(make_worker, monkeypatch, tmp_path, caplog):
    monkeypatch.setattr("app.plates.detect.DEFAULT_WEIGHTS", str(tmp_path / "none.pt"))
    with caplog.at_level(logging.WARNING):
        worker = make_worker(load=load_models)
        until(lambda: worker.status()["status"] == "off")
    assert "weights not found" in worker.status()["message"].lower()
    assert "Plate reading is off" in caplog.text
    cam = Camera(worker, tmp_path)
    cam.frame(car())
    assert "plate unreadable" in cam.alert()  # not 'pending': nothing will come
    cam.rt.stop()
    assert cam.event()["subject"]["plate_status"] == "unreadable"


def test_disabled_in_config_and_system_health():
    from app.api.system import get_system_health
    from app.core import health

    worker = PlateWorker(PlateSettings(enabled=False))
    worker.start()
    assert worker._thread is None and not worker.available
    before = dict(health._components)
    try:
        health.register_component("plate_reader", worker.status)
        shown = get_system_health(None, get_connection())["plate_reader"]
    finally:
        health._components.clear()
        health._components.update(before)
    assert shown["status"] == "off" and "config" in shown["message"]


def test_engine_failure_turns_reading_off_and_reloads(make_worker):
    broken, good = Engine(), Engine()
    broken.error = OcrError("gone")
    engines = [broken, good]
    worker = make_worker(load=lambda _: (Finder(), engines.pop(0)), engine_retry_s=0.3)
    until(lambda: worker.status()["status"] == "ok")
    finals = []
    s = PlateSession("cam01", 1, lambda s, r, final: finals.append(r.verdict.status) if final else None)
    worker.submit(s, vehicle_image(), T0)
    worker.finish(s)
    until(lambda: finals == ["unreadable"])
    until(lambda: worker.status()["status"] == "off")
    until(lambda: worker.status()["status"] == "ok", "the reload")
    assert broken.closed


def test_one_bad_crop_does_not_stop_the_worker(make_worker):
    engine = Engine()
    engine.error = ValueError(f"bad {PLATE}")
    worker = make_worker(engine)
    s = PlateSession("cam01", 1, lambda *_: None)
    worker.submit(s, vehicle_image(), T0)
    until(lambda: worker.status()["errors"] == 1)
    engine.error = None
    worker.submit(s, vehicle_image(), T0 + 300)
    until(lambda: len(s.reads) == 1)


# --- frame to event, alert, sidecar and index ----------------------------------------------------------------------

def test_plate_reaches_event_alert_sidecar_and_search_index(make_worker, tmp_path):
    engine = Engine()
    engine.go.clear()
    cam = Camera(make_worker(engine), tmp_path)
    cam.frame(car())
    assert "plate pending" in cam.alert()
    assert "plate" not in cam.event()["subject"]

    cam.frame(car())
    engine.go.set()
    cam.settle()
    cam.frame(car())
    subject = cam.event()["subject"]
    assert (subject["plate"], subject["plate_status"]) == (PLATE, "ok")
    assert subject["plate_confidence"] == pytest.approx(0.95)
    assert PLATE in cam.alert()
    assert cam.rt.attr_store.get_known_value(1, "plate") == PLATE

    cam.frame()  # the vehicle is gone
    cam.frame(step_ms=2500)
    event = cam.event()
    assert event["ended_at"] and event["clip_id"] == "clip1"
    sidecar = json.loads((tmp_path / "clip1.meta.json").read_text(encoding="utf-8"))
    assert (sidecar["plate"], sidecar["plate_confidence"]) == (PLATE, subject["plate_confidence"])
    assert sidecar["plate_crop"] == "clip1_plate.jpg"
    assert cv2.imread(str(tmp_path / "clip1_plate.jpg")).shape[1] >= 100

    def search(text):
        return [r[0] for r in cam.conn.execute(
            "SELECT event_id FROM events_plate_fts WHERE plate_key MATCH ?", (f'"{text}"',))]
    assert search("05AB") == [event["id"]] and search("99Z") == []

    # The database is lost: the plate comes back from the sidecar.
    cam.conn.execute("DELETE FROM alerts")
    cam.conn.execute("DELETE FROM events")
    cam.conn.execute("DELETE FROM clips")
    assert search("05AB") == []
    cam.conn.commit()
    assert rebuild_index(str(tmp_path), conn=cam.conn)["restored_events"] == 1
    again = cam.event()
    assert (again["subject"]["plate"], again["subject"]["plate_confidence"]) == (PLATE, subject["plate_confidence"])
    assert again["subject"]["plate_crop"] == "clip1_plate.jpg" and again["plate_key"] == PLATE
    assert search("1234") == [event["id"]]


def test_late_read_updates_an_event_that_has_already_ended(make_worker, tmp_path):
    """A line crossing ends in the frame it starts, so its plate always comes later."""
    engine = Engine()
    engine.go.clear()
    cam = Camera(make_worker(engine), tmp_path, zones=[line()], rule=spec("line_crossing"))
    cam.frame(car(y=450))
    cam.frame(car(y=550))
    assert cam.event()["ended_at"] and cam.event()["clip_id"] == "clip1"
    assert "plate pending" in cam.alert()
    assert "plate" not in json.loads((tmp_path / "clip1.meta.json").read_text(encoding="utf-8"))

    engine.go.set()
    cam.settle()
    cam.frame(car(y=600))
    assert cam.event()["subject"]["plate"] == PLATE and PLATE in cam.alert()
    assert json.loads((tmp_path / "clip1.meta.json").read_text(encoding="utf-8"))["plate"] == PLATE
    count = cam.conn.execute("SELECT count FROM alerts").fetchone()["count"]
    assert count == 1  # changing the text is not a second alert

    cam.frame(step_ms=2500)
    cam.frame()
    assert not cam.events._plate_tracks and not cam.rt._plate_sessions
    assert cam.rt.attr_store.get(1) is None


def test_flagged_and_unreadable_plates(make_worker, tmp_path):
    cam = Camera(make_worker(Engine("KA05AB12")), tmp_path)
    for _ in range(3):
        cam.frame(car())
    cam.settle()
    cam.frame(car())
    subject = cam.event()["subject"]
    assert (subject["plate"], subject["plate_status"]) == ("KA05AB12", "flagged")
    assert "KA05AB12 (flagged: plate not readable)" in cam.alert()
    # Shown, but never 'known': a rule condition on the plate must not match it.
    assert not cam.rt.attr_store.is_known(1, "plate")


def test_vehicle_without_any_read_ends_as_unreadable(make_worker, tmp_path):
    cam = Camera(make_worker(Engine("")), tmp_path)
    cam.frame(car())
    assert "plate pending" in cam.alert()
    cam.settle()
    cam.frame(step_ms=2500)
    cam.frame()
    subject = cam.event()["subject"]
    assert (subject["plate"], subject["plate_status"]) == (None, "unreadable")
    assert "plate unreadable" in cam.alert()
    sidecar = json.loads((tmp_path / "clip1.meta.json").read_text(encoding="utf-8"))
    assert sidecar["plate"] is None and sidecar["plate_status"] == "unreadable"
    assert cam.event()["plate_key"] is None


def test_event_that_starts_after_the_plate_was_read_gets_it(make_worker, tmp_path):
    late = spec()
    late.trigger.min_seconds = 2.0
    cam = Camera(make_worker(Engine(), max_attempts_per_track=3), tmp_path, rule=late)
    for _ in range(6):
        cam.frame(car())
    cam.settle()
    assert cam.rt._plate_sessions[1].attempts == 3 and not cam.events.get_events(cam.conn)
    for _ in range(4):
        cam.frame(car())
    assert cam.event()["subject"]["plate"] == PLATE and cam.event()["plate_key"] == PLATE
    assert PLATE in cam.alert()


def test_attempts_are_limited_and_only_for_vehicles_in_the_zone(make_worker, tmp_path):
    cam = Camera(make_worker(Engine()), tmp_path)
    far = TrackedObject(4, "car", 0.9, (200, 300, 290, 390), (245, 390), T0)  # 90 px high: too small
    for _ in range(4):
        cam.frame(car(), car(x=800, track_id=2), car(track_id=3, cls="person"), far, step_ms=100)
    sessions = cam.rt._plate_sessions
    assert 3 not in sessions
    assert [sessions[t].attempts for t in (1, 2, 4)] == [2, 0, 0]  # one per 0.2 s


def test_stop_waits_for_outstanding_reads(make_worker, tmp_path):
    engine = Engine()
    engine.go.clear()
    cam = Camera(make_worker(engine), tmp_path)
    cam.frame(car())
    cam.frame(car())
    threading.Timer(0.3, engine.go.set).start()
    cam.rt.stop()
    assert cam.event()["subject"]["plate"] == PLATE
    assert json.loads((tmp_path / "clip1.meta.json").read_text(encoding="utf-8"))["plate"] == PLATE


def test_person_events_have_no_plate(make_worker, tmp_path):
    cam = Camera(make_worker(Engine()), tmp_path, rule=spec(kind="person"))
    cam.frame(car(cls="person"))
    cam.frame(car(cls="person"), step_ms=2500)
    assert "plate" not in cam.alert() and "plate" not in cam.event()["subject"]


def test_plate_never_logged_above_debug(make_worker, tmp_path, caplog):
    engine = Engine()
    with caplog.at_level(logging.DEBUG):
        cam = Camera(make_worker(engine), tmp_path)
        for _ in range(3):
            cam.frame(car())
        cam.settle()
        engine.error = ValueError(f"bad {PLATE}")
        cam.frame(car())
        cam.settle()
        cam.frame(car())
        cam.rt.stop()
    assert cam.event()["subject"]["plate"] == PLATE
    leaks = [r.getMessage() for r in caplog.records if PLATE in r.getMessage() and r.levelno > logging.DEBUG]
    assert leaks == []
    assert any(PLATE in r.getMessage() for r in caplog.records)  # the check itself sees plate texts


def test_update_sidecar_merges(tmp_path):
    path = tmp_path / "c.meta.json"
    path.write_text('{"a": 1, "status": "incomplete"}', encoding="utf-8")
    threads = [threading.Thread(target=update_sidecar, args=(path, {f"k{n}": n})) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"a": 1, "status": "incomplete", **{f"k{n}": n for n in range(8)}}
    assert not list(tmp_path.glob("*.tmp"))


# --- real models on a real clip ----------------------------------------------------------------------------------

@pytest.mark.gpu
@pytest.mark.integration
def test_real_clip_produces_reads(make_worker, tmp_path):
    from app.plates.baseline import load_passes
    from app.plates.detect import DEFAULT_WEIGHTS, repo_path
    from app.sources.filesource import FileSource
    from app.sources.timesource import FileTimeSource

    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("no CUDA GPU")
    truth = repo_path("test_data/vehicles/passes_ground_truth.csv")
    clips = {p.name: p for p in repo_path("backend/data/clips").rglob("*.mp4")}
    labelled = [p for p in load_passes(truth) if p.truth and p.clip in clips] if truth.is_file() else []
    if not labelled or not repo_path(DEFAULT_WEIGHTS).is_file():
        pytest.skip("labelled clips or plate weights are not on this machine")
    from app.vision.detector import Detector

    worker = make_worker(load=load_models, ocr_engine="easyocr_whole")
    end = time.monotonic() + 120
    while worker.status()["status"] == "loading" and time.monotonic() < end:
        time.sleep(0.1)
    if not worker.available:
        pytest.skip(worker.status()["message"])

    cam = Camera(worker, tmp_path, zones=[polygon(box=(0.0, 0.0, 1.0, 1.0))])
    source = FileSource(str(clips[labelled[0].clip]), FileTimeSource(T0))
    detector, tracker = Detector(), Tracker(fps=int(source.fps))
    for n, (image, ts) in enumerate(source.iter_frames()):
        if n % 5:
            continue
        objects = tracker.update(detector.detect(image), image, ts)
        frame = TrackedFrame("cam01", ts, (source.width, source.height), objects, image)
        cam.rt.on_plate_frame(frame)
        cam.rt.on_tracked_frame(frame)
        cam.settle()
    cam.rt.stop()
    assert worker.status()["reads"] > 0
    subjects = [e["subject"] for e in cam.events.get_events(cam.conn)]
    assert subjects and all(s["plate_status"] in ("ok", "flagged", "unreadable") for s in subjects)
