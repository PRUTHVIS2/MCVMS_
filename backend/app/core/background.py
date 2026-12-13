"""Named background thread that repeats one job until it is stopped.

WHY: slow work (cutting clips, deleting files, opening cameras) must never run on the asyncio loop, where it would
freeze every open page. The thread has a stop event and is joined on shutdown. An exception is logged and the job runs
again at the next interval; if a job never seems to run, look for its name in the log.
"""

import logging
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


class PeriodicThread:
    """Calls `job` every `interval_s` seconds, counted from the end of the previous call."""

    def __init__(self, name: str, interval_s: float, job: Callable[[], Any]) -> None:
        self.name = name
        self.interval_s = interval_s
        self._job = job
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout_s: float) -> bool:
        """Ask the thread to end and wait for it. Returns False when it is still busy after the timeout."""
        self._stop.set()
        if self._thread.ident is not None:
            self._thread.join(timeout_s)
        if self._thread.is_alive():
            logger.warning("Background job '%s' did not stop within %s s", self.name, timeout_s)
            return False
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._job()
            except Exception:
                logger.exception("Background job '%s' failed", self.name)
            self._stop.wait(self.interval_s)
