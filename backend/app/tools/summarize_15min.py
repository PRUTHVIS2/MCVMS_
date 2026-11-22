import json
from pathlib import Path

cams = ['cam01', 'cam03', 'cam04']
res = {'baseline': {}, 'idd': {}}

for m in ['baseline', 'idd']:
    for c in cams:
        p = Path(f'data/eval_15min_{m}_{c}.json')
        with open(p, 'r') as f:
            d = json.load(f)
            res[m][c] = d[m][c]

print("=" * 95)
print("15-MINUTE THREE-CAMERA EVALUATION: BASELINE (YOLO11n COCO) VS RETRAINED (YOLO11s IDD)")
print("=" * 95)

for c in cams:
    b = res['baseline'][c]
    i = res['idd'][c]
    vf = b['video_file']
    be = b['total_events']
    ie = i['total_events']
    btk = b['unique_tracks']
    itk = i['unique_tracks']
    
    print(f"\nCAMERA: {c.upper()} | Footage: {vf} (First 15 mins / 900 s)")
    print(f"  Rule: '{b['events'][0]['rule_name'] if b['events'] else 'N/A'}'")
    print(f"  Events Triggered: Baseline={be} | Retrained IDD={ie} (Diff: {ie - be:+d})")
    print(f"  Unique Tracks:    Baseline={btk} | Retrained IDD={itk}")
    print(f"  Performance:      Baseline={b['avg_fps']} FPS ({b['wall_time_s']}s) | Retrained IDD={i['avg_fps']} FPS ({i['wall_time_s']}s)")
    print(f"  {'Category':<16} | {'Baseline':<12} | {'Retrained IDD':<14} | {'Difference':<12} | {'Change %'}")
    print("  " + "-" * 70)
    for cat in ['auto_rickshaw', 'two_wheeler', 'car', 'bus', 'truck', 'person']:
        bc = b['counts_by_class'].get(cat, 0)
        ic = i['counts_by_class'].get(cat, 0)
        diff = ic - bc
        pct = f"{(diff / bc * 100):+.1f}%" if bc > 0 else "NEW"
        print(f"  {cat:<16} | {bc:<12} | {ic:<14} | {diff:<+12d} | {pct}")

print("\n" + "=" * 95)
print("EVENT TIMINGS & BREAKDOWN PER CAMERA")
print("=" * 95)

for c in cams:
    b = res['baseline'][c]
    i = res['idd'][c]
    print(f"\n--- {c.upper()} Events Timeline ---")
    print("Baseline Events:")
    for ev in b['events']:
        print(f"  - Event #{ev['event_idx']}: {ev['video_time_min']:.2f} min ({ev['video_time_s']:.1f}s) | Track #{ev['track_id']} ({ev['category']}) | conf={ev['confidence']}")
    print("Retrained IDD Events:")
    for ev in i['events']:
        print(f"  - Event #{ev['event_idx']}: {ev['video_time_min']:.2f} min ({ev['video_time_s']:.1f}s) | Track #{ev['track_id']} ({ev['category']}) | conf={ev['confidence']}")

