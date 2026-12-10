"""The whole frame loop, driven with synthetic hands and no camera.

Reported: *"The gesture service stopped unexpectedly (1) ... TypeError: 'Point'
object is not subscriptable."*

Nothing in the suite ran `GestureService.run` end to end, so a crash that only
happens once a hand is actually in front of the camera - the auto-centre
learning a neutral point from `pointer_anchor`, which returns a `Point`, then
indexing those samples as tuples - survived until the user hit it.

This drives the real loop with a fake tracker through every pose the pipeline
branches on: open hand, pinch, fist, three-finger scroll, the left hand's
switcher pinch, no hand at all, and a re-entry after a gap.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import serve  # noqa: E402
from orbit_gestures.geometry import Point, pointer_position  # noqa: E402
from orbit_gestures.tracker import FrameResult  # noqa: E402
from test_gesture import (  # noqa: E402
    make_anatomical_hand,
    make_face,
    make_folded_three_finger_pinch,
    make_relaxed_fist,
    make_scroll_hand,
    make_world_hand,
)


class FakeTracker:
    """Stands in for the camera and the landmarkers."""

    capture_description = "synthetic"

    def __init__(self, frames):
        self._frames = frames
        self._i = 0
        self.grabber = type("Grabber", (), {"failures": 0})()

    async def read_async(self):
        if self._i >= len(self._frames):
            raise _Exhausted
        hand, world, label = self._frames[self._i]
        self._i += 1
        return object(), FrameResult(
            hands=[hand] if hand else [],
            world_hands=[world] if world else [],
            faces=[make_face()],
            face_matrices=[None],
            hand_labels=[label] if hand else [],
            hand_scores=[0.9] if hand else [],
            hand_confidence=1.0 if hand else 0.0,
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


class _Exhausted(Exception):
    pass


def _frames():
    open_hand = make_anatomical_hand(Point(0.5, 0.55), curled=False)
    world = make_world_hand()
    frames = []
    # Enough for the auto-centre to learn a neutral point - the path that crashed.
    frames += [(open_hand, world, "Right")] * 12
    frames += [(make_anatomical_hand(Point(0.5, 0.55), pinching=True), world, "Right")] * 6
    frames += [(make_relaxed_fist(0.5, 0.55), world, "Right")] * 30
    frames += [(make_scroll_hand(0.5, 0.55), world, "Right")] * 8
    frames += [(make_folded_three_finger_pinch(0.3, 0.5), world, "Left")] * 8
    frames += [(None, None, "")] * 6
    frames += [(open_hand, world, "Right")] * 10
    return frames


def test_the_frame_loop_survives_every_pose() -> None:
    service = serve.GestureService()
    # Force the auto-centre path: a deliberate calibration short-circuits it.
    service.calibration = None
    sent: list[dict] = []

    async def fake_broadcast(message, **kwargs):
        sent.append(message)

    tracker = FakeTracker(_frames())
    service.broadcast = fake_broadcast
    service.tracker = tracker

    real_tracker = serve.Tracker
    serve.Tracker = lambda *args, **kwargs: tracker
    try:
        asyncio.run(asyncio.wait_for(service.run(), timeout=60))
    except _Exhausted:
        pass
    finally:
        serve.Tracker = real_tracker

    assert service.frames > 0, "the loop never processed a frame"
    assert service._auto_center is not None, "the neutral point was never learned"
    assert any(m.get("type") == "status" for m in sent), "no status frame went out"


def test_a_flipped_label_does_not_freeze_the_cursor() -> None:
    """MediaPipe relabels a moving right hand `Left`; the cursor must survive it.

    Reported as an "invisible barrier" at the edge of the screen: the hand was
    still exactly where the cursor was, but `choose_hand` refused every explicit
    Left and the pointer stopped until the label came back. The frame loop has to
    keep the same hand for a moment after a confirmed right-hand frame.
    """
    service = serve.GestureService()
    # The synthetic loop runs far faster than real time, so the intent gate's
    # 33 ms dwell would never elapse. Start it open; the pose below keeps it in
    # the zone (`palm_camera_dot` = 1.0, well clear of the mouth).
    service._intent_active = True
    hand = make_anatomical_hand(Point(0.72, 0.72), curled=False)
    world = make_world_hand()
    frames = [(hand, world, "Right")] * 10 + [(hand, world, "Left")] * 10
    sent: list[dict] = []

    async def fake_broadcast(message, **kwargs):
        sent.append(message)

    tracker = FakeTracker(frames)
    service.broadcast = fake_broadcast
    service.tracker = tracker

    real_tracker = serve.Tracker
    serve.Tracker = lambda *args, **kwargs: tracker
    try:
        asyncio.run(asyncio.wait_for(service.run(), timeout=60))
    except _Exhausted:
        pass
    finally:
        serve.Tracker = real_tracker

    pointer_frames = [m for m in sent if m.get("type") == "pointer"]
    assert pointer_frames, "no pointer frame went out"
    visible = [m for m in pointer_frames if m.get("x") is not None]
    assert visible, "the pointer never became visible"
    assert pointer_frames[-1].get("x") is not None, "the flipped label froze the cursor"


def test_the_middle_of_the_frame_is_the_middle_of_the_screen() -> None:
    """The mapping is deliberately this simple.

    A palm at the centre of the camera frame is the centre of the screen, and a
    palm to the right is to the right. No learned origin, no per-laptop offset.
    """
    centre = pointer_position(make_anatomical_hand(Point(0.5, 0.5), curled=False))
    assert centre is not None
    # The synthetic hand's palm midpoint is a few millimetres off the exact
    # frame centre; the mapping itself adds no offset.
    assert abs(centre[0] - 0.5) < 0.05
    assert abs(centre[1] - 0.5) < 0.05

    right = pointer_position(make_anatomical_hand(Point(0.6, 0.5), curled=False))
    assert right is not None and right[0] > 0.5


def test_a_busy_camera_is_retried_in_the_same_process(monkeypatch) -> None:
    """A camera held by another app must not tear the service down.

    The desktop used to see an error, kill Python, reload both models and try
    again. When the other app closed, the camera only came back after that whole
    cycle. The service now waits and retries itself, so the UI can stay on its
    truthful `starting` state and pick the camera up as soon as it is free.
    """
    service = serve.GestureService()
    attempts: list[int] = []

    class FakeTracker:
        pass

    def fake_tracker(*_args, **_kwargs):
        attempts.append(1)
        if len(attempts) < 3:
            raise RuntimeError("Could not open camera 0. The device is busy.")
        return FakeTracker()

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(serve, "Tracker", fake_tracker)
    monkeypatch.setattr(serve.asyncio, "sleep", no_sleep)

    opened = asyncio.run(service._open_tracker())
    assert opened is True
    assert len(attempts) == 3, "the camera was not retried"
    assert service.error is None


def test_the_origin_never_depends_on_where_the_hand_started() -> None:
    """An edge-of-frame hand must not become "the middle".

    The old sampler accepted x=0.94 as centre, so moving back to the middle of
    the camera frame threw the cursor hard left. The origin is now fixed at the
    frame centre, regardless of where the hand is first seen.
    """
    service = serve.GestureService()

    edge = service._effective_calibration((0.94, 0.64))
    corner = service._effective_calibration((0.05, 0.05))

    assert edge is not None and corner is not None
    assert (edge.x, edge.y) == (0.5, 0.5)
    assert (corner.x, corner.y) == (0.5, 0.5)
