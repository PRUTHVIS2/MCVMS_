"""15-Minute Multi-Camera Benchmark Tool.

Evaluates the first 15 minutes (900 seconds) of footage on specified cameras
against their database-configured zones and rules using both detector models.

Usage:
    python -m app.tools.evaluate_15min_cams --model baseline --camera cam01
    python -m app.tools.evaluate_15min_cams --model idd --camera cam01
    python -m app.tools.evaluate_15min_cams --model baseline --camera all
"""

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import torch

from app.attributes.store import AttributeStore
from app.core.geometry import denormalize_points
from app.core.types import TrackedFrame
from app.rules.engine import CompiledRule, CompiledZone, Decision, RuleEngine, RulesConfig
from app.rules.models import RegisteredActionSpec
from app.vision.detector import Detector
from app.vision.tracker import Tracker


CAMERA_FILES = {
    "cam01": r"G:\Projects\MVMS_\mcvms\test_videos\exit_gate_17.mp4",
    "cam03": r"G:\Projects\MVMS_\mcvms\test_videos\entry_17.mp4",
    "cam04": r"G:\Projects\MVMS_\mcvms\test_videos\material_gate_18.mp4",
}

MODELS_CONFIG = {
    "baseline": {
        "name": "Baseline (YOLO11n COCO)",
        "weights": "yolo11n.pt",
        "class_map": {
            0: "person",
            2: "car",
            3: "two_wheeler",
            5: "bus",
            7: "truck",
        },
    },
    "idd": {
        "name": "Retrained IDD (YOLO11s IDD)",
        "weights": "data/models/detector_idd_best.pt",
        "class_map": {
            0: "person",
            2: "two_wheeler",
            3: "auto_rickshaw",
            4: "car",
            5: "bus",
            6: "truck",
        },
    },
}


