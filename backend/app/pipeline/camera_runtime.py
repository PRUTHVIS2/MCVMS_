"""Supervised per-camera runtime pipeline.

docs/04_ZONES_AND_RULES.md, docs/02_ARCHITECTURE.md:
Wires together FrameSource, Analyzer, RuleEngine, AttributeStore, and EventService.
Supports hot-reload of compiled rules and zones without pipeline interruption.
"""

import json
import logging
import sqlite3
import threading
import time
from collections import deque
from pathlib import Path

from app.api.ws import manager as ws_manager
from app.attributes.store import AttributeStore
from app.attributes.vehicle_attrs import CategorySettings, CategoryVote
from app.config import config
from app.core.clock import Clock
from app.core.db import get_connection
from app.core.geometry import point_in_polygon
from app.core.types import TrackedFrame
from app.pipeline.analyzer import Analyzer
from app.plates.eligibility import build_regions
from app.plates.worker import PlateResult, PlateSession, PlateWorker
from app.recorder.clipper import Clipper
from app.rules.engine import CompiledRule, CompiledZone, Decision, RuleEngine, RulesConfig
from app.rules.models import RegisteredActionSpec
from app.services.events import EventService
from app.services.exemptions import is_calendar_exempt
from app.vision.crops import crop_full_res

logger = logging.getLogger(__name__)

active_runtimes: dict[str, "CameraRuntime"] = {}

FPS_WINDOW = 100  # analysed frames used for the speed shown on the System page


def register_runtime(runtime: "CameraRuntime") -> None:
    """Register an active camera runtime for hot-reloading."""
    active_runtimes[runtime.camera_id] = runtime


def unregister_runtime(camera_id: str) -> None:
    """Unregister a stopped camera runtime."""
    active_runtimes.pop(camera_id, None)


def get_runtime(camera_id: str) -> "CameraRuntime | None":
    """Get active camera runtime if registered."""
    return active_runtimes.get(camera_id)


def reload_camera_rules(camera_id: str, db_conn: sqlite3.Connection | None = None) -> bool:
    """Hot-reload rules for an active camera runtime if running."""
    rt = active_runtimes.get(camera_id)
    if rt is not None:
        rt.reload_from_db(db_conn)
        return True
    return False


def load_rules_for_camera(
    camera_id: str,
    db_conn: sqlite3.Connection
) -> tuple[list[CompiledRule], dict[str, CompiledZone]]:
    """Load active compiled rules and zones for a given camera from SQLite."""
    # 1. Load zones
    zones_rows = db_conn.execute(
        "SELECT id, name, kind, shape, points_json, direction, is_read_area FROM zones WHERE camera_id = ?",
        (camera_id,)
    ).fetchall()

    compiled_zones: dict[str, CompiledZone] = {}
    for r in zones_rows:
        try:
            points_raw = json.loads(r["points_json"])
            pts = [(float(p[0]), float(p[1])) for p in points_raw]
        except (json.JSONDecodeError, TypeError, ValueError):
            pts = []
        cz = CompiledZone(
            id=r["id"],
            name=r["name"],
            kind=r["kind"],
            shape=r["shape"],
            points=pts,
            direction=r["direction"],
            is_read_area=bool(r["is_read_area"])
        )
        compiled_zones[cz.id] = cz

    # 2. Load armed registered actions on special zones
    actions_rows = db_conn.execute(
        """
        SELECT a.id, a.zone_id, a.name, a.spec_json
        FROM registered_actions a
        JOIN zones z ON a.zone_id = z.id
        WHERE z.camera_id = ? AND a.enabled = 1 AND z.kind = 'special'
        """,
        (camera_id,)
    ).fetchall()

    compiled_rules: list[CompiledRule] = []
    for r in actions_rows:
        try:
            spec = RegisteredActionSpec.model_validate_json(r["spec_json"])
            cr = CompiledRule(
                id=r["id"],
                zone_id=r["zone_id"],
                spec=spec
            )
            compiled_rules.append(cr)
        except Exception as e:  # noqa: BLE001
            logger.error(f"Error compiling registered action {r['id']}: {e}")

    return compiled_rules, compiled_zones


