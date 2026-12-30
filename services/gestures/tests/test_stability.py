"""Reproductions of: left/right confusion, zig-zag cursor, glitchy scrolling."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import serve  # noqa: E402
from orbit_gestures.geometry import Point, pointer_anchor  # noqa: E402
from orbit_gestures.machine import MouthGestureMachine  # noqa: E402
from orbit_gestures.stability import HandIdentity, PalmStabilizer, ScrollLatch  # noqa: E402
from test_frame_loop import FakeTracker, _Exhausted  # noqa: E402
from test_gesture import (  # noqa: E402
    make_anatomical_hand,
    make_relaxed_fist,
    make_scroll_hand,
    make_world_hand,
)


def test_a_flipped_label_does_not_change_the_hand() -> None:
    identity = HandIdentity()
    now = 0
    for _ in range(20):
        now += 33
        assert identity.assign([(0.6, 0.5)], ["Right"], now) == ["Right"]
    for _ in range(10):  # a third of a second of wrong labels
        now += 33
        assert identity.assign([(0.6, 0.5)], ["Left"], now) == ["Right"]


def test_no_side_change_while_a_gesture_is_held() -> None:
    identity = HandIdentity()
    identity.assign([(0.6, 0.5)], ["Right"], 0)
    for i in range(1, 60):
        assert identity.assign([(0.6, 0.5)], ["Left"], i * 33, locked=True) == ["Right"]


def test_two_hands_are_never_both_right() -> None:
    identity = HandIdentity()
    for i in range(10):
        identity.assign([(0.7, 0.5)], ["Right"], i * 33)
    for i in range(10, 20):
        labels = identity.assign([(0.7, 0.5), (0.2, 0.5)], ["Right", "Right"], i * 33)
    assert labels == ["Right", "Left"]


def test_a_new_left_hand_is_confirmed_before_it_can_act() -> None:
    identity = HandIdentity()
    seen = [identity.assign([(0.2, 0.5)], ["Left"], i * 33)[0] for i in range(6)]
    assert seen[:3] == ["", "", ""] and seen[-1] == "Left"


def _shift(hand, index, dx, dy):
    moved = list(hand)
    p = moved[index]
    moved[index] = Point(p.x + dx, p.y + dy, p.z)
    return moved


def test_a_jumping_pinky_knuckle_does_not_zig_zag_the_cursor() -> None:
    hand = make_anatomical_hand(Point(0.5, 0.55), curled=False)
    closing = make_relaxed_fist(0.5, 0.55)
    palm = PalmStabilizer()
    now = 0
    for _ in range(10):
        now += 33
        palm.update(hand, None, now)
    raw, steady = [], []
    for i in range(20):
        now += 33
        noisy = _shift(closing, 17, 0.04 if i % 2 else -0.04, 0.0)
        raw.append(pointer_anchor(noisy).x)
        steady.append(palm.update(noisy, None, now)[0])

    def wobble(values):
        return max(values[5:]) - min(values[5:])

    assert wobble(steady) < wobble(raw) * 0.25, (wobble(steady), wobble(raw))


def test_an_open_hand_keeps_the_exact_anchor() -> None:
    hand = make_anatomical_hand(Point(0.4, 0.5), curled=False)
    result = PalmStabilizer().update(hand, None, 0)
    anchor = pointer_anchor(hand)
    assert abs(result[0] - anchor.x) < 1e-9 and abs(result[1] - anchor.y) < 1e-9


def test_the_scroll_pose_survives_flicker() -> None:
    hand = make_scroll_hand(0.5, 0.55)
    latch = ScrollLatch()
    latch.update(hand, None, True, 0)
    assert latch.update(hand, None, True, 33)
    for i in range(2, 30):  # the detector only agrees every other frame
        assert latch.update(hand, None, i % 2 == 0, i * 33)
    fist = make_relaxed_fist(0.5, 0.55)
    for i in range(30, 40):
        latch.update(fist, None, False, i * 33)
    assert not latch.on


def test_a_right_fist_grab_never_moves_left_hand_things() -> None:
    machine = MouthGestureMachine()
    machine.arm(0)
    kinds: list[str] = []
    for i in range(40):
        events = machine.update(
            i * 33,
            at_mouth=False,
            in_front=True,
            hand_visible=True,
            face_visible=True,
            distance=1.6,
            pointer=(0.5, 0.5),
            left_fist=True,
            left_three_pinch=i % 2 == 0,
            left_pointer=(0.2 + i * 0.01, 0.5),
            left_visible=True,
        )
        kinds += [e.kind for e in events]
    assert "window.grab" in kinds
    assert not [k for k in kinds if k.startswith("window.cycle") or k == "desktop.switch"], kinds


def test_the_service_keeps_a_relabelled_right_fist_right() -> None:
    service = serve.GestureService()
    service.machine.arm(0)
    open_hand = make_anatomical_hand(Point(0.6, 0.55), curled=False)
    fist = make_relaxed_fist(0.6, 0.55)
    world = make_world_hand()
    frames = [(open_hand, world, "Right")] * 20
    # MediaPipe calls the closing fist "Left" most of the time.
    for i in range(30):
        frames.append((fist, world, "Right" if i % 4 == 0 else "Left"))
    tracker = FakeTracker(frames)
    sent: list[dict] = []

    async def broadcast(message, **kwargs):
        sent.append(message)

    service.broadcast = broadcast
    service.tracker = tracker
    real = serve.Tracker
    serve.Tracker = lambda *a, **k: tracker
    try:
        asyncio.run(asyncio.wait_for(service.run(), timeout=60))
    except _Exhausted:
        pass
    finally:
        serve.Tracker = real

    assert service.frames == len(frames) + 1 or service.frames >= len(frames)
    assert not service._left_fist_last, "the right fist was read as a left fist"
    assert not service._left_pinch.on