def load_camera_setup_from_db(db_path: Path, cam_name: str) -> dict[str, Any]:
    """Load camera, zone, and rule configuration from database."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    cam_row = c.execute("SELECT * FROM cameras WHERE name = ?", (cam_name,)).fetchone()
    if not cam_row:
        raise ValueError(f"Camera '{cam_name}' not found in database")

    cam_id = cam_row["id"]
    zone_row = c.execute("SELECT * FROM zones WHERE camera_id = ? AND kind = 'special'", (cam_id,)).fetchone()
    if not zone_row:
        raise ValueError(f"No special zone found for camera '{cam_name}'")

    action_row = c.execute("SELECT * FROM registered_actions WHERE zone_id = ?", (zone_row["id"],)).fetchone()
    if not action_row:
        raise ValueError(f"No action found for zone '{zone_row['name']}' on '{cam_name}'")

    spec = RegisteredActionSpec.model_validate_json(action_row["spec_json"])

    conn.close()
    return {
        "camera_id": cam_id,
        "camera_name": cam_name,
        "zone_row": dict(zone_row),
        "action_row": dict(action_row),
        "spec": spec,
    }


def evaluate_camera(
    cam_name: str,
    video_path: str,
    model_key: str,
    detector: Detector,
    db_path: Path,
    duration_s: float = 900.0,
    batch_size: int = 16,
) -> dict[str, Any]:
    """Run 15-minute evaluation on a single camera."""
    cfg = MODELS_CONFIG[model_key]
    setup = load_camera_setup_from_db(db_path, cam_name)

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise FileNotFoundError(f"Cannot open video file: {video_path}")

    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(cap.get(cv2.CAP_PROP_FPS))
    total_frames_in_file = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

    max_frames = int(fps * duration_s)
    if max_frames > total_frames_in_file:
        max_frames = total_frames_in_file

    print(f"\n================================================================================")
    print(f"CAMERA: {cam_name} | MODEL: {cfg['name']}")
    print(f"Video: {Path(video_path).name} ({w}x{h} @ {fps:.1f} FPS)")
    print(f"Evaluating {max_frames} frames ({max_frames / fps:.1f} seconds / {max_frames / fps / 60:.1f} minutes)")
    print(f"Zone: '{setup['zone_row']['name']}' ({setup['zone_row']['shape']}, direction='{setup['zone_row']['direction']}')")
    print(f"Rule: '{setup['spec'].name}' (trigger={setup['spec'].trigger.template}, severity={setup['spec'].response.severity})")
    print(f"================================================================================")

    # Compile zone and rule
    pts_raw = json.loads(setup["zone_row"]["points_json"])
    pts = [(float(p[0]), float(p[1])) for p in pts_raw]
    if all(0.0 <= p[0] <= 1.0 and 0.0 <= p[1] <= 1.0 for p in pts):
        pts = denormalize_points(pts, w, h)

    cz = CompiledZone(
        id=setup["zone_row"]["id"],
        name=setup["zone_row"]["name"],
        kind=setup["zone_row"]["kind"],
        shape=setup["zone_row"]["shape"],
        points=pts,
        direction=setup["zone_row"]["direction"],
        is_read_area=bool(setup["zone_row"]["is_read_area"]),
    )

    cr = CompiledRule(
        id=setup["action_row"]["id"],
        zone_id=setup["zone_row"]["id"],
        spec=setup["spec"],
    )

    rule_engine = RuleEngine(rules=[cr], zones={cz.id: cz}, cfg=RulesConfig())
    tracker = Tracker(fps=int(fps))
    attr_store = AttributeStore()

    counts_by_class: dict[str, int] = {
        "person": 0,
        "car": 0,
        "two_wheeler": 0,
        "auto_rickshaw": 0,
        "bus": 0,
        "truck": 0,
    }

    triggered_events: list[dict[str, Any]] = []
    unique_tracks = set()

    frame_idx = 0
    t_start = time.time()
    last_log_time = t_start
    last_log_frame = 0

    batch_frames = []
    batch_ts_ms = []

    def process_batch(frames: list, ts_list: list[int]):
        nonlocal frame_idx
        results_dets = detector.detect(frames)
        for i in range(len(frames)):
            frm = frames[i]
            tms = ts_list[i]
            dets = results_dets[i]

            for d in dets:
                counts_by_class[d.cls] = counts_by_class.get(d.cls, 0) + 1

            tracked_objects = tracker.update(dets, frm, tms)
            for obj in tracked_objects:
                unique_tracks.add(obj.track_id)
                kind = "person" if obj.cls == "person" else "vehicle"
                attr_store.set_attr(
                    track_id=obj.track_id,
                    kind=kind,
                    name="category",
                    value=obj.cls,
                    conf=obj.conf,
                    state="known",
                    ts_ms=tms,
                )
                is_heavy = obj.cls in ("truck", "bus")
                attr_store.set_attr(
                    track_id=obj.track_id,
                    kind=kind,
                    name="heavy",
                    value=is_heavy,
                    conf=obj.conf,
                    state="known",
                    ts_ms=tms,
                )

            tf = TrackedFrame(
                camera_id=setup["camera_id"],
                ts_ms=tms,
                frame_size=(w, h),
                objects=tracked_objects,
            )

            decisions = rule_engine.step(tf, attr_store.all_attrs(), tms)
            for d in decisions:
                if d.kind == "start":
                    subj_cat = "unknown"
                    if d.track_id is not None:
                        cat_attr = attr_store.get_attr(d.track_id, "category")
                        if cat_attr:
                            subj_cat = cat_attr.value

                    event_record = {
                        "event_idx": len(triggered_events) + 1,
                        "rule_id": d.rule_id,
                        "rule_name": setup["spec"].name,
                        "track_id": d.track_id,
                        "category": subj_cat,
                        "confidence": round(d.confidence, 3),
                        "video_time_s": round(tms / 1000.0, 2),
                        "video_time_min": round(tms / 60000.0, 2),
                        "severity": setup["spec"].response.severity,
                    }
                    triggered_events.append(event_record)
                    print(
                        f"  [EVENT #{len(triggered_events)}] at {event_record['video_time_min']:.2f} min "
                        f"({event_record['video_time_s']:.1f}s) | Track #{d.track_id} ({subj_cat}) | "
                        f"Severity: {event_record['severity']}"
                    )

    while frame_idx < max_frames:
        ret, frame = cap.read()
        if not ret:
            break

        ts_ms = int((frame_idx / fps) * 1000)
        batch_frames.append(frame)
        batch_ts_ms.append(ts_ms)
        frame_idx += 1

        if len(batch_frames) >= batch_size:
            process_batch(batch_frames, batch_ts_ms)
            batch_frames.clear()
            batch_ts_ms.clear()

        # Progress reporting every 1500 frames (~1-1.25 minutes of video)
        if frame_idx % 1500 == 0 or frame_idx == max_frames:
            now = time.time()
            interval_sec = now - last_log_time
            interval_fps = (frame_idx - last_log_frame) / interval_sec if interval_sec > 0 else 0
            overall_fps = frame_idx / (now - t_start)
            progress_pct = (frame_idx / max_frames) * 100
            print(
                f"  Progress: {frame_idx}/{max_frames} frames ({progress_pct:.1f}%) | "
                f"Speed: {interval_fps:.1f} FPS (avg: {overall_fps:.1f} FPS) | "
                f"Events so far: {len(triggered_events)}"
            )
            last_log_time = now
            last_log_frame = frame_idx

    # Process any trailing frames in final batch
    if batch_frames:
        process_batch(batch_frames, batch_ts_ms)
        batch_frames.clear()
        batch_ts_ms.clear()

    cap.release()
    total_elapsed = time.time() - t_start
    avg_fps = frame_idx / total_elapsed if total_elapsed > 0 else 0.0

    print(f"\nFinished {cam_name}: {frame_idx} frames in {total_elapsed:.1f}s ({avg_fps:.1f} FPS)")
    print(f"Total Unique Tracks: {len(unique_tracks)}")
    print(f"Total Rule Events Triggered: {len(triggered_events)}")
    print(f"Detections: {counts_by_class}\n")

    return {
        "camera_name": cam_name,
        "video_file": Path(video_path).name,
        "model_key": model_key,
        "model_name": cfg["name"],
        "frames_evaluated": frame_idx,
        "video_duration_s": round(frame_idx / fps, 1),
        "video_duration_min": round(frame_idx / fps / 60.0, 2),
        "wall_time_s": round(total_elapsed, 1),
        "avg_fps": round(avg_fps, 1),
        "unique_tracks": len(unique_tracks),
        "total_events": len(triggered_events),
        "events": triggered_events,
        "counts_by_class": counts_by_class,
    }


def main():
    parser = argparse.ArgumentParser(description="15-minute evaluation on 3 cameras")
    parser.add_argument("--model", choices=["baseline", "idd", "both"], default="both", help="Model to evaluate")
    parser.add_argument("--camera", choices=["cam01", "cam03", "cam04", "all"], default="all", help="Camera(s)")
    parser.add_argument("--duration", type=float, default=900.0, help="Duration in seconds (default: 900s = 15m)")
    parser.add_argument("--batch-size", type=int, default=16, help="Inference batch size")
    parser.add_argument("--output", type=str, default=None, help="Output JSON path")
    args = parser.parse_args()

    db_path = Path(__file__).resolve().parent.parent.parent / "data" / "mcvms.db"
    if not db_path.exists():
        db_path = Path(__file__).resolve().parent.parent.parent.parent / "backend" / "data" / "mcvms.db"

    cameras_to_test = ["cam01", "cam03", "cam04"] if args.camera == "all" else [args.camera]
    models_to_test = ["baseline", "idd"] if args.model == "both" else [args.model]

    all_results: dict[str, dict[str, Any]] = {m: {} for m in models_to_test}

    for m_key in models_to_test:
        cfg = MODELS_CONFIG[m_key]
        print(f"\n================================================================================")
        print(f"INITIALIZING DETECTOR: {cfg['name']}")
        print(f"Weights: {cfg['weights']}")
        print(f"Class Map: {cfg['class_map']}")
        print(f"================================================================================")

        detector = Detector(
            model_path=cfg["weights"],
            class_map=cfg["class_map"],
        )

        for cam in cameras_to_test:
            video_file = CAMERA_FILES[cam]
            res = evaluate_camera(
                cam_name=cam,
                video_path=video_file,
                model_key=m_key,
                detector=detector,
                db_path=db_path,
                duration_s=args.duration,
                batch_size=args.batch_size,
            )
            all_results[m_key][cam] = res

    # Save results
    output_path = args.output
    if not output_path:
        out_dir = db_path.parent
        output_path = str(out_dir / f"eval_15min_cams_{int(time.time())}.json")

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2)
    print(f"\nAll results saved to: {output_path}")

    # Print Comparison Table if both models evaluated
    if "baseline" in all_results and "idd" in all_results:
        print("\n" + "=" * 105)
        print(f"{'15-MINUTE MULTI-CAMERA MODEL COMPARISON REPORT':^105}")
        print("=" * 105)
        hdr = (
            f"{'Camera':<8} | {'Video':<22} | {'Model':<24} | {'Events':<6} | "
            f"{'AutoRick':<8} | {'2-Wheel':<8} | {'Car':<8} | {'Bus/Trk':<8} | {'FPS':<6}"
        )
        print(hdr)
        print("-" * 105)
        for cam in cameras_to_test:
            b_res = all_results["baseline"].get(cam)
            i_res = all_results["idd"].get(cam)

            if b_res:
                b_c = b_res["counts_by_class"]
                b_bt = b_c.get("bus", 0) + b_c.get("truck", 0)
                print(
                    f"{cam:<8} | {b_res['video_file']:<22} | {'Baseline (YOLO11n COCO)':<24} | "
                    f"{b_res['total_events']:<6} | {b_c.get('auto_rickshaw', 0):<8} | "
                    f"{b_c.get('two_wheeler', 0):<8} | {b_c.get('car', 0):<8} | {b_bt:<8} | "
                    f"{b_res['avg_fps']:<6.1f}"
                )
            if i_res:
                i_c = i_res["counts_by_class"]
                i_bt = i_c.get("bus", 0) + i_c.get("truck", 0)
                print(
                    f"{'':<8} | {'':<22} | {'Retrained (YOLO11s IDD)':<24} | "
                    f"{i_res['total_events']:<6} | {i_c.get('auto_rickshaw', 0):<8} | "
                    f"{i_c.get('two_wheeler', 0):<8} | {i_c.get('car', 0):<8} | {i_bt:<8} | "
                    f"{i_res['avg_fps']:<6.1f}"
                )
            print("-" * 105)


if __name__ == "__main__":
    main()

