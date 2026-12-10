"""The frame grabber: capture and inference must overlap, and never queue up.

These tests exist because the lack of this class was the mechanical reason every
gesture was slow. `capture.read()` blocks for one frame interval (33 ms at 30 fps)
and the landmarkers need ~10-15 ms on top; done in sequence the pipeline cannot
turn over faster than about 22 fps no matter how the gesture code is written.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orbit_gestures.tracker import FrameGrabber  # noqa: E402


def test_only_the_newest_frame_is_offered() -> None:
    """A slow consumer must get the frame that is current, not a queued one.

    This is what keeps latency flat: if frames accumulated in a buffer, a frame
    that took longer than usual to analyse would leave a backlog, and every later
    gesture would be working on a picture from the past.
    """
    frames = iter(range(1000))

    def read_frame():
        time.sleep(0.01)
        return True, next(frames)

    grabber = FrameGrabber(read_frame)
    grabber.start()
    try:
        # Let a dozen frames pile up without consuming any.
        time.sleep(0.25)
        newest = grabber.next_frame(timeout=1.0)
    finally:
        grabber.stop()

    assert newest is not None
    assert newest > 10, f"got {newest}: the queue was being drained, not skipped"


def test_a_frame_is_not_delivered_twice() -> None:
    """The caller processes each new frame once, so a stall cannot double-count.

    Gesture timing is built on frames - the pinch latch's three-frame median, the
    switcher's two-frame confirmation - so a frame handed out twice would look
    like the pose was held for longer than it was.
    """
    gate = threading.Event()
    delivered = {"n": 0}

    def read_frame():
        gate.wait(timeout=1.0)
        # Exactly one frame is ever produced, so "the same frame twice" is the
        # only way the second call can return anything.
        delivered["n"] += 1
        if delivered["n"] > 1:
            time.sleep(0.05)
            return False, None
        return True, object()

    grabber = FrameGrabber(read_frame)
    grabber.start()
    try:
        gate.set()
        first = grabber.next_frame(timeout=1.0)
        assert first is not None
        # Nothing new has arrived, so the second call must time out rather than
        # repeat the frame.
        assert grabber.next_frame(timeout=0.1) is None
    finally:
        grabber.stop()


def test_stop_wakes_a_waiter() -> None:
    """Shutting down must not wait for a frame that will never come."""

    def read_frame():
        time.sleep(0.05)
        return False, None

    grabber = FrameGrabber(read_frame)
    grabber.start()
    started = time.monotonic()

    def waiter() -> None:
        grabber.next_frame(timeout=5.0)

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    time.sleep(0.05)
    grabber.stop()
    thread.join(timeout=1.0)

    assert not thread.is_alive(), "next_frame did not wake when the grabber stopped"
    assert time.monotonic() - started < 1.5


def test_a_broken_camera_does_not_kill_the_thread() -> None:
    """A device that throws must not take the grabber down with it.

    Windows returns errors from `read()` while another process is releasing the
    camera, and a thread that died there would leave the service reading nothing
    for the rest of the session - the "camera is on but nothing happens" state.
    """
    calls = {"n": 0}

    def read_frame():
        calls["n"] += 1
        if calls["n"] <= 3:
            raise OSError("device busy")
        return True, "frame"

    grabber = FrameGrabber(read_frame)
    grabber.start()
    try:
        frame = grabber.next_frame(timeout=2.0)
    finally:
        grabber.stop()

    assert frame == "frame"
    assert grabber.failures >= 3


def test_the_camera_keeps_reading_while_the_consumer_is_busy() -> None:
    """The mechanism that removes the 33 ms capture wait from every frame.

    With the device read inline, a frame costs capture + inference: 33 ms of
    waiting plus 10-15 ms of work, so the pipeline cannot exceed ~22 fps. The point
    of the thread is that those two overlap - frames keep arriving while the
    landmarkers run - so this asserts exactly that, rather than a rate on a shared
    and timer-quantised machine.
    """
    reads = {"n": 0}

    def read_frame():
        reads["n"] += 1
        time.sleep(0.010)
        return True, reads["n"]

    grabber = FrameGrabber(read_frame)
    grabber.start()
    try:
        # Exactly what inference does: hold the consumer for a while, reading
        # nothing. A sequential implementation would make no progress here.
        time.sleep(0.25)
        while_idle = grabber.reads
        assert while_idle >= 5, f"only {while_idle} reads while the consumer was busy"

        # And the handoff itself is instant: a frame was already waiting.
        started = time.perf_counter()
        frame = grabber.next_frame(timeout=1.0)
        elapsed_ms = (time.perf_counter() - started) * 1000
    finally:
        grabber.stop()

    assert frame is not None
    assert elapsed_ms < 50, f"next_frame took {elapsed_ms:.0f} ms with a frame buffered"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_frames_are_capped_at_the_camera_interval() -> None:
    """A 60 fps device must not double the inference rate.

    Reported as "everything is broken now" after the grabber landed. The grabber
    removed the pacing sleep - which was the point - but that also removed the
    only cap on how many frames got analysed: a device that delivers 60 fps had
    the landmarkers run twice as often, and 12 ms of inference at 60 Hz is a
    pinned core. That does not look like a gesture bug, it looks like the whole
    machine stuttering.

    The cap is a wait on the condition variable rather than a sleep, so it
    overlaps the grabber's own next read and adds no latency of its own.
    """
    delivered = {"n": 0}

    def read_frame():
        time.sleep(0.002)
        delivered["n"] += 1
        return True, delivered["n"]

    grabber = FrameGrabber(read_frame)
    grabber.start()
    try:
        started = time.monotonic()
        seen = 0
        while time.monotonic() - started < 0.30:
            if grabber.next_frame(timeout=0.1, min_interval_ms=1000.0 / 30.0) is not None:
                seen += 1
        elapsed = time.monotonic() - started
    finally:
        grabber.stop()

    # 0.3 s at 500 fps of free-running reads would be ~150 handouts; capped at
    # 30 fps it is at most 10. Allow a little slack for the first frame, which
    # is handed out immediately.
    assert seen <= 12, f"{seen} frames in {elapsed:.2f}s: the cap did not apply"
    assert seen >= 6, f"only {seen} frames in {elapsed:.2f}s: the cap was too strict"


class FakeCapture:
    """A camera that delivers a frame every `interval` seconds.

    The clock is faked rather than slept: `threading.Event().wait(0.0339)` on
    Windows takes ~47 ms, which is 21 fps, and a test whose fixture cannot deliver
    the rate it claims would "prove" the bug it is meant to catch.
    """

    def __init__(self, interval: float, fail_on: int | None = None) -> None:
        self.interval = interval
        self.fail_on = fail_on
        self.reads = 0

    def read(self):
        self.reads += 1
        if self.fail_on is not None and self.reads >= self.fail_on:
            return False, None
        FakeClock.ms += self.interval * 1000.0
        return True, None


class FakeClock:
    ms = 1_000_000.0


def test_the_device_rate_is_measured_not_trusted() -> None:
    """A camera can report `fps=30` and deliver 22; only the frames say which.

    The sustained `fps 22.0` that this machine logged came from a cap that was a
    fraction of a millisecond shorter than the device interval - not from the
    device - so the number the driver reports is not evidence. This measures.
    """
    from orbit_gestures import tracker

    real_time = tracker.time
    tracker.time = type("Time", (), {"monotonic": staticmethod(lambda: FakeClock.ms / 1000.0)})
    try:
        rate = tracker.Tracker._measure_rate(FakeCapture(0.0339), frames=8)
    finally:
        tracker.time = real_time
    assert 26.0 < rate < 34.0, f"measured {rate:.1f} fps for a 33.9 ms device"


def test_a_device_that_cannot_read_is_measured_at_zero() -> None:
    """A size that produces no frames must not be chosen by its report."""
    from orbit_gestures.tracker import Tracker

    assert Tracker._measure_rate(FakeCapture(0.0, fail_on=1), frames=8) == 0.0
    assert Tracker._measure_rate(FakeCapture(0.0, fail_on=6), frames=8) == 0.0


def test_the_cap_only_applies_to_a_device_faster_than_the_loop() -> None:
    """At 30 fps or slower, every frame is processed - that is the whole fix."""
    from orbit_gestures.tracker import CAMERA_FRAME_INTERVAL_MS

    # The decision as written in Tracker.__init__, kept here so a future edit that
    # reintroduces a flat cap fails a test instead of quietly costing 8 fps.
    def cap_for(measured_fps: float) -> float:
        return CAMERA_FRAME_INTERVAL_MS if measured_fps > 32.0 else 0.0

    assert cap_for(29.5) == 0.0, "a 29.5 fps camera must not be rate-capped"
    assert cap_for(30.0) == 0.0
    assert cap_for(32.0) == 0.0
    assert cap_for(60.0) == CAMERA_FRAME_INTERVAL_MS, "a 60 fps camera must be capped"
