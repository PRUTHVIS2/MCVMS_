"""Generate visual artifacts for 15-minute evaluation analysis.

1. Full-frame event images with vehicle bounding box and line drawn:
   - Every cam01 event (baseline + IDD)
   - Every cam03 event (baseline + IDD)
   - 25 random cam04 IDD-only events
2. Contact sheets of 30 random auto_rickshaw crops per camera from the IDD run.
3. Side-by-side frames (baseline vs IDD) at 10 random times per camera where baseline sees a bus/truck.
4. Calculate unique track counts per class per model per camera for tracks lasting >= N frames.
"""

import json
import math
import random
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import torch
from ultralytics import YOLO

from app.core.geometry import denormalize_points
from app.vision.detector import Detector
from app.vision.tracker import Tracker


VIDEO_PATHS = {
    "cam01": r"G:\Projects\MVMS_\mcvms\test_videos\exit_gate_17.mp4",
    "cam03": r"G:\Projects\MVMS_\mcvms\test_videos\entry_17.mp4",
    "cam04": r"G:\Projects\MVMS_\mcvms\test_videos\material_gate_18.mp4",
}


def get_zone_data(db_path: Path, cam_name: str) -> tuple[str, list[list[float]], str]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    cam = c.execute("SELECT id FROM cameras WHERE name = ?", (cam_name,)).fetchone()
    zone = c.execute("SELECT name, points_json, direction FROM zones WHERE camera_id = ? AND kind = 'special'", (cam["id"],)).fetchone()
    conn.close()
    return zone["name"], json.loads(zone["points_json"]), zone["direction"]


