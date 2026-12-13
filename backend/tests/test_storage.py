"""Step 15: retention, disk levels, file check, backup and the plate read rate (docs/07 s5 to s7, docs/09 s2)."""

import json
from datetime import date
from pathlib import Path

import pytest

from app.core.clock import SimulatedClock
from app.core.db import get_connection
from app.plates.read_rate import plate_read_rate, rate
from app.recorder.clipper import Clipper, compute_sha256
from app.recorder.policy import (
    DAY_MS,
    HOUR_MS,
    BackupPolicy,
    ClipInfo,
    DiskPolicy,
    RetentionPolicy,
    cleanup_candidates,
    disk_level,
    estimate_storage_gb,
    expired,
    expiry,
    keep_before_ms,
    load_storage_settings,
)
from app.recorder.storage import DiskUse, StorageCare, UnsafePathError, safe_delete
from app.services.alerts import AlertService

NOW = 1_800_000_000_000  # 2027-01-15


def settings(**changes):
    """Shipped settings without the date that protects the real evaluation footage."""
    base = load_storage_settings()
    retention = base.retention.model_copy(update={"keep_recorded_before": None})
    return base.model_copy(update={"retention": retention, **changes})


class Rig:
    """Storage care on temporary folders with a disk that fills and empties with the files in them."""

    def __init__(self, tmp_path: Path, capacity: int = 10_000, other: int = 0, **changes) -> None:
        self.conn = get_connection()
        self.conn.execute("INSERT INTO cameras (id,name,rtsp_url_enc,created_at) VALUES ('cam','Gate','x',0)")
        self.clock = SimulatedClock(NOW)
        self.root, self.capacity, self.other = tmp_path, capacity, other
        self.clipper = Clipper(str(tmp_path / "clips"), str(tmp_path / "continuous"), clock=self.clock)
        self.care = StorageCare(settings(**changes), self.clipper, AlertService(), "Asia/Kolkata", self.clock,
                                tmp_path / "backup", self.disk)

    def disk(self) -> DiskUse:
        used = self.other + sum(f.stat().st_size for f in self.root.rglob("*") if f.suffix in (".mp4", ".mkv"))
        return DiskUse(used / self.capacity * 100, (self.capacity - used) / 1e9)

    def clip(self, name: str, cls: str = "event_low", age_days: float = 100, size: int = 100, event: str | None = None,
             expires: bool = True, **columns) -> Path:
        created = NOW - int(age_days * DAY_MS)
        folder = self.clipper.clips_dir / "2027" / "cam"
        folder.mkdir(parents=True, exist_ok=True)
        video = folder / f"{name}.mp4"
        video.write_bytes(name[0].encode() * size)
        for extra in ("_key_first.jpg", "_plate.jpg", ".meta.json"):
            (folder / f"{name}{extra}").write_text("{}")
        row = {
            "id": name, "kind": "event", "camera_id": "cam", "path": str(video),
            "sidecar_path": str(folder / f"{name}.meta.json"), "start_ts": created, "end_ts": created, "status": "ready",
            "size_bytes": size, "sha256": compute_sha256(video), "retention_class": cls, "created_at": created,
            "expires_at": expiry(cls, created, self.care.settings.retention) if expires else None, **columns,
        }
        self.conn.execute(f"INSERT INTO clips ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        if event:
            self.conn.execute(
                "INSERT INTO events (id,camera_id,severity,kind,status,started_at,subject_json,clip_id) "
                "VALUES (?,'cam','low','presence',?,?,?,?)",
                (f"ev-{name}", event, created, json.dumps({"cls": "car", "plate_crop": f"{name}_plate.jpg"}), name),
            )
        return video

    def segment(self, age_hours: float, size: int = 100) -> Path:
        from datetime import UTC, datetime
        folder = self.clipper.continuous_dir / "cam"
        folder.mkdir(parents=True, exist_ok=True)
        start = datetime.fromtimestamp((NOW - age_hours * HOUR_MS) / 1000, UTC)
        f = folder / f"{start:%Y%m%d_%H%M%S}.mkv"
        f.write_bytes(b"x" * size)
        return f

    def status(self, clip_id: str) -> str:
        return self.conn.execute("SELECT status FROM clips WHERE id = ?", (clip_id,)).fetchone()["status"]

    def audits(self, action: str) -> list[dict]:
        rows = self.conn.execute("SELECT detail_json FROM audit_log WHERE action = ?", (action,))
        return [json.loads(r["detail_json"]) for r in rows]


def info(name: str, cls: str = "event_low", start: int = NOW, expires: int | None = NOW, **flags) -> ClipInfo:
    return ClipInfo(name, cls, start, start, expires, 1, flags.get("pinned", False), flags.get("protected", False))


# --- decisions (pure) -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("cls", "days"), [("event_low", 14), ("event_medium", 30), ("event_critical", 90)])
def test_each_class_expires_after_its_own_time(cls, days):
    assert expiry(cls, NOW, RetentionPolicy()) == NOW + days * DAY_MS


def test_unknown_class_never_expires():
    assert expiry("pinned", NOW, RetentionPolicy()) is None


def test_expired_keeps_pinned_protected_undated_and_old_footage():
    clips = [info("gone"), info("later", expires=NOW + 1), info("pinned", pinned=True),
             info("protected", protected=True), info("undated", expires=None), info("dataset", start=NOW - 5)]
    assert [c.id for c in expired(clips, NOW, keep_before=NOW - 4)] == ["gone"]


def test_cleanup_takes_only_the_class_and_not_fresh_clips():
    old = NOW - 25 * HOUR_MS
    clips = [info("b", start=old + 1, expires=NOW + DAY_MS), info("a", start=old, expires=NOW + DAY_MS),
             info("fresh", expires=NOW + DAY_MS), info("other", "event_critical", start=old),
             info("pinned", start=old, pinned=True)]
    assert [c.id for c in cleanup_candidates(clips, "event_low", NOW, 0, DiskPolicy())] == ["a", "b"]


@pytest.mark.parametrize(("percent", "level"), [(79.9, "ok"), (80, "warn"), (90, "clean"), (95, "emergency")])
def test_disk_levels(percent, level):
    assert disk_level(percent, DiskPolicy()) == level


def test_disk_limits_must_rise():
    with pytest.raises(ValueError, match="warn_percent"):
        DiskPolicy(warn_percent=95, clean_percent=90)


def test_protected_day_starts_at_local_midnight():
    policy = RetentionPolicy(keep_recorded_before=date(2026, 12, 14))
    assert keep_before_ms(policy, "Asia/Kolkata") == keep_before_ms(policy, "UTC") - int(5.5 * HOUR_MS)


def test_shipped_settings_protect_the_labelled_footage():
    """The labelled plate clips were recorded up to 2026-12-13; deleting them would destroy the evaluation data."""
    assert load_storage_settings().retention.keep_recorded_before >= date(2026, 12, 14)


def test_storage_estimate():
    result = estimate_storage_gb(2, 8, 10, 50, 30, settings())
    assert result == {"continuous_gb": 86.4, "clips_gb": 30.0, "total_gb": 116.4}


# --- deleting -------------------------------------------------------------------------------------------------------

def test_deleter_refuses_paths_outside(tmp_path):
    root = tmp_path / "clips"
    root.mkdir()
    outside = tmp_path / "keep.txt"
    outside.write_text("x")
    for path in (outside, root / ".." / "keep.txt", root):
        with pytest.raises(UnsafePathError):
            safe_delete(path, [root])
    assert outside.exists() and root.exists()
    assert safe_delete(root / "missing.mp4", [root]) == 0


def test_clip_row_pointing_outside_is_not_deleted(tmp_path):
    rig = Rig(tmp_path)
    outside = tmp_path / "private.mp4"
    outside.write_bytes(b"x")
    rig.clip("a", path=str(outside))
    assert rig.care.run_retention(rig.conn)["clips"] == 0
    assert outside.exists() and rig.status("a") == "ready"


def test_retention_deletes_all_files_of_expired_clips_only(tmp_path):
    rig = Rig(tmp_path)
    gone = rig.clip("gone", event="acknowledged")
    kept = [rig.clip("new", age_days=1), rig.clip("pin", pinned=1), rig.clip("open", event="open"),
            rig.clip("flag", protected=1), rig.clip("undated", expires=False)]
    assert rig.care.run_retention(rig.conn)["clips"] == 1
    assert not list(gone.parent.glob("gone*"))
    assert all(v.exists() for v in kept)
    assert rig.status("gone") == "expired"
    event = rig.conn.execute("SELECT * FROM events WHERE id = 'ev-gone'").fetchone()
    assert json.loads(event["subject_json"]) == {"cls": "car", "plate_crop": None}
    audit = rig.audits("delete_clips")
    assert len(audit) == 1 and audit[0]["clip_ids"] == ["gone"] and audit[0]["by_class"] == {"event_low": 1}


def test_clip_pinned_after_the_list_was_made_is_kept(tmp_path):
    rig = Rig(tmp_path)
    video = rig.clip("a")
    due = expired(rig.care.clip_infos(rig.conn), NOW, 0)
    rig.conn.execute("UPDATE clips SET pinned = 1")
    assert rig.care.delete_clips(rig.conn, due, "expired") == 0
    assert video.exists()


def test_footage_from_before_the_protected_day_is_kept_even_when_the_disk_is_full(tmp_path):
    retention = RetentionPolicy(keep_recorded_before=date(2027, 1, 14))
    rig = Rig(tmp_path, capacity=100, retention=retention)
    files = [rig.clip("a", event="acknowledged"), rig.segment(100), rig.segment(1)]
    rig.care.run_retention(rig.conn)
    rig.care.check_disk(rig.conn)
    assert rig.care.level == "emergency" and all(f.exists() for f in files)


def test_old_recording_is_deleted_but_never_the_newest_file(tmp_path):
    rig = Rig(tmp_path)
    old, recent = rig.segment(13), rig.segment(11)
    assert rig.care.run_retention(rig.conn)["segments"] == 1
    assert not old.exists() and recent.exists()
    recent.unlink()
    last = rig.segment(20)
    rig.care.run_retention(rig.conn)
    assert last.exists()


def test_switch_stops_all_deletion(tmp_path):
    rig = Rig(tmp_path, capacity=100, retention=RetentionPolicy(enabled=False))
    files = [rig.clip("a"), rig.segment(100), rig.segment(1)]
    rig.care.tick(rig.conn)
    assert all(f.exists() for f in files)


def test_event_rows_go_after_metadata_days_and_open_ones_stay(tmp_path):
    rig = Rig(tmp_path)
    rig.clip("old", age_days=400, event="acknowledged")
    rig.clip("open", age_days=400, event="open")
    rig.clip("young", age_days=100, event="acknowledged")
    rig.conn.execute("INSERT INTO alerts (id,level,kind,message,event_id,created_at) VALUES ('al','low','rule','m','ev-old',0)")
    assert rig.care.run_retention(rig.conn)["events"] == 1
    assert {r["id"] for r in rig.conn.execute("SELECT id FROM events")} == {"ev-open", "ev-young"}
    assert rig.conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0


# --- disk levels in action --------------------------------------------------------------------------------------------

def test_full_disk_is_cleaned_in_order_and_stops_when_there_is_enough_space(tmp_path):
    rig = Rig(tmp_path, capacity=1000, other=600)
    segments = [rig.segment(3), rig.segment(2), rig.segment(0.1)]
    low, critical = rig.clip("low", age_days=2), rig.clip("crit", "event_critical", age_days=2)
    assert rig.disk().percent == pytest.approx(110)
    rig.care.check_disk(rig.conn)
    # 110 % -> both old recordings, then the low clip; that is enough, so the critical clip stays.
    assert [f.exists() for f in segments] == [False, False, True]
    assert not low.exists() and critical.exists()
    assert rig.care.level == "warn"


def test_each_level_raises_one_alert_and_recovery_clears_it(tmp_path):
    rig = Rig(tmp_path, capacity=1000, other=850)

    def alerts() -> list[tuple]:
        return [tuple(r) for r in rig.conn.execute("SELECT level, status, count FROM alerts WHERE kind = 'disk_low'")]

    rig.care.check_disk(rig.conn)
    rig.care.check_disk(rig.conn)
    assert alerts() == [("medium", "open", 1)]
    rig.other = 960
    rig.care.check_disk(rig.conn)
    assert rig.care.emergency and alerts() == [("critical", "open", 2)]
    rig.other = 100
    rig.care.check_disk(rig.conn)
    assert not rig.care.emergency and alerts() == [("critical", "dismissed", 2)]


# --- file check and backup --------------------------------------------------------------------------------------------

def test_changed_and_missing_clips_are_flagged_once(tmp_path):
    rig = Rig(tmp_path)
    rig.clip("good", age_days=3)
    rig.clip("bad", age_days=2).write_bytes(b"changed")
    rig.clip("lost", age_days=1).unlink()
    assert rig.care.verify_clips(rig.conn) == {"ok": 1, "corrupt": 1, "missing": 1}
    found = {r["id"]: r["integrity"] for r in rig.conn.execute("SELECT id, integrity FROM clips")}
    assert found == {"good": "ok", "bad": "corrupt", "lost": "missing"}
    assert rig.care.verify_clips(rig.conn) == {}  # checked this week
    rig.clock.advance(8 * DAY_MS)
    assert rig.care.verify_clips(rig.conn).total() == 3
    counts = [r["count"] for r in rig.conn.execute("SELECT count FROM alerts WHERE kind = 'clip_damaged'")]
    assert counts == [1, 1]


def test_pinned_clips_are_copied_and_checked(tmp_path):
    rig = Rig(tmp_path, backup=BackupPolicy(enabled=True))
    video = rig.clip("pin", pinned=1)
    rig.clip("other")
    rig.clip("bad", pinned=1, sha256="0" * 64)
    assert rig.care.back_up_pinned(rig.conn) == 1
    assert (tmp_path / "backup" / "pin.mp4").read_bytes() == video.read_bytes()
    assert sorted(f.name for f in (tmp_path / "backup").iterdir()) == ["pin.meta.json", "pin.mp4"]
    assert rig.care.back_up_pinned(rig.conn) == 0


def test_clip_that_was_cut_again_is_checked_again(tmp_path):
    rig = Rig(tmp_path)
    rig.clip("a")
    rig.care.verify_clips(rig.conn)
    rig.conn.execute("UPDATE clips SET sha256 = 'new'")
    assert tuple(rig.conn.execute("SELECT integrity, verified_at FROM clips").fetchone()) == (None, None)


def test_status_counts(tmp_path):
    rig = Rig(tmp_path)
    rig.clip("open", event="open")
    rig.clip("undated", expires=False)
    rig.clip("gone")
    rig.care.run_retention(rig.conn)
    status = rig.care.status(rig.conn)
    assert (status["clips"], status["waiting_for_acknowledge"], status["kept_without_expiry"]) == (2, 1, 1)
    assert status["last_deletion"]["count"] == 1 and "clip_ids" not in status["last_deletion"]


def test_clip_is_given_up_after_the_retry_limit(tmp_path):
    """Without any recording a clip is tried `retry_limit` times, then marked failed and reported once."""
    rig = Rig(tmp_path)
    rig.clipper.continuous_dir.joinpath("cam").mkdir(parents=True)
    rig.clip("a", status="needs_repair", end_ts=NOW + 1000)
    failed: list[str] = []
    rig.clipper.find_covering_segments = lambda *a, **k: []
    rig.clipper.repair_clip = lambda *a, **k: None
    rig.clipper.repair_all_pending(rig.conn, on_failed=failed.append)
    rig.clock.advance(11_000)
    for _ in range(4):
        rig.clipper.repair_all_pending(rig.conn, on_failed=failed.append)
    assert rig.status("a") == "needs_repair"  # the round before the recording ended did not count
    for _ in range(2):
        rig.clipper.repair_all_pending(rig.conn, on_failed=failed.append)
    assert rig.status("a") == "failed" and failed == ["a"]


# --- plate read rate --------------------------------------------------------------------------------------------------

def test_read_rate():
    assert rate({"ok": 3, "flagged": 1, "unreadable": 2}) == {
        "events": 6, "read": 3, "flagged": 1, "unreadable": 2, "read_rate": 0.5}
    assert rate({})["read_rate"] is None


def test_plate_read_rate_counts_recent_vehicle_events(tmp_path):
    conn = get_connection()
    rows = [("cam", "car", "ok", NOW), ("cam", "truck", "unreadable", NOW), ("cam", "two_wheeler", "flagged", NOW),
            ("cam", "person", None, NOW), ("cam", "car", None, NOW), ("cam", "car", "ok", NOW - DAY_MS),
            ("other", "car", "ok", NOW)]
    for i, (cam, cls, status, ts) in enumerate(rows):
        subject = {"cls": cls, **({"plate_status": status} if status else {})}
        conn.execute("INSERT INTO events (id,camera_id,severity,kind,started_at,subject_json) VALUES (?,?,'low','p',?,?)",
                     (str(i), cam, ts, json.dumps(subject)))
    result = plate_read_rate(conn, NOW - 1, ["cam"])
    assert result["cars_and_trucks"]["events"] == 2 and result["cars_and_trucks"]["read_rate"] == 0.5
    assert result["two_wheelers"]["flagged"] == 1
    assert plate_read_rate(conn, NOW - 1)["cars_and_trucks"]["events"] == 3
    assert plate_read_rate(conn, NOW - 1, [])["cars_and_trucks"]["events"] == 0
