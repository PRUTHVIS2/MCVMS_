"""Events service managing event records, decisions from RuleEngine, clip requests, and actions.

docs/04_ZONES_AND_RULES.md sections 5-6, docs/08_API_AND_UI.md sections 1, 2, 5:
- Translates RuleEngine decisions ('start', 'update', 'end') into SQLite events table rows.
- Creates associated alerts via AlertService (suppressed for dry runs).
- Requests frame-accurate event clips via Clipper.
- Late-binding attribute update broadcasting ('event.updated').
- Acknowledge and false-alarm operations with role enforcement.
"""

import json
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import ulid

from app.api.ws import manager as ws_manager
from app.core import latency
from app.core.clock import Clock
from app.plates.normalise import search_key
from app.plates.worker import PlateResult
from app.recorder.clipper import Clipper, ClipRequest, update_sidecar
from app.rules.engine import Decision
from app.rules.models import RegisteredActionSpec
from app.services.alerts import AlertService, format_rule_alert_message

logger = logging.getLogger(__name__)

_TRIGRAM_LEN = 3  # the FTS5 trigram index cannot find shorter texts


@dataclass
class _PlateTrack:
    """Plate of one tracked vehicle and the events it caused, kept until the vehicle is gone."""

    result: PlateResult | None = None
    events: list[dict[str, Any]] = field(default_factory=list)


def plate_fields(result: PlateResult, crop_name: str | None = None) -> dict[str, Any]:
    """Plate fields as stored in `subject_json` and in the clip sidecar."""
    v = result.verdict
    return {
        "plate": v.text, "plate_confidence": round(v.conf, 3) if v.text else None, "plate_status": v.status,
        "plate_crop": crop_name,
    }


