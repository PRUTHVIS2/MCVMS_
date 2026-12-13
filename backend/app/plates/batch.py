"""Batch plate pipeline over one clip, shared by `plate_probe` and `plate_baseline`.

WHY: crops are collected once and can then be read by several OCR engines, so a comparison between engines uses
exactly the same images. The live worker (`worker.py`) has its own scheduling. If a clip cannot be opened, FileSource
raises and the caller decides whether to go on with the next clip.
"""

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from app.core.types import Detection
from app.plates.detect import PlateBox
from app.plates.normalise import NormalisedRead, normalise_read
from app.plates.ocr import OcrEngine
from app.plates.preprocess import sharpness
from app.plates.settings import PlateSettings
from app.plates.voting import VoteResult, vote
from app.sources.filesource import FileSource
from app.sources.timesource import FileTimeSource
from app.vision.crops import crop_full_res
from app.vision.tracker import Tracker

Box = tuple[float, float, float, float]


class VehicleDetector(Protocol):
    """What the batch pipeline needs from `app.vision.detector.Detector`."""

    def detect(self, frames: np.ndarray) -> list[Detection]:
        """Return detections for one frame."""


class PlateFinder(Protocol):
    """What the batch pipeline needs from `app.plates.detect.PlateDetector`."""

    def detect(self, vehicle_crop: np.ndarray) -> PlateBox | None:
        """Return the best plate box or None."""


@dataclass
class Attempt:
    """One try at finding a readable plate on a vehicle. `t_s` is seconds from the start of the clip."""

    t_s: float
    status: str  # 'ok', 'low_quality' or 'no_plate'
    plate_w: float = 0.0
    plate_h: float = 0.0
    sharpness: float = 0.0
    det_conf: float = 0.0
    crop: np.ndarray | None = None


@dataclass
class VehicleTrack:
    """A tracked vehicle with its path and plate attempts."""

    track_id: int
    path: list[tuple[float, Box]] = field(default_factory=list)
    classes: Counter = field(default_factory=Counter)
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def category(self) -> str:
        """Most frequent detector class."""
        return self.classes.most_common(1)[0][0]

    @property
    def move_frac(self) -> float:
        """Largest distance from the starting point, in units of the median box diagonal."""
        centres = np.array([((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for _, b in self.path])
        diagonal = float(np.median([math.hypot(b[2] - b[0], b[3] - b[1]) for _, b in self.path]))
        return float(np.linalg.norm(centres - centres[0], axis=1).max()) / max(diagonal, 1e-6)

    def at(self, t_s: float) -> tuple[float, Box]:
        """(time distance, box) of the path sample closest to `t_s`."""
        ts, box = min(self.path, key=lambda p: abs(p[0] - t_s))
        return abs(ts - t_s), box


def make_attempt(frame: np.ndarray, vehicle_box: Box, t_s: float, finder: PlateFinder, cfg: PlateSettings) -> Attempt:
    """Detect the plate in one vehicle box of the full-resolution frame and apply the quality gate."""
    return attempt_on_vehicle(crop_full_res(frame, vehicle_box, cfg.vehicle_crop_pad_frac), t_s, finder, cfg)


def attempt_on_vehicle(vehicle: np.ndarray, t_s: float, finder: PlateFinder, cfg: PlateSettings) -> Attempt:
    """The same for a vehicle that is already cropped from the full-resolution frame (live worker)."""
    box = finder.detect(vehicle) if vehicle.size else None
    if box is None:
        return Attempt(t_s, "no_plate")
    # The gate measures the plate itself; padding is only added to the crop handed to OCR.
    sharp = sharpness(crop_full_res(vehicle, box.xyxy))
    ok = box.width >= cfg.min_plate_w_px and sharp >= cfg.min_sharpness
    return Attempt(
        t_s, "ok" if ok else "low_quality", box.width, box.xyxy[3] - box.xyxy[1], sharp, box.conf,
        crop_full_res(vehicle, box.xyxy, cfg.crop_pad_frac) if ok else None,
    )


def collect_tracks(
    clip_path: str, detector: VehicleDetector, finder: PlateFinder, cfg: PlateSettings
) -> list[VehicleTrack]:
    """Track the vehicles of a clip and collect plate attempts for each of them."""
    source = FileSource(clip_path, FileTimeSource(0), paced=False)
    tracker = Tracker(fps=int(source.fps))
    tracks: dict[int, VehicleTrack] = {}
    for frame, ts_ms in source.iter_frames():
        t_s = ts_ms / 1000.0
        for obj in tracker.update(detector.detect(frame), frame, ts_ms):
            if obj.cls == "person":
                continue
            track = tracks.setdefault(obj.track_id, VehicleTrack(obj.track_id))
            track.path.append((t_s, obj.xyxy))
            track.classes[obj.cls] += 1
            due = not track.attempts or t_s - track.attempts[-1].t_s >= cfg.min_attempt_interval_s
            tall = obj.xyxy[3] - obj.xyxy[1] >= cfg.min_vehicle_px
            if due and tall and len(track.attempts) < cfg.max_attempts_per_track:
                track.attempts.append(make_attempt(frame, obj.xyxy, t_s, finder, cfg))
    return list(tracks.values())


def read_crops(
    crops: list[np.ndarray], engine: OcrEngine, cfg: PlateSettings
) -> tuple[list[NormalisedRead], VoteResult]:
    """OCR the crops of one track, normalise every read and vote."""
    reads = []
    for crop in crops:
        text, confs = engine.read(crop)
        reads.append(normalise_read(text, confs, cfg.formats, cfg.repair_max))
    return reads, vote(reads, cfg)
