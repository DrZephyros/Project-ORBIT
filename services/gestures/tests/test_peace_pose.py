"""Peace-sign (V sign) detection, tested against a projected hand rather than a
hand-drawn fixture.

Kept separate from `test_gesture.py` because that file records its assertions
through `check()` for a readable table; these are plain pytest asserts about one
pose, and they are the ones that describe what a peace sign actually is.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orbit_gestures.geometry import (  # noqa: E402
    PEACE_EXTENDED_REACH,
    PEACE_FOLDED_REACH,
    finger_curls_3d,
    finger_reach,
    peace_orientation,
    peace_sign_pose,
)

import peace_hand_model as model  # noqa: E402

# The model's palm faces +z, which MediaPipe's convention reports as a *left*
# hand (palm-forward reads about -1). Mirroring x makes the same hand right-handed,
# which is how both chiralities are covered without a second model.
HANDEDNESS = "Left"


def mirrored(points):
    return [model.P(-pt.x, pt.y, pt.z) for pt in points]

# Every hand is judged at these angles. A detector that only works with the palm
# square to the camera is the bug being fixed.
ANGLES = [
    (pitch, yaw, roll)
    for pitch in (-45, -25, 0, 25, 45)
    for yaw in (-40, -25, 0, 25, 40)
    for roll in (-30, 0, 30)
]


def scenes(flex, depth_error=False, fingers=("ring", "pinky"), forward=0.85, flip=False):
    """(2D image landmarks, 3D world landmarks) pairs across the angle sweep."""
    for pitch, yaw, roll in ANGLES:
        world = model.rotate(model.build_hand(flex), pitch, yaw, roll)
        if flip:
            world = mirrored(world)
        if depth_error:
            world = model.with_depth_error(world, fingers=fingers, forward=forward)
        yield model.project(world), world


def pose(hand_2d, world, handedness=HANDEDNESS):
    return peace_sign_pose(hand_2d, world, handedness=handedness)


def test_a_plain_v_sign_is_a_peace_sign_at_every_angle() -> None:
    """The reported pose: index and middle up, ring and pinky folded, fingers apart."""
    for image, world in scenes(model.V):
        assert pose(image, world), "a natural V sign was rejected"


def test_a_relaxed_v_sign_is_a_peace_sign() -> None:
    """Nobody holds the two raised fingers ramrod straight."""
    for image, world in scenes(model.V_RELAXED):
        assert pose(image, world), "a relaxed V sign was rejected"


def test_a_v_sign_survives_a_bad_depth_estimate_on_the_folded_fingers() -> None:
    """The failure the user kept hitting: the folded pair reads as extended.

    A folded fingertip is hidden behind the palm, so its estimated depth is a
    guess and it often lands in front of the palm. The curl ratio then measures a
    long span through space and reports the folded finger as straight, so the pose
    was rejected - while a *crossed* V, whose fingers the estimator resolves
    differently, passed. That is why crossing the fingers was the only thing that
    worked.

    Reach is immune to this: it compares each tip with the same wrist, so a single
    bad tip only moves its own number. The assertions below pin down that the two
    readings genuinely disagree here and that the pose is still accepted.
    """
    misread = 0
    total = 0
    for image, world in scenes(model.V, depth_error=True):
        curls = finger_curls_3d(world)
        total += 1
        # The gate the old code applied to the folded pair: ring and pinky had to
        # average at least 0.40 curled. Count the angles where the depth error
        # drags them under it, i.e. where the curl reading would have refused a
        # real V sign.
        if (curls[2] + curls[3]) / 2.0 < 0.40:
            misread += 1
        assert pose(image, world), (
            "a V sign with a bad depth reading was rejected: "
            f"reach={finger_reach(world)}"
        )
    assert misread >= total // 2, (
        f"the depth error only fooled the curl reading at {misread}/{total} angles, "
        "so this test is not covering the reported failure"
    )


def test_a_v_sign_where_the_ring_finger_follows_the_middle_is_still_a_v() -> None:
    """People rarely fold the ring finger all the way; it drifts up with the middle."""
    for image, world in scenes(model.V_RING_FOLLOWS):
        reach = finger_reach(world)
        assert reach is not None
        assert reach[2] <= PEACE_FOLDED_REACH, f"the fixture is not a V: reach {reach}"
        assert pose(image, world), "a V sign with a lazy ring finger was rejected"


@pytest.mark.parametrize(
    "flex,label",
    [
        (model.OPEN, "an open hand"),
        (model.FIST, "a fist"),
        (model.THREE_UP, "three fingers up"),
    ],
)
def test_non_v_shapes_are_rejected(flex, label) -> None:
    """Widening the pose must not let the neighbours in.

    One rejected case per pose is not enough: the whole point of the `either
    reading` rule is tolerance, so the guards have to hold at every angle.
    """
    for image, world in scenes(flex):
        assert not pose(image, world), f"{label} was taken for a peace sign"


def test_reach_separates_the_raised_pair_from_the_folded_pair() -> None:
    """The thresholds are checked against real proportions, not chosen by eye."""
    reach = finger_reach(model.rotate(model.build_hand(model.V), 0, 0, 0))
    assert reach is not None
    index, middle, ring, pinky = reach
    assert index >= PEACE_EXTENDED_REACH and middle >= PEACE_EXTENDED_REACH
    assert ring <= PEACE_FOLDED_REACH and pinky <= PEACE_FOLDED_REACH
    # A clear margin either side of both thresholds, not a near miss.
    assert min(index, middle) - PEACE_EXTENDED_REACH > 0.15
    assert PEACE_FOLDED_REACH - max(ring, pinky) > 0.4


def test_the_sign_must_be_presented_facing_the_camera() -> None:
    """A V made from *any* angle is still a V, which is why this is refused.

    Reported: "it should only work when the P sign is displayed in the proper
    orientation... if I just make a 2 with my fingers and put it anywhere, it works,
    like sideways, backwards, any orientation works." The shape test cannot see the
    difference: the back of a V sign is the same shape as the front of one.
    """
    hand = model.build_hand(model.V)
    palm_forward = model.rotate(hand, 0, 0, 0)
    assert pose(model.project(palm_forward), palm_forward)

    for label, pitched in (
        ("the back of the hand", model.rotate(hand, 0, 180, 0)),
        ("held sideways", model.rotate(hand, 0, 0, 90)),
        ("upside down", model.rotate(hand, 0, 0, 180)),
        ("edge-on", model.rotate(hand, 0, 90, 0)),
    ):
        assert not peace_orientation(model.project(pitched), pitched, HANDEDNESS)[0], (
            f"{label} was accepted as a presented peace sign"
        )
        assert not pose(model.project(pitched), pitched), f"{label} was accepted"


def test_both_hands_are_read_with_their_own_palm_direction() -> None:
    """The two hands wind in opposite directions, so the sign of the reading flips.

    "Palm towards the camera" is worth +1 on one hand and -1 on the other. Judging
    the magnitude alone would accept the back of the hand on both, which is exactly
    the "backwards works too" report.

    Live confirmation: a palm-forward left hand logs `palm=-0.89`, while the back
    of that hand logs a positive value. The per-hand sign is not cosmetic.
    """
    for handedness, flip in (("Left", False), ("Right", True)):
        forward = next(iter(scenes(model.V, flip=flip)))
        assert pose(forward[0], forward[1], handedness), f"{handedness}: palm-forward refused"
        palm_dot = peace_orientation(forward[0], forward[1], handedness)[1]
        assert (palm_dot > 0) == flip, f"{handedness}: unexpected palm value {palm_dot:.2f}"

        world = model.rotate(model.build_hand(model.V), 0, 180, 0)
        if flip:
            world = mirrored(world)
        assert not pose(model.project(world), world, handedness), (
            f"{handedness}: the back of the hand was accepted"
        )


def test_a_hand_that_is_upright_but_not_a_v_is_still_not_a_peace_sign() -> None:
    """The orientation gate is an *extra* condition, never a substitute for the shape."""
    world = model.rotate(model.build_hand(model.OPEN), 0, 0, 0)
    assert peace_orientation(model.project(world), world, HANDEDNESS)[0]
    assert not pose(model.project(world), world)


def test_no_hand_is_not_a_peace_sign() -> None:
    assert not peace_sign_pose(None)
    assert not peace_sign_pose(None, None)


def test_a_partial_hand_is_not_a_peace_sign() -> None:
    """Half a hand is not evidence of a pose."""
    world = model.build_hand(model.V)[:12]
    assert not peace_sign_pose(world[:8], world)
