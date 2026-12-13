"""Recent delays between a fired rule and its alert (docs/02 s10).

WHY: the goal "event to alert p95 under 2 s" has to be visible while the system runs, not only in a benchmark. Values
live in memory for the last `MAX_SAMPLES` alerts and start empty after a restart. Camera encoding and network delay
happen before the frame arrives and are not included.
"""

import math
import threading
from collections import deque

MAX_SAMPLES = 1000  # enough for a stable p95, small enough to show recent behaviour

_lock = threading.Lock()
_samples: dict[str, deque[float]] = {}


def percentile(values: list[float], share: float) -> float | None:
    """Nearest-rank percentile; None without values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def summarise(values: list[float]) -> dict[str, float | int | None]:
    """Count, p50, p95 and maximum."""
    return {
        "count": len(values), "p50": percentile(values, 0.50), "p95": percentile(values, 0.95),
        "max": max(values, default=None),
    }


def record(stage: str, milliseconds: float) -> None:
    """Add one measurement, for example `record("rule_to_alert", 12.5)`."""
    with _lock:
        _samples.setdefault(stage, deque(maxlen=MAX_SAMPLES)).append(milliseconds)


def get_samples(stage: str) -> list[float]:
    """All kept measurements of one stage."""
    with _lock:
        return list(_samples.get(stage, ()))


def reset() -> None:
    """Forget all measurements (benchmarks and tests)."""
    with _lock:
        _samples.clear()
