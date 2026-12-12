> **DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.**
> The vehicle registry, persistent vehicle identity screens, sightings, review queue, ID-card detection, and 10 s sighting clips are DROPPED.
> IN SCOPE: People-based zone rules (Step 11) and simple plate reading shown in event and clip metadata with a search box (Steps 12-14).

# 08_API_AND_UI.md

REST under `/api/v1`, JSON, pydantic models, JWT bearer auth (+ httpOnly cookie for the video player). Errors: `{"error":{"code","message","details"}}`. Times are epoch ms. Pagination `?limit&cursor`. Every endpoint enforces role permissions server-side.

## 1. Permission matrix
| Capability | Owner | Admin | In-charge |
|---|---|---|---|
| Users, retention, data wipe | yes | no | no |
| Cameras, zones, registered actions, calendar exemptions | yes | yes | no |
| Live wall, events, clips | yes | yes | yes (assigned cameras) |
| Acknowledge alert / event | yes | yes | yes |
| Dismiss alert, mark false alarm | yes | yes | no |
| System page, audit log | yes | yes | read-only system |
| [DROPPED] Registry (import, edit) | — | — | — |
| [DROPPED] Owner names in registry / vehicle views | — | — | — |
| [DROPPED] Review queue actions | — | — | — |
| [DROPPED] Vehicles page, sightings | — | — | — |
| [DROPPED] Merge / split vehicles | — | — | — |

## 2. Endpoints (grouped)
- **Auth:** `POST /auth/login`, `POST /auth/logout`, `GET /me`.
- **Cameras:** `GET/POST /cameras`, `PATCH/DELETE /cameras/{id}` (features `vehicles`; `id_check` [DROPPED 2026-11-22]), `POST /cameras/{id}/test`, `GET /cameras/{id}/snapshot`, `GET /cameras/{id}/stream-info`. RTSP URLs are never returned.
- **Zones:** `GET/POST /cameras/{id}/zones`, `PATCH/DELETE /zones/{id}`. Body has `kind` (`normal|special`), `shape`, `points`, `direction`, `is_read_area`. Validation of geometry. Changing `kind` special->normal with actions returns 409.
- **Registered actions:** `GET /zones/{id}/actions`, `POST /zones/{id}/actions` (**422 `zone_not_special` if the zone is normal**), `PATCH/DELETE /actions/{id}`, `GET /rule-templates` (templates, attribute catalogue, presets, applicability), `POST /actions/{id}/dry-run` (`clip_id` or uploaded test clip).
- **Calendar exemptions:** `GET/POST/DELETE /calendar`.
- **Events:** `GET /events` (filters: camera, zone, action, severity, status, date range; `plate` search box in Step 14), `GET /events/{id}`, `POST /events/{id}/ack`, `POST /events/{id}/false-alarm`, `GET /events/{id}/clip` (range requests).
- **Alerts:** `GET /alerts`, `POST /alerts/{id}/ack`, `POST /alerts/{id}/dismiss` (reason required).
- [DROPPED 2026-11-22] **Vehicles:** `GET /vehicles`, `GET/PATCH /vehicles/{id}`, `POST /vehicles/{id}/merge|split` (out of scope).
- [DROPPED 2026-11-22] **Sightings:** `GET /sightings`, `GET /sightings/{id}`, `GET /sightings/{id}/clip` (out of scope).
- [DROPPED 2026-11-22] **Review queue:** `GET /review`, `POST /review/{id}/*` (out of scope).
- [DROPPED 2026-11-22] **Registry:** `GET/POST/PATCH/DELETE /registry`, `POST /registry/import|rematch` (out of scope).
- [DROPPED 2026-11-22] **ID checks:** `GET /id-checks` (out of scope).
- **System:** `GET /system/health` (camera status, FPS, queue drops, disk, worker status, GPU), `GET /system/config-summary`, `GET /audit`.
- **WebSocket** `/ws` (token in query or first message): `alert.created`, `alert.updated`, `event.created|updated|ended`, `camera.status`, `tracks` (live boxes: id, class, box, attributes, in-zone flags) at up to 10 Hz per subscribed camera. `subscribe {camera_ids}` / `unsubscribe`. (`sighting.created`, `review.created` [DROPPED 2026-11-22]).

