"""Live plate reading in one background thread shared by all cameras (docs/05 s3 and s10).

WHY: reading a plate takes about 0.2 s, far too long for the analysis thread. Cameras put vehicle crops into a bounded
queue; when it is full the oldest crop is dropped and counted, so a busy moment costs reads but never delays alerts.
If the weights or the OCR engine are missing, the worker reports 'off' with the reason, the System page shows a banner
and everything else keeps working. If all engines fail while running, they are reloaded after `engine_retry_s`.
"""

import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.plates.batch import PlateFinder, attempt_on_vehicle
from app.plates.normalise import NormalisedRead, normalise_read
from app.plates.ocr import OcrChain, OcrEngine, OcrError
from app.plates.settings import PlateSettings
from app.plates.voting import PlateVerdict, crop_score, judge, vote

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlateResult:
    """Best knowledge about the plate of one vehicle, with the best crop as evidence."""

    verdict: PlateVerdict
    crop: np.ndarray | None = field(default=None, repr=False, compare=False)


NOTHING_READ = PlateResult(PlateVerdict("unreadable", None, 0.0))


@dataclass(eq=False)
class PlateSession:
    """Plate reading of one vehicle track. `publish(session, result, final)` must be quick and not block."""

    camera_id: str
    track_id: int
    publish: Callable[["PlateSession", PlateResult, bool], None]
    last_seen_ms: int = 0
    last_attempt_ms: int | None = None
    attempts: int = 0
    pending: int = 0
    finished: bool = False  # no more crops are accepted
    lost: bool = False  # the vehicle has left
    reads: list[NormalisedRead] = field(default_factory=list)
    best_score: float = -1.0
    result: PlateResult = NOTHING_READ


def load_models(cfg: PlateSettings) -> tuple[PlateFinder, OcrEngine]:
    """Load the plate detector and the OCR engines; raise when one of them cannot be used."""
    from app.plates.detect import PlateDetector

    finder = PlateDetector(cfg)
    chain = OcrChain.from_settings(cfg)
    if not chain.name:
        raise OcrError(f"No OCR engine could be loaded (configured: {cfg.ocr_engine})")
    return finder, chain


