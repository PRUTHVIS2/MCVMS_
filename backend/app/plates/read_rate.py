"""Share of recent vehicle events whose plate was read (docs/08 s3 point 10).

WHY: a camera that slowly turns away or gets dirty still creates events, but its plates become unreadable. This
number shows it. It says how often a plate was read, NOT how often it was read correctly: nobody has checked live
plates against the truth, only the labelled test clips have been (docs/results/plate_live_*).
"""

import sqlite3
from typing import Any

_FOUR_WHEELERS = ("car", "truck", "bus")


def rate(counts: dict[str, int]) -> dict[str, Any]:
    """Counts of plate statuses to a share; None when there is nothing to judge."""
    read, flagged, unreadable = (counts.get(s, 0) for s in ("ok", "flagged", "unreadable"))
    total = read + flagged + unreadable
    return {"events": total, "read": read, "flagged": flagged, "unreadable": unreadable,
            "read_rate": round(read / total, 3) if total else None}


def plate_read_rate(conn: sqlite3.Connection, since_ms: int, camera_ids: list[str] | None = None) -> dict[str, Any]:
    """Read rate of vehicle events since `since_ms`, for cars and trucks and for two-wheelers.

    Two-wheelers are apart because their plates mostly cannot be read, which would hide a problem with the others.
    Events from before plate reading existed have no plate status and are not counted.
    """
    cameras = "" if camera_ids is None else f" AND camera_id IN ({','.join('?' * len(camera_ids))})"
    rows = conn.execute(
        "SELECT json_extract(subject_json, '$.cls') AS cls, json_extract(subject_json, '$.plate_status') AS status, "
        f"COUNT(*) AS n FROM events WHERE started_at >= ? AND dry_run = 0{cameras} GROUP BY 1, 2",
        (since_ms, *(camera_ids or ())),
    ).fetchall()
    groups: dict[str, dict[str, int]] = {"cars_and_trucks": {}, "two_wheelers": {}}
    for r in rows:
        group = "cars_and_trucks" if r["cls"] in _FOUR_WHEELERS else "two_wheelers" if r["cls"] == "two_wheeler" else None
        if group and r["status"]:
            groups[group][r["status"]] = groups[group].get(r["status"], 0) + r["n"]
    return {name: rate(counts) for name, counts in groups.items()}
