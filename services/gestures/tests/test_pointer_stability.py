"""The cursor filter: steady when still, quick when moving, deaf to one bad frame."""

import random

from orbit_gestures.geometry import PointerSmoother


def test_a_resting_hand_does_not_shake_the_cursor() -> None:
    rng = random.Random(3)
    smoother = PointerSmoother()
    out = []
    for i in range(200):
        # ~0.4% of the camera frame of landmark noise, after the 2.2x gain.
        raw = (0.5 + rng.gauss(0, 0.008), 0.5 + rng.gauss(0, 0.008))
        out.append(smoother.update(raw, i * 40)[0])
    settled = out[20:]
    worst_step = max(abs(a - b) for a, b in zip(settled, settled[1:]))
    # 0.009 -> 0.013: the filter now runs at 1.2 Hz minimum cutoff instead of
    # 0.5 Hz so the cursor keeps up with the hand ("it should glide like a
    # butterfly"). A resting hand is a little less dead still as the price.
    assert worst_step < 0.013, worst_step


def test_a_moving_hand_is_followed_closely() -> None:
    smoother = PointerSmoother()
    for i in range(30):
        x = 0.1 + i * 0.02  # 0.6 screen widths a second
        out = smoother.update((x, 0.5), i * 33)
    assert x - out[0] < 0.035, x - out[0]


def test_one_stray_frame_is_invisible() -> None:
    smoother = PointerSmoother()
    for i in range(10):
        smoother.update((0.2, 0.2), i * 33)
    assert smoother.update((0.9, 0.9), 330) == (0.2, 0.2)
    assert smoother.update((0.2, 0.2), 363) == (0.2, 0.2)


def test_repeated_strays_never_snap_through_the_gap_rule() -> None:
    smoother = PointerSmoother()
    smoother.update((0.2, 0.2), 0)
    # Far samples that disagree with each other: not a hand.
    for i in range(1, 20):
        far = (0.95, 0.95) if i % 2 else (0.95, 0.05)
        assert smoother.update(far, i * 33) == (0.2, 0.2)


def test_a_real_fast_move_is_accepted_on_the_second_frame() -> None:
    smoother = PointerSmoother()
    smoother.update((0.1, 0.1), 0)
    assert smoother.update((0.8, 0.8), 33) == (0.1, 0.1)
    assert smoother.update((0.8, 0.8), 66)[0] > 0.3
