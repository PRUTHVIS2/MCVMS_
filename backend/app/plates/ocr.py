"""OCR engines behind one interface (docs/05 s3 point 5).

WHY: the best engine for our cameras is a measured choice, so engines must be interchangeable. EasyOCR runs in this
process; Awiros (PaddlePaddle) runs in its own environment as a child process. A failing engine is logged once and
skipped, and `plate.ocr_fallbacks` names what to try next; if none works the plate stays unread.
"""

import base64
import json
import logging
import os
import queue
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np

from app.plates.detect import repo_path
from app.plates.preprocess import preprocess, split_lines
from app.plates.settings import PlateSettings

logger = logging.getLogger(__name__)

ALLOWLIST = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
Read = tuple[str, list[float]]
WORKER = Path(__file__).with_name("awiros_worker.py")


class OcrError(RuntimeError):
    """The engine could not load or answer. This differs from reading nothing, which returns an empty text."""


class OcrEngine(Protocol):
    """Reads a plate crop (BGR) into text and one confidence per character."""

    name: str
    device: str

    def read(self, image: np.ndarray) -> Read:
        """Return (text, per_char_conf)."""

    def close(self) -> None:
        """Release resources."""


def reading_order(pieces: list[tuple]) -> list[tuple]:
    """Sort (corner points, text, conf) pieces row by row, left to right. Pieces overlapping in height share a row."""
    rows: list[list[tuple]] = []
    for piece in sorted(pieces, key=lambda p: sum(point[1] for point in p[0])):
        ys = [point[1] for point in piece[0]]
        centre = (min(ys) + max(ys)) / 2
        if rows and centre < max(point[1] for p in rows[-1] for point in p[0]):
            rows[-1].append(piece)
        else:
            rows.append([piece])
    return [p for row in rows for p in sorted(row, key=lambda p: min(point[0] for point in p[0]))]


class EasyOcrEngine:
    """EasyOCR with an A-Z0-9 allowlist; two-line plates are split and read half by half.

    `split=False` skips the split and lets the library find the lines itself. The split goes by the shape of the box,
    and the box of a tilted one-line plate looks like a two-line plate.

    `find_text=True` is the library's normal use (locate text, then read it). With False the whole crop is treated
    as one text line. EasyOCR gives one confidence per text piece, which is repeated for each of its characters.
    """

    def __init__(self, cfg: PlateSettings, name: str = "easyocr", find_text: bool = True, split: bool = True) -> None:
        self.name = name
        self._split = split
        self._cfg = cfg
        self._find_text = find_text
        try:
            import easyocr
            import torch

            gpu = torch.cuda.is_available()
            self.device = "gpu" if gpu else "cpu"
            if not gpu:
                logger.warning("CUDA not available. EasyOCR runs on CPU and will be slow.")
            self._reader = easyocr.Reader(
                ["en"], gpu=gpu, model_storage_directory=str(repo_path(cfg.easyocr_dir)),
                download_enabled=False, verbose=False,
            )
        except Exception as e:
            raise OcrError(f"EasyOCR could not be loaded: {e}") from e

    def read(self, image: np.ndarray) -> Read:
        """Return (text, per_char_conf) for one plate crop."""
        text = ""
        confs: list[float] = []
        prepared = preprocess(image, self._cfg.preprocess, self._cfg.polarity_normalise)
        lines = split_lines(prepared, self._cfg.two_line_aspect) if self._split else [prepared]
        for line in lines:
            if self._find_text:
                pieces = self._reader.readtext(line, allowlist=ALLOWLIST)
            else:
                grey = cv2.cvtColor(line, cv2.COLOR_BGR2GRAY)
                h, w = grey.shape
                pieces = self._reader.recognize(
                    grey, horizontal_list=[[0, w, 0, h]], free_list=[], allowlist=ALLOWLIST
                )
            for _, piece, conf in reading_order(pieces):
                text += piece
                confs += [float(conf)] * len(piece)
        return text, confs

    def close(self) -> None:
        """Nothing to release; the model is freed with the object."""


