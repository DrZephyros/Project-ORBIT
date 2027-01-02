"""The real frame loop: dictation events from a synthetic 3D face and fist."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import serve  # noqa: E402
from orbit_gestures.tracker import FrameResult  # noqa: E402
from test_dictation_zone import make_face, make_hand  # noqa: E402
from test_frame_loop import FakeTracker, _Exhausted  # noqa: E402

FRONT = make_hand((0.0, 0.0, 7.0))
CHEEK = make_hand((8.5, -1.0, -2.0))
EDGE = make_hand((7.5, 0.0, 7.0))
GONE = (None, None)
FRAME_S = 1 / 30


class Scene(FakeTracker):
    def __init__(self, frames, clock, yaw=0.0):
        super().__init__(frames)
        self.clock = clock
        self.face = make_face(yaw)

    async def read_async(self):
        if self._i >= len(self._frames):
            raise _Exhausted
        hand, world = self._frames[self._i]
        self._i += 1
        self.clock[0] += FRAME_S
        await asyncio.sleep(0)
        return object(), FrameResult(
            hands=[hand] if hand else [],
            world_hands=[world] if world else [],
            faces=[self.face],
            face_matrices=[None],
            hand_labels=["Right"] if hand else [],
            hand_scores=[0.9] if hand else [],
            hand_confidence=1.0 if hand else 0.0,
            face_confidence=1.0,
            width=640,
            height=480,
            success=True,
            frame_mean=120.0,
        )


def run(frames, monkeypatch, yaw=0.0):
    clock = [1000.0]
    fake_time = SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
    fake_time.monotonic = lambda: clock[0]
    monkeypatch.setattr(serve, "time", fake_time)
    service = serve.GestureService()
    service.machine.arm(1_000_000)
    tracker = Scene(frames, clock, yaw)
    kinds: list[str] = []

    async def broadcast(message, **kwargs):
        kind = str(message.get("kind", ""))
        if kind.startswith(("dictation.", "window.grab")):
            kinds.append(kind)

    service.broadcast = broadcast
    service.tracker = tracker
    monkeypatch.setattr(serve, "Tracker", lambda *a, **k: tracker)
    try:
        asyncio.run(asyncio.wait_for(service.run(), timeout=60))
    except _Exhausted:
        pass
    return kinds


def test_fist_in_front_starts_once_and_stops_when_lowered(monkeypatch):
    assert run([FRONT] * 60 + [GONE] * 60, monkeypatch) == ["dictation.start", "dictation.stop"]


def test_head_turned_still_works(monkeypatch):
    front = make_hand((0.0, 0.0, 8.0), yaw=30)
    assert run([front] * 60 + [GONE] * 60, monkeypatch, yaw=30) == ["dictation.start", "dictation.stop"]


def test_cheek_fist_does_nothing(monkeypatch):
    assert run([CHEEK] * 90, monkeypatch) == []


def test_it_does_not_retrigger_by_itself(monkeypatch):
    frames = [FRONT] * 45 + ([EDGE] * 8 + [FRONT] * 8) * 8
    kinds = run(frames, monkeypatch)
    assert kinds.count("dictation.start") == 1, kinds


def test_a_second_deliberate_gesture_starts_again(monkeypatch):
    frames = [FRONT] * 45 + [GONE] * 60 + [FRONT] * 45 + [GONE] * 60
    assert run(frames, monkeypatch) == ["dictation.start", "dictation.stop"] * 2
