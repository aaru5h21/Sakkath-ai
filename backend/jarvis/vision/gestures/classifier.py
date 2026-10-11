"""Landmarks → high-level gesture labels (pure, deterministic, testable).

Priority: PINCH > POINT > FIST > OPEN_PALM > NONE, with hysteresis on the
pinch threshold so a jittery thumb cannot flicker between states.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from jarvis.vision.gestures.landmarks import HandPose, Point, build_pose

# Hysteresis: pinch engages below PINCH_ON, releases above PINCH_OFF.
PINCH_ON = 0.34
PINCH_OFF = 0.46

GESTURE_NONE = "NONE"
GESTURE_OPEN_PALM = "HAND_OPEN"
GESTURE_FIST = "FIST"
GESTURE_POINT = "POINT"
GESTURE_PINCH = "PINCH"


@dataclass(slots=True)
class GestureFrame:
    """One classified (still unsmoothed) observation."""

    gesture: str
    pinch: float
    pinching: bool
    palm: tuple[float, float]
    confidence: float
    handedness: str
    count: int
    orientation_deg: float

    @property
    def is_active(self) -> bool:
        return self.gesture != GESTURE_NONE


class GestureClassifier:
    """Stateful only for pinch hysteresis — everything else is stateless."""

    def __init__(self, pinch_on: float = PINCH_ON, pinch_off: float = PINCH_OFF) -> None:
        self.pinch_on = pinch_on
        self.pinch_off = pinch_off
        self._pinching = False

    def reset(self) -> None:
        self._pinching = False

    def classify(self, landmarks: Sequence[Point], handedness: str = "Right",
                 confidence: float = 1.0) -> GestureFrame:
        pose = build_pose(landmarks, handedness, confidence)
        return self.classify_pose(pose)

    def classify_pose(self, pose: HandPose) -> GestureFrame:
        if self._pinching:
            self._pinching = pose.pinch < self.pinch_off
        else:
            self._pinching = pose.pinch < self.pinch_on

        index, middle, ring, pinky = pose.extended[1], pose.extended[2], \
            pose.extended[3], pose.extended[4]

        if self._pinching:
            gesture = GESTURE_PINCH
        elif index and not middle and not ring and not pinky:
            gesture = GESTURE_POINT
        elif pose.count == 0:
            gesture = GESTURE_FIST
        elif index and middle and ring and pinky:
            gesture = GESTURE_OPEN_PALM
        else:
            gesture = GESTURE_NONE

        return GestureFrame(
            gesture=gesture,
            pinch=pose.pinch,
            pinching=self._pinching,
            palm=pose.palm,
            confidence=pose.confidence,
            handedness=pose.handedness,
            count=pose.count,
            orientation_deg=pose.orientation_deg,
        )
