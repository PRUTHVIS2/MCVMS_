# Results

Every number here was printed or written by a script in this repository. The command stands next to it. Commands start in
the folder of the README unless `cd backend` is shown.

**Computer:** Intel CPU with 24 threads, 32 GB memory, NVIDIA RTX 4070 Ti, Windows 11.
**Models:** vehicles and people YOLO11n; plates YOLOv11s fine-tuned by morsetechlab, then Awiros ANPR-OCR. All are used as
published; nothing was trained for these results.

## Summary

| Goal (docs/01, section 5) | Result | Met? |
|---|---|---|
| 8 analysed pictures per second and camera, 3 cameras | 12.1 | yes |
| Event to alert under 2 s for 95 % of alerts, 3 cameras | 0.16 s, without camera and network delay | yes |
| Rules: no difference from the answer files | none on 5 real and 12 drawn clips | yes, but see the note in section 2 |
| Plates read exactly in good daylight: 80 % or more | 58 % of all readable plates, 76 % of cars and trucks | **no** |
| Wrong plate reads: report the number | 3 of 50 shown as correct although wrong | reported |

Not measured at all: night, rain, real lorries and buses, vehicle colour, and several real cameras over the network.

## 1. Speed

```powershell
cd backend
.venv\Scripts\python -m app.tools.bench --clips <clip1> <clip2> <clip3> --cameras 1 2 3 4 5 6 --seconds 60
.venv\Scripts\python ..\scripts\plot_bench.py ..\docs\results\bench_2026-12-14.json
```

Data: three of our own clips (2688x1520 and 1920x1080 at 30 pictures per second, 2592x1944 at 20), played in real time in
a loop, with recording, rules and plate reading switched on. The clip names are in the
[JSON file](results/bench_2026-12-14.json). From 4 cameras on, clips are used twice.

| Cameras | Pictures/s, slowest camera | Picture to alert, p95 | Rule to alert, p95 | Plate pictures dropped | CPU | GPU |
|---|---|---|---|---|---|---|
| 1 | 29.8 | 49 ms | 1.3 ms | 0 | 23 % | 18 % |
| 2 | 19.9 | 86 ms | 1.9 ms | 5 | 32 % | 41 % |
| 3 | 12.1 | 161 ms | 2.0 ms | 470 | 38 % | 23 % |
| 4 (simulated) | 8.4 | 186 ms | 2.1 ms | 620 | 39 % | 24 % |
| 5 (simulated) | 7.0 | 231 ms | 2.2 ms | 952 | 43 % | 22 % |
| 6 (simulated) | 5.2 | 309 ms | 3.0 ms | 1594 | 45 % | 27 % |

![Speed for 1 to 6 cameras](results/bench_2026-12-14.png)

- Four cameras are the most this PC should get if 8 pictures per second are wanted.
- Neither the CPU nor the graphics card is busy at the limit. The single Python process is probably what slows it down; this
  was not examined.
- **Plate reading does not keep up from 3 cameras on** in this test. It is a hard test: 43 to 127 events a minute.
  Dropped pictures do not always mean lost plates, because up to 30 pictures of each vehicle are tried.
- Videos were ready 56 s (1 camera) to 103 s (3 cameras) after their end, p95. They are cut one after the other, and there
  was a queue because of the many events.

## 2. Rules

```powershell
cd backend
.venv\Scripts\python -m app.tools.run_rules --clip ..\test_data\events\car_exit.mp4 --answer ..\test_data\events\car_exit.json
```

| Clip | Rule | Expected | Found | Largest time difference |
|---|---|---|---|---|
| car_exit | car crosses a line | 1 | 1 | 0.11 s |
| car_dwell | car stays too long | 1 | 1 | 1.28 s |
| car_exit_negative | nothing should happen | 0 | 0 | |
| lib_entrance_person | person in a zone | 1 | 1 | 0.15 s |
| entry_gate_person | person in a zone | 12 | 12 | 0.00 s |

**Note:** the 12 answers for `entry_gate_person` were taken from the system's own output and not marked by a person. This clip
shows that the result stays the same, not that it is right. Independent answers exist for only three events and one clip
without events.

The 12 drawn clips test schedule limits, counting, waiting times and flickering detections. They run with the normal
tests: `python -m pytest tests/test_run_rules_synthetic.py`.

## 3. Number plates

Data: 62 vehicle passes from two cameras in daylight, labelled by hand. A person could read 50 of the plates: 36 cars, 2
trucks, 12 two-wheelers.

### Which reader

```powershell
python scripts\plate_baseline.py --date 2026-12-12 --reuse-crops
```

| Reader | Exact | Wrong | Not read |
|---|---|---|---|
| Awiros | 29 (58 %, 95 % interval 44 to 71 %) | 12 (24 %) | 9 (18 %) |
| EasyOCR, best variant | 6 (12 %) | 2 (4 %) | 42 (84 %) |

Awiros was right on 23 plates where the best EasyOCR variant was not, and never the other way round (exact McNemar test,
p = 2.4e-07). Full report: [results/plate_baseline_2026-12-12](results/plate_baseline_2026-12-12/report.md).

### As built, in real time

```powershell
python scripts\plate_live_check.py --baseline-date 2026-12-12
```

Plates that do not end in four digits are now shown as "not readable". That turned most wrong reads into flagged ones:

| | Correct | Wrong | Flagged as not readable | Not read |
|---|---|---|---|---|
| Cars (36) | 27 | 3 | 4 | 2 |
| Trucks (2) | 2 | 0 | 0 | 0 |
| Two-wheelers (12) | 0 | 0 | 6 | 6 |
| **All (50)** | **29** | **3** | **10** | **8** |

- When a plate is shown without a flag, it was right in 29 of 32 cases.
- The four-digit rule was chosen **after** seeing the baseline, on the same 50 plates. Its benefit is therefore too
  optimistic until it is checked on new clips. A real plate with fewer digits is always flagged.
- Plates appeared at once in half of the events and at most 2.2 s after the alert.

## 4. Vehicle type and "heavy"

```powershell
python scripts\category_check.py
```

Data: the same 62 passes.

| Labelled as | Recognised as |
|---|---|
| 36 cars | 31 car, 4 bus, 1 unknown |
| 2 trucks (both pickups) | 1 truck, 1 car |
| 24 two-wheelers | 24 two-wheeler |

- **False heavy vehicles: 4 of 60 light ones**, all cars seen as a bus. A heavy-vehicle rule can give a false alert there.
- **How many lorries and buses are missed is unknown**, because none is in the labelled clips.
- The settings (5 pictures, 60 % agreement) were fixed before this check and not changed after it.

## 5. Disk space

```powershell
cd backend
.venv\Scripts\python -m app.tools.bench --storage-estimate --cameras 4
```

| Four cameras | |
|---|---|
| Raw recording, 12 hours | 86.5 GB |
| Event videos, 30 days | 328.6 GB |
| **Together** | **415.1 GB** |

Based on 955 stored videos: 40.1 MB each, 68.2 per camera and day. Those days were short test sessions, so a full day can
need more.

## 6. What would make these results stronger

1. 30 to 50 new labelled passes, to test the four-digit rule on plates it was not made for.
2. Clips with real lorries and buses, to measure how many are found.
3. Clips at night and in rain.
4. Event times for `entry_gate_person` marked by a person.
5. A run of several hours with real network cameras.
