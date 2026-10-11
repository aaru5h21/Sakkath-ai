"""Gesture geometry, classification and smoothing (no camera/MediaPipe)."""

import pytest

from jarvis.vision.gestures.classifier import (
    GESTURE_FIST,
    GESTURE_OPEN_PALM,
    GESTURE_PINCH,
    GESTURE_POINT,
    GestureClassifier,
)
from jarvis.vision.gestures.landmarks import (
    build_pose,
    dist,
    extended_flags,
    palm_center,
    pinch_distance,
)
from jarvis.vision.gestures.smoothing import DebouncedEmitter, EMA, SwipeDetector


def _hand(ex):
    """Build 21 synthetic landmarks. ``ex`` = (thumb,index,middle,ring,pinky)."""
    pts = [[0.0, 0.0, 0.0] for _ in range(21)]
    for i, mcp in enumerate((5, 9, 13, 17)):
        pts[mcp] = [0.1 + i * 0.1, 0.2, 0.0]
    for f, (pip, dip, tip) in enumerate(((6, 7, 8), (10, 11, 12), (14, 15, 16), (18, 19, 20))):
        base = 0.1 + f * 0.1
        pts[pip] = [base, 0.25, 0.0]
        if ex[f + 1]:                       # extended → tip far from wrist
            pts[dip] = [base, 0.35, 0.0]
            pts[tip] = [base, 0.45, 0.0]
        else:                               # folded → tip curled back to wrist
            pts[dip] = [base, 0.15, 0.0]
            pts[tip] = [base, 0.05, 0.0]
    # thumb folded across the palm (tip closer to the pinky MCP than the IP)
    pts[1] = [0.00, 0.15, 0.0]
    pts[2] = [0.02, 0.20, 0.0]
    pts[3] = [0.06, 0.25, 0.0]
    pts[4] = [0.09, 0.28, 0.0]
    return pts


def test_dist_and_palm_center():
    assert dist([0, 0, 0], [3, 4, 0]) == pytest.approx(5.0)
    center = palm_center(_hand((False, False, False, False, False)))
    assert 0.0 < center[0] < 1.0 and 0.0 < center[1] < 1.0


def test_finger_extension_flags():
    flags = extended_flags(_hand((False, True, False, False, False)))
    assert flags[1] is True
    assert flags[2] is False and flags[3] is False and flags[4] is False


def test_pinch_distance_small_when_thumb_meets_index():
    pts = _hand((True, True, False, False, False))
    pts[4] = list(pts[8])                   # thumb tip on index tip
    assert pinch_distance(pts) < 0.05


def test_classifier_point_and_fist_and_open():
    clf = GestureClassifier()
    assert clf.classify(_hand((False, True, False, False, False))).gesture == GESTURE_POINT
    assert clf.classify(_hand((False, False, False, False, False))).gesture == GESTURE_FIST
    assert clf.classify(_hand((False, True, True, True, True))).gesture == GESTURE_OPEN_PALM


def test_pinch_hysteresis():
    clf = GestureClassifier(pinch_on=0.34, pinch_off=0.46)
    pose_pinch = build_pose(_hand((True, True, False, False, False)))
    pose_pinch.pinch = 0.30
    assert clf.classify_pose(pose_pinch).gesture == GESTURE_PINCH

    # between the thresholds → stays pinching (hysteresis)
    pose_mid = build_pose(_hand((True, True, False, False, False)))
    pose_mid.pinch = 0.40
    frame = clf.classify_pose(pose_mid)
    assert frame.gesture == GESTURE_PINCH and frame.pinching is True

    # above OFF → releases
    pose_off = build_pose(_hand((True, True, False, False, False)))
    pose_off.pinch = 0.60
    assert clf.classify_pose(pose_off).pinching is False


def test_ema_converges():
    ema = EMA(alpha=0.5)
    assert ema.update(1.0) == 1.0
    ema.update(0.0)
    assert 0.0 < ema.get() < 1.0
    for _ in range(30):
        ema.update(10.0)
    assert ema.get() == pytest.approx(10.0, abs=1e-3)


def test_ema_rejects_bad_alpha():
    with pytest.raises(ValueError):
        EMA(alpha=0.0)


def test_debounced_emitter():
    d = DebouncedEmitter(default_cooldown_s=0.5, cooldowns={"pinch": 0.2})
    assert d.allow("pinch", 0.0) is True
    assert d.allow("pinch", 0.1) is False
    assert d.allow("pinch", 0.25) is True
    assert d.allow("other", 0.3) is True
    assert d.allow("other", 0.6) is False       # within the 0.5 s cooldown
    assert d.allow("other", 0.9) is True


def _feed_all(detector, points):
    events = []
    for x, y, t in points:
        ev = detector.feed(x, y, t)
        if ev is not None:
            events.append(ev)
    return events


def test_swipe_right_and_left():
    d = SwipeDetector(threshold=0.2, window_s=0.5, max_duration_s=0.9, cooldown_s=0.0)
    right = _feed_all(d, [(0.1, 0.5, 0.00), (0.3, 0.5, 0.05), (0.6, 0.5, 0.10)])
    assert right and right[0].direction == "SWIPE_RIGHT"

    d.reset()
    left = _feed_all(d, [(0.8, 0.5, 0.00), (0.6, 0.5, 0.05), (0.3, 0.5, 0.10)])
    assert left and left[0].direction == "SWIPE_LEFT"


def test_swipe_up_down():
    d = SwipeDetector(threshold=0.2, window_s=0.5, max_duration_s=0.9, cooldown_s=0.0)
    # image y grows downward → smaller y is "up"
    up = _feed_all(d, [(0.5, 0.8, 0.00), (0.5, 0.5, 0.05), (0.5, 0.3, 0.10)])
    assert up and up[0].direction == "SWIPE_UP"


def test_swipe_below_threshold_is_none():
    d = SwipeDetector(threshold=0.3)
    evs = _feed_all(d, [(0.5, 0.5, 0.0), (0.55, 0.5, 0.05), (0.6, 0.5, 0.1)])
    assert evs == []