def draw_zone_line(img: np.ndarray, pts: list[tuple[float, float]], name: str, direction: str | None = None):
    """Draw zone line and direction arrow on full frame."""
    if len(pts) >= 2:
        p1 = (int(pts[0][0]), int(pts[0][1]))
        p2 = (int(pts[1][0]), int(pts[1][1]))
        # Draw thick cyan zone line
        cv2.line(img, p1, p2, (255, 255, 0), 3, cv2.LINE_AA)
        cv2.circle(img, p1, 6, (0, 255, 255), -1)
        cv2.circle(img, p2, 6, (0, 255, 255), -1)
        
        # Label zone
        mid_x = int((p1[0] + p2[0]) / 2)
        mid_y = int((p1[1] + p2[1]) / 2)
        label = f"{name} ({direction or 'both'})"
        cv2.putText(img, label, (mid_x - 60, mid_y - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 4)
        cv2.putText(img, label, (mid_x - 60, mid_y - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)


def draw_event_box(img: np.ndarray, box: list[float], cls_name: str, track_id: int, conf: float, event_idx: int):
    """Draw red/amber vehicle detection box with label."""
    x1, y1, x2, y2 = [int(v) for v in box]
    color = (0, 0, 255) # Red for triggered vehicle
    cv2.rectangle(img, (x1, y1), (x2, y2), color, 3)
    
    # Tag
    tag = f"EVENT #{event_idx}: Track #{track_id} {cls_name} ({conf:.2f})"
    (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.65, 2)
    cv2.rectangle(img, (x1, max(0, y1 - 25)), (x1 + tw + 10, y1), color, -1)
    cv2.putText(img, tag, (x1 + 5, y1 - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)


def create_contact_sheet(crops: list[np.ndarray], labels: list[str], title: str, thumb_size: int = 150) -> np.ndarray:
    """Create a grid contact sheet from a list of crops."""
    n = len(crops)
    if n == 0:
        blank = np.zeros((300, 600, 3), dtype=np.uint8)
        cv2.putText(blank, f"{title}: No crops available", (50, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        return blank

    cols = min(6, n)
    rows = math.ceil(n / cols)

    cell_w = thumb_size
    cell_h = thumb_size + 30 # extra space for text
    header_h = 50

    sheet = np.zeros((header_h + rows * cell_h, cols * cell_w, 3), dtype=np.uint8)
    sheet[:] = (30, 30, 30) # dark grey background

    # Title header
    cv2.putText(sheet, title, (20, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)

    for idx, (crop, lbl) in enumerate(zip(crops, labels)):
        r = idx // cols
        c = idx % cols

        x_offset = c * cell_w
        y_offset = header_h + r * cell_h

        # Resize crop preserving aspect ratio
        ch, cw = crop.shape[:2]
        if ch > 0 and cw > 0:
            scale = min((cell_w - 10) / cw, (thumb_size - 10) / ch)
            nw = max(1, int(cw * scale))
            nh = max(1, int(ch * scale))
            resized = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_AREA)

            # Center in thumbnail cell
            px = x_offset + (cell_w - nw) // 2
            py = y_offset + (thumb_size - nh) // 2
            sheet[py:py+nh, px:px+nw] = resized

            # Border
            cv2.rectangle(sheet, (x_offset + 2, y_offset + 2), (x_offset + cell_w - 3, y_offset + cell_h - 3), (70, 70, 70), 1)

            # Label
            cv2.putText(sheet, lbl, (x_offset + 6, y_offset + thumb_size + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 200, 200), 1)

    return sheet


def main():
    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    backend_root = Path(__file__).resolve().parent.parent.parent
    db_path = backend_root / "data" / "mcvms.db"

    out_events = backend_root / "data" / "events"
    out_contact = backend_root / "data" / "contact_sheets"
    out_heavy = backend_root / "data" / "heavy_comparisons"

    # Also sync root data paths
    root_events = repo_root / "data" / "events"
    root_contact = repo_root / "data" / "contact_sheets"
    root_heavy = repo_root / "data" / "heavy_comparisons"

    for d in [out_events, out_contact, out_heavy, root_events, root_contact, root_heavy]:
        d.mkdir(parents=True, exist_ok=True)

    def save_image(img: np.ndarray, rel_dir: str, filename: str):
        p1 = backend_root / "data" / rel_dir / filename
        p2 = repo_root / "data" / rel_dir / filename
        cv2.imwrite(str(p1), img)
        cv2.imwrite(str(p2), img)

    # Load baseline and IDD event records
    events_data = {"baseline": {}, "idd": {}}
    for m in ["baseline", "idd"]:
        for c in ["cam01", "cam03", "cam04"]:
            p = backend_root / "data" / f"eval_15min_{m}_{c}.json"
            with open(p, "r") as f:
                events_data[m][c] = json.load(f)[m][c]["events"]

    # 1. Load Detectors
    print("Loading Baseline model (yolo11n.pt)...")
    base_det = Detector("yolo11n.pt")
    print("Loading Retrained IDD model (detector_idd_best.pt)...")
    idd_det = Detector(
        model_path="data/models/detector_idd_best.pt",
        class_map={0: "person", 2: "two_wheeler", 3: "auto_rickshaw", 4: "car", 5: "bus", 6: "truck"}
    )

    # Prepare event targets for Item 4:
    # cam01: 3 baseline + 3 idd
    # cam03: 10 baseline + 11 idd
    # cam04: 25 random idd-only events (unmatched within 1.5s)
    b_evs_04 = events_data["baseline"]["cam04"]
    i_evs_04 = events_data["idd"]["cam04"]
    idd_only_04 = [
        e for e in i_evs_04
        if min(abs(b["video_time_s"] - e["video_time_s"]) for b in b_evs_04) > 1.5
    ]
    random.seed(42)
    selected_25_idd_04 = random.sample(idd_only_04, 25)

    targets_to_extract = {
        "cam01": [("baseline", e) for e in events_data["baseline"]["cam01"]] + [("idd", e) for e in events_data["idd"]["cam01"]],
        "cam03": [("baseline", e) for e in events_data["baseline"]["cam03"]] + [("idd", e) for e in events_data["idd"]["cam03"]],
        "cam04": [("idd_only", e) for e in selected_25_idd_04],
    }

    print("\n" + "=" * 80)
    print("EXTRACTING ITEM 4 FULL-FRAME EVENT IMAGES...")
    print("=" * 80)

    for cam, ev_list in targets_to_extract.items():
        vpath = VIDEO_PATHS[cam]
        cap = cv2.VideoCapture(vpath)
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        zone_name, zone_pts_raw, zone_dir = get_zone_data(db_path, cam)
        zone_pts = [(float(p[0]), float(p[1])) for p in zone_pts_raw]
        if all(0.0 <= p[0] <= 1.0 and 0.0 <= p[1] <= 1.0 for p in zone_pts):
            zone_pts = denormalize_points(zone_pts, w, h)

        for model_lbl, ev in ev_list:
            t_s = ev["video_time_s"]
            target_frame_idx = int(round(t_s * fps))

            # Initialize fresh tracker for warm-up
            tracker = Tracker(fps=int(fps))
            detector = base_det if model_lbl == "baseline" else idd_det

            # Warm up tracker for 30 frames (1-1.5s) leading up to event frame
            start_frame_idx = max(0, target_frame_idx - 30)
            cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame_idx)

            tracked_obj_found = None
            final_frame = None

            for cur_idx in range(start_frame_idx, target_frame_idx + 1):
                ret, frame = cap.read()
                if not ret:
                    break
                final_frame = frame
                cur_ts_ms = int((cur_idx / fps) * 1000)
                dets = detector.detect(frame)
                tracked = tracker.update(dets, frame, cur_ts_ms)

                if cur_idx == target_frame_idx:
                    # Find triggering track
                    for obj in tracked:
                        if obj.track_id == ev["track_id"]:
                            tracked_obj_found = obj
                            break
                    if not tracked_obj_found and tracked:
                        # Fallback to closest box or highest conf
                        tracked_obj_found = max(tracked, key=lambda o: o.conf)

            if final_frame is not None:
                img_out = final_frame.copy()
                draw_zone_line(img_out, zone_pts, zone_name, zone_dir)

                if tracked_obj_found:
                    draw_event_box(
                        img_out,
                        tracked_obj_found.xyxy,
                        ev["category"],
                        ev["track_id"],
                        ev["confidence"],
                        ev["event_idx"],
                    )
                else:
                    # If track lost right on that frame, write banner
                    cv2.putText(
                        img_out,
                        f"EVENT #{ev['event_idx']}: Track #{ev['track_id']} ({ev['category']}) at {t_s:.1f}s",
                        (50, 80),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        1.0,
                        (0, 0, 255),
                        2,
                    )

                fname = f"{cam}_{model_lbl}_event_{ev['event_idx']}_{t_s:.1f}s_track{ev['track_id']}_{ev['category']}.jpg"
                save_image(img_out, "events", fname)
                print(f"  Saved: data/events/{fname}")

        cap.release()

    # 2. Extract Auto-Rickshaw Crops & Contact Sheet (Item 5)
    print("\n" + "=" * 80)
    print("EXTRACTING ITEM 5 AUTO-RICKSHAW CROPS & CONTACT SHEETS...")
    print("=" * 80)

    for cam in ["cam01", "cam03", "cam04"]:
        vpath = VIDEO_PATHS[cam]
        cap = cv2.VideoCapture(vpath)
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        total_frames = int(fps * 900) # 15 mins

        # Collect candidate auto_rickshaw crops
        auto_crops = []
        auto_labels = []

        step = int(fps * 1.5) # sample every 1.5s
        for f_idx in range(0, total_frames, step):
            cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
            ret, frame = cap.read()
            if not ret:
                break
            dets = idd_det.detect(frame)
            for d in dets:
                if d.cls == "auto_rickshaw":
                    x1, y1, x2, y2 = [int(v) for v in d.xyxy]
                    w_box = x2 - x1
                    h_box = y2 - y1
                    if w_box >= 30 and h_box >= 30 and y1 >= 0 and x1 >= 0:
                        crop = frame[y1:y2, x1:x2]
                        if crop.size > 0:
                            auto_crops.append(crop)
                            auto_labels.append(f"{f_idx/fps:.1f}s (c={d.conf:.2f})")

        cap.release()
        print(f"  {cam}: Found {len(auto_crops)} candidate auto-rickshaw crops")

        # Sample up to 30
        if len(auto_crops) > 30:
            random.seed(42)
            indices = sorted(random.sample(range(len(auto_crops)), 30))
            selected_crops = [auto_crops[i] for i in indices]
            selected_labels = [auto_labels[i] for i in indices]
        else:
            selected_crops = auto_crops
            selected_labels = auto_labels

        sheet_title = f"{cam.upper()} - 30 Auto-Rickshaw Crops (IDD Model, First 15m)"
        contact_img = create_contact_sheet(selected_crops, selected_labels, sheet_title)
        cname = f"{cam}_auto_rickshaw_contact_sheet.jpg"
        save_image(contact_img, "contact_sheets", cname)
        print(f"  Saved contact sheet: data/contact_sheets/{cname} ({len(selected_crops)} crops)")

    # 3. Extract Side-by-Side Heavy Vehicle Comparisons (Item 6)
    print("\n" + "=" * 80)
    print("EXTRACTING ITEM 6 SIDE-BY-SIDE HEAVY COMPARISON FRAMES (10 per camera)...")
    print("=" * 80)

    for cam in ["cam01", "cam03", "cam04"]:
        vpath = VIDEO_PATHS[cam]
        cap = cv2.VideoCapture(vpath)
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        total_frames = int(fps * 900)

        # Scan for frames where baseline detects bus or truck
        heavy_frames = []
        step = int(fps * 2.0) # every 2 seconds
        for f_idx in range(0, total_frames, step):
            cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
            ret, frame = cap.read()
            if not ret:
                break
            b_dets = base_det.detect(frame)
            if any(d.cls in ("bus", "truck") for d in b_dets):
                heavy_frames.append(f_idx)

        print(f"  {cam}: Found {len(heavy_frames)} candidate timestamps where baseline sees bus/truck")
        random.seed(42)
        sample_indices = sorted(random.sample(heavy_frames, min(10, len(heavy_frames))))

        for idx, f_idx in enumerate(sample_indices):
            cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
            ret, frame = cap.read()
            if not ret:
                continue

            t_s = f_idx / fps

            # Baseline frame
            img_base = frame.copy()
            b_dets = base_det.detect(img_base)
            for d in b_dets:
                if d.cls in ("bus", "truck", "car"):
                    x1, y1, x2, y2 = [int(v) for v in d.xyxy]
                    col = (255, 0, 0) if d.cls == "bus" else ((0, 165, 255) if d.cls == "truck" else (0, 255, 0))
                    cv2.rectangle(img_base, (x1, y1), (x2, y2), col, 2)
                    cv2.putText(img_base, f"{d.cls} {d.conf:.2f}", (x1, max(0, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 2)

            # IDD frame
            img_idd = frame.copy()
            i_dets = idd_det.detect(img_idd)
            for d in i_dets:
                if d.cls in ("bus", "truck", "car", "auto_rickshaw"):
                    x1, y1, x2, y2 = [int(v) for v in d.xyxy]
                    col = (255, 0, 0) if d.cls == "bus" else ((0, 165, 255) if d.cls == "truck" else ((0, 255, 255) if d.cls == "auto_rickshaw" else (0, 255, 0)))
                    cv2.rectangle(img_idd, (x1, y1), (x2, y2), col, 2)
                    cv2.putText(img_idd, f"{d.cls} {d.conf:.2f}", (x1, max(0, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 2)

            # Resize both down to 960x540 for clean side-by-side display
            h_new, w_new = 540, 960
            s_base = cv2.resize(img_base, (w_new, h_new))
            s_idd = cv2.resize(img_idd, (w_new, h_new))

            # Add headers
            header = np.zeros((40, w_new * 2, 3), dtype=np.uint8)
            cv2.putText(header, f"BASELINE (YOLO11n): {cam} at {t_s:.1f}s ({t_s/60:.2f}m)", (20, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            cv2.putText(header, f"RETRAINED IDD (YOLO11s): {cam} at {t_s:.1f}s", (w_new + 20, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)

            combined_frames = np.hstack([s_base, s_idd])
            final_img = np.vstack([header, combined_frames])

            hname = f"{cam}_heavy_comparison_{idx+1}_{t_s:.1f}s.jpg"
            save_image(final_img, "heavy_comparisons", hname)
            print(f"    Saved: data/heavy_comparisons/{hname}")

        cap.release()

    print("\nVisual extraction complete!")


if __name__ == "__main__":
    main()