class AwirosEngine:
    """Awiros ANPR OCR (PP-OCRv5 fine-tuned on Indian plates) in a child process.

    It was trained on natural colour crops and reads two rows itself, so it gets the crop unchanged.
    """

    name = "awiros"

    def __init__(self, cfg: PlateSettings) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._next_id = 0
        self._lines: queue.Queue[str | None] = queue.Queue()  # at most one reply is outstanding, so it stays small
        python, model_dir = repo_path(cfg.awiros_python), repo_path(cfg.awiros_dir)
        if not python.is_file() or not (model_dir / "model.safetensors").is_file():
            raise OcrError(f"Awiros is not installed (python: {python}, model: {model_dir})")
        self._proc = subprocess.Popen(
            [str(python), str(WORKER), "--model-dir", str(model_dir)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            env={**os.environ, "OMP_NUM_THREADS": str(cfg.awiros_threads)},
        )
        threading.Thread(target=self._pump, name="awiros-ocr-reader", daemon=True).start()
        self.device = str(self._receive(cfg.ocr_start_timeout_s)["device"])
        logger.info("Awiros OCR ready on %s", self.device)

    def _pump(self) -> None:
        # A blocking pipe read has no timeout, so a thread does it; it ends when the child closes its stdout.
        for line in self._proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def _receive(self, timeout_s: float) -> dict[str, Any]:
        try:
            line = self._lines.get(timeout=timeout_s)
        except queue.Empty:
            self.close()
            raise OcrError(f"Awiros did not answer within {timeout_s} s") from None
        if line is None:
            raise OcrError(f"Awiros worker stopped (exit code {self._proc.poll()})")
        return json.loads(line)

    def read(self, image: np.ndarray) -> Read:
        """Return (text, per_char_conf) for one plate crop."""
        ok, png = cv2.imencode(".png", image)
        if not ok:
            raise OcrError("Could not encode the plate crop")
        with self._lock:
            self._next_id += 1
            request = {"id": self._next_id, "png": base64.b64encode(png.tobytes()).decode("ascii")}
            try:
                self._proc.stdin.write(json.dumps(request) + "\n")
                self._proc.stdin.flush()
            except (OSError, ValueError) as e:
                raise OcrError(f"Awiros worker is gone: {e}") from e
            reply = self._receive(self._cfg.ocr_read_timeout_s)
        if "error" in reply:
            raise OcrError(reply["error"])
        return reply["text"], reply["confs"]

    def close(self) -> None:
        """Stop the child process."""
        if self._proc.poll() is None:
            self._proc.kill()
            self._proc.wait(timeout=self._cfg.ocr_read_timeout_s)


ENGINES: dict[str, Callable[[PlateSettings], OcrEngine]] = {
    "easyocr": EasyOcrEngine,
    "easyocr_direct": lambda cfg: EasyOcrEngine(cfg, "easyocr_direct", find_text=False),
    "easyocr_whole": lambda cfg: EasyOcrEngine(cfg, "easyocr_whole", split=False),
    "awiros": AwirosEngine,
}


def create_engine(name: str, cfg: PlateSettings) -> OcrEngine:
    """Build an engine by its configured name."""
    if name not in ENGINES:
        raise OcrError(f"Unknown OCR engine {name!r}; known: {sorted(ENGINES)}")
    return ENGINES[name](cfg)


class OcrChain:
    """Primary engine plus fallbacks. An engine that fails is logged once and not used again."""

    def __init__(self, engines: list[OcrEngine]) -> None:
        self._engines = list(engines)
        self.name = "+".join(e.name for e in engines)

    @classmethod
    def from_settings(cls, cfg: PlateSettings) -> "OcrChain":
        """Load `plate.ocr_engine` and `plate.ocr_fallbacks`, skipping those that cannot load."""
        engines: list[OcrEngine] = []
        for name in [cfg.ocr_engine, *cfg.ocr_fallbacks]:
            try:
                engines.append(create_engine(name, cfg))
            except OcrError as e:
                logger.error("OCR engine %s skipped: %s", name, e)
        return cls(engines)

    def read(self, image: np.ndarray) -> Read:
        """Read with the first engine that works; raise OcrError when none is left."""
        while self._engines:
            engine = self._engines[0]
            try:
                return engine.read(image)
            except Exception as e:  # noqa: BLE001 - any engine error means "use the next engine"
                logger.error("OCR engine %s failed and is now skipped: %s", engine.name, e)
                self._engines.pop(0)
                engine.close()
        raise OcrError("No OCR engine available")

    def close(self) -> None:
        """Close all engines."""
        for engine in self._engines:
            engine.close()
