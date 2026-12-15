"""The send path must never let a slow consumer stall the frame loop.

Reported: *"whenever I click with a pinch, I feel like everything momentarily
freezes."* The click makes the desktop main process busy, and `broadcast` used to
`await ws.send(...)` **inside** the frame loop: the socket buffer filled, `send`
waited for the consumer, and the whole pipeline stopped - no frame, no cursor, no
gesture logic - until it drained. The freeze was downstream of the service and the
service was waiting for it.

So the loop now only drops a message into a structure and returns, snapshots are
coalesced by key (a client that missed a pointer frame wants the newest one, not
both), and a pump task does the awaiting. These tests hold that behaviour.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import serve  # noqa: E402


class SlowClient:
    """A client that takes `delay` seconds to accept each message."""

    def __init__(self, delay: float = 0.05) -> None:
        self.delay = delay
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        await asyncio.sleep(self.delay)
        self.sent.append(data)


class CountingClient:
    """A client that accepts instantly, for checking delivery."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


async def _drain(service: serve.GestureService, seconds: float = 0.4) -> None:
    # Let the pump run until it has caught up.
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not service._events and not service._snapshots:
            break
        await asyncio.sleep(0.01)


def test_a_slow_client_does_not_stall_the_frame_loop() -> None:
    """200 pointer frames against a 50 ms consumer must still be instant.

    The old code awaited every send, so this took 200 x 50 ms = ten seconds of
    frozen pipeline. Anything close to that is the reported freeze.
    """

    async def scenario() -> tuple[float, int]:
        service = serve.GestureService()
        slow = SlowClient(0.05)
        service.clients.add(slow)
        started = time.monotonic()
        for i in range(200):
            await service.broadcast({"type": "pointer", "x": i / 200.0}, key="pointer")
        elapsed = time.monotonic() - started
        await _drain(service)
        service.running = False
        await asyncio.sleep(0.05)
        return elapsed, len(slow.sent)

    elapsed, sent = asyncio.run(scenario())
    assert elapsed < 0.5, f"broadcast took {elapsed:.2f}s for 200 frames: the loop is waiting"
    # Coalesced: the consumer sees the newest pointer frame, not a backlog of 200.
    assert sent <= 5, f"the slow client received {sent} messages: snapshots were queued, not coalesced"


def test_events_are_never_dropped_and_keep_their_order() -> None:
    """Order matters for a press and its release; only snapshots may collapse."""

    async def scenario() -> list[str]:
        service = serve.GestureService()
        client = SlowClient(0.001)
        service.clients.add(client)
        await service.broadcast({"type": "event", "kind": "pointer.press"}, key=None)
        await service.broadcast({"type": "event", "kind": "pointer.release"}, key=None)
        await service.broadcast({"type": "pointer", "x": 0.1}, key="pointer")
        await service.broadcast({"type": "pointer", "x": 0.9}, key="pointer")
        await _drain(service)
        service.running = False
        await asyncio.sleep(0.05)
        return client.sent

    sent = asyncio.run(scenario())
    kinds = [data for data in sent]
    assert any('"pointer.press"' in k for k in kinds), f"a press was dropped: {kinds}"
    assert any('"pointer.release"' in k for k in kinds), f"a release was dropped: {kinds}"
    press = next(i for i, k in enumerate(kinds) if '"pointer.press"' in k)
    release = next(i for i, k in enumerate(kinds) if '"pointer.release"' in k)
    assert press < release, f"press and release were reordered: {kinds}"
    # Only the newest pointer snapshot survives.
    pointer_frames = [k for k in kinds if '"type": "pointer"' in k]
    assert len(pointer_frames) == 1, f"stale pointer frames were sent: {pointer_frames}"
    assert "0.9" in pointer_frames[0], f"the newest pointer frame was not the one kept: {pointer_frames}"


