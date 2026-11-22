"""Count unique tracks per class lasting at least N frames per model per camera."""

import json
from collections import Counter, defaultdict
from pathlib import Path
import cv2
from app.vision.detector import Detector
from app.vision.tracker import Tracker

VIDEO_PATHS = {
    "cam01": r"G:\Projects\MVMS_\mcvms\test_videos\exit_gate_17.mp4",
    "cam03": r"G:\Projects\MVMS_\mcvms\test_videos\entry_17.mp4",
    "cam04": r"G:\Projects\MVMS_\mcvms\test_videos\material_gate_18.mp4",
}

MODELS = {
    "baseline": {
        "model_path": "yolo11n.pt",
        "class_map": {0: "person", 2: "car", 3: "two_wheeler", 5: "bus", 7: "truck"}
    },
    "idd": {
        "model_path": "data/models/detector_idd_best.pt",
        "class_map": {0: "person", 2: "two_wheeler", 3: "auto_rickshaw", 4: "car", 5: "bus", 6: "truck"}
    }
}

CONFIRM_N = {
    "cam01": 4, # from confirm.n_of_m [4, 5]
    "cam03": 2, # from confirm.n_of_m [2, 3]
    "cam04": 2, # from confirm.n_of_m [2, 3]
}

def analyze_tracks(vpath: str, detector: Detector, max_frames: int, fps: float, batch_size: int = 16):
    cap = cv2.VideoCapture(vpath)
    tracker = Tracker(fps=int(fps))
    
    track_lens = defaultdict(int)
    track_classes = defaultdict(list)
    
    batch_frames = []
    batch_ts = []
    f_idx = 0
    
    def process(frames, ts_list):
        res = detector.detect(frames)
        for i in range(len(frames)):
            objs = tracker.update(res[i], frames[i], ts_list[i])
            for o in objs:
                track_lens[o.track_id] += 1
                track_classes[o.track_id].append(o.cls)
                
    while f_idx < max_frames:
        ret, frame = cap.read()
        if not ret: break
        batch_frames.append(frame)
        batch_ts.append(int((f_idx / fps) * 1000))
        f_idx += 1
        if len(batch_frames) >= batch_size:
            process(batch_frames, batch_ts)
            batch_frames.clear()
            batch_ts.clear()
            
    if batch_frames:
        process(batch_frames, batch_ts)
    cap.release()
    
    return track_lens, track_classes

def get_track_counts(track_lens, track_classes, min_n: int):
    counts = Counter()
    for tid, length in track_lens.items():
        if length >= min_n:
            classes = track_classes[tid]
            majority_cls = Counter(classes).most_common(1)[0][0]
            counts[majority_cls] += 1
    return dict(counts)

def main():
    results = {}
    for m_key, m_cfg in MODELS.items():
        det = Detector(model_path=m_cfg["model_path"], class_map=m_cfg["class_map"])
        results[m_key] = {}
        for cam, vpath in VIDEO_PATHS.items():
            cap = cv2.VideoCapture(vpath)
            fps = float(cap.get(cv2.CAP_PROP_FPS))
            cap.release()
            max_f = int(fps * 900)
            
            print(f"Tracking {cam} with {m_key} ({max_f} frames)...")
            tlens, tclasses = analyze_tracks(vpath, det, max_f, fps)
            
            cfg_n = CONFIRM_N[cam]
            results[m_key][cam] = {
                "total_unique_tracks": len(tlens),
                "config_n": cfg_n,
                f"n_{cfg_n}_tracks": get_track_counts(tlens, tclasses, cfg_n),
                "n_5_tracks": get_track_counts(tlens, tclasses, 5),
                "n_10_tracks": get_track_counts(tlens, tclasses, 10),
            }
            print(f"  {cam} ({m_key}) tracks >= {cfg_n} frames: {results[m_key][cam][f'n_{cfg_n}_tracks']}")

    out_file = Path("data/track_counts_15min.json")
    with open(out_file, "w") as f:
        json.dump(results, f, indent=2)
    print("Saved to", out_file)

if __name__ == "__main__":
    main()