## 3. Screens (React + Vite + TypeScript strict + Tailwind, dark theme)
1. **Login.**
2. **Live wall:** grid of cameras (WebRTC via MediaMTX, HLS fallback) with a canvas overlay: boxes, track id, attribute chips (truck, white, KA05...), zone outlines (special zones drawn dashed amber, normal zones dotted grey), status dot. Click opens a large view. Alert bell with severity colours and sound option.
3. **Events:** filterable list (with plate partial search in Step 14), detail drawer with clip player (pre-roll marker), key frames, subject attributes (and plate crop if read), ack / false alarm buttons.
4. [DROPPED 2026-11-22] **Vehicles page:** out of scope.
5. [DROPPED 2026-11-22] **Review queue:** out of scope.
6. [DROPPED 2026-11-22] **Registry:** out of scope.
7. **Setup (wizard, section 4) and Cameras/Zones/Rules manager.**
8. **Alerts** list (levels, ack, dismiss).
9. [DROPPED 2026-11-22] **ID checks:** out of scope.
10. **System:** camera status, FPS, queue drops, disk, worker status, plate read rate, latency stats, "About accuracy" (limitations list from docs/01 s6).
11. **Users and audit** (owner).

## 4. Setup wizard (`Setup` page, step 10 of PLAN)
For a selected camera:
1. **Camera features:** switch "vehicle detection". (ID-card check [DROPPED 2026-11-22]).
2. **Draw zones on the live snapshot:** polygon tool (click points, double click to close), line tool with direction arrow and flip button, drag handles to edit, undo, names, colour. For each zone choose **Kind: Normal (just record who passes) or Special (can have registered actions)**; for normal polygons an optional "use as plate read area" toggle.
3. **Registered actions (only shown for special zones):** rule builder with presets:
   - *Heavy vehicle in zone* (vehicle, category picker, schedule),
   - *Any vehicle in zone* (vehicle, presence),
   - *Vehicle stays too long* (dwell),
   - *Vehicle count above N* (count_threshold),
   - *Vehicle crosses line* (line_crossing),
   - *People presets (Step 11):* `person_in_zone`, `person_dwell`, `person_count`, `person_line`.
   *(Presets `unregistered_vehicle` and `person_no_id` are [DROPPED 2026-11-22]).*
   Fields: what to look for (subject + conditions in plain words), armed schedule (days + from/to), active dates (from/until), how long before alert (min seconds), severity, escalation rows, cooldown, alert expiry, exemptions, pre-roll/hold. Live sentence summary.
4. **Dry run:** pick a stored clip or upload one; shows the timeline of what would fire with markers, without creating alerts.
5. **Save and arm.** Rules can be paused/edited later; edits are audited.
Selecting a normal zone hides the "add registered action" control and explains why.

## 5. Alert wording (one line, no jargon)
- Rule event: `{severity icon} {rule name} · {camera} · {zone} · {HH:MM}` plus `(escalated)` when applicable.
- Vehicle rule: adds `{category} {colour} {plate or "plate unreadable"}`.
- Person rule: `{rule name} · {camera} · {zone} · {HH:MM}`.
- System: `camera_offline`, `disk_low`, `recording_gap`, `worker_disabled` etc.
*(Review-queue alerts `unresolved_plate`, `plate_mismatch`, `review_digest`, `review_overdue` and old ID alert "Person without visible ID" are [DROPPED 2026-11-22]).*
Delivery: dashboard bell + list + WebSocket. `Notifier` interface has disabled stubs for email/Telegram.
