# DECISIONS.md (append-only; agent and human record decisions here)

Format: `YYYY-MM-DD | decision | reason | alternative considered | who`.

## Seeded design decisions (pack authors)
- Single backend process with threads instead of process-per-camera | simpler, models share the GPU, fewer moving parts for a student project | process-per-camera (revisit only if step 20 shows a bottleneck) | pack
- Plate is the authoritative vehicle identity; appearance embeddings only suggest candidates | appearance matching would merge look-alike vehicles | auto-merge by appearance | pack
- Vehicle make/model recognition NOT built; type + colour (+ optional coarse `body_type`, default off) | no Indian-vehicle dataset; low value for the effort | fine-grained classifier | pack
- Person re-identification and face recognition dropped | not required by scope; biometric and privacy-heavy | OSNet Re-ID from the earlier pack | pack
- `id_state` has three states; `unknown` never alerts | absence of a detection is not proof of absence of a card | binary wearing/not wearing | pack
- ID card handled by pose -> torso crop -> classifier -> per-track aggregation, not full-frame small-object detection | a card is only tens of pixels in a wide shot | YOLO detector fine-tune on `id_card` (fallback if Gate 2 fails) | pack
- Special vs normal zone enforced in the DB (triggers), the API (422) and the UI | a UI-only check can be bypassed | UI only | pack
- "Heavy" derived from detector category (truck, bus) | no weight information in video; a custom model can refine | box-size heuristic | pack
- Human commits to git; agent stops after each step | student keeps control and a clean history | agent commits | pack
- "Registered action active for how long" is modelled as: `schedule` (armed hours), `valid` (calendar dates), `trigger.min_seconds` (how long before alerting), `cooldown_s`, `alert_ttl_min` (how long an alert stays open) | the phrase was ambiguous; these cover each reading | single duration field | pack

## Open questions (fill answers before the related step)
- Camera mounting, resolution and angle at the real sites (steps 11, 17)
- RVCE ID card style: lanyard? colour scheme? (step 17; decides whether a lanyard resolver is worth adding)
- Vehicle registry source and format (step 13)
- Retention values and access policy from the department (step 20)
- Who receives alerts (dashboard only for now)

## Log
- 2026-11-01 | Timezone resolution fallback in schedule evaluator | Windows standard library does not ship IANA tzdata, which causes zoneinfo.ZoneInfo("Asia/Kolkata") to fail without the optional tzdata package | Require external system configuration | agent
- 2026-11-02 | Continuous segment filename UTC timestamp convention | AGENT_RULES section 8 mandates UTC integer epoch ms throughout backend. FFmpeg subprocess sets TZ=UTC so strftime generates YYYYMMDD_HHMMSS in UTC cross-platform. Clipper parse_segment_timestamp parses UTC by default (with optional segment_tz override). Old local-named files will be interpreted as UTC (5.5h offset for IST), so queries for current timestamps will not match them; users re-record segments cleanly | Local timezone filenames with per-camera timezone parsing | agent
- 2026-11-02 | Sighting clip retention class and segment boundary gap tolerance | Sighting clips default to `sighting_resolved` per docs/07 s5 (or metadata status) instead of `event_medium`. Clipper filters 0-byte active segments, refines segment ends via probed duration, and allows 2.5s GOP/keyframe tolerance across segment boundaries to avoid false gap alarms. Batch mode clamps window_start_ts and window_end_ts to source video length | Strict 0-tolerance boundary gap check without duration probe | agent
- 2026-11-22 | Project scope reduction (People-based zone rules and simplified plate reading) | Keep project scope lean and achievable. OUT OF SCOPE (must not be built): ID-card detection, vehicle registry and matching tiers, persistent vehicle identity (vehicles, sightings, merge/split, review queue), appearance embeddings, 10 s sighting clips, and vehicle-aware presets that depend on a registry (presets `person_no_id`, `unregistered_vehicle` and attributes `id_state`, `registry_status`, `registry_kind`, `vehicle_id` removed). IN SCOPE: people-based zone rules (`person_in_zone`, `person_dwell`, `person_count`, `person_line` in Step 11) and simple plate reading shown in event and clip metadata with a partial search box (Steps 12-14). Active detector: `yolo11n.pt` stays the active detector; IDD-retrained weights are not used because they lost person recall on real clips. Database schema: tables `registry_entries`, `vehicles`, `sightings`, `review_items`, and `id_checks` stay in the schema unused (old migrations remain unchanged) | Full multi-camera identity tracking, re-identification embeddings, and pose-based ID card classification | human / agent
