"""Phantom hands on the face, and the other faults reported in the same session.

The phantom and the real hand below are traced from the reported screenshot of
the gesture page (a 480x360 preview of the 640x480 camera frame). They are
approximations of the landmarks, not a recording of them.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import peace_hand_model as model  # noqa: E402
import serve  # noqa: E402
from orbit_gestures.dictation import missing_backend  # noqa: E402
from orbit_gestures.geometry import (  # noqa: E402
    Point,
    balled_fist,
    hand_is_plausible,
    peace_orientation,
)
from orbit_gestures.machine import GestureConfig, MouthGestureMachine, Phase  # noqa: E402
from orbit_gestures.tracker import FrameResult  # noqa: E402
from test_gesture import (  # noqa: E402
    feed,
    make_anatomical_hand,
    make_face,
    make_fist,
    make_hand,
    make_world_hand,
)

ASPECT = 480 / 640


def _px(x: float, y: float) -> Point:
    """A preview-screenshot pixel as a normalised landmark."""
    return Point((x - 415) / 480, (y - 250) / 360)


def _traced(pixels: list[tuple[int, int]]) -> list[Point]:
    return [_px(x, y) for x, y in pixels]


# Wrist, then thumb, index, middle, ring, pinky (four points each).
PHANTOM = _traced([
    (633, 460),
    (630, 468), (624, 473), (618, 476), (612, 478),
    (631, 456), (625, 448), (619, 441), (612, 437),
    (630, 461), (622, 458), (615, 456), (611, 455),
    (628, 466), (620, 465), (612, 463), (607, 463),
    (628, 470), (620, 471), (612, 470), (607, 469),
])
REAL = _traced([
    (814, 507),
    (789, 503), (763, 493), (748, 485), (739, 473),
    (827, 439), (830, 427), (833, 421), (832, 442),
    (793, 433), (794, 418), (793, 403), (795, 459),
    (777, 433), (771, 420), (765, 409), (772, 464),
    (756, 440), (744, 440), (741, 422), (751, 467),
])


def _face() -> list[Point]:
    face = make_face(width=(658 - 569) / 480, cx=(613 - 415) / 480, cy=(430 - 250) / 360)
    lips = _px(617, 462)
    face[13] = Point(lips.x, lips.y - 0.01)
    face[14] = Point(lips.x, lips.y + 0.01)
    return face


def test_the_reported_phantom_is_rejected_and_the_real_hand_is_not() -> None:
    assert not hand_is_plausible(PHANTOM, _face(), ASPECT)
    assert hand_is_plausible(REAL, _face(), ASPECT)


def test_compact_and_sparse_fixtures_stay_plausible() -> None:
    face = make_face()
    for hand in (
        make_fist(Point(0.5, 0.45)),
        make_fist(Point(0.5, 0.45), closed=False),
        make_hand(Point(0.5, 0.4)),
        make_anatomical_hand(Point(0.5, 0.5)),
    ):
        assert hand_is_plausible(hand, face)


def test_a_collapsed_detection_is_not_a_balled_fist() -> None:
    collapsed = [Point(0.5 + p.x * 0.2, 0.5 + p.y * 0.2) for p in PHANTOM]
    assert not hand_is_plausible(collapsed)
    assert not balled_fist(collapsed)


class _Done(Exception):
    pass


class _Tracker:
    capture_description = "synthetic"

    def __init__(self, frames):
        self._frames = list(frames)
        self.grabber = type("Grabber", (), {"failures": 0})()

    async def read_async(self):
        if not self._frames:
            raise _Done
        hands = self._frames.pop(0)
        return None, FrameResult(
            hands=[h for h, _, _ in hands],
            world_hands=[make_world_hand() for _ in hands],
            faces=[_face()],
            face_matrices=[None],
            hand_labels=[label for _, label, _ in hands],
            hand_scores=[score for _, _, score in hands],
            hand_confidence=1.0 if hands else 0.0,
            face_confidence=1.0,
            width=640,
            height=480,
            success=True,
            frame_mean=120.0,
        )

    def reopen_camera(self):
        return False

    def release(self):
        pass


def _run(frames) -> tuple[serve.GestureService, list[dict]]:
    service = serve.GestureService()
    sent: list[dict] = []

    async def fake_broadcast(message, **kwargs):
        sent.append(message)

    tracker = _Tracker(frames)
    service.broadcast = fake_broadcast
    service.tracker = tracker
    service.machine.arm(0)
    real = serve.Tracker
    serve.Tracker = lambda *args, **kwargs: tracker
    try:
        asyncio.run(asyncio.wait_for(service.run(), timeout=30))
    except _Done:
        pass
    finally:
        serve.Tracker = real
    return service, sent


def test_the_frame_loop_never_sees_a_phantom() -> None:
    seen: list[FrameResult] = []
    original = serve.GestureService._drop_implausible_hands

    def spy(self, result, aspect, now):
        out = original(self, result, aspect, now)
        seen.append(out)
        return out

    serve.GestureService._drop_implausible_hands = spy
    try:
        # The phantom is listed first, scores higher and is labelled like the
        # real hand - on both sides.
        for label in ("Right", "Left"):
            seen.clear()
            _run([[(PHANTOM, label, 0.99), (REAL, label, 0.80)]] * 8)
            assert seen and all(r.hands == [REAL] for r in seen)
            assert all(r.hand_labels == [label] and r.hand_scores == [0.80] for r in seen)
            assert all(len(r.world_hands) == 1 for r in seen)
    finally:
        serve.GestureService._drop_implausible_hands = original


def test_a_phantom_alone_is_no_hand_at_all() -> None:
    _, sent = _run([[(PHANTOM, "Right", 0.99)]] * 20)
    statuses = [m for m in sent if m.get("type") == "status"]
    assert statuses
    assert not any(m.get("handDetected") for m in statuses)
    assert not any(str(m.get("kind", "")).startswith("dictation") for m in sent)


def _listening() -> MouthGestureMachine:
    machine = MouthGestureMachine(GestureConfig(hold_ms=200))
    machine.arm(0)
    for t in range(0, 300, 33):
        feed(machine, t, at_mouth=True, distance=0.1)
    assert machine.phase is Phase.LISTENING
    return machine


def test_a_brief_hand_dropout_does_not_end_dictation() -> None:
    machine = _listening()
    events = []
    for t in range(330, 930, 60):
        events += feed(machine, t, hand=False, distance=float("inf"))
    events += feed(machine, 960, at_mouth=True, distance=0.1)
    assert "dictation.stop" not in [e.kind for e in events]
    assert machine.phase is Phase.LISTENING


def test_a_hand_that_stays_gone_still_ends_dictation() -> None:
    machine = _listening()
    events = []
    for t in range(330, 1500, 60):
        events += feed(machine, t, hand=False, distance=float("inf"))
    assert "dictation.stop" in [e.kind for e in events]


def test_left_swipe_travel_survives_a_short_dropout() -> None:
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)
    events = []
    t = 0
    for step in range(9):
        t += 50
        # One frame in the middle reads as an open hand.
        events += feed(
            machine, t, hand=False, face=True, left_fist=step != 4,
            left_pointer=(0.30 + step * 0.03, 0.5),
        )
    switches = [e for e in events if e.kind == "desktop.switch"]
    assert [e.detail["direction"] for e in switches] == ["right"]


def test_a_naturally_angled_right_hand_sign_is_accepted() -> None:
    def mirrored(points):
        return [model.P(-p.x, p.y, p.z) for p in points]

    for yaw, expected in ((73, True), (90, False), (180, False)):
        world = mirrored(model.rotate(model.build_hand(model.V), 0, yaw, 0))
        ok, palm, _ = peace_orientation(model.project(world), world, "Right")
        assert ok is expected, f"yaw {yaw}: palm={palm:+.2f}"


def test_a_missing_dictation_backend_names_the_interpreter() -> None:
    reason = missing_backend(("orbit_no_such_module",))
    assert reason is not None
    assert sys.executable in reason and "pip install" in reason
