"""Show what plate reading gets out of one clip (docs/05 s3, camera guidance).

WHY: run this before trusting a camera position. It prints the reads of every vehicle track, how wide the plates are
in pixels and how many tracks had at least one plate good enough to read. If few tracks qualify, move or zoom the
camera instead of lowering the limits.

python -m app.tools.plate_probe --clip path/to/clip.mp4 [--engine awiros]
"""

import argparse
import sys
from itertools import pairwise

from app.plates.batch import VehicleTrack, collect_tracks, read_crops
from app.plates.detect import PlateDetector
from app.plates.ocr import ENGINES, OcrChain, OcrError, create_engine
from app.plates.settings import load_plate_settings
from app.vision.detector import Detector


def width_histogram(widths: list[float], edges: list[int]) -> list[tuple[str, int]]:
    """Count plate widths per bin, with open-ended first and last bins."""
    bounds = [0.0, *edges, float("inf")]
    labels = [f"<{edges[0]}", *[f"{a}-{b - 1}" for a, b in pairwise(edges)], f">={edges[-1]}"]
    return [
        (label, sum(lo <= w < hi for w in widths))
        for label, lo, hi in zip(labels, bounds, bounds[1:], strict=False)
    ]


def qualifying_share(tracks: list[VehicleTrack]) -> float | None:
    """Share of tracks with at least one plate that passed the quality gate."""
    return sum(any(a.status == "ok" for a in t.attempts) for t in tracks) / len(tracks) if tracks else None


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description="Print plate reads per vehicle track for one clip")
    parser.add_argument("--clip", required=True)
    parser.add_argument("--engine", choices=sorted(ENGINES), help="default: plate.ocr_engine and its fallbacks")
    args = parser.parse_args()
    cfg = load_plate_settings()
    try:
        engine = create_engine(args.engine, cfg) if args.engine else OcrChain.from_settings(cfg)
    except OcrError as e:
        print(f"ERROR: {e}")
        return 1

    try:
        tracks = [t for t in collect_tracks(args.clip, Detector(), PlateDetector(cfg), cfg) if t.attempts]
        for track in tracks:
            crops = [a.crop for a in track.attempts if a.crop is not None]
            reads, result = read_crops(crops, engine, cfg)
            moving = "moving" if track.move_frac >= cfg.match_min_move_frac else "parked"
            print(
                f"\nTrack {track.track_id} ({track.category}, {moving}) "
                f"{track.path[0][0]:.1f}-{track.path[-1][0]:.1f} s: "
                f"{len(track.attempts)} attempts, {len(crops)} good enough to read"
            )
            ok_attempts = [a for a in track.attempts if a.crop is not None]
            for a, r in zip(ok_attempts, reads, strict=True):
                mean = sum(r.confs) / len(r.confs) if r.confs else 0.0
                flag = "" if r.valid else "  (not a plate layout)"
                fixed = f"  ({r.repairs} repaired)" if r.repairs else ""
                print(f"  {a.t_s:6.2f} s  {a.plate_w:4.0f} px  {r.text or '-':<12} {mean:.2f}{fixed}{flag}")
            shown = result.plate or f"unreadable ({result.reason}), partial: {result.partial or '-'}"
            print(f"  => {shown}  conf {result.conf:.2f} from {result.n_reads} reads")
    except (OcrError, RuntimeError) as e:
        print(f"ERROR: {e}")
        return 1
    finally:
        engine.close()

    print("\nPlate width (px), all detected plates:")
    widths = [a.plate_w for t in tracks for a in t.attempts if a.status != "no_plate"]
    for label, count in width_histogram(widths, cfg.report_width_bins):
        print(f"  {label:>8}  {count}")
    share = qualifying_share(tracks)
    if share is None:
        print("No vehicle tracks found.")
    else:
        print(f"Tracks with at least one readable-quality plate: {share:.0%} of {len(tracks)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