class CameraRuntime:
    """Supervised execution pipeline for a single camera."""

    def __init__(
        self,
        camera_id: str,
        analyzer: Analyzer,
        event_service: EventService,
        rules: list[CompiledRule] | None = None,
        zones: dict[str, CompiledZone] | None = None,
        attr_store: AttributeStore | None = None,
        clipper: Clipper | None = None,
        clock: Clock | None = None,
        camera_name: str | None = None,
        source_file: Path | None = None,
        rules_config: RulesConfig | None = None,
        plate_worker: PlateWorker | None = None
    ):
        self.camera_id = camera_id
        self.camera_name = camera_name or camera_id
        self.analyzer = analyzer
        self.event_service = event_service
        self.attr_store = attr_store or AttributeStore()
        self.clipper = clipper
        self.clock = clock or Clock()
        self.source_file = source_file
        self.rules_config = rules_config or RulesConfig()

        self._lock = threading.Lock()
        self.rules = rules or []
        self.zones = zones or {}
        self.engine = RuleEngine(rules=self.rules, zones=self.zones, cfg=self.rules_config)

        # Ends of events whose rule was changed. Only on_tracked_frame and stop write events, so they pick these up.
        self._ended_by_reload: list[Decision] = []

        self.last_frame_ts: int = 0
        self.last_track_broadcast_ms: int = 0
        track_hz = float(config.analysis.get("track_broadcast_hz", 25))
        self.broadcast_interval_ms = (1000.0 / track_hz) if track_hz > 0 else 40.0
        self.processed_frames: int = 0
        self._frame_times: deque[float] = deque(maxlen=FPS_WINDOW)
        self._category_cfg = CategorySettings.model_validate(config.vehicles)
        self._category_votes: dict[int, CategoryVote] = {}
        self.is_running: bool = False

        # Subscribe to analyzer
        self.analyzer.subscribe(self.on_tracked_frame)

        # Plates: crops are taken on their own subscriber thread, because on_tracked_frame can be busy for seconds
        # cutting a clip, often exactly while the vehicle is best visible. Results come back through
        # _plate_results and are applied at the start of on_tracked_frame, so events have a single writer.
        self.plate_worker = plate_worker
        self._plate_sessions: dict[int, PlateSession] = {}
        self._plate_sessions_lock = threading.Lock()
        self._plate_results: dict[PlateSession, tuple[PlateResult, bool]] = {}
        self._plate_results_lock = threading.Lock()
        self._stopping = False
        if plate_worker is not None:
            self.analyzer.subscribe(self.on_plate_frame)

    def reload_rules(self, rules: list[CompiledRule], zones: dict[str, CompiledZone]) -> None:
        """Thread-safe hot reload of rules and zones."""
        with self._lock:
            self.rules = rules
            self.zones = zones
            engine = RuleEngine(rules=rules, zones=zones, cfg=self.rules_config)
            self._ended_by_reload += engine.take_over(self.engine, self.last_frame_ts or self.clock.now_ms())
            self.engine = engine
            logger.info(
                f"CameraRuntime({self.camera_id}) hot-reloaded: {len(rules)} rules, {len(zones)} zones"
            )

    def reload_from_db(self, db_conn: sqlite3.Connection | None = None) -> None:
        """Reload active rules and zones from the database."""
        conn = db_conn or get_connection()
        rules, zones = load_rules_for_camera(self.camera_id, conn)
        self.reload_rules(rules, zones)

    def on_plate_frame(self, frame: TrackedFrame) -> None:
        """Queue plate crops of eligible vehicles and finish vehicles that have left."""
        worker = self.plate_worker
        if worker is None:
            return
        cfg = worker.cfg
        with self._lock:
            rules, zones = self.rules, self.zones
        conn = get_connection()
        regions = build_regions(
            rules, zones, frame.frame_size, frame.ts_ms,
            lambda calendar_id, ts: is_calendar_exempt(self.camera_id, calendar_id, ts, conn)
        )

        to_finish: list[PlateSession] = []
        with self._plate_sessions_lock:
            if self._stopping:
                return
            for obj in frame.objects:
                if obj.cls == "person":
                    continue
                session = self._plate_sessions.get(obj.track_id)
                if session is None:
                    session = PlateSession(self.camera_id, obj.track_id, self._on_plate)
                    self._plate_sessions[obj.track_id] = session
                session.last_seen_ms = frame.ts_ms
                last = session.last_attempt_ms
                if (
                    frame.image is None
                    or not worker.available
                    or session.finished
                    or obj.xyxy[3] - obj.xyxy[1] < cfg.min_vehicle_px
                    or (last is not None and frame.ts_ms - last < cfg.min_attempt_interval_s * 1000)
                    or not regions.allow(obj, cfg.line_near_diag)
                ):
                    continue
                vehicle = crop_full_res(frame.image, obj.xyxy, cfg.vehicle_crop_pad_frac)
                if vehicle.size:
                    worker.submit(session, vehicle, frame.ts_ms)
                if session.attempts >= cfg.max_attempts_per_track:
                    to_finish.append(session)

            for track_id, session in list(self._plate_sessions.items()):
                if frame.ts_ms - session.last_seen_ms > cfg.track_lost_s * 1000:
                    del self._plate_sessions[track_id]
                    session.lost = True
                    to_finish.append(session)
        for session in to_finish:
            worker.finish(session)

    def analysis_fps(self) -> float:
        """Analysed frames per second over the last frames; 0 when the camera delivers nothing."""
        times = list(self._frame_times)
        if len(times) < 2:
            return 0.0
        # Counting up to now lets the value fall when frames stop coming.
        return (len(times) - 1) / max(time.monotonic() - times[0], 1e-6)

    def _update_categories(self, frame: TrackedFrame) -> None:
        """Vote on the category of each vehicle and publish `category` and `heavy` (lock held)."""
        for obj in frame.objects:
            if obj.cls == "person":
                continue
            vote = self._category_votes.setdefault(obj.track_id, CategoryVote())
            vote.add(obj.cls, frame.ts_ms)
            result = vote.result(self._category_cfg)
            if result is None:
                # Also when the majority was lost again: the rule must not go on with an old answer.
                for name in ("category", "heavy"):
                    if self.attr_store.is_known(obj.track_id, name):
                        self.attr_store.set_attr(obj.track_id, "vehicle", name, None, 0.0, "unknown", frame.ts_ms)
                continue
            category, share = result
            for name, value in (("category", category), ("heavy", category in config.heavy_categories)):
                self.attr_store.set_attr(obj.track_id, "vehicle", name, value, share, "known", frame.ts_ms)
        for track_id, vote in list(self._category_votes.items()):
            if frame.ts_ms - vote.last_seen_ms > self._category_cfg.track_lost_s * 1000:
                del self._category_votes[track_id]
                if track_id not in self._plate_sessions:  # otherwise _apply_plates removes it after the last read
                    self.attr_store.remove_track(track_id)

    def _on_plate(self, session: PlateSession, result: PlateResult, final: bool) -> None:
        """Called by the plate worker; only stores the newest result of the vehicle."""
        with self._plate_results_lock:
            self._plate_results[session] = (result, final)

    def _apply_plates(self, conn: sqlite3.Connection, now_ms: int) -> set[PlateSession]:
        """Write new plate results to the attribute store and the events. Returns the finished vehicles."""
        with self._plate_results_lock:
            results, self._plate_results = self._plate_results, {}
        for session, (result, final) in results.items():
            gone = final and session.lost
            verdict = result.verdict
            with self._lock:
                if gone:
                    self.attr_store.remove_track(session.track_id)
                else:
                    # A flagged plate keeps its text but stays 'unknown', so rule conditions never match it.
                    self.attr_store.set_attr(
                        session.track_id, "vehicle", "plate", verdict.text, verdict.conf,
                        "known" if verdict.status == "ok" else "unknown", now_ms
                    )
            try:
                self.event_service.bind_plate(self.camera_id, session.track_id, result, gone, conn)
            except (sqlite3.Error, OSError) as e:
                logger.error(f"Could not store plate for camera {self.camera_id} track {session.track_id}: {e}")
        return {s for s, (_, final) in results.items() if final}

    def _finish_plates(self, conn: sqlite3.Connection, now_ms: int) -> None:
        """On stop: finish all vehicles and wait a short time for outstanding reads."""
        worker = self.plate_worker
        if worker is None:
            return
        with self._plate_sessions_lock:
            waiting = set(self._plate_sessions.values())
            self._plate_sessions.clear()
        for session in waiting:
            session.lost = True
            worker.finish(session)
        deadline = time.monotonic() + worker.cfg.finalize_wait_s
        while True:
            waiting -= self._apply_plates(conn, now_ms)
            if not waiting or time.monotonic() >= deadline:
                return
            time.sleep(0.05)

    def on_tracked_frame(self, frame: TrackedFrame) -> None:
        """Callback invoked on every TrackedFrame emitted by Analyzer."""
        self.last_frame_ts = frame.ts_ms
        self.processed_frames += 1
        self._frame_times.append(time.monotonic())
        now_ms = frame.ts_ms

        conn = get_connection()
        self._apply_plates(conn, now_ms)

        def exempt_callback(action_id: str, ts: int) -> bool:
            return is_calendar_exempt(self.camera_id, action_id, ts, conn)

        with self._lock:
            self._update_categories(frame)
            attrs = self.attr_store.all_attrs()
            decisions, self._ended_by_reload = self._ended_by_reload, []
            decisions += self.engine.step(
                frame=frame,
                attrs=attrs,
                now_ms=now_ms,
                exempt=exempt_callback
            )
            # Find rule specs for decisions
            rules_by_id = {r.id: r.spec for r in self.rules}

        for dec in decisions:
            spec = rules_by_id.get(dec.rule_id)
            try:
                self.event_service.handle_decision(
                    decision=dec,
                    camera_id=self.camera_id,
                    db_conn=conn,
                    camera_name=self.camera_name,
                    rule_spec=spec,
                    source_file=self.source_file,
                    now_ms=now_ms
                )
            except Exception as e:  # noqa: BLE001
                logger.error(f"Error handling decision for camera {self.camera_id}: {e}")

        # Broadcast live tracks for UI overlay canvas (configured in config/app.yaml, default 25 Hz)
        if (now_ms - self.last_track_broadcast_ms) >= self.broadcast_interval_ms:
            self.last_track_broadcast_ms = now_ms
            w, h = frame.frame_size
            tracks_payload = []
            for obj in frame.objects:
                obj_attrs = attrs.get(obj.track_id)
                attr_dict = {}
                if obj_attrs:
                    for k, v in obj_attrs.attrs.items():
                        attr_dict[k] = {"value": v.value, "conf": v.conf, "state": v.state}

                in_zones = []
                for zid, cz in self.zones.items():
                    if cz.shape == "polygon":
                        zone_pts = [(p[0] * w, p[1] * h) for p in cz.points]
                        if point_in_polygon(obj.foot_point, zone_pts):
                            in_zones.append(zid)

                tracks_payload.append({
                    "id": obj.track_id,
                    "class": obj.cls,
                    "conf": round(float(obj.conf), 3),
                    "bbox": [round(float(c), 1) for c in obj.xyxy],
                    "foot_point": [round(float(c), 1) for c in obj.foot_point],
                    "attributes": attr_dict,
                    "in_zones": in_zones,
                })

            ws_manager.broadcast_tracks_sync(self.camera_id, {
                "type": "tracks",
                "camera_id": self.camera_id,
                "ts_ms": now_ms,
                "frame_ts_ms": frame.ts_ms,
                "lag_ms": max(0, self.clock.now_ms() - frame.ts_ms),
                "frame_size": [w, h],
                "tracks": tracks_payload,
            })

    def start(self) -> None:
        """Start the camera runtime pipeline."""
        self.is_running = True
        self.analyzer.start()
        logger.info(f"CameraRuntime({self.camera_id}) started.")

    def stop(self) -> None:
        """Gracefully stop runtime and flush open events."""
        self.is_running = False
        with self._plate_sessions_lock:
            self._stopping = True
        self.analyzer.stop()

        # Flush open events from engine
        now_ms = self.last_frame_ts or self.clock.now_ms()
        conn = get_connection()

        with self._lock:
            flush_decisions, self._ended_by_reload = self._ended_by_reload, []
            flush_decisions += self.engine.flush(now_ms)
            rules_by_id = {r.id: r.spec for r in self.rules}

        for dec in flush_decisions:
            spec = rules_by_id.get(dec.rule_id)
            try:
                self.event_service.handle_decision(
                    decision=dec,
                    camera_id=self.camera_id,
                    db_conn=conn,
                    camera_name=self.camera_name,
                    rule_spec=spec,
                    source_file=self.source_file,
                    now_ms=now_ms
                )
            except Exception as e:  # noqa: BLE001
                logger.error(f"Error flushing decision for camera {self.camera_id}: {e}")
        self._finish_plates(conn, now_ms)

        logger.info(f"CameraRuntime({self.camera_id}) stopped.")
