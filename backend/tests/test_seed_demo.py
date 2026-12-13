"""The demo data is complete, marked as synthetic and never mixed with real data."""

import json

import pytest

from app.core.db import get_connection, set_db_path
from app.services.events import EventService
from app.tools import seed_demo


def test_demo_events_have_clips_alerts_and_marked_plates(tmp_path):
    assert seed_demo.main(["--folder", str(tmp_path)]) == 0
    set_db_path(tmp_path / "data/mcvms.db")
    conn = get_connection()
    events = conn.execute("SELECT * FROM events ORDER BY started_at").fetchall()
    assert len(events) == len(seed_demo.EVENTS)
    for e in events:
        assert json.loads(e["subject_json"])["synthetic"] is True
        clip = conn.execute("SELECT status, path FROM clips WHERE id = ?", (e["clip_id"],)).fetchone()
        assert clip["status"] == "ready" and (tmp_path / clip["path"]).stat().st_size > 1000
    assert all("synthetic" in r["name"] for r in conn.execute("SELECT name FROM cameras"))
    assert conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] >= 3
    found = EventService().get_events(conn, plate="dm2002")
    assert len(found) == 2
    assert all(plate is None or plate.startswith("XX") for _, _, plate, _, _ in seed_demo.EVENTS)

    with pytest.raises(SystemExit, match="already has cameras"):
        seed_demo.seed(tmp_path)
