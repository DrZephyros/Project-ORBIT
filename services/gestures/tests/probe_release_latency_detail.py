"""Where the 363 ms release actually goes.

The probe measures the total; this breaks it into the two layers so a change is
aimed at the real cost instead of guessed at:

* how many frames the latch itself takes to decide the pinch is gone (its
  smoothing has to carry the smoothed distances across `pinch_off`), and
* how long the machine then waits after that.

Run: python services/gestures/tests/probe_release_latency_detail.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orbit_gestures.geometry import PinchLatch, Point  # noqa: E402
from orbit_gestures.machine import GestureConfig, MouthGestureMachine  # noqa: E402

from tests.test_gesture import (  # noqa: E402
    feed,
    make_anatomical_hand,
    make_folded_three_finger_pinch,
)

FRAME_MS = 33


def main() -> None:
    pinched = make_folded_three_finger_pinch()
    open_hand = make_anatomical_hand(Point(0.5, 0.5))
    latch = PinchLatch()
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)

    t = 0
    for _ in range(6):
        latch.update(pinched, None, t)
        feed(
            machine, t, left_three_pinch=latch.on,
            left_pointer=(0.5, 0.5), left_visible=True,
        )
        t += FRAME_MS
    assert machine._switch_open

    opened_at = t
    latch_off_at = None
    commit_at = None
    for _ in range(120):
        on = latch.update(open_hand, None, t)
        if not on and latch_off_at is None:
            latch_off_at = t - opened_at
        events = feed(
            machine, t, left_three_pinch=on,
            left_pointer=(0.5, 0.5), left_visible=True,
        )
        if any(e.kind == "window.cycle.end" for e in events) and commit_at is None:
            commit_at = t - opened_at
            break
        t += FRAME_MS

    print(f"latch: smoothed index={latch.index:.2f} middle={latch.middle:.2f} "
          f"outer={latch.outer:.2f} (pinch_off={latch.pinch_off})")
    print(f"latch released after      : {latch_off_at} ms")
    print(f"machine committed after   : {commit_at} ms")
    print(f"machine grace after latch : {None if None in (latch_off_at, commit_at) else commit_at - latch_off_at} ms")
    print(f"  off_ms                  = {latch.off_ms:.0f}")
    print(f"  switch_release_ms       = {machine.config.switch_release_ms}")


if __name__ == "__main__":
    main()
