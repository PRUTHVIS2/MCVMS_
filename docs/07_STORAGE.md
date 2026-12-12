> **DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md. Do not implement.**
> 10 s sighting clips, ID-card evidence crops, and vehicle/sighting metadata are DROPPED.
> Only variable-length event clips and event metadata are produced.

# 07_STORAGE.md (recording, clips, retention, integrity)

All numbers live in `config/storage_policy.yaml` (with WHY/FAILURE comments). This file explains the behaviour.

## 1. Stored data
| Data | Where | Kept |
|---|---|---|
| Continuous segments (rolling source for cutting) | `data/continuous/<camera>/YYYYMMDD_HHMMSS.mkv` | `continuous.retention_hours` (default 12) |
| Event clips (registered action fired) | `data/clips/<yyyy>/<mm>/<dd>/<camera>/<id>.mp4` + `<id>.meta.json` + key frames | by retention class |
| Metadata: events, cameras, zones, rules | SQLite `data/mcvms.db` | `retention.metadata_days` (365) |
*(10 s sighting clips, ID-card evidence crops, and vehicle/sighting persistent records are [DROPPED 2026-11-22]). Plate crops attach to event metadata.*

## 2. Continuous recording (live mode)
One FFmpeg per camera: `-rtsp_transport tcp -i <url> -an -c copy -f segment -segment_time 10 -segment_format matroska -strftime 1 -reset_timestamps 1 ...`. No re-encode (almost no CPU/GPU), no audio (privacy), MKV so a crash or power cut does not corrupt the segment. Camera keyframe interval should be 1 to 2 s. A supervisor restarts a dead recorder within 5 s and logs a `recording_gap`; clips overlapping a gap are `incomplete`.

## 3. Cutting clips (`recorder/clipper.py`)
- **Event clip:** from `start - pre_roll_s` (15) until the event ends plus `hold_s`, capped at `max_clip_min` (per rule, default by severity). Long events keep their first `max_clip_min`; the key frames cover the rest.
- **Sighting clip:** [DROPPED 2026-11-22: out of scope, see PLAN.md and docs/DECISIONS.md].
- Method: find segments overlapping the window, concat, trim, re-encode H.264 (`h264_nvenc`, fallback `libx264`) for frame-accurate, browser-safe output, no audio. Write to a temp file then atomic rename. Compute SHA-256 and write the sidecar.
- Cut only after the covering segments exist (wait up to 15 s). A failed cut leaves the row `needs_repair` and retries every 5 min, 5 times, then one alert.
- Batch mode cuts from the source file itself.

## 4. Sidecar JSON (`<id>.meta.json`)
Everything needed to rebuild the DB row: ids, kind, camera, times, severity, zones, hashes, key frame names, plus plate and plate confidence when read. `python -m app.tools.rebuild_index` rebuilds `clips` and `events` from sidecars if the DB is lost. (Sightings/vehicles rebuild [DROPPED 2026-11-22]).

## 5. Retention classes
Each clip gets `retention_class` and `expires_at` at creation: event clips by severity (`event_low`, `event_medium`, `event_critical`), and `pinned` (keep). (Sighting retention classes `sighting_*` are [DROPPED 2026-11-22]). **Protected** clips (open event) are never deleted. The retention job runs hourly, deletes only paths inside configured data directories, and audits each deletion batch.

## 6. Disk watermarks
Warn at 80 percent (alert admin), clean at 90 percent (delete in `cleanup_order`), emergency at 95 percent (stop continuous recording, keep creating events, skip new clip video, alert loudly). Protected and pinned items are never auto-deleted. Estimate storage needs at step 15 and print them (`tools/bench --storage-estimate`).

## 7. Integrity, audit, backup
SHA-256 per clip, weekly verification, mismatch marks `corrupt` and alerts. Audit actions: view_clip, export_clip, delete_clip, pin_clip, dismiss_alert, zone/rule change, user change. (Plate correction, vehicle merge/split, registry change, id feedback are [DROPPED 2026-11-22]). Optional backup path (`paths.backup`, disabled by default) copies pinned items with hash verification and retries.

## 8. Health
Frozen stream after `health.frozen_stream_after_seconds` (30) -> reconnect with backoff `[1,2,4,8,16,32,60]` s, one `camera_offline` alert. Disk write test on start. Time sync (NTP) required in live mode; warn if the clock cannot be verified.