def test_a_click_does_not_hold_up_the_next_frame() -> None:
    """The concrete report: a burst of events plus a slow client.

    A press, a release and a run of pointer frames - the shape of one pinch click -
    against a consumer that takes 20 ms per message. The frame loop must not
    accumulate that: the whole burst has to be handed over in well under one
    message's latency.
    """

    async def scenario() -> float:
        service = serve.GestureService()
        service.clients.add(SlowClient(0.02))
        started = time.monotonic()
        for _ in range(3):
            await service.broadcast({"type": "event", "kind": "pointer.press"}, key=None)
            for i in range(10):
                await service.broadcast({"type": "pointer", "x": i / 10.0}, key="pointer")
            await service.broadcast({"type": "event", "kind": "pointer.release"}, key=None)
        elapsed = time.monotonic() - started
        await _drain(service, 2.0)
        service.running = False
        await asyncio.sleep(0.05)
        return elapsed

    elapsed = asyncio.run(scenario())
    assert elapsed < 0.3, f"a click burst cost the loop {elapsed:.2f}s"


def test_a_late_client_is_handed_the_latest_status() -> None:
    """Reported: "the starting camera animation still plays even after it is
    started."

    A client that connects after the first frame used to be sent a placeholder
    `{"type": "status", "initial": true}` and nothing else - `_last_state` was
    read in `handler` but never assigned. The desktop waits for a real status, so
    it kept "starting" until the next throttled frame; anything showing a boot
    animation from the placeholder had no way to learn the camera was live.

    Now the newest status snapshot is kept and handed over on connect, so a
    late joiner is immediately told where things stand.
    """

    class FakeSocket:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def send(self, data: str) -> None:
            self.sent.append(data)

        def __aiter__(self):
            async def empty():
                if False:  # pragma: no cover - never yields
                    yield ""
                return

            return empty()

    async def scenario() -> tuple[str, str]:
        service = serve.GestureService()
        # Before any frame: the placeholder, and it is marked as such.
        early = FakeSocket()
        await service.handler(early)
        # Once frames flow the status is remembered...
        service.clients.add(CountingClient())
        await service.broadcast({"type": "status", "frames": 12}, key="status")
        await _drain(service)
        # ...and a client connecting later is given it immediately.
        late = FakeSocket()
        await service.handler(late)
        service.running = False
        await asyncio.sleep(0.05)
        return early.sent[0], late.sent[0]

    early, late = asyncio.run(scenario())
    assert '"initial": true' in early, early
    assert '"initial"' not in late, f"a running service sent the placeholder: {late}"
    assert '"frames": 12' in late, f"the late client did not get the real status: {late}"


def test_reopening_the_camera_forgets_the_old_status() -> None:
    """A cached status must not outlive the tracker that produced it.

    After the camera is lost and reopened, the first status is a frame away. If the
    previous status were still cached, a client connecting in that gap would be
    told the camera is running with numbers from a tracker that no longer exists.
    """

    async def scenario() -> dict[str, object]:
        service = serve.GestureService()
        service.clients.add(CountingClient())
        await service.broadcast({"type": "status", "frames": 99}, key="status")
        cached = dict(service._last_state)

        # `_open_tracker` builds the tracker in a worker thread, so this is a
        # plain callable and not a coroutine.
        def fake_tracker(*_args, **_kwargs):
            return object()

        original = serve.Tracker
        serve.Tracker = fake_tracker  # type: ignore[assignment]
        try:
            opened = await service._open_tracker()
        finally:
            serve.Tracker = original  # type: ignore[assignment]
        assert opened
        service.running = False
        await asyncio.sleep(0.05)
        return {"cached": cached, "after": dict(service._last_state)}

    state = asyncio.run(scenario())
    assert state["cached"].get("frames") == 99
    assert state["after"] == {}, "a stale status survived the camera reopening"


def test_the_service_asks_not_to_be_throttled_in_the_background() -> None:
    """Reported: "the frame rate drops instantly when I exit the app."

    A process with no foreground window is eligible for Windows power throttling
    (Efficiency mode), and a child process inherits its parent's job object - so the
    gesture service was throttled as hard as Electron was. The service now asks for
    ABOVE_NORMAL and clears PROCESS_POWER_THROTTLING_EXECUTION_SPEED at startup.

    The return value is what the startup log prints, so a platform that refuses the
    call is visible rather than silently assumed to have worked.
    """
    note = serve.raise_process_priority()
    assert isinstance(note, str) and note, "raise_process_priority returned nothing"
    assert "failed" not in note.lower(), note
