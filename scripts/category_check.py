"""Check the voted vehicle category (car, truck, two-wheeler) and the 'heavy' flag against the labelled passes.

WHY: a heavy-vehicle rule is only useful if it fires on trucks and not on cars. This replays the labelled clips frame
by frame through the detector, the tracker and the same vote as the live system. `ever_heavy` is the number that
matters for false alarms: at some moment during the pass the vehicle counted as heavy, so a rule could have fired.
If many passes are unmatched, see `match_track` in app/plates/baseline.py.

  backend/.venv/Scripts/python.exe scripts/category_check.py
"""

import argparse
import json
import logging
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.attributes.vehicle_attrs import CategorySettings, CategoryVote
from app.config import config
from app.plates.baseline import load_passes, match_track
from app.plates.batch import VehicleTrack
from app.plates.settings import load_plate_settings
from app.sources.filesource import FileSource
from app.sources.timesource import FileTimeSource
from app.vision.detector import Detector
from app.vision.tracker import Tracker


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--truth", type=Path, default=ROOT / "test_data/vehicles/passes_ground_truth.csv")
    parser.add_argument("--clips", type=Path, default=ROOT / "backend/data/clips")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    cfg, plate_cfg = CategorySettings.model_validate(config.vehicles), load_plate_settings()
    detector = Detector()
    passes = load_passes(args.truth)
    files = {p.name: p for p in args.clips.rglob("*.mp4")}
    rows = []
    for clip in dict.fromkeys(p.clip for p in passes):
        source = FileSource(str(files[clip]), FileTimeSource(0))
        tracker = Tracker(fps=int(source.fps))
        tracks: dict[int, VehicleTrack] = {}
        votes: dict[int, CategoryVote] = {}
        ever_heavy: set[int] = set()
        for frame, ts in source.iter_frames():
            for o in tracker.update(detector.detect(frame), frame, ts):
                if o.cls == "person":
                    continue
                track = tracks.setdefault(o.track_id, VehicleTrack(o.track_id))
                track.path.append((ts / 1000, o.xyxy))
                track.classes[o.cls] += 1
                vote = votes.setdefault(o.track_id, CategoryVote())
                vote.add(o.cls, ts)
                result = vote.result(cfg)
                if result and result[0] in config.heavy_categories:
                    ever_heavy.add(o.track_id)
        for p in (p for p in passes if p.clip == clip):
            track = match_track(list(tracks.values()), p.t_s, p.category, plate_cfg)
            final = votes[track.track_id].result(cfg) if track else None
            rows.append((p.category, final[0] if final else "unknown", bool(track), bool(track) and track.track_id in ever_heavy))
        print(f"{clip}: {rows[-1]}", flush=True)

    matched = [r for r in rows if r[2]]
    light = [r for r in matched if r[0] not in config.heavy_categories]
    heavy = [r for r in matched if r[0] in config.heavy_categories]
    result = {
        "date": datetime.now().astimezone().date().isoformat(),
        "command": "python scripts/category_check.py " + " ".join(sys.argv[1:]), "settings": cfg.model_dump(),
        "detector": Path(detector.model_path).name, "passes": len(rows), "matched": len(matched),
        "final_category": {f"{t} -> {f}": n for (t, f), n in sorted(Counter((r[0], r[1]) for r in matched).items())},
        "light_vehicles": len(light), "light_vehicles_ever_heavy": sum(r[3] for r in light),
        "heavy_vehicles": len(heavy), "heavy_vehicles_ever_heavy": sum(r[3] for r in heavy),
    }
    out = ROOT / "docs/results" / f"category_{result['date']}.json"
    out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
