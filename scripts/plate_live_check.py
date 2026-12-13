"""Replay the labelled clips through the live plate pipeline in real time and compare with the Step 12 baseline.

WHY: the baseline read every crop without hurry. Live, the analyzer skips frames, crops are dropped when the queue is
full and only vehicles near an armed zone are read. This script shows what that costs: the same passes, the same
matching, the zones and rules of the app database, but through Analyzer, CameraRuntime, PlateWorker and EventService.
The app database is only read; events go to a temporary database under data/plate_live_check/<date>/.
Takes as long as the clips. If no pass is matched, check that the camera names in --db and in the CSV agree.

  backend/.venv/Scripts/python.exe scripts/plate_live_check.py --baseline-date 2026-12-12
"""

import argparse
import json
import logging
import sqlite3
import sys
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import median

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core import db as core_db
from app.core.clock import Clock
from app.pipeline.analyzer import Analyzer
from app.pipeline.camera_runtime import CameraRuntime, load_rules_for_camera
from app.plates.baseline import load_passes, match_track
from app.plates.batch import VehicleTrack
from app.plates.normalise import NormalisedRead
from app.plates.settings import load_plate_settings
from app.plates.voting import judge, vote
from app.plates.worker import PlateWorker
from app.services.events import EventService
from app.tools.migrate import migrate
from app.vision.detector import Detector
from app.vision.tracker import Tracker

OUTCOMES = ("correct", "wrong", "flagged", "unreadable")


class ClipSource:
    """Plays a clip at its own speed and offers only the newest frame, like `RTSPSource`."""

    def __init__(self, path: Path) -> None:
        self._cap = cv2.VideoCapture(str(path))
        if not self._cap.isOpened():
            raise RuntimeError(f"Could not open {path}")
        self.fps = self._cap.get(cv2.CAP_PROP_FPS) or 25.0
        self.done = threading.Event()
        self.start_ms = 0
        self._latest: tuple | None = None
        self._thread = threading.Thread(target=self._run, name="clip-source", daemon=True)

    def start(self) -> None:
        self.start_ms = Clock().now_ms()
        self._thread.start()

    def _run(self) -> None:
        begin, n = time.monotonic(), 0
        while True:
            ok, frame = self._cap.read()
            if not ok:
                break
            n += 1
            time.sleep(max(0.0, begin + n / self.fps - time.monotonic()))
            self._latest = (frame, Clock().now_ms())
        self._cap.release()
        self.done.set()

    def get_latest(self) -> tuple | None:
        return self._latest


def copy_setup(app_db: Path, conn: sqlite3.Connection) -> None:
    """Copy cameras, zones and rules, which events refer to, into the temporary database."""
    conn.execute("ATTACH DATABASE ? AS app", (app_db.as_posix(),))
    for table in ("cameras", "zones", "registered_actions"):
        conn.execute(f"INSERT INTO main.{table} SELECT * FROM app.{table}")
    conn.commit()
    conn.execute("DETACH DATABASE app")


def outcome(truth: str, status: str, text: str | None) -> str:
    """Outcome of a pass whose plate a human could read."""
    return status if status != "ok" else "correct" if text == truth else "wrong"


def replay(clip: Path, camera: str, rules: tuple, detector: Detector, worker: PlateWorker) -> dict:
    """Play one clip through the live pipeline; returns tracks, final plates, events and delays."""
    source = ClipSource(clip)
    events = EventService(plates_available=lambda: worker.available)
    runtime = CameraRuntime(
        camera, Analyzer(camera, source, detector, Tracker(fps=int(source.fps))), events, *rules, plate_worker=worker
    )
    tracks: dict[int, VehicleTrack] = {}
    plates: dict[int, tuple[str, str | None]] = {}
    first_ok_ms: dict[int, int] = {}

    def record_path(frame) -> None:
        for o in frame.objects:
            if o.cls != "person":
                t = tracks.setdefault(o.track_id, VehicleTrack(o.track_id))
                t.path.append(((frame.ts_ms - source.start_ms) / 1000, o.xyxy))
                t.classes[o.cls] += 1

    bind = events.bind_plate

    def record_plate(camera_id, track_id, result, gone, conn) -> None:
        plates[track_id] = (result.verdict.status, result.verdict.text)
        if result.verdict.status == "ok":
            first_ok_ms.setdefault(track_id, Clock().now_ms())
        bind(camera_id, track_id, result, gone, conn)

    events.bind_plate = record_plate
    runtime.analyzer.subscribe(record_path, maxsize=100)
    source.start()
    runtime.start()
    source.done.wait()
    frames = runtime.processed_frames
    seconds = (Clock().now_ms() - source.start_ms) / 1000
    runtime.stop()
    rows = core_db.get_connection().execute(
        # Only vehicle rules: a track whose class flips can also cause a person event, which never gets a plate.
        "SELECT e.track_id, e.started_at, e.subject_json FROM events e JOIN registered_actions a ON a.id = e.action_id "
        "WHERE e.camera_id = ? AND e.started_at >= ? AND json_extract(a.spec_json, '$.subject.kind') = 'vehicle'",
        (camera, source.start_ms),
    ).fetchall()
    return {
        "tracks": list(tracks.values()), "plates": plates, "fps": frames / seconds,
        "events": {r["track_id"]: json.loads(r["subject_json"]) for r in rows},
        "delays": [max(0, first_ok_ms[r["track_id"]] - r["started_at"]) / 1000 for r in rows
                   if r["track_id"] in first_ok_ms],
    }


