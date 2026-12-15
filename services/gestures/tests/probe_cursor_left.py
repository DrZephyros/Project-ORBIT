"""The freeze-then-resume lurch in the cursor.

Reported: "the cursor moves abruptly as I move it toward the left in the file
explorer app."

The chain, from `serve.py`:

1. `_update_intent` keeps the gesture active until the palm has been out of the
   zone for `INTENT_EXIT_MS` (266 ms). During that window the cursor is still
   tracking normally.
2. Once inactive, the call site freezes the *position* only:
       if not self._intent_active and not grab_active and not pressing:
           pointer = self._freeze_pointer_out_of_zone(...)
   The frozen point is `self.pointer` - the last smoothed value.
3. `self.pointer = self.smoother.update((pointer.x, pointer.y), now_ms)` is
   still called every frame while frozen, with the *frozen* coordinates. So the
   filter's state is pinned to the old point while the hand keeps travelling.
4. Re-entry needs only `INTENT_ENTER_MS` (33 ms). On that frame the filter is fed
   the *real* target, which is now however far the hand travelled during steps
   1-3, and it applies `alpha_fast` (0.72) to the whole distance at once.

So the cursor stops, the hand keeps going, and then 72% of the accumulated gap
is applied in a single frame. This measures that.

Run directly: python services/gestures/tests/probe_cursor_left.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orbit_gestures.geometry import (  # noqa: E402
    POINTER_GAIN,
    POINTER_POSITION_GAIN_X,
    PointerSmoother,
    pointer_position,
)

SCREEN_W = 1536
FRAME_MS = 33


class FakePoint:
    __slots__ = ("x", "y", "z")

    def __init__(self, x: float, y: float) -> None:
        self.x = x
        self.y = y
        self.z = 0.0


def hand_at(anchor_x: float) -> list[FakePoint]:
    return [FakePoint(anchor_x, 0.5) for _ in range(21)]


def simulate(frozen_frames: int) -> float:
    """Cursor jump (px) on the frame the gate reopens.

    `frozen_frames` is how many samples the hand travels while the position is
    pinned. The real number is roughly EXIT_MS + ENTER_MS of travel at the
    service's sample rate, i.e. about 9-10 frames at 30 fps.
    """
    smoother = PointerSmoother()
    anchor = 0.50
    step = 0.02  # a steady leftward hand sweep
    cursor_px = None
    now = 0

    # Phase 1: gate open, hand sweeping left, filter tracking.
    for _ in range(5):
        pos = pointer_position(hand_at(anchor))
        smoothed = smoother.update(pos, now)
        now += FRAME_MS
        cursor_px = smoothed[0] * SCREEN_W
        anchor -= step

    frozen_at = cursor_px

    # Phase 2: gate closed. The service feeds the *frozen* coordinates, so the
    # filter's state is pinned while the hand keeps moving left.
    frozen = smoother.value
    for _ in range(frozen_frames):
        smoothed = smoother.update(frozen, now)
        now += FRAME_MS
        anchor -= step

    hand_has_moved_px = 0.0
    if frozen is not None:
        hand_has_moved_px = abs(
            pointer_position(hand_at(anchor))[0] - pointer_position(hand_at(frozen[0]))[0]
        ) * SCREEN_W

    # Phase 3: the gate reopens and the real target reaches the filter again.
    target = pointer_position(hand_at(anchor))
    resumed = smoother.update(target, now)
    jump = abs(resumed[0] * SCREEN_W - frozen_at)
    return jump, hand_has_moved_px, frozen_at, resumed[0] * SCREEN_W


def main() -> None:
    gain = POINTER_POSITION_GAIN_X * POINTER_GAIN
    print(f"x gain {gain:.3f};  screen {SCREEN_W} px wide\n")
    print("a smooth hand sweep should move the cursor in ~40 px steps for this")
    print("hand speed (0.02 of the frame per sample)\n")
    print(f"{'frozen samples':>15} {'hand travelled':>16} {'cursor jump on resume':>23}")
    print(f"{'':>15} {'':16} {'(px)':>23}")
    for frames in (5, 9, 10, 15):
        jump, travelled, before, after = simulate(frames)
        print(f"{frames:>15} {travelled:>13.0f} px {jump:>20.0f} px")
    print()
    print("The resume applies alpha_fast (~0.72) to the accumulated gap in ONE")
    print("frame, so the cursor covers most of the distance it missed instantly.")
    print("That is the lurch: it is not the hand accelerating, it is the cursor")
    print("catching up on a freeze the user never asked for.")


if __name__ == "__main__":
    main()
