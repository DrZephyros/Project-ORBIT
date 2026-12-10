"""Regressions from the live session where a fist clicked and a left V was refused.

Both cases were read straight out of the gesture service log, so these tests use
the exact numbers the camera produced rather than a hand-built approximation.

1. A relaxed right fist measured `curls=[0.61 0.81 0.75 0.52]` while the user was
   grabbing. `FIST_STRONG_CURL` was 0.80, so the 0.75 ring finger did not clear
   the bar and `fist_pose` said "not a fist". `detect_pointer` then fell through
   to the thumb-index distance and emitted `pointer.press` mid-grab.
2. A left-hand peace sign measured `palm=+0.99` and was logged as "back of the
   hand", because `peace_orientation` flipped the sign for a Left label. After
   the tracker mirrors the frame both hands have the same chirality, so the sign
   is not per-hand; the magnitude is.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import orbit_gestures.geometry as geometry  # noqa: E402
from orbit_gestures.geometry import Point, peace_orientation  # noqa: E402
from orbit_gestures.machine import MouthGestureMachine  # noqa: E402
from test_gesture import make_anatomical_hand, make_face, make_peace_hand, make_world_hand  # noqa: E402


def test_every_logged_grab_attempt_is_a_grab(monkeypatch) -> None:
    """The eight fist poses from the live "grabbing windows does not work" session.

    Each line is the `curls=[index middle ring pinky]` the service printed while
    the user was making a grab. The middle finger is the one that separates a
    fist from a V sign, and the outer pair is allowed to be loose because a
    relaxed grab holds it that way.
    """
    poses = [
        [0.54, 0.58, 0.52, 0.29],
        [0.38, 0.32, 0.34, 0.13],
        [0.40, 0.47, 0.32, 0.08],
        [0.49, 0.52, 0.40, 0.20],
        [0.53, 0.65, 0.50, 0.44],
        [0.51, 0.60, 0.56, 0.29],
        [0.69, 0.72, 0.60, 0.46],
        [0.68, 0.61, 0.52, 0.38],
    ]
    for curls in poses:
        monkeypatch.setattr(
            geometry, "_closure_curls", lambda hand, world_hand=None, c=curls: list(c)
        )
        assert geometry.fist_pose(
            [object()] * 21, curl_threshold=geometry.GRAB_CURL_THRESHOLD
        ), curls


def test_a_natural_pinch_is_not_a_grab(monkeypatch) -> None:
    """The pinch fixture that must keep clicking, not grabbing.

    Touching the thumb to the index pulls the middle finger down with it, so the
    outer fingers are genuinely closed. The shared (strict) gate has to reject it;
    the lenient grab gate is only used on purpose-built grab poses.
    """
    monkeypatch.setattr(
        geometry, "_closure_curls", lambda hand, world_hand=None: [0.89, 0.80, 0.60, 0.45]
    )
    assert not geometry.fist_pose([object()] * 21)


def test_a_balled_fist_survives_hidden_fingertips(monkeypatch) -> None:
    """A tight fist hides its tips, so the curl reading can say "open". Reach knows.

    Reported: *"When I fully curl my fist into a ball it doesn't work. A very loose
    fist works."* Both curl estimators can place an occluded fingertip where an
    extended one would be. `balled_fist` uses tip-to-wrist reach instead, and the
    thumb-distance band keeps a click and an open hand out.
    """
    hand = make_anatomical_hand(Point(0.80, 0.50), curled=True)
    face = make_face()
    monkeypatch.setattr(
        geometry, "_closure_curls", lambda h, world_hand=None: [0.0, 0.0, 0.0, 0.0]
    )

    assert geometry.balled_fist(hand)
    reading = geometry.detect_fist(
        hand, face, curl_threshold=geometry.GRAB_CURL_THRESHOLD
    )
    assert reading.curled and reading.in_front, reading.reason

    pointer = geometry.detect_pointer(
        hand, fist_curl_threshold=geometry.GRAB_CURL_THRESHOLD
    )
    assert pointer.hand_visible and not pointer.pinch and pointer.reason == "fist"

    # The shared strict gate must not pick up the fallback: a resting hand is
    # still refused, which is what the "shared gate" regression test covers.
    assert not geometry.detect_fist(hand, face).curled


def test_an_open_hand_is_not_a_balled_fist() -> None:
    hand = make_anatomical_hand(Point(0.80, 0.50), curled=False)
    assert not geometry.balled_fist(hand)


def test_a_click_is_not_a_balled_fist() -> None:
    from test_gesture import HAND_MIDDLE_TIP, HAND_THUMB_TIP, make_pointing_hand

    hand = make_pointing_hand(0.5, 0.5, pinched=True)
    thumb = hand[HAND_THUMB_TIP]
    hand[HAND_MIDDLE_TIP] = Point(thumb.x + 0.03, thumb.y)

    assert not geometry.balled_fist(hand)


def test_the_logged_relaxed_fist_is_a_fist(monkeypatch) -> None:
    curls = [0.61, 0.81, 0.75, 0.52]
    monkeypatch.setattr(
        geometry, "_closure_curls", lambda hand, world_hand=None: list(curls)
    )

    assert geometry.fist_pose([object()] * 21, curl_threshold=geometry.GRAB_CURL_THRESHOLD)


def test_a_logged_grab_pose_actually_grabs_a_window(monkeypatch) -> None:
    """End to end: the live curls must reach `window.grab`, not just `fist_pose`."""
    monkeypatch.setattr(
        geometry, "_closure_curls", lambda hand, world_hand=None: [0.53, 0.65, 0.50, 0.44]
    )
    hand = make_anatomical_hand(Point(0.80, 0.50), curled=False)
    face = make_face()
    machine = MouthGestureMachine()
    machine.arm(0)

    events = []
    for now in range(0, 800, 33):
        reading = geometry.detect_fist(
            hand, face, curl_threshold=geometry.GRAB_CURL_THRESHOLD
        )
        events.extend(
            machine.update(
                now,
                at_mouth=reading.at_mouth,
                in_front=reading.in_front,
                hand_visible=reading.hand_visible,
                face_visible=reading.face_visible,
                distance=reading.distance,
                confidence=1.0,
                curl=reading.curl,
            )
        )

    assert any(event.kind == "window.grab" for event in events), [e.kind for e in events]


def test_a_pinch_or_peace_sign_is_still_not_a_fist(monkeypatch) -> None:
    # A real pinch keeps the ring and pinky open; the middle is what decides.
    monkeypatch.setattr(
        geometry, "_closure_curls", lambda hand, world_hand=None: [1.0, 0.95, 0.05, 0.03]
    )
    assert not geometry.fist_pose([object()] * 21, curl_threshold=geometry.GRAB_CURL_THRESHOLD)

    # A V sign raises the middle finger, so it can never reach the fist gate.
    monkeypatch.setattr(
        geometry, "_closure_curls", lambda hand, world_hand=None: [0.10, 0.12, 0.85, 0.90]
    )
    assert not geometry.fist_pose([object()] * 21, curl_threshold=geometry.GRAB_CURL_THRESHOLD)


def test_a_left_hand_palm_forward_presents_a_peace_sign() -> None:
    hand = make_peace_hand(Point(0.5, 0.5), ring_curl=0.90, pinky_curl=0.90)
    # The synthetic hand is the right-hand model; a left hand winds the other way,
    # so mirror x. Live, a palm-forward left hand reads about -0.89 and used to be
    # refused as "back of the hand".
    world = [Point(-p.x, p.y, p.z) for p in make_world_hand()]

    ok, palm_dot, tilt = peace_orientation(hand, world, handedness="Left")

    assert palm_dot < -0.9, "the fixture is not palm-forward for a left hand"
    assert tilt < 20, "the fixture is not upright"
    assert ok, "a palm-forward left V sign was refused"