def baseline_verdicts(date: str, cfg) -> dict[tuple[str, int], str]:
    """Outcomes of the Step 12 reads with the same flagging rule."""
    path = ROOT / f"data/plate_baseline/{date}/reads_{cfg.ocr_engine}.json"
    out = {}
    for row in json.loads(path.read_text(encoding="utf-8")):
        if row["truth"] is not None:
            reads = [NormalisedRead(r["text"], tuple(r["confs"]), r["valid"], r["repairs"]) for r in row["reads"]]
            verdict = judge(vote(reads, cfg), cfg)
            out[row["camera"], row["pass_no"]] = outcome(row["truth"], verdict.status, verdict.text)
    return out


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--truth", type=Path, default=ROOT / "test_data/vehicles/passes_ground_truth.csv")
    parser.add_argument("--clips", type=Path, default=ROOT / "backend/data/clips")
    parser.add_argument("--db", type=Path, default=ROOT / "backend/data/mcvms.db", help="app database, only read")
    parser.add_argument("--baseline-date", required=True, help="date folder of the Step 12 baseline")
    parser.add_argument("--limit", type=int, help="only the first N clips")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    date = datetime.now().astimezone().date().isoformat()
    work_dir = ROOT / "data/plate_live_check" / date
    work_dir.mkdir(parents=True, exist_ok=True)
    cfg = load_plate_settings()

    with sqlite3.connect(f"file:{args.db.as_posix()}?mode=ro", uri=True) as app_db:
        app_db.row_factory = sqlite3.Row
        cameras = {r["name"]: r["id"] for r in app_db.execute("SELECT id, name FROM cameras")}
        rules = {name: load_rules_for_camera(cid, app_db) for name, cid in cameras.items()}
    app_db.close()

    temp_db = work_dir / "events.db"
    for old in work_dir.glob("events.db*"):
        old.unlink()
    core_db.set_db_path(temp_db)
    migrate(Clock())
    copy_setup(args.db, core_db.get_connection())

    passes = load_passes(args.truth)
    files = {p.name: p for p in args.clips.rglob("*.mp4")}
    clips = list(dict.fromkeys(p.clip for p in passes))[:args.limit]
    detector, worker = Detector(), PlateWorker(cfg)
    worker.start()
    while worker.status()["status"] == "loading":
        time.sleep(0.1)
    if not worker.available:
        print(f"ERROR: {worker.status()['message']}")
        return 1

    rows, delays, fps = [], [], []
    for n, clip in enumerate(clips, 1):
        members = [p for p in passes if p.clip == clip]
        camera = members[0].camera
        run = replay(files[clip], cameras[camera], rules[camera], detector, worker)
        delays += run["delays"]
        fps.append(run["fps"])
        for p in members:
            track = match_track(run["tracks"], p.t_s, p.category, cfg)
            tid = track.track_id if track else None
            status, text = run["plates"].get(tid, ("unreadable", None))
            event = run["events"].get(tid)
            rows.append({
                "camera": camera, "pass_no": p.pass_no, "category": p.category, "truth": p.truth, "text": text,
                "outcome": outcome(p.truth, status, text) if p.truth else status,
                "matched": track is not None, "has_event": event is not None,
                "event_has_same_plate": event is not None and event.get("plate") == text,
            })
        print(f"[{n}/{len(clips)}] {clip}: {[r['outcome'] for r in rows[-len(members):]]}, "
              f"{run['fps']:.1f} fps, {worker.status()['queue_drops']} drops so far", flush=True)
    status = worker.status()
    worker.stop()
    (work_dir / "passes.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")

    base = baseline_verdicts(args.baseline_date, cfg)
    readable = [r for r in rows if r["truth"]]
    live_count = Counter(r["outcome"] for r in readable)
    base_count = Counter(base[r["camera"], r["pass_no"]] for r in readable)
    moves = Counter((base[r["camera"], r["pass_no"]], r["outcome"]) for r in readable)
    with_event = [r for r in rows if r["has_event"]]
    result = {
        "date": date, "command": "python scripts/plate_live_check.py " + " ".join(sys.argv[1:]), "clips": len(clips),
        "passes": len(rows), "readable": len(readable), "matched": sum(r["matched"] for r in rows),
        "live": {o: live_count[o] for o in OUTCOMES}, "baseline": {o: base_count[o] for o in OUTCOMES},
        "changes": {f"{a} -> {b}": c for (a, b), c in sorted(moves.items()) if a != b},
        "live_by_category": {
            c: dict(Counter(r["outcome"] for r in readable if r["category"] == c))
            for c in sorted({r["category"] for r in readable})
        },
        "human_unreadable": dict(Counter(r["outcome"] for r in rows if not r["truth"])),
        "passes_with_event": len(with_event),
        "events_with_same_plate": sum(r["event_has_same_plate"] for r in with_event),
        "plate_delay_s": {"events": len(delays), "median": median(delays) if delays else None,
                          "max": max(delays, default=None)},
        "analysis_fps_median": median(fps), "analysis_fps_min": min(fps), "reads": status["reads"], "queue_drops": status["queue_drops"],
        "errors": status["errors"], "engine": status["engine"],
    }
    out_dir = ROOT / "docs/results" / f"plate_live_{date}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "live_check.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
