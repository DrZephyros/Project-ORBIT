"""Dictation zone on a synthetic 3D scene: pinhole camera, 478-point face, fist.

Head frame (cm): origin at the lips, x to image right, y down, z out of the face.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orbit_gestures.dictation_zone import (  # noqa: E402
    FOCAL_RATIO,
    IRIS_GAIN,
    DictationLatch,
    assess_mouth,
)
from orbit_gestures.geometry import Point  # noqa: E402

W, H = 640, 480
F = FOCAL_RATIO * W
MOUTH = (0.0, 2.0, 50.0)


def _camera(local, yaw):
    t = math.radians(yaw)
    right = (math.cos(t), 0.0, math.sin(t))
    forward = (math.sin(t), 0.0, -math.cos(t))
    x, y, z = local
    return (
        MOUTH[0] + x * right[0] + z * forward[0],
        MOUTH[1] + y,
        MOUTH[2] + x * right[2] + z * forward[2],
    )


def _project(p):
    return ((F * p[0] / p[2] + W / 2) / W, (F * p[1] / p[2] + H / 2) / H)


def make_face(yaw=0.0, gaze=None, size=478):
    """`gaze` is where the eyes point (degrees); None means at the camera."""
    eye_mid = _camera((0.0, -7.0, -1.5), yaw)
    camera_yaw = math.degrees(math.atan2(-eye_mid[0], eye_mid[2]))
    gaze = camera_yaw if gaze is None else gaze
    offset = math.sin(math.radians(gaze - yaw)) / IRIS_GAIN * 3.0  # cm in a 3 cm eye
    points = {
        234: (-7.0, -3.0, -7.0), 454: (7.0, -3.0, -7.0),
        10: (0.0, -13.0, -2.0), 152: (0.0, 5.0, -1.0),
        13: (0.0, -0.3, 0.0), 14: (0.0, 0.3, 0.0),
        33: (-4.5, -7.0, -1.5), 133: (-1.5, -7.0, -1.5), 468: (-3.0 + offset, -7.0, -1.5),
        362: (1.5, -7.0, -1.5), 263: (4.5, -7.0, -1.5), 473: (3.0 + offset, -7.0, -1.5),
    }
    ref = _camera((0.0, -3.0, -7.0), yaw)[2]
    face = [Point(0.5, 0.5, 0.0)] * size
    for index, local in points.items():
        if index >= size:
            continue
        p = _camera(local, yaw)
        u, v = _project(p)
        face[index] = Point(u, v, (p[2] - ref) * F / ref / W)
    return face


def make_hand(local, yaw=0.0, closed=True):
    """A right fist (or open hand) whose knuckle block is centred on `local`."""
    centre = _camera(local, yaw)
    offsets = [(0.0, 0.0, 0.0)] * 21
    offsets[0] = (0.0, 5.0, 0.0)
    offsets[1:5] = [(-2.5, 3.5, 0.0), (-3.5, 2.0, 0.0), (-3.0, 1.0, -0.5), (-2.0, 0.8, -1.0)]
    for finger, x in enumerate((-2.4, -0.8, 0.8, 2.4)):
        mcp = 5 + finger * 4
        if closed:
            offsets[mcp:mcp + 4] = [(x, 1.5, 0.0), (x, -1.5, 0.0), (x, -1.0, 1.5), (x, 0.8, 1.2)]
        else:
            offsets[mcp:mcp + 4] = [(x, 1.0, 0.0), (x, -2.5, 0.0), (x, -5.0, 0.0), (x, -7.0, 0.0)]
    hand, world = [], []
    for dx, dy, dz in offsets:
        dx, dy, dz = dx * 1.4, dy * 1.4, dz * 1.4  # real fist size
        p = (centre[0] + dx, centre[1] + dy, centre[2] + dz)
        u, v = _project(p)
        hand.append(Point(u, v, dz * F / centre[2] / W))
        world.append(Point(dx / 100, dy / 100, dz / 100))
    return hand, world


def judge(local, yaw=0.0, gaze=None, closed=True):
    hand, world = make_hand(local, yaw, closed)
    return assess_mouth(hand, world, make_face(yaw, gaze), W, H)


FRONT = (0.0, 0.0, 7.0)


@pytest.mark.parametrize("yaw", [-40, -30, -15, 0, 15, 30, 40])
@pytest.mark.parametrize("gap", [4.0, 8.0, 13.0])
def test_fist_in_front_of_lips_works_at_any_head_angle(yaw, gap):
    reading = judge((0.0, 0.0, gap), yaw)
    assert reading.enter, reading


@pytest.mark.parametrize("local", [(2.5, 1.0, 6.0), (-2.5, -1.0, 6.0), (0.0, 3.5, 7.0)])
def test_a_little_off_centre_is_fine(local):
    assert judge(local).enter


@pytest.mark.parametrize("yaw", [-30, -20, 0, 20, 30])
@pytest.mark.parametrize("side", [-1, 1])
def test_fist_on_a_cheek_never_dictates(yaw, side):
    assert not judge((side * 8.5, -1.0, -2.0), yaw).enter


@pytest.mark.parametrize(
    "local",
    [
        (13.0, 0.0, 7.0),    # well off to the side
        (0.0, 13.0, 4.0),    # chest
        (0.0, 9.5, -2.0),    # propping the chin
        (0.0, -10.0, 5.0),   # forehead
        (0.0, 0.0, 36.0),    # held out toward the camera: that is a grab
    ],
)
def test_elsewhere_does_not_dictate(local):
    assert not judge(local).enter


def test_eye_contact_is_required():
    assert judge(FRONT, yaw=30, gaze=30).reason == "no eye contact"
    assert judge(FRONT, yaw=0, gaze=35).reason == "no eye contact"


def test_open_hand_does_not_dictate():
    assert not judge(FRONT, closed=False).enter


def test_partial_face_cannot_be_judged():
    hand, world = make_hand(FRONT)
    assert assess_mouth(hand, world, make_face(size=400), W, H) is None


def _run(latch, frames, start=0, step=50):
    """frames: (reading, hand_present, listening)."""
    return [latch.update(start + i * step, *frame) for i, frame in enumerate(frames)]


def test_latch_one_gesture_one_session():
    latch = DictationLatch()
    near = judge(FRONT)
    away = judge((0.0, 16.0, 10.0))
    assert _run(latch, [(near, True, False), (near, True, True)]) == [True, True]
    # The session ends while the fist is still there: it must not restart.
    assert not any(_run(latch, [(near, True, False)] * 100, start=200))
    # Flickers shorter than the re-arm time do not re-arm either.
    flicker = [(away, True, False)] * 4 + [(near, True, False)] * 4
    assert not any(_run(latch, flicker * 5, start=6000))
    # Nor does losing sight of the face.
    assert not any(_run(latch, [(None, True, False)] * 30 + [(near, True, False)], start=10000))
    # Lowering the hand does.
    _run(latch, [(away, True, False)] * 14, start=20000)
    assert latch.update(21000, near, True, False)


def test_latch_survives_a_blink_but_not_looking_away():
    latch = DictationLatch()
    near = judge(FRONT)
    blink = judge(FRONT, gaze=45)
    assert latch.update(0, near, True, False)
    assert latch.update(200, blink, True, False)
    assert not latch.update(900, blink, True, False)
    assert not DictationLatch().update(0, blink, True, False)


def test_running_session_ignores_eye_contact_and_small_drift():
    latch = DictationLatch()
    assert latch.update(0, judge((0.0, 0.0, 7.0), gaze=45), True, True)
    assert latch.update(50, judge((7.5, 2.0, 7.0)), True, True)
    assert not latch.update(100, judge((15.0, 2.0, 7.0)), True, True)
