"""Speed benchmark: how many cameras can this computer analyse at once? (docs/09 s4.5)

Runs the live pipeline (decode, detect, track, rules, plate reading, recording, clip cutting, alerts) with looping
video files in place of cameras. More cameras than files means the files are used several times, so those runs are
SIMULATED. Every vehicle in the picture triggers a rule and gets its plate read, which is the heaviest case.

  python -m app.tools.bench --clips a.mp4 b.mp4 c.mp4 --cameras 1 2 3 4 5 6 --seconds 60
  python -m app.tools.bench --synthetic --cameras 1 2 --seconds 10     (no GPU and no footage needed)
  python -m app.tools.bench --storage-estimate --cameras 3

Results go to docs/results/bench_<date>.csv and .json; `scripts/plot_bench.py` draws them. Camera encoding and network
delay are not included. If the numbers look bad, first check that no other program uses the GPU: stop the backend.
"""

import argparse
import csv
import json
import logging
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Self

import cv2
import numpy as np
import psutil

from app.config import config
from app.core import db as core_db
from app.core import latency
from app.core.background import PeriodicThread
from app.core.clock import Clock
from app.pipeline.analyzer import Analyzer
from app.pipeline.camera_runtime import CameraRuntime, load_rules_for_camera
from app.plates.settings import load_plate_settings
from app.plates.worker import PlateWorker
from app.recorder.clipper import Clipper
from app.recorder.ffmpeg_recorder import FFmpegRecorder
from app.recorder.policy import estimate_storage_gb, load_storage_settings
from app.services.alerts import AlertService
from app.services.events import EventService
from app.sources.filesource import LoopingFileSource
from app.tools.migrate import migrate
from app.vision.tracker import Tracker

ROOT = Path(__file__).resolve().parents[3]
TARGET_FPS = 8.0  # docs/01 s5: per camera, with 3 cameras
TARGET_ALERT_P95_MS = 2000.0  # docs/01 s5
WARM_UP_S = 5.0  # first frames are slow while the GPU and the trackers start; they are not measured

RULE = {
    "name": "Benchmark: any vehicle", "subject": {"kind": "vehicle", "where": []},
    "trigger": {"template": "presence", "min_seconds": 0.0, "reset_after_s": 2.0},
    "confirm": {"n_of_m": [2, 3], "min_confidence": 0.5},
    "response": {"severity": "medium", "cooldown_s": 0, "pre_roll_s": 5, "hold_s": 5, "max_clip_min": 1},
}


def make_synthetic_video(path: Path) -> None:
    """Four seconds in which a red and a blue box (truck and car for the synthetic detector) cross the picture."""
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 25, (640, 360))
    for i in range(100):
        frame = np.full((360, 640, 3), 50, dtype=np.uint8)
        if i < 60:
            cv2.rectangle(frame, (20 + 8 * i, 60), (100 + 8 * i, 130), (0, 0, 255), -1)
            cv2.rectangle(frame, (540 - 8 * i, 220), (620 - 8 * i, 290), (255, 0, 0), -1)
        out.write(frame)
    out.release()


class LoadSampler:
    """Samples the load of the computer once per second. Values are for all programs together."""

    def __init__(self) -> None:
        self.cpu: list[float] = []
        self.ram_gb: list[float] = []
        self.gpu: list[float] = []
        self.gpu_mem_mb: list[float] = []
        psutil.cpu_percent()
        self._job = PeriodicThread("bench-load", 1.0, self._sample)

    def _sample(self) -> None:
        self.cpu.append(psutil.cpu_percent())
        self.ram_gb.append(psutil.virtual_memory().used / 1024**3)
        if shutil.which("nvidia-smi"):
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10, check=False,
            ).stdout.split("\n")[0]
            if "," in out:
                use, mem = out.split(",")
                self.gpu.append(float(use))
                self.gpu_mem_mb.append(float(mem))

    def __enter__(self) -> Self:
        self._job.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._job.stop(15)


def mean(values: list[float]) -> float | None:
    """Rounded mean; None without values."""
    return round(sum(values) / len(values), 1) if values else None


