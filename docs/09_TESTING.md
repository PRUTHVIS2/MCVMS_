> **DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.**
> The ID-card baseline, registry and matching, and identity/embedder gates are DROPPED.
> The simplified plate baseline (Step 12) is KEPT.

# 09_TESTING.md

## 1. Levels
1. **Unit (pure, no GPU):** geometry, rule engine, escalation, schedule, plate normalise/voting, retention decisions. (Weighted edit distance/tiers and ID aggregation are [DROPPED]). Fast, deterministic, run everywhere.
2. **Synthetic pipeline:** scripted detectors emit tracks with attributes; generated videos (`tools/fake_camera`, `tools/make_synthetic_clip`) with coloured boxes moving along known paths; simulated clock. Proves rules, events, alerts, clips. (Sightings and SightingFinalizer are [DROPPED]).
3. **Integration (markers `integration`, `gpu`):** FFmpeg, MediaMTX, real weights, real clips. Skipped with a reason when unavailable.
4. **Evaluation on real footage (scripts):** produce numbers for the report. Never mixed into CI-style tests.
5. **Frontend:** vitest for logic (rule summary sentence, geometry helpers), Playwright smoke (login, draw zone, special-zone gating, create rule, dry run).

## 2. Always-true checks (run every step)
- `test_no_time_time_in_pure_packages` (grep `time.time`/`datetime.now` in `rules/`, `attributes/`, `plates/voting.py`, `plates/normalise.py`). (matching/ is [DROPPED]).
- Permission matrix over every endpoint x role (`tests/test_permissions.py`, table from `docs/08`).
- `test_normal_zone_rejects_actions` at API and raw-SQL trigger level.
- [DROPPED 2026-11-22] `test_names_hidden_for_incharge` (registry and owner labels are out of scope).
- `test_plate_never_logged_above_debug` (log capture).
- Unknown never matches (rule engine + attribute store).
- Event loop lag test: p95 under 100 ms while two scripted pipelines run.
- Shutdown test: no stray threads or FFmpeg processes.
- Retention safety: the deleter refuses paths outside data dirs and never deletes protected or pinned clips.
- [DROPPED 2026-11-22] Idempotence of finalizer, review digest, rematch (out of scope).
- `crop_full_res` returns exact pixels for a known pattern (plates must come from full-res). (Torso crops [DROPPED]).

## 3. Ground-truth formats (human supplied, read-only for the agent)
### 3.1 Event answers (`test_data/events/*.json`)
See `test_data/events/README.md`. Zones and rules are given inside each JSON so the test builds them itself.
### 3.2 Vehicle passes (`test_data/vehicles/passes_ground_truth.csv`)
One row per vehicle passing a camera: `clip, camera, pass_no, approx_time_s, true_plate, plate_readable (yes|partial|no), category, colour, view (front|rear|side), light (day|dusk|night), direction (in|out|na), notes`. `true_plate` blank when unreadable; write the visible characters you are sure of and `*` for others in `notes`.
(Note: `registry_test.csv` and cross-camera pairs `cross_camera_pairs.csv` are [DROPPED 2026-11-22]).
### 3.3 ID-card tracks (`test_data/id/id_ground_truth.csv`) [DROPPED]
> **DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.**

## 4. Metrics
### 4.1 Rule engine (per clip)
Expected events found (start time within `tolerance_s`), false events, duplicate events, end time accuracy; overall precision/recall.
### 4.2 Plates (`scripts/plate_baseline.py` - simplified baseline, Step 12)
Per pass vs truth:
| Metric | Definition |
|---|---|
| Exact read rate | final plate equals truth (among `plate_readable=yes`) |
| Character accuracy | Levenshtein character similarity on read plates |
| Unreadable rate | share of vehicle passes where plate could not be read |
| Wrong-read rate | plate read but characters differ from truth |
| Plate detector | precision, recall, mAP50 on plate test frames |
*(Registry and review-load metrics: wrong-accepted status, safe-failure rate, review load, top-3 hit rate, and unregistered precision/recall are [DROPPED 2026-11-22]).*
Every table is broken down by `category`, `view`, `light` first.
### 4.3 Vehicle identity [DROPPED]
> **DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.**
### 4.4 ID card (`scripts/id_baseline.py`) [DROPPED]
> **DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.**
### 4.5 Latency and scale (`tools/bench.py`, `scripts/plot_bench.py`)
Stamps in `docs/02` section 10. p50/p95/max of `t_rule_fired -> t_alert_sent` and `t_rule_fired -> t_clip_ready`, analysis FPS per camera, plate attempts per second, queue drops, GPU/CPU/RAM. Run with 1, 2 and 3 cameras (plus 4 to 6 simulated with duplicated file streams). Outputs `docs/results/bench_<date>.csv` + PNGs. State that camera encode and network delay are excluded.

## 5. Decision gates
### Gate 1 (step 12): simplified plate baseline
1. Human records 30 to 50 vehicle passes at the intended camera position(s) and fills `passes_ground_truth.csv` and supplies plate detector weights.
2. Agent runs `plate_probe` and `scripts/plate_baseline.py` with plate detector + OCR, writes report to `docs/results/plate_baseline_<date>/` (exact-match rate, character accuracy, unreadable rate, wrong-read rate).
3. Agent proposes (evidence-based): proceed as is, move camera/read area, preprocess chain. **Human decides.** Record decision and numbers in `PROGRESS.md` and `docs/DECISIONS.md`. Never tune thresholds without this data.
*(Registry/matching tests dropped).*
### Gate 2: ID-card baseline [DROPPED]
> **DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.**

## 6. Reporting rule
Every evaluation script writes `docs/results/<name>.json` plus plots; `docs/RESULTS.md` summarises numbers with the exact command and data used. **Never include a number that was not produced by a script in this repository.**
