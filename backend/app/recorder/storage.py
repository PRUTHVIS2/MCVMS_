"""Storage care: deletes old footage, reacts to a full disk, checks clips for damage and copies pinned ones.

WHY: cameras fill any disk, and a stored clip is only evidence if it is unchanged. `app/recorder/policy.py` decides,
this module acts. Safety rules: a file is deleted only inside the clip and recording folders; pinned clips, clips of
open events and footage from before `keep_recorded_before` are never deleted; each batch is written to the audit log.
A file that cannot be deleted (for example because someone is watching it) stays and is tried again at the next run.
To stop all deletion set `retention.enabled: false` in `config/storage_policy.yaml`.
"""

import json
import logging
import os
import shutil
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.audit import log_audit
from app.core.clock import Clock
from app.recorder.clipper import Clipper, compute_sha256, parse_segment_timestamp
from app.recorder.policy import (
    DAY_MS,
    HOUR_MS,
    ClipInfo,
    DiskLevel,
    StorageSettings,
    cleanup_candidates,
    disk_level,
    expired,
    keep_before_ms,
)
from app.services.alerts import AlertService

logger = logging.getLogger(__name__)

_CLIP_COLUMNS = """
    SELECT c.id, c.retention_class, c.start_ts, c.created_at, c.expires_at, c.size_bytes, c.pinned, c.protected,
           EXISTS(SELECT 1 FROM events e WHERE e.clip_id = c.id AND e.status = 'open') AS open_event
    FROM clips c WHERE c.status != 'expired'
"""


_DISK_ALERTS = {
    "warn": ("medium", ""),
    "clean": ("medium", "; old recordings are being deleted"),
    "emergency": ("critical", "; recording and clip videos are stopped, events and alerts continue"),
}


class UnsafePathError(ValueError):
    """Raised instead of deleting something outside the footage folders."""


def safe_delete(path: Path, roots: Iterable[Path]) -> int:
    """Delete one file inside one of `roots` and return its size; a missing file counts as 0 bytes."""
    real = path.resolve()  # follows links and '..', so neither can lead outside
    if not any(root.resolve() in real.parents for root in roots):
        raise UnsafePathError(f"Refusing to delete outside the footage folders: {path}")
    try:
        size = real.stat().st_size
        real.unlink()
    except FileNotFoundError:
        return 0
    return size


@dataclass(frozen=True)
class DiskUse:
    """Used share and free space of the disk that holds the clips."""

    percent: float
    free_gb: float


