"""
Detection zones: the parts of a camera's view the trigger should watch.

Measured on real footage, the trigger fired 86 times an hour and most of it
was movement in places that do not matter - a doorway onto the street, a
ceiling fan, a television, pavement outside the window. Zones are the
cheapest honest fix: say "watch this shelf, ignore the street", and the
events that were never worth a person's attention stop being generated at
all, rather than being generated and then filtered.

Two rules, applied in this order:

- If a camera has any INCLUDE zone, a person counts only while standing in
  one. With no include zone the whole frame counts, which is the right
  default: a zone nobody drew must never silently hide an incident.
- An EXCLUDE zone removes anyone standing in it, and wins over include.

A person is placed by the bottom-centre of their box - where their feet are.
Using the centre of the box would put a tall person standing just outside a
zone inside it, because their head leans over the line.

Zone points are normalised 0-1, so they survive a resolution change.
"""
import numpy as np

try:                      # cv2 is always present in this project; guard anyway
    import cv2
except ImportError:       # pragma: no cover
    cv2 = None


def anchor_of(bbox) -> tuple:
    """Where a person is standing: bottom-centre of the box, in pixels."""
    x1, y1, x2, y2 = bbox
    return ((x1 + x2) / 2.0, float(y2))


def point_in_polygon(x: float, y: float, poly) -> bool:
    """Ray casting. poly is [(x, y), ...] in the same units as x, y."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            x_cross = (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi
            if x < x_cross:
                inside = not inside
        j = i
    return inside


class ZoneSet:
    """The enabled zones for one camera, ready to test points against."""

    def __init__(self, zones=None):
        zones = [z for z in (zones or []) if z.get("enabled", True)]
        self.include = [z["polygon"] for z in zones if z["kind"] == "include"]
        self.exclude = [z["polygon"] for z in zones if z["kind"] == "exclude"]
        self.names = [z.get("name") for z in zones]
        self._mask_cache = {}

    def __bool__(self) -> bool:
        return bool(self.include or self.exclude)

    @property
    def count(self) -> int:
        return len(self.include) + len(self.exclude)

    def allows(self, bbox, frame_shape) -> bool:
        """Does a person with this box count?"""
        if not self:
            return True
        h, w = frame_shape[:2]
        px, py = anchor_of(bbox)
        x, y = px / max(1, w), py / max(1, h)
        if any(point_in_polygon(x, y, poly) for poly in self.exclude):
            return False
        if self.include:
            return any(point_in_polygon(x, y, poly) for poly in self.include)
        return True

    def filter_people(self, detections, frame_shape) -> list:
        if not self:
            return detections
        return [d for d in detections if self.allows(d["bbox"], frame_shape)]

    def mask(self, shape):
        """
        Binary mask for motion, at the shape motion is measured on.

        Motion is the cheaper half of the trigger and runs on every frame, so
        restricting it matters as much as filtering people: a television or a
        street outside the window produces motion constantly, and without a
        mask it keeps waking the expensive half up.

        None means "no restriction".
        """
        if not self or cv2 is None:
            return None
        key = tuple(shape[:2])
        if key in self._mask_cache:
            return self._mask_cache[key]

        h, w = shape[:2]
        if self.include:
            mask = np.zeros((h, w), np.uint8)
            for poly in self.include:
                pts = np.array([[int(x * w), int(y * h)] for x, y in poly], np.int32)
                cv2.fillPoly(mask, [pts], 1)
        else:
            mask = np.ones((h, w), np.uint8)
        for poly in self.exclude:
            pts = np.array([[int(x * w), int(y * h)] for x, y in poly], np.int32)
            cv2.fillPoly(mask, [pts], 0)

        self._mask_cache[key] = mask
        return mask


def for_camera(camera_id: str) -> ZoneSet:
    """Load a camera's enabled zones. Empty set if it has none."""
    if not camera_id:
        return ZoneSet()
    try:
        from storage import repository
        return ZoneSet(repository.list_zones(camera_id, enabled_only=True))
    except Exception:
        # a zone lookup failing must not stop the camera being watched
        return ZoneSet()
