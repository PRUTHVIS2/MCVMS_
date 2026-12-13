"""Storage settings and the pure decisions built on them (docs/07 s5 to s7).

WHY: deleting footage cannot be undone, so "what may be deleted" is kept apart from "delete it" and is tested without
touching a disk. All functions take the time as a parameter. If too much or too little is deleted, change
`config/storage_policy.yaml`; a wrong key there stops the start-up.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS

DiskLevel = Literal["ok", "warn", "clean", "emergency"]
CleanupItem = Literal["continuous", "event_low", "event_medium", "event_critical"]


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContinuousPolicy(_Section):
    retention_hours: float = Field(12, gt=0, description="Raw recording kept for cutting clips.")
    min_keep_hours: float = Field(1, gt=0, description="Kept even when the disk is full; new clips are cut from it.")


class RetentionPolicy(_Section):
    enabled: bool = Field(True, description="False stops all automatic deletion.")
    event_low_days: float = Field(14, gt=0)
    event_medium_days: float = Field(30, gt=0)
    event_critical_days: float = Field(90, gt=0)
    metadata_days: float = Field(365, gt=0, description="Event rows, kept longer than their video.")
    keep_recorded_before: date | None = Field(None, description="Footage from before this local day is never deleted.")
    run_interval_min: float = Field(60, gt=0)


class DiskPolicy(_Section):
    check_interval_s: float = Field(60, gt=0)
    warn_percent: float = Field(80, gt=0, lt=100)
    clean_percent: float = Field(90, gt=0, lt=100)
    emergency_percent: float = Field(95, gt=0, lt=100, description="Stops raw recording and new clip videos.")
    cleanup_order: list[CleanupItem] = Field(
        default_factory=lambda: ["continuous", "event_low", "event_medium", "event_critical"]
    )
    min_clip_age_hours: float = Field(24, ge=0, description="A full disk never deletes clips younger than this.")

    @model_validator(mode="after")
    def _ascending(self) -> "DiskPolicy":
        if not self.warn_percent < self.clean_percent < self.emergency_percent:
            raise ValueError("disk: warn_percent < clean_percent < emergency_percent is required")
        return self


class IntegrityPolicy(_Section):
    enabled: bool = True
    interval_days: float = Field(7, gt=0)
    seconds_per_run: float = Field(10, gt=0, description="Reading time per check run, so recording is not disturbed.")


class BackupPolicy(_Section):
    enabled: bool = Field(False, description="Copies pinned clips to paths.backup in app.yaml.")
    retries: int = Field(3, ge=1)


class StorageSettings(_Section):
    continuous: ContinuousPolicy
    retention: RetentionPolicy
    disk: DiskPolicy
    integrity: IntegrityPolicy
    backup: BackupPolicy


def load_storage_settings() -> StorageSettings:
    """Validate the sections of storage_policy.yaml that are in use."""
    from app.config import storage_policy

    return StorageSettings.model_validate({name: getattr(storage_policy, name) for name in StorageSettings.model_fields})


@dataclass(frozen=True)
class ClipInfo:
    """What the decisions need to know about a clip."""

    id: str
    retention_class: str | None
    start_ts: int
    created_at: int
    expires_at: int | None
    size_bytes: int
    pinned: bool
    protected: bool  # by the database column or because its event is still open


def expiry(retention_class: str, created_at: int, policy: RetentionPolicy) -> int | None:
    """When a new clip expires. Unknown classes never expire, because nobody decided about them."""
    days = {
        "event_low": policy.event_low_days,
        "event_medium": policy.event_medium_days,
        "event_critical": policy.event_critical_days,
    }.get(retention_class)
    return None if days is None else created_at + int(days * DAY_MS)


def keep_before_ms(policy: RetentionPolicy, timezone: str) -> int:
    """Start of `keep_recorded_before` as epoch ms; 0 when it is not set."""
    if policy.keep_recorded_before is None:
        return 0
    return int(datetime.combine(policy.keep_recorded_before, time.min, ZoneInfo(timezone)).timestamp() * 1000)


def may_delete(clip: ClipInfo, keep_before: int) -> bool:
    """False for pinned and protected clips, kept footage, and clips made before expiry dates existed."""
    return (
        not clip.pinned and not clip.protected and clip.expires_at is not None and clip.start_ts >= keep_before
    )


def expired(clips: Iterable[ClipInfo], now_ms: int, keep_before: int) -> list[ClipInfo]:
    """Clips whose time is over, oldest first."""
    return sorted(
        (c for c in clips if may_delete(c, keep_before) and c.expires_at is not None and c.expires_at <= now_ms),
        key=lambda c: c.start_ts,
    )


def cleanup_candidates(
    clips: Iterable[ClipInfo], retention_class: str, now_ms: int, keep_before: int, policy: DiskPolicy
) -> list[ClipInfo]:
    """Clips of one class that a full disk may delete before their time, oldest first."""
    newest = now_ms - int(policy.min_clip_age_hours * HOUR_MS)
    return sorted(
        (
            c for c in clips
            if c.retention_class == retention_class and may_delete(c, keep_before) and c.created_at <= newest
        ),
        key=lambda c: c.start_ts,
    )


def disk_level(percent_used: float, policy: DiskPolicy) -> DiskLevel:
    """Map the used share of the disk to the action level."""
    if percent_used >= policy.emergency_percent:
        return "emergency"
    if percent_used >= policy.clean_percent:
        return "clean"
    return "warn" if percent_used >= policy.warn_percent else "ok"


def estimate_storage_gb(
    cameras: int, mbit_per_s: float, events_per_camera_day: float, clip_mb: float, clip_days: float,
    policy: StorageSettings,
) -> dict[str, float]:
    """Disk space needed once old files are deleted as fast as new ones arrive."""
    continuous = cameras * mbit_per_s / 8 * policy.continuous.retention_hours * 3600 / 1000
    clips = cameras * events_per_camera_day * clip_mb * clip_days / 1000
    return {"continuous_gb": round(continuous, 1), "clips_gb": round(clips, 1),
            "total_gb": round(continuous + clips, 1)}
