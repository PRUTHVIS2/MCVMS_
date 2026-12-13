"""Checks made once when the backend starts (docs/02 s7).

WHY: a missing program or an unwritable disk should be named at the start, not discovered when the first clip is
missing. Problems are logged and shown on the System page; the app still starts, because live video and old events
may work. The only exception is a damaged database: writing to it would make it worse, so the start stops with the
command that rebuilds it.
"""

import logging
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Check:
    """Result of one check; `message` says what to do when it is not ok."""

    name: str
    status: Literal["ok", "warning"]
    message: str


class DatabaseDamagedError(RuntimeError):
    """The database file failed SQLite's own check."""


def check_database(conn: sqlite3.Connection) -> None:
    """Raise when SQLite finds damage."""
    try:
        problem = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
    except sqlite3.DatabaseError as e:
        problem = str(e)
    if problem != "ok":
        raise DatabaseDamagedError(
            f"The database is damaged ({problem}). Move data/mcvms.db away (do not delete it), then run "
            "'python -m app.tools.rebuild_index' to restore events and clips from the files next to the clips."
        )


def check_folder(folder: Path) -> Check:
    """Write and delete a small file."""
    probe = folder / ".write_test"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as e:
        return Check("Data folder", "warning", f"Cannot write to {folder}: {type(e).__name__}. No clips can be saved")
    return Check("Data folder", "ok", "Writable")


def check_program(name: str) -> Check:
    """Look for a command-line program."""
    if shutil.which(name):
        return Check(name, "ok", "Found")
    return Check(name, "warning", f"{name} is not on the PATH. Recording and clips do not work without it")


def check_gpu(wanted: str) -> Check:
    """Compare the configured device with what PyTorch can use."""
    import torch

    if torch.cuda.is_available():
        return Check("GPU", "ok", torch.cuda.get_device_name(0))
    if wanted == "cpu":
        return Check("GPU", "ok", "Not used (device: cpu)")
    return Check("GPU", "warning", "No CUDA device. Analysis runs on the CPU and is slow")


def run_checks(checks: list[Callable[[], Check]]) -> list[dict[str, Any]]:
    """Run all checks and log the ones that need attention."""
    results = [check() for check in checks]
    for r in results:
        if r.status != "ok":
            logger.warning("Start-up check '%s': %s", r.name, r.message)
    return [asdict(r) for r in results]
