"""Category vote (docs/05 s2) and clips that are cut in the background."""

import subprocess
from datetime import UTC, datetime

import pytest

from app.attributes.vehicle_attrs import CategorySettings, CategoryVote
from app.core.clock import SimulatedClock
from app.core.db import get_connection
from app.recorder.clipper import Clipper, ClipRequest, compute_sha256

CFG = CategorySettings()


@pytest.mark.parametrize(("seen", "expected"), [
    (["truck"] * 4, None),  # too few frames
    (["truck"] * 5, ("truck", 1.0)),
    (["truck", "truck", "truck", "car", "car"], ("truck", 0.6)),
    (["truck", "truck", "car", "car", "bus"], None),  # no clear majority
])
def test_category_needs_enough_frames_and_a_majority(seen, expected):
    vote = CategoryVote()
    for i, cls in enumerate(seen):
        vote.add(cls, i)
    assert vote.result(CFG) == expected


def test_majority_can_be_lost_again():
    vote = CategoryVote()
    for cls in ["truck"] * 5 + ["car"] * 4:
        vote.add(cls, 0)
    assert vote.result(CFG) is None


def test_unknown_key_in_config_is_refused():
    with pytest.raises(ValueError, match="category_vote_min_frame"):
        CategorySettings.model_validate({"category_vote_min_frame": 3})


def test_deferred_clip_is_cut_once_its_end_is_recorded(tmp_path):
    start = int(datetime(2027, 1, 1, tzinfo=UTC).timestamp() * 1000)
    folder = tmp_path / "rec" / "cam"
    folder.mkdir(parents=True)
    for second in (0, 10, 20):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=10:size=320x180:rate=10",
                        "-c:v", "libx264", str(folder / f"20270101_0000{second:02d}.mkv")], check=True, timeout=60)
    conn = get_connection()
    clock = SimulatedClock(start + 12_000)
    clipper = Clipper(str(tmp_path / "clips"), str(tmp_path / "rec"), clock=clock)
    clip = clipper.process_clip_request(
        ClipRequest("event", "cam", start + 8_000, start + 12_000, pre_roll_s=3, hold_s=3), db_conn=conn, defer=True)

    def row():
        return conn.execute("SELECT * FROM clips WHERE id = ?", (clip.clip_id,)).fetchone()

    assert row()["status"] == "pending" and row()["expires_at"] > clock.now_ms()
    clock.advance(12_000)  # the clip ends at 15 s, its file is complete at 25 s
    assert clipper.repair_all_pending(conn) == [] and row()["status"] == "pending"
    clock.advance(2_000)
    assert [r.status for r in clipper.repair_all_pending(conn)] == ["ready"]
    from pathlib import Path
    assert row()["sha256"] == compute_sha256(Path(row()["path"])) and 9.5 < row()["duration_s"] < 10.5