def prepare_database(path: Path, cameras: int) -> sqlite3.Connection:
    """New database with one special zone over the whole picture and one rule per camera."""
    core_db.set_db_path(path)
    migrate(Clock())
    conn = core_db.get_connection()
    for i in range(cameras):
        cam = f"bench{i + 1}"
        conn.execute("INSERT INTO cameras (id,name,rtsp_url_enc,created_at) VALUES (?,?,'',0)", (cam, cam))
        conn.execute(
            "INSERT INTO zones (id,camera_id,name,kind,shape,points_json,created_at,updated_at) "
            "VALUES (?,?,'Whole picture','special','polygon','[[0,0],[1,0],[1,1],[0,1]]',0,0)", (f"z-{cam}", cam))
        conn.execute(
            "INSERT INTO registered_actions (id,zone_id,name,spec_json,severity,created_at,updated_at) "
            "VALUES (?,?,?,?,'medium',0,0)", (f"a-{cam}", f"z-{cam}", RULE["name"], json.dumps(RULE)))
    return conn


def run_once(
    cameras: int, clips: list[Path], seconds: float, detector: Any, worker: PlateWorker | None, work_dir: Path
) -> dict[str, Any]:
    """Run `cameras` pipelines for `seconds` and return one result row."""
    conn = prepare_database(work_dir / "bench.db", cameras)
    clock = Clock()
    clipper = Clipper(str(work_dir / "clips"), str(work_dir / "continuous"), clock=clock)
    events = EventService(
        AlertService(), clipper, clock, plates_available=(lambda: worker.available) if worker else None,
        defer_clips=True,
    )
    frame_to_alert: list[float] = []
    busy_ms: list[float] = []
    fired_ms: dict[str, int] = {}
    measuring = threading.Event()
    handle = events.handle_decision

    def timed(**kwargs: Any) -> dict[str, Any]:
        start = time.perf_counter()
        row = handle(**kwargs)
        if measuring.is_set():
            if kwargs["decision"].kind == "start":
                now = clock.now_ms()
                frame_to_alert.append(now - kwargs["now_ms"])
                fired_ms[row["id"]] = now
            elif kwargs["decision"].kind == "end":
                busy_ms.append((time.perf_counter() - start) * 1000)
        return row

    events.handle_decision = timed  # type: ignore[method-assign]
    files = [clips[i % len(clips)] for i in range(cameras)]
    sources = [LoopingFileSource(str(f), clock, f"bench{i + 1}") for i, f in enumerate(files)]
    analysed = [0] * cameras
    runtimes, recorders = [], []
    for i, source in enumerate(sources):
        cam = f"bench{i + 1}"
        analyzer = Analyzer(cam, source, detector, Tracker(fps=int(source.fps)))  # type: ignore[arg-type]

        def count(_frame: Any, i: int = i) -> None:
            analysed[i] += 1

        analyzer.subscribe(count, maxsize=1000)
        rules, zones = load_rules_for_camera(cam, conn)
        runtimes.append(CameraRuntime(cam, analyzer, events, rules, zones, clipper=clipper, clock=clock,
                                      plate_worker=worker))
        recorders.append(FFmpegRecorder(cam, str(files[i]), str(work_dir / "continuous"), clock,
                                        input_args=("-re", "-stream_loop", "-1")))

    ready: dict[str, float] = {}

    def look_for_clips() -> None:
        for r in core_db.get_connection().execute(
            "SELECT e.id, c.end_ts FROM events e JOIN clips c ON c.id = e.clip_id WHERE c.status = 'ready'"
        ):
            if r["id"] in fired_ms and r["id"] not in ready:
                ready[r["id"]] = clock.now_ms()
                after_end.append((clock.now_ms() - r["end_ts"]) / 1000)

    after_end: list[float] = []
    stopping = threading.Event()
    jobs = [
        PeriodicThread("bench-repair", float(config.clips.get("retry_interval_s", 5.0)),
                       lambda: clipper.repair_all_pending(core_db.get_connection(), stop=stopping.is_set)),
        PeriodicThread("bench-clips", 0.2, look_for_clips),
    ]
    for r in recorders:
        r.start()
    for s in sources:
        s.start()
    for rt in runtimes:
        rt.start()
    for job in jobs:
        job.start()
    time.sleep(WARM_UP_S)

    latency.reset()
    before = list(analysed), [rt.processed_frames for rt in runtimes], [s.frames for s in sources]
    plates_before = worker.status() if worker else {}
    start = time.monotonic()
    measuring.set()
    with LoadSampler() as load:
        time.sleep(seconds)
    elapsed = time.monotonic() - start
    measuring.clear()
    fps = [(a - b) / elapsed for a, b in zip(analysed, before[0], strict=True)]
    rule_fps = [(rt.processed_frames - b) / elapsed for rt, b in zip(runtimes, before[1], strict=True)]
    source_fps = [(s.frames - b) / elapsed for s, b in zip(sources, before[2], strict=True)]
    plates_after = worker.status() if worker else {}
    time.sleep(min(25.0, seconds))  # clips of the last events are still being cut

    stopping.set()  # many clips can still be waiting; only the one being cut is finished
    for job in jobs:
        job.stop(30)
    for group in (runtimes, recorders, sources):
        for item in group:
            item.stop()
    rule_to_alert = latency.summarise(latency.get_samples("rule_to_alert"))
    to_alert = latency.summarise(frame_to_alert)
    to_clip = latency.summarise([(ready[e] - fired_ms[e]) / 1000 for e in ready])
    clip_wait = latency.summarise(after_end)
    block = latency.summarise(busy_ms)

    def rounded(value: float | None, digits: int = 1) -> float | int | None:
        return None if value is None else round(value, digits)

    row = {
        "cameras": cameras, "simulated": cameras > len(clips), "seconds": round(elapsed, 1),
        "source_fps_min": rounded(min(source_fps)), "analysis_fps_min": rounded(min(fps)),
        "analysis_fps_mean": mean(fps), "rule_fps_min": rounded(min(rule_fps)), "events": len(fired_ms),
        "rule_to_alert_p50_ms": rounded(rule_to_alert["p50"]), "rule_to_alert_p95_ms": rounded(rule_to_alert["p95"]),
        "rule_to_alert_max_ms": rounded(rule_to_alert["max"]),
        "frame_to_alert_p50_ms": rounded(to_alert["p50"]), "frame_to_alert_p95_ms": rounded(to_alert["p95"]),
        "frame_to_alert_max_ms": rounded(to_alert["max"]),
        "clips_ready": len(ready),
        "rule_to_clip_p50_s": rounded(to_clip["p50"]), "rule_to_clip_p95_s": rounded(to_clip["p95"]),
        "rule_to_clip_max_s": rounded(to_clip["max"]),
        "clip_end_to_ready_p95_s": rounded(clip_wait["p95"]),
        "event_end_busy_p95_ms": rounded(block["p95"]),
        "plate_reads_per_s": rounded((plates_after["reads"] - plates_before["reads"]) / elapsed, 2) if worker else None,
        "plate_queue_drops": plates_after["queue_drops"] - plates_before["queue_drops"] if worker else None,
        "cpu_percent_mean": mean(load.cpu), "ram_gb_max": rounded(max(load.ram_gb, default=None)),
        "gpu_percent_mean": mean(load.gpu), "gpu_mem_mb_max": max(load.gpu_mem_mb, default=None),
    }
    core_db.set_db_path(None)
    return row


