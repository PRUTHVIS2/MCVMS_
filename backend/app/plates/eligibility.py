"""Decide which vehicles may have their plate read (pure, docs/04 s1 and docs/05 s3 point 1).

WHY: plates are personal data, so they are read only where a rule needs them: for vehicles inside a zone that has an
armed vehicle rule. A line has no inside, so for line rules "inside" means close to the line. If the camera has read
areas, the vehicle must also be in one of them. If plates are never read, check that the rule is armed and that the
zone covers the foot point (bottom centre) of the vehicle.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

from app.core.geometry import denormalize_points, distance_to_segment, point_in_polygon
from app.core.types import TrackedObject
from app.rules.engine import CompiledRule, CompiledZone
from app.rules.schedule import is_rule_armed

Points = list[tuple[float, float]]


@dataclass(frozen=True)
class PlateRegions:
    """Pixel regions of one camera at one moment."""

    polygons: tuple[Points, ...]
    lines: tuple[Points, ...]
    read_areas: tuple[Points, ...]

    def allow(self, obj: TrackedObject, line_near_diag: float) -> bool:
        """True when the plate of this vehicle may be read now."""
        foot = obj.foot_point
        if self.read_areas and not any(point_in_polygon(foot, p) for p in self.read_areas):
            return False
        if any(point_in_polygon(foot, p) for p in self.polygons):
            return True
        if not self.lines:
            return False
        if self.read_areas:
            return True  # the read area says where to read for a line rule
        x1, y1, x2, y2 = obj.xyxy
        reach = line_near_diag * math.hypot(x2 - x1, y2 - y1)
        return any(distance_to_segment(foot, p[0], p[1]) <= reach for p in self.lines)


def build_regions(
    rules: list[CompiledRule],
    zones: dict[str, CompiledZone],
    frame_size: tuple[int, int],
    now_ms: int,
    exempt: Callable[[str, int], bool] | None = None,
) -> PlateRegions:
    """Collect the zones that have an armed vehicle rule at `now_ms`, plus the read areas."""
    def pixels(zone: CompiledZone) -> Points:
        # Same convention as RuleEngine: zones are stored as 0..1, anything else is already in pixels.
        normalised = all(0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 for x, y in zone.points)
        return denormalize_points(zone.points, *frame_size) if normalised else zone.points

    armed = {
        r.zone_id for r in rules
        if r.zone_id in zones and r.spec.subject.kind == "vehicle" and is_rule_armed(r.spec, now_ms, exempt)
    }
    special = [zones[z] for z in sorted(armed)]
    return PlateRegions(
        polygons=tuple(pixels(z) for z in special if z.shape == "polygon" and len(z.points) >= 3),
        lines=tuple(pixels(z) for z in special if z.shape == "line" and len(z.points) >= 2),
        read_areas=tuple(
            pixels(z) for z in zones.values() if z.is_read_area and z.shape == "polygon" and len(z.points) >= 3
        ),
    )
