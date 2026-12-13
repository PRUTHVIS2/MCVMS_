"""Measure plate reading on the labelled passes and compare OCR engines (PLAN.md Step 12, Decision Gate 1).

WHY: one command that reproduces every number in docs/results/plate_baseline_<date>/. It only measures; thresholds
come from config/app.yaml. Plate crops and texts are written to data/plate_baseline/<date>/, which is not in git.
If an engine cannot load, the script stops with the reason; leave it out with --engines to go on without it.

Run from the repository root with the backend environment:
  backend/.venv/Scripts/python.exe scripts/plate_baseline.py
  ... --reuse-crops    read the crops of an earlier run on the same date again (skips the video pass)
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.plates import baseline
from app.plates.ocr import ENGINES, OcrError, create_engine
from app.plates.settings import load_plate_settings


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--truth", type=Path, default=ROOT / "test_data/vehicles/passes_ground_truth.csv")
    parser.add_argument("--clips", type=Path, default=ROOT / "backend/data/clips")
    parser.add_argument("--engines", nargs="+", choices=sorted(ENGINES), default=sorted(ENGINES))
    parser.add_argument("--date", default=datetime.now().astimezone().date().isoformat(), help="name of the output folders")
    parser.add_argument("--reuse-crops", action="store_true")
    args = parser.parse_args()

    cfg = load_plate_settings()
    work_dir = ROOT / "data/plate_baseline" / args.date
    if args.reuse_crops:
        passes, collected_with = baseline.load_manifest(work_dir)
        # The configured engine does not affect the crops, and --engines decides what is compared here.
        ignored = {"ocr_engine", "ocr_fallbacks"}
        # Settings added after the crops were collected (live reading, Step 13) cannot have affected them either.
        now = cfg.model_dump()
        if any(now.get(k) != v for k, v in collected_with.items() if k not in ignored):
            print("ERROR: plate settings changed since these crops were collected; run without --reuse-crops")
            return 1
    else:
        from app.plates.detect import PlateDetector
        from app.vision.detector import Detector

        clips = {p.name: p for p in args.clips.rglob("*.mp4")}
        passes = baseline.load_passes(args.truth)
        missing = sorted({p.clip for p in passes} - clips.keys())
        if missing:
            print(f"ERROR: clips not found under {args.clips}: {missing}")
            return 1
        baseline.collect(passes, clips.__getitem__, Detector(), PlateDetector(cfg), cfg, work_dir, print)

    rows, devices = {}, {}
    for name in args.engines:
        try:
            engine = create_engine(name, cfg)
            try:
                rows[name] = baseline.evaluate(passes, engine, cfg, work_dir)
            finally:
                engine.close()
        except OcrError as e:
            print(f"ERROR: {name}: {e}")
            return 1
        devices[name] = engine.device
        print(f"{name}: done on {engine.device}")

    report = baseline.analyse(passes, rows, cfg)
    command = "python scripts/plate_baseline.py" + "".join(f" {a}" for a in sys.argv[1:])
    report = {"date": args.date, "command": command, "devices": devices, "settings": cfg.model_dump(), **report}
    out_dir = ROOT / "docs/results" / f"plate_baseline_{args.date}"
    baseline.write_report(report, out_dir)
    print(baseline.render_markdown(report))
    print(f"Report: {out_dir}\nCrops and reads (local only): {work_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
