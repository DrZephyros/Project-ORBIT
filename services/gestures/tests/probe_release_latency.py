"""How long the window switcher actually takes to commit after the hand opens.

Reported: "there is a delay when I three pinch to shift windows and I leave it
it takes a while for it to register that I left it."

The delay is not one number. The left-hand pose leaves `PinchLatch`, which holds
it for `off_ms`; the machine then holds the switcher for `switch_release_ms`
more. Those add up, and the sum is what the user feels. Measuring one constant in
isolation says nothing about the wait.

Two releases exist and they must not be confused:

* **Opening the hand in place** - the hand is still in frame and still has an
  anchor, so the pinch latch's own debounce runs first and the machine's release
  grace runs after it. This is the ordinary "I am done" and it is what the
  switcher commit is judged on.
* **The hand leaving the frame** - no anchor, so the machine sees an unpinched
  frame directly and only its missing-hand grace applies. That one is a tracker
  dropout guard and is deliberately longer.

Run directly to print the measurement:

    python services/gestures/tests/probe_release_latency.py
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


def measure_release_ms(*, keep_in_frame: bool) -> int:
    """Frame time, from the hand opening, until `window.cycle.end` is emitted.

    `keep_in_frame` models a hand that opens where it is (anchor still valid).
    Otherwise the hand is treated as having left the frame.
    """
    pinched = make_folded_three_finger_pinch()
    open_hand = make_anatomical_hand(Point(0.5, 0.5))
    latch = PinchLatch()
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)

    t = 0
    for _ in range(4):
        feed(
            machine,
            t,
            left_three_pinch=latch.update(pinched, None, t),
            left_pointer=(0.5, 0.5),
            left_visible=True,
        )
        t += FRAME_MS
    assert machine._switch_open, "the switcher never opened"

    opened_at = t
    for _ in range(120):
        pinched_now = latch.update(open_hand, None, t)
        if keep_in_frame:
            event = feed(
                machine,
                t,
                left_three_pinch=pinched_now,
                left_pointer=(0.5, 0.5),
                left_visible=True,
            )
        else:
            event = feed(
                machine,
                t,
                left_three_pinch=False,
                left_pointer=None,
                left_visible=False,
            )
        if any(e.kind == "window.cycle.end" for e in event):
            return t - opened_at
        t += FRAME_MS
    raise AssertionError("the switcher never closed")


def main() -> None:
    opened = measure_release_ms(keep_in_frame=True)
    gone = measure_release_ms(keep_in_frame=False)
    print(f"hand opens where it is : {opened} ms")
    print(f"hand leaves the frame  : {gone} ms")
    # The ordinary release is what the user is waiting on.
    #
    # The frame grid this runs on is 33 ms and the latch commits on the frame
    # *after* its window expires, so a 140 ms latch window is measured as ~165 ms
    # here. The budget covers that quantisation plus the machine's own grace; it
    # is a ceiling on the chain, not a claim about any single constant.
    budget = 250
    failed = False
    if opened > budget:
        print(f"FAIL: opening the hand takes {opened} ms (budget {budget} ms)")
        failed = True
    if failed:
        raise SystemExit(1)
    print("PASS")


if __name__ == "__main__":
    main()
