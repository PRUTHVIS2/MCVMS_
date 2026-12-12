> **DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.**
> Scope change (2026-11-22): ID-card detection, vehicle registry and matching tiers, persistent vehicle identity (vehicles, sightings, merge/split, review queue), appearance embeddings, 10 s sighting clips, and registry-dependent presets are OUT OF SCOPE.
> IN SCOPE: People-based zone rules (Step 11) and simple plate reading shown in event and clip metadata with a search box (Steps 12-14). Where this file disagrees with PLAN.md, PLAN.md wins.

# 01_PRODUCT_SPEC.md

## 1. Purpose
A college project (MCA internship, Team 18) that turns ordinary IP cameras into a system that (A) understands vehicles and reads licence plates and (B) enforces people-based zone rules, using one shared idea: **the admin draws zones on camera footage and attaches registered actions (rules) to them.**

### A. Vehicle intelligence
- Detect vehicles on every vehicle-enabled camera. For vehicle events, record **type, colour, number plate** and metadata (camera, zones, times, confidence, best plate crop).
- [DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md] Persistent vehicle tags (`V-000123`), cross-camera identity linking, appearance embeddings, 10 s sighting clips, and review queues are dropped. Replaced by simple plate reading in event/clip metadata with partial search (Steps 12-14).
- Optional soft attribute `body_type` is DROPPED. Fine-grained make/model recognition is NOT built.
- Registered actions on special zones can use vehicle attributes, for example: "a heavy truck must not be seen in this zone between 09:00 and 17:00; if seen, raise a critical alert."

### B. People-based zone rules (Replaces ID-card detection)
- [DROPPED 2026-11-22: ID-card detection is out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.]
- IN SCOPE (Step 11): People-based zone rules (restricted-area presence `person_in_zone`, `person_dwell`, `person_count`, `person_line`).
- Admins choose what is watched, when the rule is armed, how long the condition must hold, the alert severity and escalation, and special cases (exempt dates, time windows).

### Shared
Zones (normal vs special), registered actions, alerts, event clips with pre-roll, dashboard, roles, audit. (Review queue dropped).

## 2. Vocabulary
| Term | Meaning |
|---|---|
| Camera | An RTSP source (or a file in batch mode). Has `features`: `vehicles`. (`id_check` is [DROPPED 2026-11-22]). |
| Zone | A polygon or a line the admin draws on a camera view. Has `kind`: `normal` or `special`. |
| Normal zone | A named area. Can act as the plate "read area". **Registered actions are not allowed.** (Sighting history tracking is [DROPPED 2026-11-22]). |
| Special zone | A zone on which the admin may register actions. Enforced by the API and the database, not only the UI. |
| Registered action (rule) | "In this special zone, when a subject matching these conditions does this for this long, during this schedule, do that response." Table `registered_actions`. |
| Subject | What a rule watches: a `vehicle` or a `person`, plus attribute conditions. |
| Attribute | A fact about a track with a confidence and a state `known`/`unknown` (for example `category=truck`, `heavy=true`). (`id_state`, `registry_status`, `registry_kind`, `vehicle_id` are [DROPPED 2026-11-22]). |
| Track | One object followed over time in one camera (ByteTrack id). |
| Sighting | [DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md]. |
| Vehicle (tag) | [DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md]. |
| Event | A rule fired (with evidence, clip, severity, plate if read). |
| Alert | The notification for an event or a system condition. Levels: low, medium, critical. |
| Review item | [DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md]. |

## 3. Users and roles
| Role | Can |
|---|---|
| Owner | Everything, including users, retention, wiping data. Created from `.env` on first start. |
| Admin | Cameras, zones, rules, dismiss alerts, system diagnostics, audit log. (Registry, review queue dropped). |
| In-charge | View live, events, event clips with plate reads, acknowledge alerts. Cannot edit cameras/zones/rules. Optionally limited to assigned cameras. (Review queue, vehicle pages dropped). |
Full permission matrix in `docs/08_API_AND_UI.md`.

## 4. Phases and milestones
| Phase | Steps | Milestone demo |
|---|---|---|
| A. Foundation | 0 to 10 | Draw a special zone on a demo camera, register "heavy vehicle (truck/bus) in this zone in a time window", play a clip with a truck, get a critical alert with clip and pre-roll. Normal zones cannot take rules. |
| B. People rules and plates | 11 to 14 | People zone rules (entry, dwell, count, line). Plate baseline and live plate reading shown in event and clip metadata with a partial search box. (Old registry/sightings/ID-card milestones [DROPPED 2026-11-22]). |
| C. Finish | 15 to 16 | System health, benchmarks, retention, hardening, demo script, handover. |

## 5. Targets (goals to MEASURE and report honestly, not claims)
| Area | Goal | How measured |
|---|---|---|
| Analysis speed | 8 FPS per camera with 3 cameras | `tools/bench` |
| Event to alert (clip replay) | p95 under 2 s | `tools/bench` |
| Rule engine | Zero mismatches against test answer JSONs (`test_data/events`) | `tools/run_rules` |
| Plate exact read, good daylight view | 80 percent or more | `scripts/plate_baseline.py` |
| Wrong-read rate | Reported, measure character accuracy & exact matches | `scripts/plate_baseline.py` |
| Review load | [DROPPED 2026-11-22: review queue dropped] | — |
| ID-card goals | [DROPPED 2026-11-22: ID cards dropped] | — |
If a goal is missed, report the number and propose a fix. Do not tune thresholds without evidence.

## 6. Honest limitations (shown to the user in the UI "About accuracy" page)
- Plates: unreadable at night glare, extreme angles, dirty or damaged plates. Many two-wheelers carry no readable front plate, so bikes need a rear-facing view.
- Colour is unreliable at night and under coloured lighting. Silver, grey and white are easily confused. Colour is never used for identity.
- "Heavy" is a heuristic from the detected category (truck, bus). Small trucks and tempos may be classed as trucks; auto-rickshaws need a custom class.
- [DROPPED 2026-11-22] ID card limitations: out of scope (ID card feature dropped).
- [DROPPED 2026-11-22] Appearance-based vehicle matching: out of scope (dropped).

## 7. Out of scope (do not build, do not add dependencies for)
ID-card detection, vehicle registry and matching tiers, persistent vehicle identity (vehicles, sightings, merge/split, review queue), appearance embeddings, 10 s sighting clips, vehicle-aware presets that depend on a registry, face recognition or any biometric matching, person re-identification, staff/student classification, make/model recognition, licence-plate lookup against external government databases, audio recording, cloud upload, mobile apps, actuator/barrier control, automatic penalties, multi-site federation, email/SMS/Telegram delivery (interface stub only).

## 8. Privacy and compliance (placeholders the department must fill)
Footage of people and plates is personal data (India: DPDP Act 2023). Before any recording of real people: written approval from the department, signage, defined retention (`config/storage_policy.yaml`), access policy, and consent from every person filmed for test data. The system: no audio, role-limited access, audited views/exports, plate text never logged above DEBUG. Face matching stays disabled. (ID-card evidence crops and owner labels dropped).

## 9. Assumptions to confirm (log answers in `docs/DECISIONS.md`)
1. Where cameras are mounted and their resolution (drives whether plates are readable). 2. Retention limits. 3. Who receives alerts and what special cases the department wants. (ID cards and vehicle registry [DROPPED 2026-11-22]).
