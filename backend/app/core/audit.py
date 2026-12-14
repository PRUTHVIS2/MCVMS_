"""Who did what, and what the system did by itself."""

import json
import sqlite3

from app.core.clock import Clock
from app.core.db import begin_write, get_connection


def log_audit(user_id: str | None, action: str, target: str, detail: dict | None = None,
              conn: sqlite3.Connection | None = None) -> None:
    """Write one entry.

    An endpoint that has changed something passes its connection: the entry then belongs to the same transaction. Another
    connection would have to wait for that transaction and fail with "database is locked".
    """
    own = conn is None
    if conn is None:
        conn = get_connection()
        begin_write(conn)  # a login, for example, has only read until now
    ts = Clock().now_ms()
    detail_str = json.dumps(detail) if detail else None

    conn.execute(
        "INSERT INTO audit_log (ts, user_id, action, target, detail_json) VALUES (?, ?, ?, ?, ?)",
        (ts, user_id, action, target, detail_str)
    )
    if own:
        conn.commit()
