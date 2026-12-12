"""Camera distances for showing one object in the Creation Kit render window.

Use a conservative vertical viewing angle, not Skyrim's game camera setting.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULT_FOV = 38.0
DEFAULT_ASPECT = 16 / 9


@dataclass(frozen=True)
class Bounds:
    """Axis-aligned model bounds relative to the reference pivot."""
    min: tuple[float, float, float]
    max: tuple[float, float, float]

    @property
    def center(self) -> tuple[float, float, float]:
        return tuple((a + b) / 2 for a, b in zip(self.min, self.max))

    @property
    def size(self) -> tuple[float, float, float]:
        return tuple(b - a for a, b in zip(self.min, self.max))


def fit_distance(bounds: Bounds, fov: float = DEFAULT_FOV, aspect: float = DEFAULT_ASPECT,
                 margin: float = 1.12, minimum: float = 50.0, maximum: float = 50000.0) -> float:
    """Fit a sphere centered on the CK orbit pivot, not the box center."""
    radius = math.hypot(*(max(abs(a), abs(b)) for a, b in zip(bounds.min, bounds.max)))
    vfov = math.radians(fov)
    hfov = 2 * math.atan(math.tan(vfov / 2) * aspect)
    needed = radius / math.sin(min(vfov, hfov) / 2)
    return round(min(max(needed * margin, minimum), maximum), 1)


# Yaw is a bearing: 0 looks north. The CK's own bearing convention is read back through `camera`; these are the
# four shots a designer usually takes, named by where the camera stands relative to the object.
VIEW_YAWS = {'front': 0.0, 'right': 90.0, 'back': 180.0, 'left': 270.0, 'three_quarter': 45.0}
VIEW_PITCHES = {'front': 8.0, 'right': 8.0, 'back': 8.0, 'left': 8.0, 'three_quarter': 14.0}


def camera_for(bounds: Bounds, view: str = 'three_quarter', fov: float = DEFAULT_FOV,
               aspect: float = DEFAULT_ASPECT, margin: float = 1.12) -> dict:
    """Arguments for the daemon's `look` command that frame `bounds` from `view`."""
    if view not in VIEW_YAWS:
        raise ValueError(f'unknown view {view!r}: {", ".join(VIEW_YAWS)}')
    return {'yaw': VIEW_YAWS[view], 'pitch': VIEW_PITCHES[view], 'distance': fit_distance(bounds, fov, aspect, margin)}