class PlateWorker:
    """Bounded queue plus one thread that detects, reads and votes."""

    def __init__(
        self,
        cfg: PlateSettings,
        load: Callable[[PlateSettings], tuple[PlateFinder, OcrEngine]] = load_models,
    ) -> None:
        self.cfg = cfg
        self._load = load
        self._cond = threading.Condition()
        self._queue: deque[tuple[PlateSession, np.ndarray, int]] = deque()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = "idle" if cfg.enabled else "off"
        self._message = "Starts with the first online camera" if cfg.enabled else "Turned off in config (plate.enabled)"
        self._engine_name = ""
        self._drops = 0
        self._reads = 0
        self._errors = 0

    @property
    def available(self) -> bool:
        """True while crops are accepted (also while the models are still loading)."""
        return self._status in ("loading", "ok")

    def status(self) -> dict[str, Any]:
        """Status for the System page. Contains no plate text."""
        with self._cond:
            return {
                "status": self._status, "message": self._message, "engine": self._engine_name,
                "queue_length": len(self._queue), "queue_drops": self._drops, "reads": self._reads,
                "errors": self._errors,
            }

    def start(self) -> None:
        """Start the thread once; the models load in the background."""
        if not self.cfg.enabled or self._thread is not None:
            return
        self._set_status("loading", "Loading plate models")
        self._thread = threading.Thread(target=self._run, name="plate-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the thread and close the OCR engine."""
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=self.cfg.ocr_read_timeout_s)
            if self._thread.is_alive():
                logger.warning("Plate worker did not stop in time")

    def submit(self, session: PlateSession, vehicle: np.ndarray, ts_ms: int) -> None:
        """Queue one vehicle crop; drops the oldest crop when the queue is full."""
        done: PlateSession | None = None
        with self._cond:
            if not self.available or session.finished:
                return
            if len(self._queue) >= self.cfg.queue_size:
                oldest, _, _ = self._queue.popleft()
                self._drops += 1
                oldest.attempts -= 1  # it was never tried
                done = self._settle(oldest)
            session.attempts += 1
            session.pending += 1
            session.last_attempt_ms = ts_ms
            self._queue.append((session, vehicle, ts_ms))
            self._cond.notify()
        if done is not None:
            done.publish(done, done.result, True)

    def finish(self, session: PlateSession) -> None:
        """Accept no more crops; the final result is published once the waiting ones are read."""
        with self._cond:
            session.finished = True
            ready = session.pending == 0
        if ready:
            session.publish(session, session.result, True)

    def _settle(self, session: PlateSession) -> PlateSession | None:
        """Count one crop as dealt with (lock held). Returns the session when its final result is due."""
        session.pending -= 1
        return session if session.finished and session.pending == 0 else None

    def _set_status(self, status: str, message: str) -> None:
        with self._cond:
            self._status, self._message = status, message

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                finder, engine = self._load(self.cfg)
            except Exception as e:  # noqa: BLE001 - whatever is missing, plates go off and the app keeps running
                logger.warning("Plate reading is off: %s", e)
                self._turn_off(f"Plate reading is off: {e}")
                return
            self._engine_name = engine.name
            self._set_status("ok", "Reading plates")
            logger.info("Plate reading is on (%s)", engine.name)
            try:
                self._serve(finder, engine)
            except OcrError as e:
                logger.error("Plate reading stopped, retry in %s s: %s", self.cfg.engine_retry_s, e)
                self._turn_off("Plate reading is off: the OCR engine failed; it will be restarted automatically")
            finally:
                engine.close()
            if self._stop.wait(self.cfg.engine_retry_s if self._status == "off" else 0):
                break
            self._set_status("loading", "Reloading plate models")
        self._turn_off("Plate reading is stopped")

    def _turn_off(self, message: str) -> None:
        """Stop accepting crops and give every waiting vehicle its final result."""
        self._set_status("off", message)
        with self._cond:
            waiting = [s for s, _, _ in self._queue]
            self._queue.clear()
            done = [s for s in waiting if self._settle(s) is not None]
        for session in done:
            session.publish(session, session.result, True)

    def _serve(self, finder: PlateFinder, engine: OcrEngine) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._queue or self._stop.is_set())
                if self._stop.is_set():
                    return
                session, vehicle, ts_ms = self._queue.popleft()
            changed = False
            try:
                changed = self._read(session, vehicle, ts_ms, finder, engine)
            except OcrError:
                raise
            except Exception as e:  # noqa: BLE001 - one bad crop must not stop the others
                self._errors += 1
                # Only the type: the message of an unexpected error could contain plate text.
                logger.error("Plate attempt failed on %s track %s: %s", session.camera_id, session.track_id,
                             type(e).__name__)
            finally:
                with self._cond:
                    done = self._settle(session)
                if done is not None or changed:
                    session.publish(session, session.result, done is not None)

    def _read(
        self, session: PlateSession, vehicle: np.ndarray, ts_ms: int, finder: PlateFinder, engine: OcrEngine
    ) -> bool:
        """Try one crop. Returns True when there is a plate to show that differs from the last one."""
        attempt = attempt_on_vehicle(vehicle, ts_ms / 1000.0, finder, self.cfg)
        if attempt.crop is None:
            return False
        text, confs = engine.read(attempt.crop)
        self._reads += 1
        read = normalise_read(text, confs, self.cfg.formats, self.cfg.repair_max)
        session.reads.append(read)
        mean_conf = sum(read.confs) / len(read.confs) if read.confs else 0.0
        score = crop_score(mean_conf, attempt.sharpness, attempt.plate_w, self.cfg)
        crop = session.result.crop
        if score > session.best_score:
            session.best_score, crop = score, attempt.crop
        verdict = judge(vote(session.reads, self.cfg), self.cfg)
        logger.debug("%s track %s: read %s, now %s", session.camera_id, session.track_id, read.text, verdict)
        before = session.result.verdict
        session.result = PlateResult(verdict, crop)
        return verdict.status != "unreadable" and (verdict.status, verdict.text) != (before.status, before.text)
