"""Analyze rule events, flag close events (<= 1.0s), and identify IDD-only events on cam04."""

import json
from pathlib import Path

backend_root = Path(__file__).resolve().parent.parent.parent

events = {"baseline": {}, "idd": {}}
for m in ["baseline", "idd"]:
    for c in ["cam01", "cam03", "cam04"]:
        p = backend_root / "data" / f"eval_15min_{m}_{c}.json"
        with open(p, "r") as f:
            events[m][c] = json.load(f)[m][c]["events"]

print("=" * 80)
print("RULE EVENTS LISTING & CLOSE EVENT (<= 1.0s) FLAGGING")
print("=" * 80)

flagged_events = {"baseline": {}, "idd": {}}

for m in ["baseline", "idd"]:
    print(f"\n>>> MODEL: {m.upper()} <<<")
    for c in ["cam01", "cam03", "cam04"]:
        ev_list = events[m][c]
        print(f"\n--- {c.upper()} ({len(ev_list)} events) ---")
        
        # Check within 1.0s of another event
        close_flags = []
        for i, ev in enumerate(ev_list):
            is_close = False
            close_neighbors = []
            for j, other in enumerate(ev_list):
                if i != j and abs(ev["video_time_s"] - other["video_time_s"]) <= 1.0:
                    is_close = True
                    close_neighbors.append((other["event_idx"], other["video_time_s"]))
            close_flags.append((is_close, close_neighbors))
            
            flag_str = f" [FLAG: <=1.0s from Event #{close_neighbors[0][0]} at {close_neighbors[0][1]}s]" if is_close else ""
            print(f"  Event #{ev['event_idx']:<3} | Time: {ev['video_time_min']:>5.2f}m ({ev['video_time_s']:>6.1f}s) | Track: #{ev['track_id']:<5} | Class: {ev['category']:<14} | Conf: {ev['confidence']:.2f}{flag_str}")

# Cam04 IDD-only events analysis (events in IDD with no baseline event within 1.5s)
b04 = events["baseline"]["cam04"]
i04 = events["idd"]["cam04"]

idd_only_49 = []
for ev in i04:
    min_dt = min(abs(b["video_time_s"] - ev["video_time_s"]) for b in b04)
    if min_dt > 1.5:
        idd_only_49.append((ev, min_dt))

print("\n" + "=" * 80)
print(f"CAM04: 49 EVENTS FIRED ONLY BY IDD MODEL (No baseline event within 1.5s)")
print(f"Total IDD Events: {len(i04)} | Total Baseline Events: {len(b04)} | Net Difference: {len(i04)-len(b04)}")
print(f"Identified IDD-only events: {len(idd_only_49)}")
print("=" * 80)

hdr = f"{'Idx':<4} | {'Event #':<8} | {'Video Time':<18} | {'Track ID':<9} | {'Class':<14} | {'Conf':<6} | {'Closest Baseline Event Diff'}"
print(hdr)
print("-" * len(hdr))

class_breakdown = {}
for i, (ev, dt) in enumerate(idd_only_49):
    c = ev["category"]
    class_breakdown[c] = class_breakdown.get(c, 0) + 1
    print(f"{i+1:<4} | Event #{ev['event_idx']:<6} | {ev['video_time_min']:.2f}m ({ev['video_time_s']:>6.1f}s) | Track #{ev['track_id']:<6} | {ev['category']:<14} | {ev['confidence']:<6.2f} | {dt:.1f}s away")

print("\nBreakdown of 49 IDD-Only Events by Class:")
for c, cnt in sorted(class_breakdown.items(), key=lambda x: x[1], reverse=True):
    print(f"  - {c}: {cnt} ({cnt/len(idd_only_49)*100:.1f}%)")

