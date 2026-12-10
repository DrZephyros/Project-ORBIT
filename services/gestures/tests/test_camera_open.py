"""The camera open path must hand back one live handle, not a stale probe.

Reported: *"cam aint working."* The device was fine - a single open read 30/30
frames - but `_open_best_camera` kept an earlier candidate alive while opening the
next one. Windows gives a webcam to one handle at a time, so the returned handle
measured 11 fps and then read 0/60 frames. The function now probes each size to
learn its rate, releases every probe immediately, and reopens the winning size
once as the only handle.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import orbit_gestures.tracker as tracker  # noqa: E402


class FakeCapture:
    def __init__(self, name: str) -> None:
        self.name = name
        self.released = False

    def release(self) -> None:
        self.released = True


def test_the_open_path_keeps_one_handle_and_reopens_the_winner(monkeypatch) -> None:
    events: list[tuple[str, str]] = []
    opened: list[FakeCapture] = []
    live: set[str] = set()
    overlap: list[str] = []

    def fake_open(index, size=(640, 480)):
        capture = FakeCapture(f"cap{len(opened)}")
        opened.append(capture)
        # Opening while another handle is still live is the bug: record it.
        if live:
            overlap.append(f"{sorted(live)} still open when {capture.name} opened")
        live.add(capture.name)
        events.append(("open", capture.name, size))
        return capture

    rates: dict[str, float] = {}

    def fake_measure(capture, **kwargs):
        return rates[capture.name]

    def fake_release(self):
        self.released = True
        live.discard(self.name)
        events.append(("release", self.name))

    monkeypatch.setattr(tracker.Tracker, "_open_camera", staticmethod(fake_open))
    monkeypatch.setattr(tracker.Tracker, "_measure_rate", staticmethod(fake_measure))
    monkeypatch.setattr(tracker.Tracker, "_describe_capture", staticmethod(lambda c: c.name))
    monkeypatch.setattr(tracker.time, "sleep", lambda _s: None)
    monkeypatch.setattr(FakeCapture, "release", fake_release)

    # Rates are assigned by the size requested, so the first probe (640x480)
    # reports 10 fps and the second (480x360) reports 30.
    def h_open(index, size=(640, 480)):
        capture = fake_open(index, size)
        rates[capture.name] = 10.0 if size == (640, 480) else 30.0
        return capture

    monkeypatch.setattr(tracker.Tracker, "_open_camera", staticmethod(h_open))

    capture, description, rate = tracker.Tracker._open_best_camera(0)

    assert capture is not None
    assert rate >= tracker.CAMERA_MIN_USABLE_FPS
    assert not overlap, overlap
    # The returned handle is the last one opened (the fresh winner), and every
    # earlier probe was released.
    assert capture is opened[-1]
    assert all(probe.released for probe in opened[:-1])
    assert not capture.released
    assert events[-1] == ("open", capture.name, (480, 360))


def test_a_dead_first_probe_is_still_released(monkeypatch) -> None:
    opened: list[FakeCapture] = []
    live: set[str] = set()

    def fake_open(index, size=(640, 480)):
        capture = FakeCapture(f"cap{len(opened)}")
        opened.append(capture)
        live.add(capture.name)
        return capture

    def fake_release(self):
        self.released = True
        live.discard(self.name)

    monkeypatch.setattr(tracker.Tracker, "_open_camera", staticmethod(fake_open))
    monkeypatch.setattr(tracker.Tracker, "_measure_rate", staticmethod(lambda c, **k: 0.0))
    monkeypatch.setattr(tracker.Tracker, "_describe_capture", staticmethod(lambda c: c.name))
    monkeypatch.setattr(tracker.time, "sleep", lambda _s: None)
    monkeypatch.setattr(FakeCapture, "release", fake_release)

    capture, _description, _rate = tracker.Tracker._open_best_camera(0)

    # Even a 0 fps probe goes through the same release-before-next-open path, and
    # the final handle replaces it.
    assert capture is not None
    assert len(opened) >= 2, "the winner was never reopened"
    assert all(probe.released for probe in opened[:-1])
