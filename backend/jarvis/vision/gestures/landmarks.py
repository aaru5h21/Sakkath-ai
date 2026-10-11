"""Pure geometry over MediaPipe's 21-point hand landmarks.

No OpenCV/MediaPipe imports here — everything is plain math on
``[(x, y, z), ...]`` lists, so this module is fully unit-testable.

Landmark indices::

    0  wrist
    1-4   thumb  (CMC, MCP, IP, TIP)
    5-8   index  (MCP, PIP, DIP, TIP)
    9-12  middle
    13-16 ring
    17-20 pinky
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

Point = Sequence[float]          # (x, y, z) — only [0] and [1] are used

FINGER_TIPS = (4, 8, 12, 16, 20)
FINGER_PIPS = (3, 6, 10, 14, 18)
FINGER_MCPS = (2, 5, 9, 13, 17)
FINGER_NAMES = ("thumb", "index", "middle", "ring", "pinky")


def dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def hand_scale(landmarks: Sequence[Point]) -> float:
    """Length used to normalize distances: wrist → middle-finger MCP."""
    scale = dist(landmarks[0], landmarks[9])
    return scale if scale > 1e-6 else 1e-6


def palm_center(landmarks: Sequence[Point]) -> tuple[float, float]:
    pts = (0, 5, 9, 13, 17)
    return (
        sum(landmarks[i][0] for i in pts) / len(pts),
        sum(landmarks[i][1] for i in pts) / len(pts),
    )


def pinch_distance(landmarks: Sequence[Point]) -> float:
    """Thumb-tip ↔ index-tip distance normalized by hand size (≈0..1+)."""
    return dist(landmarks[4], landmarks[8]) / hand_scale(landmarks)


def finger_extended(landmarks: Sequence[Point], finger: int) -> bool:
    """Is finger ``0=thumb … 4=pinky`` extended?

    Four non-thumb fingers: tip is farther from the wrist than the PIP joint.
    Thumb: tip is farther from the pinky MCP than the thumb IP joint
    (works for both hand orientations, unlike a pure x-axis test).
    """
    if finger == 0:
        tip_further = dist(landmarks[4], landmarks[17]) > dist(landmarks[3], landmarks[17])
        spread = dist(landmarks[4], landmarks[17]) / hand_scale(landmarks)
        return tip_further and spread > 0.6
    tip = FINGER_TIPS[finger]
    pip = FINGER_PIPS[finger]
    return dist(landmarks[tip], landmarks[0]) > dist(landmarks[pip], landmarks[0]) * 1.08


def extended_flags(landmarks: Sequence[Point]) -> tuple[bool, ...]:
    return tuple(finger_extended(landmarks, i) for i in range(5))


def extended_count(landmarks: Sequence[Point]) -> int:
    return sum(1 for flag in extended_flags(landmarks) if flag)


def hand_orientation_deg(landmarks: Sequence[Point]) -> float:
    """Angle of the wrist → middle-MCP vector, degrees (0 = pointing up)."""
    wrist, middle = landmarks[0], landmarks[9]
    angle = math.degrees(math.atan2(middle[0] - wrist[0], wrist[1] - middle[1]))
    return (angle + 360.0) % 360.0


@dataclass(slots=True)
class HandPose:
    palm: tuple[float, float]
    pinch: float              # normalized pinch distance
    extended: tuple[bool, ...]
    count: int
    orientation_deg: float
    handedness: str
    confidence: float


def build_pose(landmarks: Sequence[Point], handedness: str = "Right",
               confidence: float = 1.0) -> HandPose:
    return HandPose(
        palm=palm_center(landmarks),
        pinch=pinch_distance(landmarks),
        extended=extended_flags(landmarks),
        count=extended_count(landmarks),
        orientation_deg=hand_orientation_deg(landmarks),
        handedness=handedness,
        confidence=confidence,
    )