class StorageCare:
    """Runs the storage jobs. Every public method can be called on its own, which the tests do."""

    def __init__(
        self,
        settings: StorageSettings,
        clipper: Clipper,
        alerts: AlertService,
        timezone: str,
        clock: Clock | None = None,
        backup_dir: Path | None = None,
        measure_disk: Callable[[], DiskUse] | None = None,
    ) -> None:
        self.settings = settings
        self.clips_dir = clipper.clips_dir
        self.continuous_dir = clipper.continuous_dir
        self.roots = (self.clips_dir, self.continuous_dir)
        self.alerts = alerts
        self.clock = clock or Clock()
        self.backup_dir = backup_dir
        self.keep_before = keep_before_ms(settings.retention, timezone)
        self.level: DiskLevel = "ok"
        self._announced: DiskLevel | None = None  # None: an alert from before the restart may be open
        self._measure = measure_disk or self._measure_disk
        self._last_retention: float | None = None

    def _measure_disk(self) -> DiskUse:
        self.clips_dir.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(self.clips_dir)
        return DiskUse(usage.used / usage.total * 100, usage.free / 1024**3)

    @property
    def emergency(self) -> bool:
        """True when nothing more may be recorded."""
        return self.level == "emergency"

    def tick(self, conn: sqlite3.Connection) -> None:
        """One round of all jobs. A job that fails is logged and does not stop the others."""
        jobs: list[tuple[str, Callable[[sqlite3.Connection], Any]]] = [("disk check", self.check_disk)]
        now = time.monotonic()
        if self._last_retention is None or now - self._last_retention >= self.settings.retention.run_interval_min * 60:
            self._last_retention = now
            jobs.insert(0, ("retention", self.run_retention))
        jobs += [("integrity check", self.verify_clips), ("backup", self.back_up_pinned)]
        for name, job in jobs:
            try:
                job(conn)
            except Exception as e:  # noqa: BLE001
                logger.error("Storage job '%s' failed: %s: %s", name, type(e).__name__, e)

    # --- retention -------------------------------------------------------------------------------------------------

    def clip_infos(self, conn: sqlite3.Connection) -> list[ClipInfo]:
        """All clips that still have files."""
        return [
            ClipInfo(
                r["id"], r["retention_class"], r["start_ts"] or r["created_at"], r["created_at"], r["expires_at"],
                r["size_bytes"] or 0, bool(r["pinned"]), bool(r["protected"] or r["open_event"]),
            )
            for r in conn.execute(_CLIP_COLUMNS)
        ]

    def run_retention(self, conn: sqlite3.Connection) -> dict[str, int]:
        """Delete expired clips, old raw recording and old event rows."""
        if not self.settings.retention.enabled:
            return {"clips": 0, "segments": 0, "events": 0}
        now = self.clock.now_ms()
        clips = self.delete_clips(conn, expired(self.clip_infos(conn), now, self.keep_before), "expired")
        hours = self.settings.continuous.retention_hours
        segments, _ = self.delete_segments(now - int(hours * HOUR_MS), "expired")
        return {"clips": clips, "segments": segments, "events": self.delete_metadata(conn, now)}

    def delete_clips(
        self, conn: sqlite3.Connection, clips: list[ClipInfo], reason: str, enough: Callable[[], bool] | None = None
    ) -> int:
        """Delete video, key frames, plate image and sidecar of each clip; the event itself stays."""
        done: list[ClipInfo] = []
        freed = 0
        for clip in clips:
            if enough is not None and enough():
                break
            row = conn.execute(f"{_CLIP_COLUMNS} AND c.id = ?", (clip.id,)).fetchone()
            if row is None or row["pinned"] or row["protected"] or row["open_event"]:
                continue  # pinned or reopened since the list was made
            path = conn.execute("SELECT path FROM clips WHERE id = ?", (clip.id,)).fetchone()["path"]
            try:
                if path:
                    video = Path(path)
                    # The video goes first: if it is in use, the clip stays complete.
                    files = [video, *video.parent.glob(f"{video.stem}_*.jpg"), video.with_name(f"{video.stem}.meta.json")]
                    freed += sum(safe_delete(f, self.roots) for f in files)
            except UnsafePathError as e:
                logger.error("Clip %s: %s", clip.id, e)
                continue
            except OSError as e:
                logger.warning("Clip %s could not be deleted now (%s); next try at the next run", clip.id, e)
                continue
            conn.execute(
                "UPDATE clips SET status='expired', path=NULL, sidecar_path=NULL, size_bytes=0, integrity=NULL "
                "WHERE id = ?", (clip.id,)
            )
            conn.execute(
                "UPDATE events SET subject_json = json_set(subject_json, '$.plate_crop', NULL) "
                "WHERE clip_id = ? AND json_extract(subject_json, '$.plate_crop') IS NOT NULL", (clip.id,)
            )
            done.append(clip)
        if done:
            log_audit(None, "delete_clips", "clips", {
                "reason": reason, "count": len(done), "freed_mb": round(freed / 1e6, 1),
                "by_class": dict(Counter(c.retention_class for c in done)), "clip_ids": [c.id for c in done],
            })
            logger.info("Deleted %d clips (%s), %.1f MB", len(done), reason, freed / 1e6)
        return len(done)

    def delete_segments(
        self, older_than_ms: int, reason: str, enough: Callable[[], bool] | None = None
    ) -> tuple[int, int]:
        """Delete raw recording that started before the given time. Returns the number of files and bytes."""
        old: list[tuple[int, Path]] = []
        for folder in self.continuous_dir.glob("*/"):
            # The newest file of a camera may still be written.
            for f in sorted(folder.glob("*.mkv"))[:-1]:
                start = parse_segment_timestamp(f.name)
                if start is not None and self.keep_before <= start < older_than_ms:
                    old.append((start, f))
        count = freed = 0
        for _, f in sorted(old):
            if enough is not None and enough():
                break
            try:
                freed += safe_delete(f, self.roots)
                count += 1
            except (UnsafePathError, OSError) as e:
                logger.warning("Recording %s was not deleted: %s", f.name, e)
        if count:
            log_audit(None, "delete_recordings", "continuous",
                      {"reason": reason, "count": count, "freed_mb": round(freed / 1e6, 1)})
        return count, freed

    def delete_metadata(self, conn: sqlite3.Connection, now_ms: int) -> int:
        """Delete event rows past `metadata_days` that are handled and have no clip left."""
        limit = now_ms - int(self.settings.retention.metadata_days * DAY_MS)
        rows = conn.execute(
            "SELECT e.id, e.clip_id FROM events e LEFT JOIN clips c ON c.id = e.clip_id "
            "WHERE e.started_at < ? AND e.started_at >= ? AND e.status != 'open' "
            "AND (c.id IS NULL OR c.status = 'expired')", (limit, self.keep_before),
        ).fetchall()
        if not rows:
            return 0
        conn.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                conn.execute("DELETE FROM alerts WHERE event_id = ?", (r["id"],))
                conn.execute("DELETE FROM events WHERE id = ?", (r["id"],))
                conn.execute("DELETE FROM clips WHERE id = ?", (r["clip_id"],))
            conn.execute("COMMIT")
        except sqlite3.Error:
            conn.execute("ROLLBACK")
            raise
        log_audit(None, "delete_events", "events", {"reason": "expired", "count": len(rows)})
        return len(rows)

    # --- disk ------------------------------------------------------------------------------------------------------

    def check_disk(self, conn: sqlite3.Connection) -> DiskLevel:
        """Measure the disk, free space when it is too full, and raise one alert per level."""
        policy = self.settings.disk
        self.level = disk_level(self._measure().percent, policy)
        if self.level in ("clean", "emergency") and self.settings.retention.enabled:
            self._clean(conn)
            self.level = disk_level(self._measure().percent, policy)
        if self.level != self._announced:
            if self.level == "ok":
                self.alerts.clear_disk_low(conn)
            else:
                severity, note = _DISK_ALERTS[self.level]
                self.alerts.raise_disk_low(self._measure().free_gb, self.clock.now_ms(), conn, severity, note)
            self._announced = self.level
        return self.level

    def _clean(self, conn: sqlite3.Connection) -> None:
        policy = self.settings.disk
        now = self.clock.now_ms()

        def enough() -> bool:
            return self._measure().percent < policy.clean_percent

        for item in policy.cleanup_order:
            if enough():
                return
            if item == "continuous":
                keep = int(self.settings.continuous.min_keep_hours * HOUR_MS)
                self.delete_segments(now - keep, "disk full", enough)
            else:
                candidates = cleanup_candidates(self.clip_infos(conn), item, now, self.keep_before, policy)
                self.delete_clips(conn, candidates, "disk full", enough)

    # --- integrity and backup ---------------------------------------------------------------------------------------

    def verify_clips(self, conn: sqlite3.Connection) -> dict[str, int]:
        """Compare clips with their stored SHA-256, the longest unchecked first, for a few seconds per call."""
        policy = self.settings.integrity
        found: Counter[str] = Counter()
        if not policy.enabled:
            return found
        stop = time.monotonic() + policy.seconds_per_run
        due = conn.execute(
            "SELECT id FROM clips WHERE status IN ('ready','incomplete') AND sha256 != '' "
            "AND (verified_at IS NULL OR verified_at < ?) ORDER BY verified_at, created_at",
            (self.clock.now_ms() - int(policy.interval_days * DAY_MS),),
        ).fetchall()
        for r in due:
            if time.monotonic() >= stop:
                break
            result = self._verify(conn, r["id"])
            if result is None:
                continue
            found[result] += 1
            before = conn.execute("SELECT integrity FROM clips WHERE id = ?", (r["id"],)).fetchone()["integrity"]
            conn.execute("UPDATE clips SET integrity = ?, verified_at = ? WHERE id = ?",
                         (result, self.clock.now_ms(), r["id"]))
            if result != "ok" and result != before:
                logger.error("Clip %s is %s", r["id"], result)
                self.alerts.raise_clip_damaged(r["id"], result, self.clock.now_ms(), conn)
        return found

    @staticmethod
    def _verify(conn: sqlite3.Connection, clip_id: str) -> str | None:
        """'ok', 'corrupt' or 'missing'; None when the clip was replaced while it was read."""
        query = "SELECT path, sha256, status FROM clips WHERE id = ?"
        row = conn.execute(query, (clip_id,)).fetchone()
        if row is None or not row["path"]:
            return None
        try:
            actual = compute_sha256(Path(row["path"]))
        except FileNotFoundError:
            actual = None
        # A repair or the retention job may have changed the clip in the meantime.
        again = conn.execute(query, (clip_id,)).fetchone()
        if again is None or tuple(again) != tuple(row):
            return None
        if actual is None:
            return "missing"
        return "ok" if actual == row["sha256"] else "corrupt"

    def back_up_pinned(self, conn: sqlite3.Connection) -> int:
        """Copy pinned clips that are not in the backup yet. A copy counts only if its SHA-256 matches."""
        if not self.settings.backup.enabled:
            return 0
        if self.backup_dir is None:
            raise ValueError("backup.enabled is true but paths.backup is not set in app.yaml")
        rows = conn.execute(
            "SELECT id, path, sidecar_path, sha256 FROM clips WHERE pinned = 1 AND backed_up_at IS NULL "
            "AND status = 'ready' AND path IS NOT NULL"
        ).fetchall()
        done = 0
        for r in rows:
            if self._copy_verified(Path(r["path"]), r["sha256"]):
                if r["sidecar_path"] and Path(r["sidecar_path"]).exists():
                    shutil.copy2(r["sidecar_path"], self.backup_dir / Path(r["sidecar_path"]).name)
                conn.execute("UPDATE clips SET backed_up_at = ? WHERE id = ?", (self.clock.now_ms(), r["id"]))
                done += 1
            else:
                logger.error("Clip %s could not be copied to the backup folder", r["id"])
        if done:
            log_audit(None, "backup_clips", "clips", {"count": done})
        return done

    def _copy_verified(self, source: Path, sha256: str) -> bool:
        assert self.backup_dir is not None
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        target = self.backup_dir / source.name
        part = target.with_suffix(".part")
        for _ in range(self.settings.backup.retries):
            try:
                shutil.copy2(source, part)
                if compute_sha256(part) == sha256:
                    os.replace(part, target)
                    return True
            except OSError as e:
                logger.warning("Backup of %s failed: %s", source.name, e)
        part.unlink(missing_ok=True)
        return False

    # --- status ----------------------------------------------------------------------------------------------------

    def status(self, conn: sqlite3.Connection) -> dict[str, Any]:
        """Numbers for the System page."""
        now = self.clock.now_ms()
        clips = self.clip_infos(conn)
        due = [c for c in clips if c.expires_at is not None and c.expires_at <= now and not c.pinned]
        damaged = conn.execute("SELECT COUNT(*) FROM clips WHERE integrity IN ('corrupt','missing')").fetchone()[0]
        last = conn.execute(
            "SELECT ts, action, detail_json FROM audit_log WHERE action IN ('delete_clips','delete_recordings') "
            "ORDER BY ts DESC LIMIT 1"
        ).fetchone()
        return {
            "level": self.level, "automatic_deletion": self.settings.retention.enabled,
            "clips": len(clips), "clips_gb": round(sum(c.size_bytes for c in clips) / 1e9, 2),
            "pinned": sum(c.pinned for c in clips),
            "kept_without_expiry": sum(c.expires_at is None for c in clips),
            "waiting_for_acknowledge": sum(c.protected for c in due),
            "damaged": damaged,
            "last_deletion": None if last is None else {
                "ts": last["ts"], "what": last["action"],
                **{k: v for k, v in json.loads(last["detail_json"] or "{}").items() if k in ("reason", "count", "freed_mb")},
            },
        }