def targets(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare with docs/01 s5. None means the run needed for the answer is missing."""
    three = next((r for r in rows if r["cameras"] == 3), None)
    return {
        "analysis_8_fps_with_3_cameras": None if three is None else three["analysis_fps_min"] >= TARGET_FPS,
        "event_to_alert_p95_under_2_s": None if three is None or three["frame_to_alert_p95_ms"] is None
        else three["frame_to_alert_p95_ms"] < TARGET_ALERT_P95_MS,
    }


def storage_estimate(db: Path, cameras: int) -> dict[str, Any]:
    """Disk space for `cameras` cameras, from the clips and recordings this system has made so far."""
    with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True) as conn:
        clips = conn.execute(
            "SELECT COUNT(*), AVG(size_bytes) / 1e6, AVG(size_bytes * 8 / duration_s) / 1e6, "
            "COUNT(DISTINCT camera_id || date(start_ts / 1000, 'unixepoch')) "
            "FROM clips WHERE status = 'ready' AND duration_s > 0"
        ).fetchone()
    conn.close()
    sizes = [f.stat().st_size for f in (db.parent / "continuous").glob("*/*.mkv")]
    if not clips[0] or not sizes:
        raise SystemExit("No clips or recordings yet; run the system for a while first")
    sizes.sort()
    recording_mbit = sizes[len(sizes) // 2] * 8 / 10 / 1e6  # files of 10 s; the median ignores cut-off files
    per_day = clips[0] / clips[3]
    settings = load_storage_settings()
    estimate = estimate_storage_gb(
        cameras, recording_mbit, per_day, clips[1], settings.retention.event_medium_days, settings
    )
    return {
        "cameras": cameras, "measured": {
            "clips": clips[0], "clip_mb_mean": round(clips[1], 1), "recording_mbit_per_s_median": round(recording_mbit, 1),
            "clips_per_camera_and_active_day": round(per_day, 1),
        },
        "kept": {"recording_hours": settings.continuous.retention_hours,
                 "clip_days": settings.retention.event_medium_days},
        "estimate": estimate,
        "note": "Days with events so far were short test sessions, so a full day can have more events.",
    }


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--clips", type=Path, nargs="+", default=[], help="video files used as cameras")
    parser.add_argument("--cameras", type=int, nargs="+", default=[1, 2, 3, 4, 5, 6])
    parser.add_argument("--seconds", type=float, default=60, help="measured time per run")
    parser.add_argument("--synthetic", action="store_true", help="generated video and detector, no plates")
    parser.add_argument("--no-plates", action="store_true", help="turn the plate worker off")
    parser.add_argument("--out", type=Path, default=ROOT / "docs/results")
    parser.add_argument("--storage-estimate", action="store_true", help="only print the disk space needed")
    parser.add_argument("--db", type=Path, default=ROOT / "backend/data/mcvms.db", help="for --storage-estimate")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)

    if args.storage_estimate:
        print(json.dumps(storage_estimate(args.db, max(args.cameras)), indent=1))
        return 0
    if not args.synthetic and not args.clips:
        parser.error("give --clips or --synthetic")

    worker = None
    rows = []
    with tempfile.TemporaryDirectory(prefix="mcvms_bench_", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        if args.synthetic:
            from app.vision.synthetic_detector import SyntheticBoxDetector

            detector: Any = SyntheticBoxDetector()
            clips = [work / "synthetic.mp4"]
            make_synthetic_video(clips[0])
            device = "cpu"
        else:
            import torch

            from app.vision.detector import Detector

            detector, clips = Detector(), args.clips
            device = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu"
            if not args.no_plates:
                worker = PlateWorker(load_plate_settings())
                worker.start()
                while worker.status()["status"] == "loading":
                    time.sleep(0.1)
                if not worker.available:
                    print(f"ERROR: {worker.status()['message']}")
                    return 1
        for n in args.cameras:
            folder = work / f"run{n}"
            folder.mkdir()
            rows.append(run_once(n, clips, args.seconds, detector, worker, folder))
            print(json.dumps(rows[-1]), flush=True)
            shutil.rmtree(folder, ignore_errors=True)
        sizes = [LoopingFileSource(str(c), Clock()) for c in clips]
        videos = [{"name": c.name, "size": f"{s.width}x{s.height}", "fps": round(s.fps, 1)}
                  for c, s in zip(clips, sizes, strict=True)]
        for s in sizes:
            s._cap.release()
        if worker:
            worker.stop()

    now = datetime.now().astimezone()
    stem = f"bench_{'synthetic_' if args.synthetic else ''}{now.date().isoformat()}"
    result = {
        "date": now.isoformat(timespec="seconds"), "synthetic": args.synthetic,
        "command": "python -m app.tools.bench " + " ".join(sys.argv[1:] if argv is None else argv),
        "computer": {"gpu": device, "cpu": platform.processor(), "cores": psutil.cpu_count(),
                     "ram_gb": round(psutil.virtual_memory().total / 1024**3)},
        "videos": videos, "plates": worker is not None, "targets_met": targets(rows), "rows": rows,
        "not_included": "camera encoding and network delay",
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{stem}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    with open(args.out / f"{stem}.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    print(f"Targets (docs/01 s5): {result['targets_met']}\nWritten: {args.out / stem}.csv and .json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
