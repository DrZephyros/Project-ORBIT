"""A window that is being dragged must not be dropped by face loss.

Reported: *"Dragging windows around not working good enough."*

Sweeping a window across the screen passes the hand in front of the face. If the
face landmarker loses the face for longer than the tracking grace, the old code
ended the grab (the machine emitted `gesture.reset`, and `detect_fist` answered
"no face" = not in front). The window stopped following and had to be picked up
again. The grab is a hand-only gesture: once the window is held, the face only
ever supplied the distance to the mouth, which no longer matters.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orbit_gestures.geometry import GRAB_CURL_THRESHOLD, Point, detect_fist  # noqa: E402
from orbit_gestures.machine import MouthGestureMachine  # noqa: E402
from test_gesture import make_face  # noqa: E402


def _closed_hand(x: float = 0.5, y: float = 0.7) -> list[Point]:
    """A hand with every fingertip drawn back toward the palm."""
    hand = [Point(x, y) for _ in range(21)]
    hand[0] = Point(x, y + 0.18)
    for i, (mcp, tip) in enumerate(((5, 8), (9, 12), (13, 16), (17, 20))):
        offset = (-0.06, -0.02, 0.02, 0.06)[i]
        hand[mcp] = Point(x + offset, y - 0.02)
        hand[mcp + 1] = Point(x + offset, y - 0.075)
        hand[mcp + 2] = Point(x + offset, y - 0.04)
        hand[tip] = Point(x + offset, y + 0.02)
    return hand


def test_a_pinch_misread_does_not_end_a_held_grab() -> None:
    """A moving fist looks like a pinch; once held, that must not drop the window.

    Reported: *"It doesn't work when I grab it; only as I release the fist it
    moves briefly."* Moving the hand brings the thumb next to the index, so
    `detect_pointer` reports a pinch. `detect_fist` short-circuits on `pinching`,
    answered "not curled", and after the 300 ms release grace the grab ended.
    The service now passes `pinching=False` whenever a grab is already held.
    """
    hand = _closed_hand(x=0.82, y=0.5)
    face = make_face()
    machine = MouthGestureMachine()
    machine.arm(0)

    def feed(now: int) -> list:
        # From 700 ms on, the pointer reading says "pinch" (a moving fist brings
        # the thumb beside the index). The service passes it to `detect_fist`
        # only while no grab is held, which is what keeps the drag alive.
        raw_pinch = now >= 700
        pinching = raw_pinch and not machine.grab_active
        reading = detect_fist(
            hand,
            face,
            curl_threshold=GRAB_CURL_THRESHOLD,
            pinching=pinching,
            held=machine.grab_active,
        )
        return machine.update(
            now,
            at_mouth=reading.at_mouth,
            in_front=reading.in_front,
            hand_visible=reading.hand_visible,
            face_visible=reading.face_visible,
            distance=reading.distance,
            confidence=1.0,
            curl=reading.curl,
        )

    for t in (0, 200, 400, 600):
        feed(t)
    assert machine.grab_active, "the grab never started"

    events = []
    for t in range(700, 2000, 100):
        events.extend(feed(t))

    assert machine.grab_active, "a pinch misread ended the drag"
    assert not any(e.kind == "window.release" for e in events)


def test_a_held_grab_survives_losing_the_face() -> None:
    hand = _closed_hand()

    assert detect_fist(hand, None, held=True).in_front
    # Without a grab, "no face" remains "do not start one": there is no scale to
    # measure the mouth distance with, and the chin rule has nothing to measure.
    assert not detect_fist(hand, None, held=False).in_front


def test_the_machine_does_not_reset_a_grab_when_the_face_vanishes() -> None:
    machine = MouthGestureMachine()
    machine.arm(0)

    machine.update(
        0, at_mouth=False, in_front=True, hand_visible=True,
        face_visible=True, distance=1.5, curl=1.0,
    )
    machine.update(
        520, at_mouth=False, in_front=True, hand_visible=True,
        face_visible=True, distance=1.5, curl=1.0,
    )
    assert machine.grab_active, "the grab never started"

    # 1.2 s with the hand still there but the face gone - well past the 400 ms
    # tracking grace that used to cancel everything.
    events = []
    for t in (700, 1000, 1300, 1600):
        events.extend(
            machine.update(
                t, at_mouth=False, in_front=True, hand_visible=True,
                face_visible=False, distance=float("inf"), curl=1.0,
            )
        )

    assert machine.grab_active, "face loss ended the drag"
    assert not any(e.kind == "gesture.reset" for e in events), "the gesture was reset"


def test_losing_the_hand_still_ends_the_grab() -> None:
    machine = MouthGestureMachine()
    machine.arm(0)
    machine.update(
        0, at_mouth=False, in_front=True, hand_visible=True,
        face_visible=True, distance=1.5, curl=1.0,
    )
    machine.update(
        520, at_mouth=False, in_front=True, hand_visible=True,
        face_visible=True, distance=1.5, curl=1.0,
    )
    assert machine.grab_active

    # The hand itself leaving is a real release; only the *face* is optional.
    events = []
    for t in (700, 1100, 1500):
        events.extend(
            machine.update(
                t, at_mouth=False, in_front=False, hand_visible=False,
                face_visible=False, distance=float("inf"), curl=0.0,
            )
        )

    assert not machine.grab_active
    assert any(e.kind == "gesture.reset" for e in events)
