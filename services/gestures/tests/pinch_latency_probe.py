"""Measure pinch -> pointer.press latency with the real detect_pointer + Machine.

Run from services/gestures:

    python tests/pinch_latency_probe.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orbit_gestures.geometry import Point, detect_pointer, pinch_distance  # noqa: E402
from orbit_gestures.machine import GestureConfig, MouthGestureMachine  # noqa: E402
from tests.test_gesture import (  # noqa: E402
    HAND_INDEX_TIP,
    HAND_THUMB_TIP,
    feed,
    make_anatomical_hand,
)

FRAME_MS = 59  # the ~17 fps the desktop log shows


def hand_at(gap: float):
    """An extended pointing hand whose thumb-to-index gap is exactly `gap`."""
    hand = make_anatomical_hand(Point(0.5, 0.5), curled=False)
    pinch = Point(0.44, 0.385)
    hand[HAND_INDEX_TIP] = pinch
    hand[HAND_THUMB_TIP] = Point(pinch.x - 0.02, pinch.y)
    width = 0.02 / pinch_distance(hand)
    hand[HAND_THUMB_TIP] = Point(pinch.x - gap * width, pinch.y)
    return hand


def run(sequence, label: str) -> None:
    machine = MouthGestureMachine(GestureConfig())
    machine.arm(0)
    t = 0
    first_closed = None
    pressed_at = None
    was_pinching = False
    for gap in sequence:
        reading = detect_pointer(
            hand_at(gap), was_pinching=was_pinching, fist_curl_threshold=0.52
        )
        was_pinching = reading.pinch
        if reading.pinch and first_closed is None:
            first_closed = t
        events = feed(
            machine,
            t,
            in_front=True,
            pinching=reading.pinch,
            pointer=(reading.x, reading.y),
        )
        if pressed_at is None and any(e.kind == "pointer.press" for e in events):
            pressed_at = t
        t += FRAME_MS
    if first_closed is None:
        verdict = "no pinch at all"
    elif pressed_at is None:
        verdict = "NEVER pressed"
    else:
        verdict = f"{pressed_at - first_closed} ms"
    print(f"{label:32s} pinch_at={first_closed!s:>5} press_at={pressed_at!s:>5} -> {verdict}")


def main() -> int:
    # The logged pinch values wobble around the 0.50 gate on real hardware.
    wobble = [0.62, 0.58, 0.49, 0.52, 0.46, 0.51, 0.47, 0.53, 0.45, 0.48, 0.46]
    run(wobble, "wobbling pinch (log-like)")
    run([0.52] * 6, "steady 0.52 (must not click)")
    run([0.45] * 4, "clean pinch")
    # A hand resting right on the press gate: the pinch is re-entered on every
    # other frame, so with no tolerance the settle is thrown away each time.
    flicker = [0.60, 0.49, 0.55, 0.49, 0.55, 0.49, 0.55, 0.49, 0.55, 0.49, 0.50]
    run(flicker, "flickering pinch at the gate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