class EventService:
    """Manages event persistence, clip requests, and alert triggers."""

    def __init__(
        self,
        alert_service: AlertService | None = None,
        clipper: Clipper | None = None,
        clock: Clock | None = None,
        plates_available: Callable[[], bool] | None = None,
        recording_allowed: Callable[[], bool] = lambda: True,
        defer_clips: bool = False
    ):
        self.alert_service = alert_service or AlertService()
        self.clipper = clipper
        self.clock = clock or Clock()
        self.defer_clips = defer_clips  # True: a background job cuts the clips (Clipper.repair_all_pending)
        self.recording_allowed = recording_allowed  # False while the disk is almost full: events without video
        # Map: (rule_id, track_id) -> dict(event_id, started_at, rule_spec, severity)
        self.active_events: dict[tuple[str, int | None], dict[str, Any]] = {}
        # Live plate reading: says whether plates can be read now. None when this service has no plate reader.
        self.plates_available = plates_available
        self._plate_tracks: dict[tuple[str, int], _PlateTrack] = {}

    def handle_decision(
        self,
        decision: Decision,
        camera_id: str,
        db_conn: sqlite3.Connection,
        camera_name: str | None = None,
        dry_run: bool = False,
        rule_spec: RegisteredActionSpec | None = None,
        source_file: Path | None = None,
        now_ms: int | None = None
    ) -> dict[str, Any]:
        """Handle a Decision emitted by RuleEngine."""
        rule_fired = time.perf_counter()
        cam_name = camera_name or camera_id
        state_key = (decision.rule_id, decision.track_id)

        if decision.kind == "start":
            event_id = str(ulid.ULID())
            severity = decision.evidence.get("severity", "medium")
            template = decision.evidence.get("template", "presence")
            zone_id = decision.evidence.get("zone_id")
            zone_name = decision.evidence.get("zone_name", "Zone")
            rule_name = decision.evidence.get("rule_name") or (rule_spec.name if rule_spec else "Rule")
            escalated = bool(decision.evidence.get("escalated", False))

            is_vehicle = decision.track_id is not None and decision.subject_snapshot.get("cls") not in (None, "person")
            plate_track = None
            if self.plates_available is not None and is_vehicle:
                plate_track = self._plate_tracks.setdefault((camera_id, decision.track_id), _PlateTrack())
            plate = plate_track.result if plate_track else None
            subject = {**decision.subject_snapshot, **(plate_fields(plate) if plate else {})}

            subject_json = json.dumps(subject)
            evidence_json = json.dumps(decision.evidence)

            db_conn.execute(
                """
                INSERT INTO events (
                    id, action_id, zone_id, camera_id, severity, kind, status,
                    started_at, ended_at, track_id, subject_json, confidence,
                    evidence_json, dry_run, plate_key
                ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?, NULL, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id, decision.rule_id, zone_id, camera_id, severity, template,
                    decision.ts_ms, decision.track_id, subject_json, float(decision.confidence),
                    evidence_json, 1 if dry_run else 0, plate.verdict.text if plate else None
                )
            )
            db_conn.commit()

            message_args = {
                "rule_name": rule_name, "camera_name": cam_name, "zone_name": zone_name, "ts_ms": decision.ts_ms,
                "severity": severity, "escalated": escalated, "is_id_rule": False,
            }

            # Record active state
            state = {
                "event_id": event_id,
                "started_at": decision.ts_ms,
                "severity": severity,
                "rule_spec": rule_spec,
                "rule_name": rule_name,
                "zone_name": zone_name,
                "dry_run": dry_run,
                "plate": plate,
                "message_args": message_args,
                "sidecar_path": None
            }
            self.active_events[state_key] = state
            if plate_track:
                plate_track.events.append(state)

            event_row = self.get_event_by_id(db_conn, event_id) or {}
            ws_manager.broadcast_event("event.created", event_row)

            # Trigger alert only if not dry-run
            if not dry_run:
                ttl_min = rule_spec.response.alert_ttl_min if rule_spec else 240
                msg = format_rule_alert_message(
                    **message_args,
                    subject_info=subject,
                    plate_pending=plate_track is not None and plate is None and self.plates_available()
                )
                self.alert_service.create_alert(
                    db_conn=db_conn,
                    level=severity,
                    kind="rule",
                    message=msg,
                    target_type="action",
                    target_id=decision.rule_id,
                    event_id=event_id,
                    now_ms=self.clock.now_ms(),
                    alert_ttl_min=ttl_min
                )
                latency.record("rule_to_alert", (time.perf_counter() - rule_fired) * 1000)

            return event_row

        elif decision.kind == "update":
            st = self.active_events.get(state_key)
            if not st:
                return {}

            event_id = st["event_id"]
            plate = st["plate"]
            subject_json = json.dumps({**decision.subject_snapshot, **(plate_fields(plate) if plate else {})})
            evidence_json = json.dumps(decision.evidence)

            db_conn.execute(
                """
                UPDATE events
                SET subject_json = ?, confidence = ?, evidence_json = ?
                WHERE id = ?
                """,
                (subject_json, float(decision.confidence), evidence_json, event_id)
            )
            db_conn.commit()

            event_row = self.get_event_by_id(db_conn, event_id) or {}
            ws_manager.broadcast_event("event.updated", event_row)
            return event_row

        elif decision.kind == "end":
            st = self.active_events.pop(state_key, None)
            if not st:
                # If end without active start (e.g. instant line crossing or flush)
                return {}

            event_id = st["event_id"]
            started_at = st["started_at"]
            ended_at = decision.ts_ms
            spec = st.get("rule_spec")
            dry = st.get("dry_run", False)

            db_conn.execute(
                "UPDATE events SET ended_at = ? WHERE id = ?",
                (ended_at, event_id)
            )
            db_conn.commit()

            # Schedule / cut clip if clipper is present and not dry-run
            clip_id = None
            if self.clipper and not dry and self.recording_allowed():
                pre_roll = spec.response.pre_roll_s if spec and spec.response.pre_roll_s is not None else 15.0
                hold = spec.response.hold_s if spec and spec.response.hold_s is not None else 20.0
                max_clip = spec.response.max_clip_min if spec else 15.0
                severity = st.get("severity", "medium")

                nominal_dur = (ended_at - started_at) / 1000.0 + pre_roll + hold
                if nominal_dur > 0.0:
                    req = ClipRequest(
                        kind="event",
                        camera_id=camera_id,
                        start_ts_ms=started_at,
                        end_ts_ms=ended_at,
                        pre_roll_s=pre_roll,
                        hold_s=hold,
                        max_clip_min=max_clip,
                        metadata={"event_id": event_id, "severity": severity}
                    )

                    try:
                        res = self.clipper.process_clip_request(
                            req,
                            source_file=source_file,
                            wait_timeout_s=1.0,
                            db_conn=db_conn,
                            **({"defer": True} if self.defer_clips and source_file is None else {})
                        )
                        clip_id = res.clip_id
                        db_conn.execute(
                            "UPDATE events SET clip_id = ? WHERE id = ?",
                            (clip_id, event_id)
                        )
                        db_conn.commit()
                        st["sidecar_path"] = res.sidecar_path
                        if st["plate"]:
                            self._store_plate(st, db_conn)
                    except Exception as e:  # noqa: BLE001
                        logger.error(f"Failed to cut clip for event {event_id}: {e}")

            event_row = self.get_event_by_id(db_conn, event_id) or {}
            ws_manager.broadcast_event("event.ended", event_row)
            return event_row

        return {}

    def bind_plate(
        self,
        camera_id: str,
        track_id: int,
        result: PlateResult,
        gone: bool,
        db_conn: sqlite3.Connection
    ) -> None:
        """Attach the plate of a vehicle to its events, also to those that have already ended.

        `gone` means the vehicle has left and nothing more will come, so its track id may be used again.
        """
        key = (camera_id, track_id)
        track = self._plate_tracks.pop(key, _PlateTrack()) if gone else self._plate_tracks.setdefault(key, _PlateTrack())
        track.result = result
        for st in track.events:
            if st["plate"] == result:
                continue
            st["plate"] = result
            subject = self._store_plate(st, db_conn)
            if not st["dry_run"]:
                self.alert_service.update_event_message(
                    db_conn, st["event_id"], format_rule_alert_message(**st["message_args"], subject_info=subject)
                )
            ws_manager.broadcast_event("event.updated", self.get_event_by_id(db_conn, st["event_id"]) or {})

    def _store_plate(self, st: dict[str, Any], db_conn: sqlite3.Connection) -> dict[str, Any]:
        """Write the plate of one event to the database and, when its clip exists, next to the clip."""
        result: PlateResult = st["plate"]
        crop_name = None
        if st["sidecar_path"]:
            sidecar = Path(st["sidecar_path"])
            if result.crop is not None:
                crop_name = sidecar.name.replace(".meta.json", "_plate.jpg")
                if not cv2.imwrite(str(sidecar.with_name(crop_name)), result.crop):
                    logger.error(f"Could not write the plate crop of event {st['event_id']}")
                    crop_name = None
            update_sidecar(sidecar, plate_fields(result, crop_name))

        fields = plate_fields(result, crop_name)
        row = db_conn.execute("SELECT subject_json FROM events WHERE id = ?", (st["event_id"],)).fetchone()
        if row is None:
            return fields
        subject = {**json.loads(row["subject_json"]), **fields}
        db_conn.execute(
            "UPDATE events SET subject_json = ?, plate_key = ? WHERE id = ?",
            (json.dumps(subject), result.verdict.text, st["event_id"])
        )
        db_conn.commit()
        return subject

    def get_event_by_id(self, db_conn: sqlite3.Connection, event_id: str) -> dict[str, Any] | None:
        """Fetch event by ID with parsed JSON fields, camera_name and zone_name."""
        query = """
            SELECT e.*, c.name AS camera_name, COALESCE(z.name, json_extract(e.evidence_json, '$.zone_name')) AS zone_name, k.status AS clip_status, k.pinned AS clip_pinned,
                   k.expires_at AS clip_expires_at, k.integrity AS clip_integrity,
                   k.start_ts AS clip_start_ts, k.end_ts AS clip_end_ts
            FROM events e
            LEFT JOIN cameras c ON e.camera_id = c.id
            LEFT JOIN zones z ON e.zone_id = z.id
            LEFT JOIN clips k ON e.clip_id = k.id
            WHERE e.id = ?
        """
        row = db_conn.execute(query, (event_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["subject"] = json.loads(d["subject_json"])
        except (json.JSONDecodeError, TypeError):
            d["subject"] = {}
        try:
            d["evidence"] = json.loads(d["evidence_json"]) if d["evidence_json"] else {}
        except (json.JSONDecodeError, TypeError):
            d["evidence"] = {}
        return d

    def get_events(
        self,
        db_conn: sqlite3.Connection,
        camera_id: str | None = None,
        zone_id: str | None = None,
        action_id: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        from_ts: int | None = None,
        to_ts: int | None = None,
        vehicle_id: int | None = None,
        limit: int = 50,
        plate: str | None = None,
        camera_ids: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """Query events with filters.

        `plate` is any part of a plate; case, spaces and hyphens do not matter. `camera_ids` limits the result to
        the cameras a user may see.
        """
        clauses = []
        params = []
        if camera_ids is not None:
            clauses.append(f"e.camera_id IN ({','.join('?' * len(camera_ids))})")
            params.extend(camera_ids)
        if plate and plate.strip():
            key = search_key(plate)
            if not key:
                return []
            # The key holds only A-Z0-9, so it needs no escaping in MATCH or LIKE.
            if len(key) >= _TRIGRAM_LEN:
                clauses.append("e.id IN (SELECT event_id FROM events_plate_fts WHERE plate_key MATCH ?)")
                params.append(f'"{key}"')
            else:
                clauses.append("e.plate_key LIKE ?")
                params.append(f"%{key}%")
        if camera_id:
            clauses.append("e.camera_id = ?")
            params.append(camera_id)
        if zone_id:
            clauses.append("e.zone_id = ?")
            params.append(zone_id)
        if action_id:
            clauses.append("e.action_id = ?")
            params.append(action_id)
        if severity:
            clauses.append("e.severity = ?")
            params.append(severity)
        if status:
            clauses.append("e.status = ?")
            params.append(status)
        if from_ts is not None:
            clauses.append("e.started_at >= ?")
            params.append(from_ts)
        if to_ts is not None:
            clauses.append("e.started_at <= ?")
            params.append(to_ts)
        if vehicle_id is not None:
            clauses.append("e.vehicle_id = ?")
            params.append(vehicle_id)

        where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT e.*, c.name AS camera_name, COALESCE(z.name, json_extract(e.evidence_json, '$.zone_name')) AS zone_name, k.status AS clip_status, k.pinned AS clip_pinned,
                   k.expires_at AS clip_expires_at, k.integrity AS clip_integrity,
                   k.start_ts AS clip_start_ts, k.end_ts AS clip_end_ts
            FROM events e
            LEFT JOIN cameras c ON e.camera_id = c.id
            LEFT JOIN zones z ON e.zone_id = z.id
            LEFT JOIN clips k ON e.clip_id = k.id
            {where_clause}
            ORDER BY e.started_at DESC
            LIMIT ?
        """
        params.append(limit)

        rows = db_conn.execute(query, params).fetchall()
        result = []
        for r in rows:
            item = dict(r)
            try:
                item["subject"] = json.loads(item["subject_json"])
            except (json.JSONDecodeError, TypeError):
                item["subject"] = {}
            try:
                item["evidence"] = json.loads(item["evidence_json"]) if item["evidence_json"] else {}
            except (json.JSONDecodeError, TypeError):
                item["evidence"] = {}
            result.append(item)
        return result

    def acknowledge_event(
        self,
        event_id: str,
        user_id: str,
        now_ms: int,
        db_conn: sqlite3.Connection
    ) -> dict[str, Any]:
        """Acknowledge an event (allowed for incharge, admin, owner)."""
        row = self.get_event_by_id(db_conn, event_id)
        if not row:
            raise KeyError(f"Event {event_id} not found")

        db_conn.execute(
            "UPDATE events SET status = 'acknowledged', ack_by = ?, ack_at = ? WHERE id = ?",
            (user_id, now_ms, event_id)
        )
        db_conn.commit()

        # Also acknowledge associated alert if open
        db_conn.execute(
            "UPDATE alerts SET status = 'acknowledged', ack_by = ?, ack_at = ? WHERE event_id = ? AND status = 'open'",
            (user_id, now_ms, event_id)
        )
        db_conn.commit()

        updated = self.get_event_by_id(db_conn, event_id) or {}
        ws_manager.broadcast_event("event.updated", updated)
        return updated

    def mark_false_alarm(
        self,
        event_id: str,
        user_id: str,
        reason: str,
        now_ms: int,
        role: str,
        db_conn: sqlite3.Connection
    ) -> dict[str, Any]:
        """Mark an event as a false alarm. Requires role in ('owner', 'admin') and a non-empty reason."""
        if role not in ("owner", "admin"):
            raise PermissionError("Only owner or admin can mark false alarm")

        if not reason or not reason.strip():
            raise ValueError("Reason is required to mark false alarm")

        row = self.get_event_by_id(db_conn, event_id)
        if not row:
            raise KeyError(f"Event {event_id} not found")

        db_conn.execute(
            "UPDATE events SET status = 'false_alarm', note = ?, ack_by = ?, ack_at = ? WHERE id = ?",
            (reason.strip(), user_id, now_ms, event_id)
        )
        db_conn.commit()

        # Also dismiss any linked alert
        db_conn.execute(
            "UPDATE alerts SET status = 'dismissed', dismiss_reason = ?, ack_by = ?, ack_at = ? WHERE event_id = ?",
            (f"Event marked false alarm: {reason.strip()}", user_id, now_ms, event_id)
        )
        db_conn.commit()

        updated = self.get_event_by_id(db_conn, event_id) or {}
        ws_manager.broadcast_event("event.updated", updated)
        return updated
