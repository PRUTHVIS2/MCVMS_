"""Find the plate inside a vehicle crop (docs/05 s3 point 2).

WHY: OCR on a whole vehicle reads stickers and shop names; a plate detector limits it to the plate. The weights are
supplied by the human at `models.plate_detector` (default data/models/plate.pt). If the file is missing, loading
raises with the path it looked for; without it, plates cannot be read but everything else works.
"""

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.plates.settings import PlateSettings

logger = logging.getLogger(__name__)

DEFAULT_WEIGHTS = "data/models/plate.pt"
REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class PlateBox:
    """A plate box in the coordinates of the image passed to `detect`."""

    xyxy: tuple[float, float, float, float]
    conf: float

    @property
    def width(self) -> float:
        """Width in pixels."""
        return self.xyxy[2] - self.xyxy[0]

    @property
    def aspect(self) -> float:
        """Width divided by height."""
        return self.width / max(self.xyxy[3] - self.xyxy[1], 1e-6)


def repo_path(path: str) -> Path:
    """Configured paths are relative to the repository root, whatever the working directory is."""
    p = Path(path)
    return p if p.is_absolute() else REPO_ROOT / p


def best_box(boxes: list[PlateBox], cfg: PlateSettings) -> PlateBox | None:
    """Most confident box that passes the confidence and aspect limits."""
    ok = [b for b in boxes if b.conf >= cfg.detector_conf and cfg.aspect_min <= b.aspect <= cfg.aspect_max]
    return max(ok, key=lambda b: b.conf, default=None)


class PlateDetector:
    """YOLO plate detector run on vehicle crops."""

    def __init__(self, cfg: PlateSettings, weights: str | None = None) -> None:
        import torch
        from ultralytics import YOLO

        from app.config import config

        path = repo_path(weights or config.models.get("plate_detector", DEFAULT_WEIGHTS))
        if not path.is_file():
            raise FileNotFoundError(f"Plate detector weights not found: {path}")
        self._cfg = cfg
        self._lock = threading.Lock()
        self._model = YOLO(str(path))
        if torch.cuda.is_available():
            self._model.to("cuda")
        else:
            logger.warning("CUDA not available. Plate detector runs on CPU and will be slow.")

    def detect(self, vehicle_crop: np.ndarray) -> PlateBox | None:
        """Return the best plate box in the crop, or None."""
        if vehicle_crop.size == 0:
            return None
        with self._lock:
            result = self._model.predict(vehicle_crop, conf=self._cfg.detector_conf, verbose=False)[0]
        boxes = [
            PlateBox((float(b[0]), float(b[1]), float(b[2]), float(b[3])), float(b[4]))
            for b in result.boxes.data.tolist()
        ]
        return best_box(boxes, self._cfg)
