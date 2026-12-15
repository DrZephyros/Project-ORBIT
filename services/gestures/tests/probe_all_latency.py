"""Release and onset latency for every gesture, measured through the real machine.

Reported: "There is a delay when I three pinch to shift windows and I leave it,
it takes a while for it to register that I left it. Increase responsiveness and
decrease latency. Ensure it is the case for everything."

The switcher bug was two debounces in series: the pinch latch held the pose for
one window and the machine waited another. Measuring a single constant in
isolation says nothing about that, so each path here is timed end to end - from
the first frame that shows the hand *doing* the releasing (or starting) thing to
the frame the event comes out. A budget per path is enforced, so a future tuning
of any one constant cannot silently recreate the wait.

Run directly:

    python services/gestures/tests/probe_all_latency.py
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

# Ceilings, not targets. Each one is roughly a quarter-second of perceived lag;
# beyond that a gesture stops feeling like the thing you just did. The frame grid
# this runs on is 33 ms and every layer commits on the frame *after* its window
# expires, so the measured value is always a little above the configured sum.
BUDGET_MS = 250

# The hand-out-of-frame switcher release gets its own ceiling, because it is not
# the same interaction: a hand vanishing is a tracker dropout, not a release, and
# `switch_missing_ms` deliberately rides out the 300-400 ms the left hand drops
# for on this hardware. It is still bounded - the old 800 ms took 825 ms end to
# end, and a second of "did it notice?" is what the report was about.
BUDGET_DROPOUT_MS = 500


def _advance_until(
    machine: MouthGestureMachine,
    kind: str,
    start_ms: int,
    release_kwargs: dict,
    limit_ms: int = 2000,
) -> int | None:
    """Feed releasing frames until `kind` appears; return ms after `start_ms`."""
    t = start_ms
    while t - start_ms < limit_ms:
        events = feed(machine, t, **release_kwargs)
        if any(e.kind == kind for e in events):
            return t - start_ms
        t += FRAME_MS
    return None


def measure_switcher_open() -> int | None:
    """Pinched hand held up -> `window.cycle.start`."""
    pinched = make_folded_three_finger_pinch()
    latch = PinchLatch()
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)
    t = 0
    while t < 2000:
        events = feed(
            machine,
            t,
            left_three_pinch=latch.update(pinched, None, t),
            left_pointer=(0.5, 0.5),
            left_visible=True,
        )
        for event in events:
            if event.kind == "window.cycle.start":
                return t
        t += FRAME_MS
    return None


def measure_switcher_release(*, hand_in_frame: bool) -> int | None:
    """Opening the hand (or dropping it) -> `window.cycle.end`.

    Two different releases, deliberately: a hand that opens where it is has an
    anchor, so the pinch latch's debounce runs as well; a hand that leaves the
    frame is a tracker dropout and gets the longer missing-hand grace.
    """
    pinched = make_folded_three_finger_pinch()
    open_hand = make_anatomical_hand(Point(0.5, 0.5))
    latch = PinchLatch()
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)

    t = 0
    for _ in range(6):
        feed(
            machine,
            t,
            left_three_pinch=latch.update(pinched, None, t),
            left_pointer=(0.5, 0.5),
            left_visible=True,
        )
        t += FRAME_MS
    if not machine._switch_open:
        return None

    released_at = t
    if hand_in_frame:
        kwargs = dict(left_pointer=(0.5, 0.5), left_visible=True)
        latch_hand = open_hand
    else:
        kwargs = dict(left_pointer=None, left_visible=False)
        latch_hand = None

    while t - released_at < 2000:
        pinched_now = latch.update(latch_hand, None, t) if latch_hand else False
        events = feed(machine, t, left_three_pinch=pinched_now, **kwargs)
        if any(e.kind == "window.cycle.end" for e in events):
            return t - released_at
        t += FRAME_MS
    return None


def measure_grab_release() -> int | None:
    """Fist lowered (hand still in front) -> `window.release`."""
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)
    t = 0
    while not machine.grab_active and t < 2000:
        feed(machine, t, in_front=True, curl=0.9)
        t += FRAME_MS
    if not machine.grab_active:
        return None
    return _advance_until(
        machine, "window.release", t, dict(in_front=False, distance=1.05, curl=0.1)
    )


def measure_dictation_stop() -> int | None:
    """Cup lowered from the mouth -> `dictation.stop`."""
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)
    t = 0
    while machine.phase.value != "listening" and t < 3000:
        feed(machine, t, at_mouth=True, distance=0.3)
        t += FRAME_MS
    if machine.phase.value != "listening":
        return None
    return _advance_until(
        machine, "dictation.stop", t, dict(at_mouth=False, distance=3.0)
    )


def measure_press() -> int | None:
    """Closed pinch -> `pointer.press`.

    Onset matters as much as release: a click that lands a quarter second after
    the pinch does not feel like a click. `pinch_settle_ms` is the whole budget
    here, and it is one frame.
    """
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)
    t = 0
    while t < 2000:
        events = feed(
            machine,
            t,
            in_front=True,
            pinching=True,
            pointer=(0.5, 0.5),
        )
        if any(e.kind == "pointer.press" for e in events):
            return t
        t += FRAME_MS
    return None


def main() -> int:
    rows: list[tuple[str, int | None, int]] = [
        # name, measured ms, ceiling (0 for unlimited)
        ("window switcher, pinch", measure_switcher_open(), BUDGET_MS),
        ("window switcher, hand opens", measure_switcher_release(hand_in_frame=True), BUDGET_MS),
        (
            "window switcher, hand lowered",
            measure_switcher_release(hand_in_frame=False),
            BUDGET_DROPOUT_MS,
        ),
        ("pinch -> click press", measure_press(), BUDGET_MS),
        ("grab release", measure_grab_release(), BUDGET_MS),
        ("dictation stop", measure_dictation_stop(), BUDGET_MS),
    ]

    failed = False
    for name, value, ceiling in rows:
        if value is None:
            print(f"{name:32s} n/a")
            failed = True
            continue
        shown = f"{value} ms"
        if ceiling and value > ceiling:
            shown += f"  FAIL (budget {ceiling} ms)"
            failed = True
        print(f"{name:32s} {shown}")
    if failed:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
