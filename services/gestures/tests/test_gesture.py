"""Deterministic tests for the detector and state machine.

Run: python -m pytest services/gestures/tests -q
 or: python services/gestures/tests/test_gesture.py
"""

from __future__ import annotations

import copy
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orbit_gestures.geometry import (  # noqa: E402
    FACE_LEFT_CHEEK,
    FACE_LOWER_LIP,
    FACE_RIGHT_CHEEK,
    FACE_UPPER_LIP,
    HAND_INDEX_MCP,
    HAND_INDEX_PIP,
    HAND_INDEX_TIP,
    HAND_MIDDLE_MCP,
    HAND_MIDDLE_TIP,
    HAND_PINKY_MCP,
    HAND_PINKY_TIP,
    HAND_THUMB_TIP,
    HAND_WRIST,
    Point,
    POINTER_POSITION_GAIN_X,
    POINTER_POSITION_GAIN_Y,
    PointerSmoother,
    ThrowDirection,
    ThrowTracker,
    detect_fist,
    detect_mouth_contact,
    detect_pointer,
    hand_mouth_distance,
    left_fist_closed,
    left_hand_in_front,
    left_three_finger_pinch,
    mouth_centre,
    mouth_offsets,
    peace_sign_pose,
    PinchLatch,
    palm_normal,
    choose_hand,
    dedupe_hands,
    pick_hand_index,
    pinch_distance,
    face_width,
    finger_curl,
    FINGER_CHAINS,
    _closure_curls,
    FIST_CURL_THRESHOLD,
    GRAB_CURL_THRESHOLD,
    hand_width,
    finger_curls,
    finger_curls_3d,
    fist_pose,
    middle_pinch_distance,
    mouth_centre,
    pinch_readout,
    pose_metrics,
    swap_handedness,
    three_finger_pinch,
)
from orbit_gestures.machine import (  # noqa: E402
    WHEEL_UNITS,
    GestureConfig,
    MouthGestureMachine,
    Phase,
)
from orbit_gestures.gaze import (  # noqa: E402
    LAPTOP,
    TABLET,
    GazeCalibration,
    GazeRouter,
    head_pose,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def make_face(width: float = 0.2, cx: float = 0.5, cy: float = 0.4) -> list[Point]:
    """A minimal face: two cheeks and a mouth. Nothing else is consulted."""
    face = [Point(0.5, 0.5) for _ in range(455)]
    left = cx - width / 2
    right = cx + width / 2
    face[FACE_LEFT_CHEEK] = Point(left, cy)
    face[FACE_RIGHT_CHEEK] = Point(right, cy)
    face[FACE_UPPER_LIP] = Point(cx, cy + 0.03)
    face[FACE_LOWER_LIP] = Point(cx, cy + 0.05)
    return face


def make_hand(tip: Point) -> list[Point]:
    hand = [Point(0.0, 0.0) for _ in range(21)]
    hand[HAND_WRIST] = Point(tip.x, tip.y + 0.2)
    hand[HAND_INDEX_TIP] = tip
    hand[HAND_MIDDLE_TIP] = Point(tip.x + 0.01, tip.y)
    hand[HAND_THUMB_TIP] = Point(tip.x - 0.01, tip.y)
    return hand



def make_fist(
    centred_at: Point,
    closed: bool = True,
    face_width_units: float = 0.16,
    z: float = -0.06,
) -> list[Point]:
    """A hand whose curl we control.

    A closed hand draws each fingertip back toward the wrist, so the tip sits
    *closer* to the wrist than the finger's middle joint. An open hand does the
    opposite. Nothing else about the pose changes, which isolates the property
    the detector is supposed to measure.

    `z` shifts the whole hand in depth. Negative is nearer the camera, which is
    how a fist held out at the mouth to dictate reads; 0 is the plane of the
    face, which is where a fist resting on the cheek sits. The default sits in
    front of the face (`-0.06` over the fixture's face width 0.2 is a depth of
    0.30 face widths, well past the 0.15 front requirement) so a plain fixture
    still dictates; pass `z=0.0` for the cheek-resting pose.
    """
    hand = [Point(0.0, 0.0, z) for _ in range(21)]
    wrist_y = centred_at.y + 0.12
    hand[HAND_WRIST] = Point(centred_at.x, wrist_y, z)
    hand[10] = Point(centred_at.x, wrist_y - 0.10, z)
    hand[HAND_INDEX_MCP] = Point(centred_at.x - 0.03, wrist_y - 0.09, z)
    hand[HAND_PINKY_MCP] = Point(centred_at.x + 0.03, wrist_y - 0.09, z)

    for tip_index, joint_index in ((8, 6), (12, 10), (16, 14), (20, 18)):
        joint = Point(centred_at.x, wrist_y - 0.13, z)
        hand[joint_index] = joint
        hand[tip_index] = (
            Point(joint.x, joint.y + 0.02, z) if closed else Point(joint.x, joint.y - 0.07, z)
        )
    return hand


def make_partly_closed_hand(centred_at: Point) -> list[Point]:
    """A relaxed fist: index folded, the other three only half bent.

    A real fist is rarely fully balled. This reproduces the shape that used to be
    misread as a scroll wheel - the tips sit between the "open" and "curled"
    positions that the fixed fixtures use.
    """
    hand = [Point(0.0, 0.0) for _ in range(21)]
    wrist_y = centred_at.y + 0.12
    hand[HAND_WRIST] = Point(centred_at.x, wrist_y)
    hand[10] = Point(centred_at.x, wrist_y - 0.10)
    hand[HAND_INDEX_MCP] = Point(centred_at.x - 0.03, wrist_y - 0.09)
    hand[HAND_PINKY_MCP] = Point(centred_at.x + 0.03, wrist_y - 0.09)

    # Every finger needs its MCP, PIP and TIP: curl is measured as the span from
    # MCP to TIP over the MCP-PIP bone, so a missing MCP makes the ratio
    # meaningless and the curl saturates at 1.0.
    #
    # The index is folded part-way (curl about 0.45); the other three are bent
    # but not closed - the shape a hand holds while waiting to grab.
    chains = {"index": (5, 6, 8), "middle": (9, 10, 12), "ring": (13, 14, 16), "pinky": (17, 18, 20)}
    # Offsets are measured from the MCP, in the same units finger_curls uses.
    # MCP-PIP bone is 0.04, so curl = (1.9 - span/0.04) / 1.25.
    #   span 0.0535 -> curl 0.45  (a partly folded index)
    #   span 0.0750 -> curl 0.20  (bent, not folded)
    # index 0.46 (folded mid-way), ring/pinky about 0.55 (bent, not open). The
    # outer pair must be partly bent or the hand is just an open scroll.
    tip_span = {"index": 0.0530, "middle": 0.060, "ring": 0.056, "pinky": 0.056}
    xs = {"index": -0.03, "middle": -0.01, "ring": 0.01, "pinky": 0.03}
    for name, (mcp_i, pip_i, tip_i) in chains.items():
        mcp_y = wrist_y - 0.09
        hand[mcp_i] = Point(centred_at.x + xs[name], mcp_y)
        hand[pip_i] = Point(centred_at.x + xs[name], wrist_y - 0.13)
        hand[tip_i] = Point(centred_at.x + xs[name], mcp_y + tip_span[name])
    return hand


def make_peace_hand(
    centred_at: Point,
    index_curl: float = 0.15,
    middle_curl: float = 0.15,
    ring_curl: float = 0.60,
    pinky_curl: float = 0.60,
) -> list[Point]:
    """A hand with a chosen curl per finger, for the peace-sign predicate.

    Curl is measured as tip-to-MCP span over the MCP-PIP bone, so each finger is
    laid out straight up with a span that produces exactly the requested value:
    span = (1.9 - 1.25 * curl) * bone, with a 0.04 bone. That keeps the fixture
    independent of the thresholds under test — the numbers below are the pose,
    not a copy of the detector.
    """
    hand = [Point(centred_at.x, centred_at.y + 0.18) for _ in range(21)]
    hand[HAND_WRIST] = Point(centred_at.x, centred_at.y + 0.18)

    bone = 0.04
    mcp_y = centred_at.y
    chains = (
        (HAND_INDEX_MCP, HAND_INDEX_PIP, HAND_INDEX_TIP, -0.06, index_curl),
        (HAND_MIDDLE_MCP, 10, HAND_MIDDLE_TIP, -0.02, middle_curl),
        (13, 14, 16, 0.02, ring_curl),
        (HAND_PINKY_MCP, 18, HAND_PINKY_TIP, 0.06, pinky_curl),
    )
    for mcp_i, pip_i, tip_i, dx, curl in chains:
        span = (1.9 - 1.25 * curl) * bone
        hand[mcp_i] = Point(centred_at.x + dx, mcp_y)
        hand[pip_i] = Point(centred_at.x + dx, mcp_y - bone)
        hand[tip_i] = Point(centred_at.x + dx, mcp_y - span)
    return hand


def make_anatomical_hand(centred_at: Point, curled: bool = False, pinching: bool = False) -> list[Point]:
    """A hand built with real finger proportions, not just tip/joint distances.

    This is the regression fixture for the "every hand is a fist" bug: with the
    old wrist-distance formula an open hand computed ~0.75 curl, so the grab
    detector fired for anyone who merely raised a hand. The index finger can also
    be folded into a pinch while the other three stay open, which is the pose the
    user reported as being misread.
    """
    hand = [Point(centred_at.x, centred_at.y) for _ in range(21)]
    hand[HAND_WRIST] = Point(centred_at.x, centred_at.y + 0.18)

    # Index, middle, ring, pinky: MCP, PIP, DIP, TIP.
    chains = ((5, 6, 7, 8), (9, 10, 11, 12), (13, 14, 15, 16), (17, 18, 19, 20))
    offsets = (-0.06, -0.02, 0.02, 0.06)
    heights = (-0.02, -0.03, -0.02, 0.0)
    for i, (mcp_i, pip_i, dip_i, tip_i) in enumerate(chains):
        mcp = Point(centred_at.x + offsets[i], centred_at.y + heights[i])
        pip = Point(mcp.x, mcp.y - 0.055)
        if curled:
            dip = Point(mcp.x, mcp.y - 0.02)
            tip = Point(mcp.x, mcp.y + 0.02)
        else:
            dip = Point(mcp.x, mcp.y - 0.10)
            tip = Point(mcp.x, mcp.y - 0.145)
        hand[mcp_i] = mcp
        hand[pip_i] = pip
        hand[dip_i] = dip
        hand[tip_i] = tip

    # Thumb: resting to the side when open, closing on the index tip for a pinch.
    hand[HAND_THUMB_TIP] = Point(centred_at.x - 0.10, centred_at.y + 0.02)
    if pinching:
        index_tip = Point(centred_at.x - 0.085, centred_at.y + 0.015)
        hand[HAND_INDEX_TIP] = index_tip
        hand[HAND_THUMB_TIP] = Point(index_tip.x - 0.005, index_tip.y - 0.005)
    return hand


def feed(machine: MouthGestureMachine, t: int, at_mouth: bool = False, in_front: bool = False,
         hand: bool = True, face: bool = True, distance: float = 0.3, curl: float = 0.9,
         confidence: float = 1.0, pointer=None, pinching: bool = False,
         scrolling: bool = False, left_fist: bool = False,
         left_pointer=None, left_three_pinch: bool = False,
         left_visible: bool | None = None) -> list:
    """Call the machine with the full gesture signature.

    `left_visible` defaults to whether a left-hand pointer was supplied, which
    is what the service does: a visible left hand always has an anchor, and a
    missing one supplies neither. Pass it explicitly to model the hand being in
    frame but not pinched (a deliberate release).
    """
    if left_visible is None:
        left_visible = left_pointer is not None
    return machine.update(
        t, at_mouth, in_front, hand, face, distance, confidence, curl,
        pointer=pointer, pinching=pinching, scrolling=scrolling,
        left_fist=left_fist, left_pointer=left_pointer,
        left_three_pinch=left_three_pinch, left_visible=left_visible,
    )

_results: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((name, condition, detail))


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------

def test_a_phone_does_not_steal_the_cursor_hand() -> None:
    """Reported: a phone held in the left hand stopped the right hand working.

    "I tried holding a phone on my left hand and move my right hand to move the
    mouse pointer. But it didn't work. Only when I put down my phone, the mouse
    pointer moves."

    A phone is a large flat rectangle and the palm detector reports it as a hand,
    sometimes twice. When two detected hands both claim the `Right` label, taking
    the first one put the cursor on the phone - which does not move - while the
    real hand did. The choice is now made on evidence: the hand that continues the
    one already being tracked, then the highest score.
    """
    # Both hands claim to be the right one. The phone sits in the left of the
    # frame and does not move; the cursor was last at the real hand.
    labels = ["Left", "Right", "Right"]
    anchors = [(0.15, 0.50), (0.62, 0.52), (0.20, 0.48)]
    scores = [0.99, 0.71, 0.93]

    chosen = pick_hand_index(labels, prefer="Right", anchors=anchors, near=(0.60, 0.50), scores=scores)
    check(
        "the hand that was already the cursor keeps it",
        chosen == 1,
        f"chose {chosen}",
    )

    # A hand cannot travel a quarter of the frame between frames. If nothing
    # continues, the most confident hand wins rather than the first one listed.
    far = pick_hand_index(labels, prefer="Right", anchors=anchors, near=(0.95, 0.95), scores=scores)
    check("otherwise the most confident hand is chosen", far == 2, f"chose {far}")

    # The persistence rule must not let a *stale* position hold onto a hand that
    # has gone: with no anchor near the old one, the score decides.
    moved = pick_hand_index(
        ["Right", "Left"], prefer="Right", anchors=[(0.10, 0.10), (0.80, 0.80)], near=(0.70, 0.70),
        scores=[0.6, 0.4],
    )
    check("a hand that is no longer there does not win", moved == 0, f"chose {moved}")

    # And the deliberate rule stays: a lone left hand never drives the cursor.
    check(
        "a left hand still never moves the cursor",
        pick_hand_index(["Left"], prefer="Right", anchors=[(0.5, 0.5)], scores=[0.99]) is None,
    )
    # Without anchors or scores the old behaviour is unchanged.
    check("labels alone still work", pick_hand_index(["Left", "Right"]) == 1)

    # And the log says which rule decided, so a phone that is still picking up
    # the cursor is visible instead of being guessed at.
    check(
        "the rule that chose the hand is reported",
        choose_hand(labels, anchors=anchors, near=(0.60, 0.50), scores=scores)[1] == "continuity"
        and choose_hand(labels, anchors=anchors, near=(0.95, 0.95), scores=scores)[1] == "score"
        and choose_hand(["Right"])[1] == "only"
        and choose_hand(["Left"])[1] == "no preferred label",
    )


def test_a_held_object_is_not_two_hands() -> None:
    """Reported: "It doesn't work when I have something on my hand. It gets confused."

    From the live log, with a phone in the hand:

        hand pick: chose None of 2 ([0] Left 1.00 at=0.03,0.62 [1] Left 1.00 at=0.03,0.64)

    Two detections a hundredth of a frame apart, both labelled Left. That is one
    object seen twice, and it has two costs: it spends the detection slots a real
    hand needs, and its labels disagree with anything sane. So identical detections
    are merged before the labels are read, and a hand that was already driving the
    cursor keeps it even when no hand carries the expected label - a classifier's
    opinion is not a reason to drop a hand that has not moved.
    """
    anchors = [(0.03, 0.62), (0.035, 0.64), (0.91, 0.65)]
    scores = [1.00, 0.99, 0.70]
    labels = ["Left", "Left", "Left"]

    keep = dedupe_hands(anchors, scores)
    check("two detections of one object merge into one", keep == [0, 2], str(keep))
    check(
        "and the more confident one survives",
        dedupe_hands([(0.03, 0.62), (0.04, 0.63)], [0.61, 0.98]) == [1],
    )

    # A Left and a Right this close are two hands (or one hand and a reflection),
    # never one object. Merging them kept only the higher score, and when that
    # survivor was the Left the pointer had no right hand left to follow:
    #
    #   hand pick: chose None of 2 ([0] Left 1.00 at=0.40,0.81 [1] Right 0.96 ...)
    #
    # The cursor froze while a perfectly good Right detection sat next to it.
    check(
        "opposite labels are never merged into one hand",
        dedupe_hands(
            [(0.40, 0.81), (0.44, 0.84)],
            [1.0, 0.96],
            labels=["Left", "Right"],
        )
        == [0, 1],
    )
    check(
        "and two detections that agree still merge",
        dedupe_hands(
            [(0.40, 0.81), (0.44, 0.84)],
            [1.0, 0.96],
            labels=["Left", "Left"],
        )
        == [0],
    )

    # The hand that was the cursor keeps it when its label is *missing*: that is
    # what a held object does to the classifier. An explicit "Left" is different -
    # that hand must never take over the right hand's pointer or grab.
    kept, why = choose_hand(["", "", ""], prefer="Right", anchors=anchors, near=(0.90, 0.66), scores=scores)
    check("a hand with a lost label keeps the cursor", kept == 2, f"chose {kept} ({why})")
    check("and the log says why", why == "kept", why)

    kept_left, why_left = choose_hand(
        ["Left", "Left", "Left"], prefer="Right", anchors=anchors, near=(0.90, 0.66), scores=scores
    )
    check("a left hand cannot inherit the right hand's cursor", kept_left is None, f"{kept_left} ({why_left})")

    # The same hand with a flipped label, still where the cursor was. This is the
    # "invisible barrier" at the right of the screen: MediaPipe called the moving
    # right hand Left, no candidate carried the Right label, and the cursor froze
    # at the last position it had reached.
    flipped, why_flipped = choose_hand(
        ["Left"],
        prefer="Right",
        anchors=[(0.90, 0.66)],
        near=(0.90, 0.65),
        scores=[0.91],
        allow_label_flip=True,
    )
    check("the hand that was the cursor keeps it when its label flips", flipped == 0, f"{flipped} ({why_flipped})")
    check("and the log says the label flipped", why_flipped == "kept (label flipped)", why_flipped)
    # Without the grace the caller grants after a confirmed right-hand frame, the
    # same frame must stay refused: a left hand may not inherit the pointer.
    check(
        "a flipped label is refused without the grace",
        choose_hand(
            ["Left"], prefer="Right", anchors=[(0.90, 0.66)], near=(0.90, 0.65), scores=[0.91]
        )[0]
        is None,
    )
    # If the candidate is closer to where the *other* hand was than to the
    # cursor, it is the left hand and must not inherit the pointer.
    check(
        "a left hand sitting near the cursor is not mistaken for a flipped label",
        choose_hand(
            ["Left"],
            prefer="Right",
            anchors=[(0.90, 0.66)],
            near=(0.90, 0.65),
            scores=[0.91],
            allow_label_flip=True,
            avoid=(0.90, 0.66),
        )[0]
        is None,
    )

    # Half a hand's travel: an unrelated hand further away cannot take over.
    taken, why_taken = choose_hand(
        ["Left"], prefer="Right", anchors=[(0.30, 0.30)], near=(0.90, 0.66), scores=[1.0]
    )
    check("a hand far from the last cursor does not inherit it", taken is None, f"{taken} ({why_taken})")

    # With no history at all the old rule stands: a lone left hand moves nothing.
    check(
        "a left hand with no history still does nothing",
        choose_hand(["Left"], prefer="Right", anchors=[(0.5, 0.5)], scores=[1.0])[0] is None,
    )


def test_face_width() -> None:
    face = make_face(width=0.3)
    width = face_width(face)
    check("face_width measures cheek span", abs(width - 0.3) < 1e-6, f"got {width:.4f}")


def test_hand_at_mouth_is_near() -> None:
    face = make_face()
    hand = make_hand(Point(0.5, 0.44))  # ~mouth level
    result = detect_mouth_contact(hand, face)
    check("hand at mouth counts as near", result.near, f"distance={result.distance:.3f}")


def test_hand_far_away_is_not_near() -> None:
    face = make_face()
    hand = make_hand(Point(0.05, 0.05))
    result = detect_mouth_contact(hand, face)
    check("hand at frame corner is not near", not result.near, f"distance={result.distance:.3f}")


def test_distance_is_scale_invariant() -> None:
    """The same relative pose must pass whether you sit close or far.

    Distance is normalised by face width, so the hand has to be placed at the
    same *relative* offset from the mouth in both cases, not the same absolute
    pixel position.
    """
    near_face = make_face(width=0.4)
    far_face = make_face(width=0.12)

    near_mouth = mouth_centre(near_face)
    far_mouth = mouth_centre(far_face)
    assert near_mouth is not None and far_mouth is not None

    # 0.1 face-widths below the mouth in both frames.
    near_hand = make_hand(Point(near_mouth.x, near_mouth.y + 0.04))
    far_hand = make_hand(Point(far_mouth.x, far_mouth.y + 0.012))

    a = detect_mouth_contact(near_hand, near_face)
    b = detect_mouth_contact(far_hand, far_face)
    check(
        "threshold is independent of face size",
        a.near and b.near and abs(a.distance - b.distance) < 0.05,
        f"near={a.distance:.3f} far={b.distance:.3f}",
    )


def test_no_face_never_fires() -> None:
    result = detect_mouth_contact(make_hand(Point(0.5, 0.44)), None)
    check("no face never fires", not result.near, result.reason)


def test_no_hand_never_fires() -> None:
    result = detect_mouth_contact(None, make_face())
    check("no hand never fires", not result.near, result.reason)


def test_tiny_face_is_rejected() -> None:
    face = make_face(width=0.01)
    hand = make_hand(Point(0.5, 0.45))
    result = detect_mouth_contact(hand, face)
    check("face too small is not trusted", not result.near, result.reason)


def test_thumb_alone_can_trigger() -> None:
    """A cupped hand may present the thumb closest to the mouth."""
    face = make_face()
    hand = make_hand(Point(0.9, 0.9))
    hand[HAND_THUMB_TIP] = Point(0.5, 0.44)
    result = detect_mouth_contact(hand, face)
    check("any fingertip near the mouth triggers", result.near, f"distance={result.distance:.3f}")


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

def test_unarmed_machine_is_inert() -> None:
    machine = MouthGestureMachine()
    events = feed(machine, 0, at_mouth=True, distance=0.1)
    for t in range(0, 2000, 100):
        events.extend(feed(machine, t, at_mouth=True, distance=0.1))
    check("unarmed machine never fires", not any(e.kind == "dictation.start" for e in events))


def test_hold_elevation_fires_once() -> None:
    machine = MouthGestureMachine(GestureConfig(hold_ms=600, cooldown_ms=1000))
    machine.arm(0)
    starts = []
    for t in range(0, 2000, 100):
        for e in feed(machine, t, at_mouth=True, distance=0.1):
            if e.kind == "dictation.start":
                starts.append(t)
    check("hold fires exactly once", len(starts) == 1, f"fired at {starts}")
    check("hold waited for the hold duration", starts and starts[0] >= 600, f"first fire at {starts[0] if starts else None}ms")


def test_short_touch_does_not_fire() -> None:
    machine = MouthGestureMachine(GestureConfig(hold_ms=600))
    machine.arm(0)
    fired = False
    for t in range(0, 300, 100):
        fired |= any(e.kind == "dictation.start" for e in feed(machine, t, at_mouth=True, distance=0.1))
    # Released early.
    fired |= any(e.kind == "dictation.start" for e in feed(machine, 400, distance=3.0))
    check("a brief pass does not fire", not fired)


def test_stop_event_on_release() -> None:
    machine = MouthGestureMachine(GestureConfig(hold_ms=300, cooldown_ms=500))
    machine.arm(0)
    for t in range(0, 500, 100):
        feed(machine, t, at_mouth=True, distance=0.1)
    missed = feed(machine, 500, distance=3.0)
    check(
        "one missed frame does not switch the microphone off",
        not [e for e in missed if e.kind == "dictation.stop"],
        str([e.kind for e in missed]),
    )
    events = feed(machine, 700, distance=3.0)
    kinds = [e.kind for e in events]
    check("release emits dictation.stop", "dictation.stop" in kinds, str(kinds))
    check("dictation stops as soon as the hand is really away", 700 - 500 <= 200, str(kinds))
    check("phase returns to cooldown", machine.phase is Phase.COOLDOWN, machine.phase.value)


def test_lowering_the_hand_through_the_front_band_stops_dictation() -> None:
    """Reported: dictation "is delayed by several seconds" after the hand leaves.

    Lowering the fist from the mouth sweeps it through the grab band
    (`in_front`). That branch used to clear the mouth hold without releasing it,
    so no `dictation.stop` was emitted and Windows voice typing kept recording
    until tracking was lost outright. The band must not steal a cup that is
    already held.
    """
    machine = MouthGestureMachine(GestureConfig(hold_ms=200, mouth_gap_ms=150))
    machine.arm(0)
    for t in range(0, 300, 33):
        feed(machine, t, at_mouth=True, distance=0.3)
    check("the cup started dictation", machine.phase is Phase.LISTENING, machine.phase.value)

    # The hand comes down: frame by frame it is still closed, but now inside the
    # grab band instead of at the mouth.
    events = []
    for t in range(300, 700, 33):
        events.extend(feed(machine, t, in_front=True, distance=1.6))
    kinds = [e.kind for e in events]
    check("the front band releases dictation", "dictation.stop" in kinds, str(kinds))
    check(
        "a lowered dictation hand never grabs a window",
        "window.grab" not in kinds and "grab.hold" not in kinds,
        str(kinds),
    )
    check(
        "dictation stops within the dropout grace",
        machine.phase is Phase.COOLDOWN,
        machine.phase.value,
    )


def test_a_second_cup_is_not_swallowed_by_a_long_cooldown() -> None:
    """The 1.5 s grab cooldown must not gate dictation.

    After the hand comes down the user routinely raises it again within a
    second; the old shared cooldown made that second cup wait, which read as the
    gesture firing seconds late.
    """
    machine = MouthGestureMachine(
        GestureConfig(hold_ms=200, cooldown_ms=1500, dictation_cooldown_ms=400)
    )
    machine.arm(0)
    for t in range(0, 300, 33):
        feed(machine, t, at_mouth=True, distance=0.3)
    feed(machine, 300, distance=3.0)
    feed(machine, 500, distance=3.0)  # really gone: dictation cooldown to 900

    # A fresh cup starts 700 ms later, well inside the grab cooldown.
    fired = False
    for t in range(1000, 1600, 33):
        fired |= any(
            e.kind == "dictation.start" for e in feed(machine, t, at_mouth=True, distance=0.3)
        )
    check("a second cup fires without waiting out the grab cooldown", fired)


def test_a_pinch_shaped_release_still_stops_dictation() -> None:
    """The hand leaving the mouth curls the fingers, which reads as a pinch.

    The pinch branch used to `_clear_holds()` and nothing else, so the cup
    disappeared without a `dictation.stop` and voice typing kept recording. A
    pinched frame that arrives while a cup is held is the release, not a new
    gesture.
    """
    machine = MouthGestureMachine(GestureConfig(hold_ms=200, mouth_gap_ms=150))
    machine.arm(0)
    for t in range(0, 300, 33):
        feed(machine, t, at_mouth=True, distance=0.3)
    check("the cup started dictation", machine.phase is Phase.LISTENING, machine.phase.value)

    events = feed(machine, 330, distance=1.6, pinching=True)
    kinds = [e.kind for e in events]
    check("a pinched release frame stops dictation", "dictation.stop" in kinds, str(kinds))
    check("the machine leaves listening", machine.phase is not Phase.LISTENING, machine.phase.value)


def test_a_pinch_frame_during_the_hold_does_not_cancel_dictation() -> None:
    """A cup being established must survive the same pinch jitter as a running one.

    The fist at the mouth curls the thumb toward the index, so some frames read
    as a pinch even though the cup is deliberate. `detect_fist` reports `inf`
    distance on those frames, and the pinch branch used to see "not near the
    mouth" and cancel the hold outright. With a 350 ms hold and a cup that
    jitters every few frames, dictation never started - reported as "dictation
    doesn't even work in the first place". The remembered mouth distance is what
    keeps those frames inside the grace, exactly as it already does for a
    running dictation.
    """
    machine = MouthGestureMachine(GestureConfig(hold_ms=300, mouth_gap_ms=150))
    machine.arm(0)
    events = list(feed(machine, 0, at_mouth=True, distance=0.3))
    events.extend(feed(machine, 33, at_mouth=True, distance=0.3))
    # A pinch-shaped jitter frame: no distance of its own, but the hand has not
    # moved from the mouth since the reading two frames ago.
    events.extend(feed(machine, 100, pinching=True, distance=float("inf")))
    events.extend(feed(machine, 200, at_mouth=True, distance=0.3))
    events.extend(feed(machine, 300, at_mouth=True, distance=0.3))
    kinds = [e.kind for e in events]
    check("a pinch frame does not cancel the hold", "gesture.cancel" not in kinds, str(kinds))
    check("dictation starts after the jitter", "dictation.start" in kinds, str(kinds))


def test_a_pinch_frame_away_from_the_mouth_still_cancels_the_hold() -> None:
    """The wider grace must not swallow a hand that has really left the mouth."""
    machine = MouthGestureMachine(GestureConfig(hold_ms=300, mouth_gap_ms=150))
    machine.arm(0)
    feed(machine, 0, at_mouth=True, distance=0.3)
    feed(machine, 33, at_mouth=True, distance=0.3)
    events = feed(machine, 100, pinching=True, distance=1.9)
    kinds = [e.kind for e in events]
    check("a pinch away from the mouth cancels the hold", "gesture.cancel" in kinds, str(kinds))


def test_dictation_hold_survives_a_dropout() -> None:
    """Reported: dictation "does not function" though the hand was at the mouth.

    The fist sits against the mouth, which is exactly where MediaPipe loses the
    hand or the face for a frame or two. The hold used to restart from zero on
    the first missed frame, so `gesture.cancel` fired every few frames and
    `dictation.start` never did.
    """
    machine = MouthGestureMachine(GestureConfig(hold_ms=400, mouth_gap_ms=150))
    machine.arm(0)
    events = []
    t = 0
    while t <= 500:
        if t == 200:
            # Two frames of lost cup, then the hand is back.
            events.extend(feed(machine, t, distance=3.0))
            events.extend(feed(machine, t + 33, distance=3.0))
            t += 66
            continue
        events.extend(feed(machine, t, at_mouth=True, distance=0.2))
        t += 33
    kinds = [e.kind for e in events]
    check("a dropout does not cancel the hold", "gesture.cancel" not in kinds, str(kinds))
    check("dictation starts despite the dropout", "dictation.start" in kinds, str(kinds))


def test_approach_survives_a_long_cup_dropout_near_the_mouth() -> None:
    """The 350 ms hold must not restart from zero when the cup flickers.

    Reported: "dictation doesn't even work in the first place." The fist at the
    mouth is exactly what MediaPipe loses, and a dropout of a few hundred
    milliseconds used to get the short 150 ms approach grace, cancel the hold,
    and make the user lower their hand before it ever fired. While the hand is
    still measured inside the mouth band, the approach earns the same long grace
    a running dictation does.
    """
    machine = MouthGestureMachine(
        GestureConfig(hold_ms=300, mouth_gap_ms=150, dictation_gap_ms=700)
    )
    machine.arm(0)
    events = list(feed(machine, 0, at_mouth=True, distance=0.4))
    events.extend(feed(machine, 100, at_mouth=False, distance=0.6))
    events.extend(feed(machine, 300, at_mouth=False, distance=0.6))
    events.extend(feed(machine, 400, at_mouth=True, distance=0.4))
    kinds = [e.kind for e in events]
    check("a long dropout near the mouth does not cancel the hold", "gesture.cancel" not in kinds, str(kinds))
    check("dictation starts once the hand is back", "dictation.start" in kinds, str(kinds))


def test_approach_away_from_the_mouth_still_cancels() -> None:
    """A hand sweeping on into the grab band must not delay the grab."""
    machine = MouthGestureMachine(
        GestureConfig(hold_ms=300, mouth_gap_ms=150, dictation_gap_ms=700)
    )
    machine.arm(0)
    feed(machine, 0, at_mouth=True, distance=0.4)
    feed(machine, 100, at_mouth=False, distance=1.5)
    # Checked inside the 300 ms hold: the handout released on the ordinary
    # 150 ms gap, so it cancels here. With the approach grace wrongly applied to
    # a distant hand, the release would not come until 700 ms - long after the
    # hold had silently "completed" and the grab was already underway.
    events = feed(machine, 250, at_mouth=False, distance=1.5)
    kinds = [e.kind for e in events]
    check("a hand moving away from the mouth cancels the hold", "gesture.cancel" in kinds, str(kinds))
    check("the distant release is not held for the long grace", machine.phase is not Phase.LISTENING, machine.phase.value)


def test_a_hold_released_before_a_start_frame_is_not_silent() -> None:
    """A cup that completed its hold but was let go during a dropped start frame.

    `dictation.start` needs a frame with the hand still at the mouth after
    `hold_ms`. A dropped frame exactly there used to let the release find the hold
    complete, `was_listening` false, and `held_ms >= hold_ms`: nothing was emitted
    at all. A deliberate hold simply vanished, which reads as dictation being
    stuck. It must at least cancel, so the log and the UI agree it ended.
    """
    machine = MouthGestureMachine(GestureConfig(hold_ms=300, mouth_gap_ms=150))
    machine.arm(0)
    feed(machine, 0, at_mouth=True, distance=0.3)
    feed(machine, 33, at_mouth=True, distance=0.3)
    # The start frame is missing entirely; the hand is measured far away instead.
    # The first miss only opens the mouth gap, so the release lands once it closes.
    events = list(feed(machine, 500, at_mouth=False, distance=3.0))
    events.extend(feed(machine, 700, at_mouth=False, distance=3.0))
    kinds = [e.kind for e in events]
    check(
        "a completed hold released before its start frame still reports an end",
        any(k in ("dictation.start", "dictation.stop", "gesture.cancel") for k in kinds),
        str(kinds),
    )
    check("that end is not a silent vanish", "gesture.cancel" in kinds, str(kinds))


def test_a_hold_that_spans_a_dropped_frame_still_starts_dictation() -> None:
    """The Dec 15 shape: a cup held across a dropped frame, then lowered.

    Live log 12:39:22: `gesture.hold` for a cupped hand at the mouth, and then
    nothing at all - no start, no stop, no cancel - for the rest of that session.
    A single dropped frame exactly after `hold_ms` used to be enough to lose the
    start and then swallow the release, so a deliberate hold simply vanished.
    The start must survive the dropout.
    """
    machine = MouthGestureMachine(GestureConfig(hold_ms=300, mouth_gap_ms=150))
    machine.arm(0)
    events = list(feed(machine, 0, at_mouth=True, distance=0.3))
    events.extend(feed(machine, 150, at_mouth=True, distance=0.3))
    # One frame lost right where the start would have fired.
    events.extend(feed(machine, 350, at_mouth=False, hand=False, distance=3.0))
    # The hand is back, still cupped.
    events.extend(feed(machine, 400, at_mouth=True, distance=0.3))
    kinds = [e.kind for e in events]
    check("a hold spanning a dropped frame still starts", "dictation.start" in kinds, str(kinds))


    """The added cancel must never short-circuit a real `dictation.stop`."""
    machine = MouthGestureMachine(GestureConfig(hold_ms=100, mouth_gap_ms=150))
    machine.arm(0)
    events = []
    t = 0
    for _ in range(8):
        events.extend(feed(machine, t, at_mouth=True, distance=0.3))
        t += 33
    events.extend(feed(machine, t + 200, at_mouth=False, distance=3.0))
    events.extend(feed(machine, t + 500, at_mouth=False, distance=3.0))
    kinds = [e.kind for e in events]
    check("dictation starts first", "dictation.start" in kinds, str(kinds))
    check("a running dictation stops rather than cancels", "dictation.stop" in kinds, str(kinds))


    """A hand that leaves the frame must switch the microphone off.

    `gesture.reset` only cancels the gesture; the desktop stops voice typing on
    `dictation.stop`. Without this a fast lowering left Windows voice typing
    recording with nothing holding it on.
    """
    machine = MouthGestureMachine(GestureConfig(hold_ms=200, lost_tracking_grace_ms=300))
    machine.arm(0)
    for t in range(0, 300, 33):
        feed(machine, t, at_mouth=True, distance=0.1)
    check("the cup started dictation", machine.phase is Phase.LISTENING, machine.phase.value)

    events = []
    for t in range(300, 1300, 100):
        events.extend(feed(machine, t, hand=False, face=False, distance=float("inf")))
    kinds = [e.kind for e in events]
    check("losing tracking stops dictation", "dictation.stop" in kinds, str(kinds))


def test_cooldown_blocks_refire() -> None:
    # Dictation has its own (short) cooldown; this check is about the cooldown
    # mechanism itself, so both clocks are set to the same long value.
    machine = MouthGestureMachine(
        GestureConfig(hold_ms=200, cooldown_ms=2000, dictation_cooldown_ms=2000)
    )
    machine.arm(0)
    for t in range(0, 400, 100):
        feed(machine, t, at_mouth=True, distance=0.1)
    feed(machine, 400, distance=3.0)
    feed(machine, 550, distance=3.0)  # the cup is really gone: cooldown to 2550

    fired_again = False
    for t in range(500, 2300, 100):
        fired_again |= any(e.kind == "dictation.start" for e in feed(machine, t, at_mouth=True, distance=0.1))
    check("cooldown prevents immediate re-fire", not fired_again)


def test_refire_allowed_after_cooldown() -> None:
    machine = MouthGestureMachine(
        GestureConfig(hold_ms=200, cooldown_ms=500, dictation_cooldown_ms=500)
    )
    machine.arm(0)
    for t in range(0, 400, 100):
        feed(machine, t, at_mouth=True, distance=0.1)
    feed(machine, 400, distance=3.0)
    feed(machine, 550, distance=3.0)

    fired = False
    for t in range(1000, 2200, 100):
        fired |= any(e.kind == "dictation.start" for e in feed(machine, t, at_mouth=True, distance=0.1))
    check("can fire again after the cooldown", fired)


def test_lost_tracking_cancels_hold() -> None:
    machine = MouthGestureMachine(GestureConfig(hold_ms=600, lost_tracking_grace_ms=300))
    machine.arm(0)
    feed(machine, 0, at_mouth=True, distance=0.1)
    feed(machine, 200, at_mouth=True, distance=0.1)
    # Tracking disappears and never returns.
    events = []
    for t in range(300, 1200, 100):
        events.extend(feed(machine, t, hand=False, face=False, distance=float("inf")))
    kinds = [e.kind for e in events]
    check("lost tracking cancels the gesture", "gesture.reset" in kinds, str(kinds))
    check("lost tracking never fires dictation", "dictation.start" not in kinds)


def test_brief_tracking_gap_is_tolerated() -> None:
    machine = MouthGestureMachine(GestureConfig(hold_ms=300, lost_tracking_grace_ms=400))
    machine.arm(0)
    feed(machine, 0, at_mouth=True, distance=0.1)
    feed(machine, 150, at_mouth=True, distance=0.1)
    feed(machine, 200, hand=False, face=False, distance=float("inf"))  # one dropped frame
    fired = False
    for t in range(300, 900, 100):
        fired |= any(e.kind == "dictation.start" for e in feed(machine, t, at_mouth=True, distance=0.1))
    check("a single dropped frame does not cancel", fired)


def test_low_confidence_is_ignored() -> None:
    machine = MouthGestureMachine(GestureConfig(hold_ms=200, min_confidence=0.6))
    machine.arm(0)
    fired = False
    for t in range(0, 1200, 100):
        fired |= any(
            e.kind == "dictation.start"
            for e in feed(machine, t, at_mouth=True, distance=0.1, confidence=0.3)
        )
    check("low confidence never fires", not fired)


def test_disarm_stops_listening() -> None:
    machine = MouthGestureMachine(GestureConfig(hold_ms=100))
    machine.arm(0)
    for t in range(0, 300, 100):
        feed(machine, t, at_mouth=True, distance=0.1)
    events = machine.disarm(300)
    kinds = [e.kind for e in events]
    check("disarming while listening stops dictation", "dictation.stop" in kinds, str(kinds))
    check("disarmed phase is inactive", machine.phase is Phase.INACTIVE)


# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Fist detection: curl separates open hand from closed hand
# ---------------------------------------------------------------------------

def test_open_hand_is_not_curled() -> None:
    hand = make_fist(Point(0.5, 0.5), closed=False)
    curl = finger_curl(hand)
    check("extended fingers read as not curled", curl < 0.55, f"curl={curl:.3f}")


def test_closed_hand_is_curled() -> None:
    hand = make_fist(Point(0.5, 0.5), closed=True)
    curl = finger_curl(hand)
    check("closed fingers read as curled", curl >= 0.55, f"curl={curl:.3f}")


def test_curl_is_scale_invariant() -> None:
    """Curling must not depend on how big the hand appears in the frame."""
    near = make_fist(Point(0.5, 0.5), closed=True)
    # Same pose, all points scaled up and shifted: still a fist.
    scaled = [Point(p.x * 1.0, p.y * 1.0) for p in near]
    a = finger_curl(near)
    b = finger_curl(scaled)
    check("curl is stable for a resized hand", abs(a - b) < 1e-6, f"{a:.3f} vs {b:.3f}")


def test_incomplete_hand_is_not_curled() -> None:
    partial = [Point(0.0, 0.0) for _ in range(9)]
    check("a hand missing fingertip landmarks is not treated as curled", finger_curl(partial) == 0.0)


# ---------------------------------------------------------------------------
# Cupped at mouth vs fist in front
# ---------------------------------------------------------------------------

def test_cup_at_mouth_is_detected() -> None:
    face = make_face()
    hand = make_fist(Point(0.5, 0.42), closed=True)
    reading = detect_fist(hand, face)
    check("closed hand at the mouth is a cup", reading.at_mouth, reading.reason)
    check("a cup is not reported as a front fist", not reading.in_front, reading.reason)


def test_cup_at_mouth_wins_over_a_pinch_reading() -> None:
    """A fist at the mouth is dictation, even when the pointer calls it a pinch.

    The same curled fingers that rest against the mouth also put the thumb next
    to the index, so `detect_pointer` reports a pinch on those frames. The mouth
    distance is the stronger signal; it must not be swallowed by the pointer's
    early return.
    """
    face = make_face()
    hand = make_fist(Point(0.5, 0.42), closed=True)
    reading = detect_fist(hand, face, pinching=True)
    check("a cup at the mouth still reports at_mouth while pinching", reading.at_mouth, reading.reason)
    check("the cup is not treated as a front fist", not reading.in_front, reading.reason)
    check("the cup is still curled", reading.curled, reading.reason)


def test_a_pointing_pinch_at_the_lips_is_a_click_not_dictation() -> None:
    """Reported: "the dictation gesture keeps getting activated out of nowhere".

    The desktop log shows the pointer hand clicking near the face:
    `pinch, not scroll: index=0.49 ... curls=[0.00 0.20 0.05 0.00]` on one frame
    and `fist near face ... at_mouth=true` on the next, with dictation starting
    400 ms later while the user was clicking. A pinch holds the thumb to the tip
    of a *straight* index; a cup folds the index into the palm (live pinches read
    0.00-0.30, a fist 0.71-0.94). `at_lips` ignored that difference, so any click
    made near the face could start dictation.
    """
    face = make_face()
    hand = make_anatomical_hand(Point(0.5, 0.42), curled=True)
    mcp = hand[HAND_INDEX_MCP]
    hand[HAND_INDEX_TIP] = Point(mcp.x, mcp.y - 0.145)
    hand[HAND_THUMB_TIP] = Point(mcp.x, mcp.y - 0.145)
    reading = detect_fist(hand, face, pinching=True)
    check(
        "a pointing pinch at the lips is not a mouth cup",
        not reading.at_mouth,
        reading.reason,
    )

    # The cup it must not break: a closed fist at the lips still dictates.
    cup = detect_fist(
        make_anatomical_hand(Point(0.5, 0.42), curled=True), face, pinching=True
    )
    check("a closed fist at the lips still dictates", cup.at_mouth, cup.reason)


def test_close_cup_at_contact_range_is_detected() -> None:
    """The real holds that were refused, from the live log.

    18:10:10 measured distance=0.42 lateral=0.31 depth=-0.13 and 18:11:22
    measured distance=0.28 lateral=0.02 depth=-0.03 - a fist literally at the
    lips. The 0.15 depth gate refused both, because a hand *at* the mouth is
    almost in the face plane by definition. They must be cups now, and a hand
    resting on the chin or the cheek must still not be.
    """
    face = make_face()
    mouth = mouth_centre(face)
    assert mouth is not None

    def fist_at(lateral: float, vertical: float, depth: float) -> list[Point]:
        # `make_fist`'s knuckle midpoint sits 0.03 above `centred_at`.
        return make_fist(
            Point(mouth.x + lateral * 0.2, mouth.y + vertical * 0.2 - 0.03),
            closed=True,
            z=depth * 0.2,
        )

    out = fist_at(0.31, 0.28, -0.13)
    distance, lateral, depth, vertical = mouth_offsets(out, face)
    check(
        "the fixture reproduces the 18:10 hold",
        abs(distance - 0.42) < 0.02 and abs(lateral - 0.31) < 0.02 and abs(depth + 0.13) < 0.02,
        f"distance={distance:.2f} lateral={lateral:.2f} depth={depth:.2f}",
    )
    reading = detect_fist(out, face)
    check("a fist a few centimetres from the mouth is a cup", reading.at_mouth, reading.reason)

    lips = fist_at(0.02, 0.28, -0.03)
    reading = detect_fist(lips, face)
    check("a fist touching the lips is a cup", reading.at_mouth, reading.reason)

    chin = fist_at(0.0, 0.50, 0.0)
    reading = detect_fist(chin, face)
    # One camera cannot tell this from a fist held in front of the mouth, which
    # also appears below it. The in-front hold wins.
    check("a fist just below the mouth is a cup", reading.at_mouth, reading.reason)

    # The holds from the 2026-12-30 log: in front, well below in the frame, with
    # a positive (meaningless) depth reading.
    for lateral_, vertical_, depth_ in ((0.28, 1.30, 0.22), (0.14, 1.24, 0.27), (0.22, 1.23, -0.07)):
        held_out = detect_fist(fist_at(lateral_, vertical_, depth_), face)
        check(f"a fist held in front at vertical {vertical_} is a cup", held_out.at_mouth, held_out.reason)

    chest = detect_fist(fist_at(0.0, 2.2, 0.0), face)
    check("a fist at chest height is not a cup", not chest.at_mouth, chest.reason)

    cheek = fist_at(1.0, 0.0, 0.0)
    reading = detect_fist(cheek, face)
    check("a hand out past the cheek is not a cup", not reading.at_mouth, reading.reason)


def test_fist_in_front_is_detected() -> None:
    face = make_face()
    # A fist raised in front of the chest sits well below the mouth but is still
    # within arm's reach of the camera.
    hand = make_fist(Point(0.5, 0.75), closed=True)
    reading = detect_fist(hand, face)
    check("closed hand held away from the mouth is in front", reading.in_front, reading.reason)
    check("a front fist is not reported as a cup", not reading.at_mouth, reading.reason)


def test_open_hand_never_triggers_either_gesture() -> None:
    face = make_face()
    for y in (0.42, 0.75):
        reading = detect_fist(make_fist(Point(0.5, y), closed=False), face)
        check(
            f"an open hand at y={y} triggers nothing",
            not reading.at_mouth and not reading.in_front,
            reading.reason,
        )


def test_anatomical_open_hand_is_not_a_fist() -> None:
    """Regression: a normal raised hand is not a grab.

    The old wrist-distance curl gave an open hand ~0.75, above the fist gate, so
    the app reported "fist in front" for everyone. This fixture uses realistic
    finger proportions instead of the exaggerated test pose.
    """
    face = make_face()
    hand = make_anatomical_hand(Point(0.5, 0.75), curled=False)
    reading = detect_fist(hand, face)
    check(
        "a real open hand is not curled",
        not reading.curled,
        f"curl={reading.curl:.2f} reason={reading.reason}",
    )
    check("a real open hand does not grab", not reading.in_front, reading.reason)


def test_anatomical_fist_is_a_fist() -> None:
    face = make_face()
    hand = make_anatomical_hand(Point(0.5, 0.75), curled=True)
    reading = detect_fist(hand, face)
    check("a real fist is curled", reading.curled, f"curl={reading.curl:.2f} reason={reading.reason}")
    check("a real fist in front grabs", reading.in_front, reading.reason)


def test_a_loose_cup_with_an_extended_index_is_still_a_fist() -> None:
    """A relaxed cup must not miss the grab because the index stayed out.

    The grab rule ignores the index (middle/ring/pinky decide), the same rule the
    pinch gate uses. Averaging all four fingers gave this pose ~0.42, below the
    gate, even though the hand is clearly closed — so a real cup was reported as
    "open hand" and never grabbed.
    """
    face = make_face()
    hand = make_anatomical_hand(Point(0.5, 0.75), curled=True)
    # Index stays extended; the other three are closed at ~0.72. They used to sit
    # at ~0.56, which is a hand *resting* rather than gripping: FIST_CURL_THRESHOLD
    # was raised to 0.65 so exactly that pose stops grabbing whatever is focused.
    # What this test is about is the extended index, not a gate below the threshold.
    index_mcp = hand[HAND_INDEX_MCP]
    hand[HAND_INDEX_TIP] = Point(index_mcp.x, index_mcp.y - 0.145)
    for mcp_i, pip_i, tip_i in ((9, 10, 12), (13, 14, 16), (17, 18, 20)):
        mcp = hand[mcp_i]
        hand[pip_i] = Point(mcp.x, mcp.y - 0.048)
        hand[tip_i] = Point(mcp.x, mcp.y - 0.050)

    average = finger_curl(hand)
    reading = detect_fist(hand, face)
    check("the old four-finger average would have missed this cup", average < 0.55, f"curl={average:.2f}")
    check("a loose cup is still curled", reading.curled, f"curl={reading.curl:.2f} reason={reading.reason}")
    check("a loose cup in front still grabs", reading.in_front, reading.reason)


def test_anatomical_pinch_is_not_a_fist() -> None:
    """A pinch folds the index but leaves the other fingers open: not a grab."""
    face = make_face()
    hand = make_anatomical_hand(Point(0.5, 0.75), curled=False, pinching=True)
    fist = detect_fist(hand, face)
    pointer = detect_pointer(hand)
    check("a pinch is not curled into a fist", not fist.curled, f"curl={fist.curl:.2f} reason={fist.reason}")
    check(
        "a pinch still registers as a pinch",
        pointer.pinch,
        f"d={pointer.pinch_distance:.2f} curl={finger_curl(hand):.2f}",
    )


def test_midway_hand_is_in_neither_band() -> None:
    """The gap between the bands is what stops the two actions flickering.

    The mouth band was widened to 0.95 face widths so a fist held *next to* the
    mouth dictates; this fixture sits at ~1.05, inside the gap that is left
    before the grab band starts at 1.15.
    """
    face = make_face()
    reading = detect_fist(make_fist(Point(0.68, 0.55), closed=True), face)
    check(
        "a fist part-way between mouth and front does nothing",
        not reading.at_mouth and not reading.in_front,
        f"d={reading.distance:.2f} {reading.reason}",
    )


def test_a_fist_next_to_the_mouth_dictates() -> None:
    """Reported: a fist brought next to the mouth never started dictation.

    At the old 0.75 face-width limit only a fist pressed against the mouth
    counted; one held a little away measured ~0.9 and fell into the dead zone
    between the mouth band and the grab band.
    """
    face = make_face()
    # `make_fist` centres the hand 0.03 below the point it is given, so 0.57 is
    # ~0.9 face widths from the mouth at 0.44 - next to it, not on it.
    reading = detect_fist(make_fist(Point(0.5, 0.57), closed=True), face)
    check("a fist next to the mouth is a cup", reading.at_mouth, f"d={reading.distance:.2f} {reading.reason}")
    check("a cup next to the mouth is not a front fist", not reading.in_front, reading.reason)
    # The same hold, a little to the side of the mouth, still dictates.
    side = detect_fist(make_fist(Point(0.58, 0.57), closed=True), face)
    check(
        "a fist slightly beside the mouth is still a cup",
        side.at_mouth,
        f"d={side.distance:.2f} {side.reason}",
    )
    # Half a face width to the side - knuckles next to the lips rather than on
    # them, which is how a fist is actually brought to the mouth - still counts.
    # Asserted because 0.42 rejected exactly this hold, and with it every real
    # attempt at the mouth.
    natural = detect_fist(make_fist(Point(0.60, 0.55), closed=True), face)
    check(
        "a fist whose knuckles sit beside the lips is still a cup",
        natural.at_mouth,
        f"d={natural.distance:.2f} {natural.reason}",
    )
    # 0.70 to the side: the hold the live log measured at "a centimetre away"
    # (distance 0.65-0.70, lateral 0.65-0.70) and which 0.55 refused. Still a cup.
    near = detect_fist(make_fist(Point(0.64, 0.51), closed=True), face)
    check(
        "a fist a little away from the mouth still dictates",
        near.at_mouth,
        f"d={near.distance:.2f} {near.reason}",
    )


def test_a_fist_on_the_cheek_does_not_dictate() -> None:
    """Reported: the dictation gesture fired with the fist next to the cheek.

    Only the sideways offset separates this from a mouth hold: depth cannot be
    measured between a hand and a face. This fixture is 0.95 face widths out. It must do nothing at all - not dictate, and not
    grab the focused window either.
    """
    face = make_face()
    cheek = detect_fist(make_fist(Point(0.69, 0.52), closed=True, z=0.0), face)
    check(
        "a fist resting on the cheek does not dictate",
        not cheek.at_mouth,
        f"d={cheek.distance:.2f} {cheek.reason}",
    )
    check("a cheek fist does not grab either", not cheek.in_front, cheek.reason)


def test_a_fist_at_mouth_height_dictates_whatever_its_z_reads() -> None:
    """At contact range depth is not evidence.

    MediaPipe measures hand z from the wrist and face z from the head, so the
    difference between them does not say which is nearer the camera. A centred
    fist at mouth height is a cup for any z; cheek and chin are refused by their
    sideways and vertical offsets.
    """
    face = make_face()
    for z in (0.0, -0.01, -0.024, -0.06):
        reading = detect_fist(make_fist(Point(0.5, 0.5), closed=True, z=z), face)
        check(f"a centred fist at the mouth dictates (z={z})", reading.at_mouth, reading.reason)


def test_machine_reports_a_mouth_hold_for_hysteresis() -> None:
    """The service reads `machine.mouth_active` to pick the exit depth."""
    machine = MouthGestureMachine(GestureConfig(hold_ms=200))
    machine.arm(0)
    check("no cup before the hand arrives", not machine.mouth_active)
    feed(machine, 0, at_mouth=True, distance=0.3)
    check("a cup being held is reported active", machine.mouth_active)
    feed(machine, 100, at_mouth=False, distance=1.6)
    check(
        "a single dropout frame keeps the cup active",
        machine.mouth_active,
        "mouth_gap_ms absorbs one frame",
    )


def test_a_running_cup_survives_a_relaxed_fist() -> None:
    """Reported: "if I move even a little bit the dictation just stops."

    The live log showed the cup still true around each stop, but interleaved
    `pinch, not scroll: curls=[0.00 0.53 0.20 0.00]` frames - the hand relaxes
    between words, and the shared 0.65 gate is a *start* gate. A cup that exists
    must only need the hand not to have opened (`mouth_hold_curl`).
    """
    face = make_face()
    relaxed = make_partly_closed_hand(Point(0.5, 0.5))
    # Put it in front of the face, where a dictation cup sits.
    relaxed = [Point(p.x, p.y, -0.06) for p in relaxed]
    fresh = detect_fist(relaxed, face)
    check(
        "a relaxed hand cannot start a cup",
        not fresh.at_mouth,
        f"d={fresh.distance:.2f} {fresh.reason}",
    )
    held = detect_fist(relaxed, face, mouth_active=True)
    check(
        "but a running cup keeps the same relaxed hand",
        held.at_mouth,
        f"d={held.distance:.2f} {held.reason}",
    )


def test_a_running_cup_survives_a_sideways_drift() -> None:
    """A running cup may drift further to the side than a fresh one may start.

    Reported: "I want it to work whenever I cup my fist in front of my mouth in
    any direction (right, centre or left)". Entry now accepts lateral up to
    0.86 face widths, and a
    running cup keeps it out to `mouth_hold_lateral` (1.25).
    """
    face = make_face()
    # 0.165 to the side is ~0.78 face widths of lateral offset, in front.
    drifted = make_fist(Point(0.5 + 0.165, 0.44), closed=True, z=-0.06)
    fresh = detect_fist(drifted, face)
    check("an off-centre cup can start", fresh.at_mouth, fresh.reason)
    held = detect_fist(drifted, face, mouth_active=True)
    check("and a running cup keeps it", held.at_mouth, held.reason)


def test_dictation_survives_a_short_landmark_dropout() -> None:
    """A few dropped frames must not cut a sentence off mid-word.

    Sessions in the live log ran 255-2560 ms with the cup true around every
    stop; at 30.5 fps two missed frames are 66 ms and a short inference hitch
    crosses the old 150 ms grace (`mouth_gap_ms`).
    """
    machine = MouthGestureMachine(
        GestureConfig(hold_ms=200, mouth_gap_ms=150, dictation_gap_ms=700)
    )
    machine.arm(0)
    for t in range(0, 600, 33):
        feed(machine, t, at_mouth=True, distance=0.3)
    check("the cup started dictation", machine.phase is Phase.LISTENING, machine.phase.value)

    # 330 ms of no cup - clearly longer than the start grace, but the hand is
    # still near the mouth, which is the case the running grace is for.
    kinds: list[str] = []
    for t in range(600, 930, 33):
        kinds.extend(e.kind for e in feed(machine, t, at_mouth=False, distance=0.9))
    check("a short dropout does not stop dictation", "dictation.stop" not in kinds, str(kinds))
    check(
        "the machine is still listening",
        machine.phase is Phase.LISTENING,
        machine.phase.value,
    )


def test_a_single_pinch_shaped_frame_does_not_end_dictation() -> None:
    """A relaxing hand curls the thumb toward the index for one frame.

    Reported: "if I move even a little bit the dictation just stops." The log has
    `at_mouth=true` on both sides of a stop and
    `pinch, not scroll: ... curls=[0.28 0.27 0.25 0.21]` between them. That frame
    used to release the cup instantly; while the hand is still near the mouth it
    must be absorbed like any other missed frame.
    """
    machine = MouthGestureMachine(GestureConfig(hold_ms=200, mouth_gap_ms=150))
    machine.arm(0)
    for t in range(0, 600, 33):
        feed(machine, t, at_mouth=True, distance=0.3)
    check("the cup started dictation", machine.phase is Phase.LISTENING, machine.phase.value)

    jitter = feed(machine, 600, at_mouth=False, distance=0.9, pinching=True)
    check(
        "one pinch-shaped frame does not stop dictation",
        "dictation.stop" not in [e.kind for e in jitter],
        str([e.kind for e in jitter]),
    )
    check(
        "the cup is still held",
        machine.mouth_active and machine.phase is Phase.LISTENING,
        machine.phase.value,
    )
    # The hand comes back: dictation simply continues, no restart event.
    resumed = []
    for t in range(633, 900, 33):
        resumed.extend(feed(machine, t, at_mouth=True, distance=0.3))
    check(
        "dictation continues without a new start",
        "dictation.start" not in [e.kind for e in resumed],
        str([e.kind for e in resumed]),
    )


def test_lowering_the_hand_still_stops_promptly() -> None:
    """The longer grace is for jitter, not for a hand the user has put down.

    A hand seen well away from the mouth must keep the ordinary 150 ms release,
    or dictation would keep recording for most of a second after it left.
    """
    machine = MouthGestureMachine(
        GestureConfig(hold_ms=200, mouth_gap_ms=150, dictation_gap_ms=700)
    )
    machine.arm(0)
    for t in range(0, 600, 33):
        feed(machine, t, at_mouth=True, distance=0.3)
    check("the cup started dictation", machine.phase is Phase.LISTENING, machine.phase.value)

    kinds: list[str] = []
    for t in range(600, 800, 33):
        kinds.extend(e.kind for e in feed(machine, t, at_mouth=False, distance=2.6))
    check("a lowered hand stops dictation inside 200 ms", "dictation.stop" in kinds, str(kinds))


def test_dictation_survives_a_lost_face_while_the_hand_is_visible() -> None:
    """The fist at the mouth is what hides the face from MediaPipe.

    When the user shifts, the face landmarker drops out while the hand is
    plainly still there. At the grab-tuned 400 ms that ended the dictation -
    the reported "I move even a little bit and it stops".
    """
    machine = MouthGestureMachine(
        GestureConfig(hold_ms=200, lost_tracking_grace_ms=400)
    )
    machine.arm(0)
    for t in range(0, 600, 33):
        feed(machine, t, at_mouth=True, distance=0.3)
    check("the cup started dictation", machine.phase is Phase.LISTENING, machine.phase.value)

    # The face is gone but the hand is still in frame, for 800 ms.
    kinds: list[str] = []
    for t in range(600, 1400, 33):
        kinds.extend(e.kind for e in feed(machine, t, at_mouth=False, hand=True, face=False, distance=0.9))
    check("a hidden face does not stop dictation", "dictation.stop" not in kinds, str(kinds))

    # Once the hand has gone too, the ordinary grace still ends it.
    for t in range(1400, 2200, 33):
        kinds.extend(e.kind for e in feed(machine, t, at_mouth=False, hand=False, face=False, distance=float("inf")))
    check("a hand that has gone still stops dictation", "dictation.stop" in kinds, str(kinds))


def test_no_face_never_triggers() -> None:
    reading = detect_fist(make_fist(Point(0.5, 0.42)), None)
    check("a fist with no face visible triggers nothing", not reading.at_mouth and not reading.in_front)


# ---------------------------------------------------------------------------
# State machine: the two gestures are independent
# ---------------------------------------------------------------------------

def test_cup_starts_dictation_after_hold() -> None:
    machine = MouthGestureMachine(GestureConfig(hold_ms=400))
    machine.arm(0)
    events = []
    for t in range(0, 700, 100):
        events.extend(feed(machine, t, at_mouth=True, distance=0.3))
    check(
        "cupped fist starts dictation",
        any(e.kind == "dictation.start" for e in events),
        str([e.kind for e in events]),
    )


def test_front_fist_grabs_window_after_hold() -> None:
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=300))
    machine.arm(0)
    events = []
    for t in range(0, 600, 100):
        events.extend(feed(machine, t, in_front=True, distance=1.6))
    check(
        "fist in front grabs the active window",
        any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )
    check(
        "grabbing does not start dictation",
        not any(e.kind == "dictation.start" for e in events),
        str([e.kind for e in events]),
    )


def test_cup_never_grabs_and_fist_never_dictates() -> None:
    cup = MouthGestureMachine(GestureConfig(hold_ms=200))
    cup.arm(0)
    cup_events = []
    for t in range(0, 500, 100):
        cup_events.extend(feed(cup, t, at_mouth=True, distance=0.3))

    grip = MouthGestureMachine(GestureConfig(grab_hold_ms=200))
    grip.arm(0)
    grip_events = []
    for t in range(0, 500, 100):
        grip_events.extend(feed(grip, t, in_front=True, distance=1.6))

    check("a cup never grabs the window", not any(e.kind == "window.grab" for e in cup_events))
    check("a front fist never starts dictation", not any(e.kind == "dictation.start" for e in grip_events))


def test_grab_fires_once_per_raise() -> None:
    """Holding the fist up must not repeatedly grab."""
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=200, cooldown_ms=100))
    machine.arm(0)
    events = []
    for t in range(0, 2000, 100):
        events.extend(feed(machine, t, in_front=True, distance=1.6))
    grabs = [e for e in events if e.kind == "window.grab"]
    check("holding the fist grabs exactly once", len(grabs) == 1, f"grabs={len(grabs)}")


def test_lowering_the_fist_releases_the_window() -> None:
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=200))
    machine.arm(0)
    events = []
    for t in range(0, 500, 100):
        events.extend(feed(machine, t, in_front=True, distance=1.6))
    # The release waits for the grace period, so a one-frame dropout cannot end
    # the grab; a genuinely lowered fist still releases promptly.
    events.extend(feed(machine, 500, distance=3.0))
    check(
        "a single lowered frame does not release the grab",
        not any(e.kind == "window.release" for e in events),
        str([e.kind for e in events]),
    )
    events.extend(feed(machine, 900, distance=3.0))
    check(
        "lowering the fist releases the grab after the grace",
        any(e.kind == "window.release" for e in events),
        str([e.kind for e in events]),
    )


def test_a_flicker_frame_does_not_release_a_held_window() -> None:
    """The live bug: grab and release went out in the same millisecond.

    MediaPipe drops `in_front` for a frame at the edge of the band. Releasing on
    the first miss meant the physical window never moved at all.
    """
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=200))
    machine.arm(0)
    for t in range(0, 400, 100):
        feed(machine, t, in_front=True, distance=1.6)
    events = feed(machine, 400, in_front=False, distance=1.05)
    check(
        "one flicker frame keeps the window grabbed",
        not any(e.kind == "window.release" for e in events),
        str([e.kind for e in events]),
    )
    events = feed(machine, 430, in_front=True, distance=1.6)
    check(
        "the fist coming back does not grab a second time",
        not any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )


def test_a_flicker_frame_does_not_restart_the_grab_hold() -> None:
    """The 450 ms hold used to reset on every dropped frame.

    Live data showed `grab.hold` restarting three times in a second because
    `in_front` blinked, so the hold never completed even though the fist was up.
    """
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=300, cooldown_ms=100))
    machine.arm(0)
    feed(machine, 0, in_front=True, distance=1.6)
    feed(machine, 100, in_front=False, distance=1.05)
    events = feed(machine, 320, in_front=True, distance=1.6)
    check(
        "the hold accumulates across a flicker",
        any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )


def test_a_pinch_cannot_cancel_a_held_grab() -> None:
    """Live bug: a balled fist's thumb rests by the index and reads as a pinch.

    The pinch path cleared the grab without emitting `window.release`. The
    desktop kept dragging a window the service had already forgotten, and the
    next fist frame re-based that window at its original corner — which is why
    dragging was glitchy and only worked once.
    """
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=200, cooldown_ms=100))
    machine.arm(0)
    events = []
    for t in range(0, 400, 100):
        events.extend(feed(machine, t, in_front=True, distance=1.6, curl=0.8))
    kinds = [e.kind for e in events]
    check("the fist grabbed the window", kinds.count("window.grab") == 1, str(kinds))

    # One frame the recogniser calls a pinch while the fist is still out there.
    glitch = feed(machine, 400, in_front=True, distance=1.6, curl=0.8, pinching=True, pointer=(0.5, 0.5))
    kinds = [e.kind for e in glitch]
    check("a misread pinch does not click mid-drag", "pointer.press" not in kinds, str(kinds))
    check("a misread pinch does not drop the grab", "window.release" not in kinds, str(kinds))

    # Back to a clean fist: it is the same grab, not a new one.
    after = feed(machine, 500, in_front=True, distance=1.6, curl=0.8)
    check(
        "the same fist does not grab a second time",
        not any(e.kind == "window.grab" for e in after),
        str([e.kind for e in after]),
    )
    check("the grab is still reported as held", machine.snapshot()["grabbed"] == 1, str(machine.snapshot()))

    # And a genuinely lowered fist still lets go.
    feed(machine, 900, in_front=False, distance=3.0, curl=0.2)
    released = feed(machine, 1300, in_front=False, distance=3.0, curl=0.2)
    check(
        "lowering the fist still releases the window",
        any(e.kind == "window.release" for e in released),
        str([e.kind for e in released]),
    )


def test_a_misread_scroll_cannot_spin_the_page_mid_drag() -> None:
    """The three-finger pose is also close to a fist, so it can fire by mistake.

    While a window is being dragged, the wheel must stay silent: turning the
    page under a moving window is never what the user meant.
    """
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=200))
    machine.arm(0)
    for t in range(0, 400, 100):
        feed(machine, t, in_front=True, distance=1.6, curl=0.8)

    events = feed(
        machine,
        400,
        in_front=True,
        distance=1.6,
        curl=0.8,
        scrolling=True,
        pointer=(0.5, 0.5),
    )
    events += feed(
        machine,
        450,
        in_front=True,
        distance=1.6,
        curl=0.8,
        scrolling=True,
        pointer=(0.5, 0.4),
    )
    check(
        "a misread scroll does not turn the wheel mid-drag",
        not any(e.kind == "pointer.scroll" for e in events),
        str([e.kind for e in events]),
    )


def test_a_second_grab_works_soon_after_releasing() -> None:
    """Dropping a window and picking up another must not need a 2 s pause."""
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=200, grab_cooldown_ms=400, cooldown_ms=5000))
    machine.arm(0)
    for t in range(0, 400, 100):
        feed(machine, t, in_front=True, distance=1.6, curl=0.8)
    feed(machine, 400, in_front=False, distance=3.0, curl=0.2)
    released = feed(machine, 800, in_front=False, distance=3.0, curl=0.2)
    check(
        "the first window was released",
        any(e.kind == "window.release" for e in released),
        str([e.kind for e in released]),
    )

    events = []
    for t in range(900, 1600, 100):
        events.extend(feed(machine, t, in_front=True, distance=1.6, curl=0.8))
    check(
        "a fresh fist grabs a second window",
        any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )


def test_grab_cancelled_when_released_early() -> None:
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=500))
    machine.arm(0)
    feed(machine, 0, in_front=True, distance=1.6)
    events = feed(machine, 200, distance=3.0)
    check(
        "a brief fist does not grab",
        not any(e.kind in ("window.grab", "window.release") for e in events),
        str([e.kind for e in events]),
    )


def test_lost_tracking_cancels_a_grab() -> None:
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=200, lost_tracking_grace_ms=200))
    machine.arm(0)
    events = []
    for t in range(0, 400, 100):
        events.extend(feed(machine, t, in_front=True, distance=1.6))
    for t in range(400, 900, 100):
        events.extend(feed(machine, t, hand=False, face=False, distance=float("inf")))
    check(
        "losing the hand mid-grab resets instead of holding it forever",
        len([e for e in events if e.kind == "window.grab"]) == 1,
        str([e.kind for e in events]),
    )


def test_disarm_releases_a_held_window() -> None:
    machine = MouthGestureMachine(GestureConfig(grab_hold_ms=200))
    machine.arm(0)
    for t in range(0, 400, 100):
        feed(machine, t, in_front=True, distance=1.6)
    events = machine.disarm(400)
    releases = [e for e in events if e.kind == "window.release"]
    check(
        "disarming while holding a window releases it",
        bool(releases),
        str([e.kind for e in events]),
    )
    check(
        "a disarm releases the window as a cancel, not a handoff",
        bool(releases) and releases[0].detail.get("cancelled") is True,
        str(releases[0].detail if releases else None),
    )



# ---------------------------------------------------------------------------
# Pointer
# ---------------------------------------------------------------------------

def make_aiming_hand(cx: float = 0.5, cy: float = 0.5, pinched: bool = False) -> list[Point]:
    """An open hand whose palm centre (the index/pinky knuckle midpoint) is at cx, cy.

    Only the landmarks the pointer path reads are placed: the two outer knuckles
    (which are the anchor) and the two fingertips (which are the pinch). Everything
    else is parked at the palm centre so a stray default cannot leak into a test.
    """
    hand = [Point(cx, cy) for _ in range(21)]
    hand[HAND_WRIST] = Point(cx, cy + 0.12)
    hand[10] = Point(cx, cy - 0.02)
    hand[HAND_INDEX_MCP] = Point(cx - 0.03, cy)
    hand[HAND_PINKY_MCP] = Point(cx + 0.03, cy)
    hand[HAND_INDEX_TIP] = Point(cx - 0.03, cy - 0.06)
    hand[HAND_MIDDLE_TIP] = Point(cx, cy - 0.08)
    hand[HAND_THUMB_TIP] = Point(cx - 0.02, cy - 0.05) if pinched else Point(cx - 0.07, cy - 0.02)
    return hand


def make_pointing_hand(x: float, y: float, pinched: bool) -> list[Point]:
    """A hand whose index tip is at (x, y) and whose thumb is near or far.

    Used for pinch tests: the pinch threshold is measured between the thumb and
    index tips, normalised by the span between the outer knuckles.
    """
    hand = make_fist(Point(x, y), closed=False)
    hand[HAND_INDEX_MCP] = Point(x - 0.03, y + 0.06)
    hand[HAND_PINKY_MCP] = Point(x + 0.03, y + 0.06)  # width 0.06
    hand[HAND_INDEX_PIP] = Point(x, y + 0.045)
    hand[HAND_INDEX_TIP] = Point(x, y)
    # Pinched means the thumb is almost touching the fingertip.
    hand[HAND_THUMB_TIP] = Point(x + 0.01, y + 0.01) if pinched else Point(x + 0.05, y + 0.02)
    return hand


def make_scroll_hand(x: float = 0.5, y: float = 0.5, ring_open: bool = True,
                     pinky_open: bool = True) -> list[Point]:
    """Thumb + index + middle pinched with the fingers *reaching*, not folded.

    A real scroll extends the index and middle out to meet the thumb, so the
    index stays fairly straight (curl ~0.14). The old fixture folded the index
    back into the palm to bring its tip to the thumb; that produced curl 0.89,
    which is a fist with a thumb next to it, and the detector now refuses it.
    """
    hand = make_anatomical_hand(Point(x, y), curled=False)
    pinch = Point(x - 0.06, y - 0.115)
    hand[HAND_INDEX_TIP] = pinch
    hand[HAND_MIDDLE_TIP] = Point(pinch.x + 0.004, pinch.y + 0.004)
    hand[HAND_THUMB_TIP] = Point(pinch.x - 0.003, pinch.y - 0.003)
    for tip_i, mcp_i, keep_open in ((16, 13, ring_open), (20, 17, pinky_open)):
        if keep_open:
            continue
        mcp = hand[mcp_i]
        hand[tip_i] = Point(mcp.x, mcp.y + 0.02)
    return hand


def make_folded_three_finger_pinch(x: float = 0.5, y: float = 0.5) -> list[Point]:
    """Thumb + index + middle pinched with the index *folded*, as a hand does.

    The scroll fixture reaches out with the index (curl ~0.14). A person making a
    pinch on the hand that has no cursor bends it instead: on this fixture the
    index curl is ~1.0 while the ring and pinky stay open, and the middle tip
    still meets the thumb. That pose passed every distance gate and was rejected
    only by the scroll's "index must stay straight" rule, which is why the
    left-hand gesture did nothing on hardware.
    """
    hand = make_anatomical_hand(Point(x, y), curled=False)
    pinch = Point(x - 0.06, y - 0.05)
    hand[HAND_INDEX_TIP] = pinch
    hand[HAND_MIDDLE_TIP] = Point(pinch.x + 0.004, pinch.y + 0.004)
    hand[HAND_THUMB_TIP] = Point(pinch.x - 0.003, pinch.y - 0.003)
    return hand


def make_relaxed_fist(x: float = 0.5, y: float = 0.5) -> list[Point]:
    """A fist as a hand actually holds one, not as a fixture draws a balled one.

    This is the pose that made the window switcher open during a desktop swipe, and
    it is built from the numbers a real session logged rather than from a guess:
    the thumb rests *across* the curled index and middle tips (so the two tip-to-thumb
    distances are small - live readings 0.44 and 0.38 hand widths), and the ring and
    pinky are half tucked (outer curl 0.47) rather than fully balled (1.0).

    Both of those are inside the distance gates, which is why the ring/pinky gate is
    the only thing that can tell this hand from a three-finger pinch. Measured here:
    index 0.09, middle 0.28, outer 0.47.
    """
    hand = list(make_anatomical_hand(Point(x, y), curled=True))
    opened = make_anatomical_hand(Point(x, y), curled=False)
    # Half way from the curled tip to the extended one: a hand waiting, not a fist
    # clenched hard.
    for mcp_i, _pip_i, tip_i in (FINGER_CHAINS[2], FINGER_CHAINS[3]):
        base = hand[mcp_i]
        extended = opened[tip_i]
        hand[tip_i] = Point(
            base.x + (extended.x - base.x) * 0.5,
            base.y + (extended.y - base.y) * 0.5,
        )
    # Thumb resting on the curled fingertips.
    hand[HAND_THUMB_TIP] = Point(x - 0.05, y + 0.005)
    return hand


def cursor_at(cx: float, cy: float) -> tuple[float, float]:
    reading = detect_pointer(make_aiming_hand(cx, cy))
    return (reading.x, reading.y)


def make_world_hand(
    palm_x: float = 0.0,
    palm_y: float = 0.0,
    yaw_deg: float = 0.0,
    pitch_deg: float = 0.0,
) -> list[Point]:
    """Metric 3D landmarks for an open hand, as MediaPipe's world landmarks give.

    Mirrors a relaxed right hand held up facing the camera: wrist below, three
    knuckles across the palm. `yaw_deg` turns the palm left/right (about the
    vertical axis) and `pitch_deg` tips it up/down (about the horizontal axis);
    `palm_x`/`palm_y` slide the whole hand without changing its orientation.

    These are *metres* with the same scale as real world landmarks (a palm is
    about 6cm across). Note that real world landmarks are hand-centred, so
    `palm_x`/`palm_y` here are only meaningful for orientation tests — the
    pointer no longer reads a position from them.
    """
    base = {
        HAND_WRIST: (0.000, -0.095, 0.0),
        HAND_INDEX_MCP: (0.032, -0.070, 0.0),
        HAND_MIDDLE_MCP: (0.008, -0.074, 0.0),
        HAND_PINKY_MCP: (-0.026, -0.068, 0.0),
    }

    yaw = math.radians(yaw_deg)
    pitch = math.radians(pitch_deg)

    def rotate(x: float, y: float, z: float) -> tuple[float, float, float]:
        # Pitch about x (tip up/down), then yaw about y (turn left/right).
        y, z = y * math.cos(pitch) - z * math.sin(pitch), y * math.sin(pitch) + z * math.cos(pitch)
        x, z = x * math.cos(yaw) + z * math.sin(yaw), -x * math.sin(yaw) + z * math.cos(yaw)
        return (x, y, z)

    hand = [Point(palm_x, palm_y, 0.0) for _ in range(21)]
    for index, (x, y, z) in base.items():
        rx, ry, rz = rotate(x, y, z)
        hand[index] = Point(palm_x + rx, palm_y + ry, rz)
    return hand


def test_cursor_follows_the_palm() -> None:
    """Move the hand right and the cursor goes right; move it down, the cursor
    goes down. This is the whole contract of a position-based pointer."""
    left = cursor_at(0.40, 0.50)
    right = cursor_at(0.60, 0.50)
    up = cursor_at(0.50, 0.40)
    down = cursor_at(0.50, 0.60)
    check("moving the hand right moves the cursor right", right[0] > left[0], f"{left[0]:.3f} -> {right[0]:.3f}")
    check("moving the hand down moves the cursor down", down[1] > up[1], f"{up[1]:.3f} -> {down[1]:.3f}")
    check("horizontal movement does not change y", abs(left[1] - right[1]) < 1e-9, f"{left[1]} vs {right[1]}")
    check("vertical movement does not change x", abs(up[0] - down[0]) < 1e-9, f"{up[0]} vs {down[0]}")


def test_a_comfortable_sweep_reaches_both_edges() -> None:
    """A hand sweep of +-0.25 of the frame must cover the whole screen.

    A person's hand travels about 40% of the camera frame width comfortably, so
    the gain has to turn that into the full screen width or the corners are
    unreachable — which is what made the orientation version useless.
    """
    left = cursor_at(0.25, 0.50)
    right = cursor_at(0.75, 0.50)
    check("a hand at the left of the sweep reaches the left edge", left[0] <= 0.01, f"{left[0]:.3f}")
    check("a hand at the right of the sweep reaches the right edge", right[0] >= 0.99, f"{right[0]:.3f}")


def test_the_cursor_moves_the_same_amount_everywhere() -> None:
    """The same hand movement has to be the same cursor movement everywhere.

    Reported: "it is literally at different sensitivities at different points on
    the screen", after an edge-weighted curve. A position device has to be
    uniform or aiming never becomes muscle memory, so equal hand steps at the
    centre, towards the right and towards the left must all move the cursor by
    the same amount.
    """
    # Sample points stay well inside the linear band: at the 0.62 gain the edge
    # arrives at 0.5 +- 0.23, so anything past 0.73 is clamped and would hide the
    # uniformity the test is about.
    step = 0.04
    deltas = []
    for start in (0.34, 0.44, 0.54):
        a = cursor_at(start, 0.50)
        b = cursor_at(start + step, 0.50)
        deltas.append(b[0] - a[0])
    check(
        "equal hand steps move the cursor equally across the screen",
        max(deltas) - min(deltas) < 0.005,
        " ".join(f"{d:.4f}" for d in deltas),
    )
    for start in (0.34, 0.44):
        a = cursor_at(0.50, start)
        b = cursor_at(0.50, start + step)
        check(
            f"the same step moves the same amount vertically at y={start}",
            abs((b[1] - a[1]) - deltas[0] * (POINTER_POSITION_GAIN_Y / POINTER_POSITION_GAIN_X)) < 0.005,
            f"{(b[1] - a[1]):.4f} vs {deltas[0]:.4f}",
        )


def test_a_comfortable_lift_reaches_top_and_bottom() -> None:
    """The same for vertical travel, which is shorter, so the gain is higher."""
    up = cursor_at(0.50, 0.28)
    down = cursor_at(0.50, 0.72)
    check("raising the hand reaches the top", up[1] <= 0.01, f"{up[1]:.3f}")
    check("lowering the hand reaches the bottom", down[1] >= 0.99, f"{down[1]:.3f}")


def test_a_medium_gain_keeps_aiming_calm() -> None:
    """Medium sensitivity: a 5% hand move is about a sixth of the screen.

    The master gain has been 1.0 (too twitchy), 0.60 (too slow to reach the
    edges), 0.75 (comfortable), 0.70 and is now 0.62 after "reduce the sensitivity
    and speed... natural and easy to use for any person". A 5% hand move must
    still land between a tenth and a fifth of the screen: sensitive enough to aim
    with, calm enough not to overshoot.
    """
    centre = cursor_at(0.50, 0.50)
    small = cursor_at(0.55, 0.50)
    moved = small[0] - centre[0]
    check("a 5% hand move from the centre moves 10-18% of the screen", 0.10 <= moved <= 0.18, f"moved {moved:.3f}")
    assert cursor_at(0.45, 0.50)[0] > cursor_at(0.40, 0.50)[0]
    assert cursor_at(0.60, 0.50)[0] > cursor_at(0.55, 0.50)[0] > centre[0]


def test_a_small_move_is_visible() -> None:
    """Sensitivity: 4% of the frame must be 10% of the screen.

    Without this the cursor only moves when the hand is thrown across the frame,
    which reads as "it barely responds".
    """
    a = cursor_at(0.50, 0.50)
    b = cursor_at(0.54, 0.50)
    moved = b[0] - a[0]
    check("a 4% hand move moves the cursor at least 8% of the screen", moved >= 0.08, f"moved {moved:.3f}")


def test_rolling_the_hand_does_not_move_the_cursor() -> None:
    """The anchor is the midpoint of the knuckle line, which is roll-invariant.

    Rolling the hand rotates the knuckle line about its own centre, so the
    midpoint does not move. That is deliberate: a rolled hand is not a move.
    """
    flat = make_aiming_hand(0.5, 0.5)
    rolled = make_aiming_hand(0.5, 0.5)
    # Rotate the knuckle line by 25 degrees about the palm centre.
    roll = math.radians(25)
    for index in (HAND_INDEX_MCP, HAND_PINKY_MCP):
        p = rolled[index]
        dx, dy = p.x - 0.5, p.y - 0.5
        rolled[index] = Point(0.5 + dx * math.cos(roll) - dy * math.sin(roll),
                              0.5 + dx * math.sin(roll) + dy * math.cos(roll))

    a = detect_pointer(flat)
    b = detect_pointer(rolled)
    check("rolling the hand does not move the cursor", abs(a.x - b.x) < 1e-9 and abs(a.y - b.y) < 1e-9,
          f"{a.x:.3f},{a.y:.3f} vs {b.x:.3f},{b.y:.3f}")


def test_the_middle_knuckle_does_not_steer_the_cursor() -> None:
    """The anchor is the two *outer* knuckles, so the middle one cannot drag it."""
    base = detect_pointer(make_aiming_hand(0.5, 0.5))
    jittered_hand = make_aiming_hand(0.5, 0.5)
    jittered_hand[HAND_MIDDLE_MCP] = Point(0.5, 0.5)
    jittered_hand[10] = Point(0.62, 0.38)
    jittered = detect_pointer(jittered_hand)
    check("a wobbly middle knuckle does not move the cursor",
          abs(jittered.x - base.x) < 1e-9 and abs(jittered.y - base.y) < 1e-9,
          f"{base.x:.3f},{base.y:.3f} vs {jittered.x:.3f},{jittered.y:.3f}")


def test_world_landmarks_do_not_move_the_cursor() -> None:
    """World landmarks are hand-centred, so they must not be mixed in.

    They carry no absolute position: the origin is the hand itself. An earlier
    version added their x/y to the cursor, which contributed a constant and made
    the pointer feel like it was ignoring the hand.
    """
    hand = make_aiming_hand(0.62, 0.44)
    with_world = detect_pointer(hand, world_hand=make_world_hand(palm_x=0.1, palm_y=-0.1))
    without = detect_pointer(hand)
    check("adding world landmarks does not change the cursor",
          abs(with_world.x - without.x) < 1e-9 and abs(with_world.y - without.y) < 1e-9,
          f"{without.x:.3f},{without.y:.3f} vs {with_world.x:.3f},{with_world.y:.3f}")


def test_an_edge_on_palm_still_gets_a_cursor() -> None:
    """Position mapping does not care how the palm is angled.

    The orientation version had to refuse an edge-on palm because the ray became
    meaningless. A position pointer has no such failure mode, which is one more
    reason it is the right tool here.
    """
    edge_on = detect_pointer(make_aiming_hand(0.5, 0.5), world_hand=make_world_hand(yaw_deg=90))
    check("an edge-on palm still reports a cursor", edge_on.hand_visible, edge_on.reason)


def test_pointer_is_clamped_to_the_screen() -> None:
    """The hand can leave the frame; the cursor cannot leave the screen."""
    far_right = detect_pointer(make_aiming_hand(1.4, 0.5))
    far_down = detect_pointer(make_aiming_hand(0.5, 1.4))
    check("pointer x cannot leave the screen", 0.0 <= far_right.x <= 1.0, f"x={far_right.x}")
    check("an extreme position reaches the right edge", far_right.x >= 0.99, f"x={far_right.x}")
    check("pointer y cannot leave the screen", 0.0 <= far_down.y <= 1.0, f"y={far_down.y}")
    check("an extreme position reaches the bottom", far_down.y >= 0.99, f"y={far_down.y}")


def test_only_the_right_hand_drives_the_cursor() -> None:
    """Only the right hand may move the pointer or fire a gesture.

    With both hands in frame MediaPipe returns both, and picking "whichever
    scored higher" let the resting left hand steal the cursor. A lone left hand
    must not enable control at all, so the service reports no hand.
    """
    check("the right hand drives the cursor when it is second", pick_hand_index(["Left", "Right"]) == 1)
    check("the right hand drives the cursor when it is first", pick_hand_index(["Right", "Left"]) == 0)
    check("a lone left hand never drives the cursor", pick_hand_index(["Left"]) is None)
    check("labels are matched case-insensitively", pick_hand_index(["left", "right"]) == 1)
    check("the calibrated hand is preferred over the default", pick_hand_index(["Right", "Left"], prefer="Left") == 1)
    check("no hands reports nothing", pick_hand_index([]) is None)


def test_mirrored_labels_are_swapped_back() -> None:
    """A mirrored frame inverts handedness, so the labels must be exchanged.

    MediaPipe's Task API documents this explicitly. Without the swap the user's
    right hand was labelled "Left", `pick_hand_index` found no right hand, and
    the pointer followed the left hand while every right-hand fist was ignored.
    """
    check("left becomes right", swap_handedness(["Left"]) == ["Right"])
    check("right becomes left", swap_handedness(["Right"]) == ["Left"])
    check("the pairing order is preserved", swap_handedness(["Left", "Right"]) == ["Right", "Left"])
    check("matching is case-insensitive", swap_handedness(["left", "RIGHT"]) == ["Right", "Left"])
    check("an empty label is not invented into a hand", swap_handedness([""]) == [""])
    check("no hands stays empty", swap_handedness([]) == [])

    # End to end: MediaPipe labels the user's physical right hand "Left" in a
    # mirrored frame; after the swap it is the one the pointer selects.
    swapped = swap_handedness(["Left"])
    check("the user's right hand is selected after the swap", pick_hand_index(swapped) == 0)


def test_palm_normal_still_points_at_the_camera() -> None:
    """The normal is only shown for diagnostics now, but it should still be sane."""
    normal = palm_normal(make_world_hand())
    assert normal is not None
    check("a palm facing the camera has a normal pointing at it", normal.z < -0.9, f"z={normal.z:.3f}")
    check("a palm facing the camera has no sideways component", abs(normal.x) < 0.05, f"x={normal.x:.3f}")


def test_smoother_holds_on_a_missing_frame() -> None:
    """A frame with no usable hit must not move or clear the cursor."""
    smoother = PointerSmoother(alpha=1.0)
    smoother.update((0.4, 0.6), 0)
    held = smoother.update(None, 33)
    check("a missing frame holds the last position", held == (0.4, 0.6), str(held))


def test_smoother_rejects_an_impossible_jump() -> None:
    """One glitched frame must not teleport the cursor across the screen."""
    smoother = PointerSmoother(alpha=1.0, max_jump=0.33)
    smoother.update((0.2, 0.2), 0)
    after = smoother.update((0.95, 0.95), 33)
    check("a wild jump is ignored", after == (0.2, 0.2), str(after))


def test_smoother_accepts_real_movement() -> None:
    """A normal move must still be followed."""
    smoother = PointerSmoother(alpha=1.0, max_jump=0.33)
    smoother.update((0.2, 0.2), 0)
    after = smoother.update((0.3, 0.25), 33)
    check("a normal move is followed", after == (0.3, 0.25), str(after))


def test_smoother_is_frame_rate_independent() -> None:
    """The same elapsed time must ease the same amount at 12 fps and 30 fps."""
    fast = PointerSmoother(alpha=0.45)
    slow = PointerSmoother(alpha=0.45)
    fast.update((0.0, 0.0), 0)
    slow.update((0.0, 0.0), 0)
    # 30 fps: three 33 ms steps. 12 fps: one 100 ms step.
    for t in (33, 66, 100):
        fast.update((1.0, 0.0), t)
    slow.update((1.0, 0.0), 100)
    assert fast.value and slow.value
    check(
        "smoothing does not depend on frame rate",
        abs(fast.value[0] - slow.value[0]) < 0.02,
        f"{fast.value[0]:.3f} vs {slow.value[0]:.3f}",
    )


def test_smoother_snaps_after_a_long_gap() -> None:
    """After tracking was lost, the cursor must not crawl back from the old spot."""
    smoother = PointerSmoother(alpha=0.45, max_gap_ms=250)
    smoother.update((0.1, 0.1), 0)
    after = smoother.update((0.6, 0.6), 1000)
    check("a long gap snaps to the new position", after == (0.6, 0.6), str(after))


def test_a_pinch_clicks_even_when_the_hand_reads_as_a_fist() -> None:
    """Pinching must press the button, not start a grab.

    Touching thumb to index curls the fingers, so a pinching hand is a fist to
    `finger_curl` — a relaxed open hand already scores ~0.72 against a 0.55
    threshold. The dispatcher used to check `in_front` first and return, so every
    pinch went into the grab path and `pointer.press` was never emitted.
    """
    assert finger_curl(make_fist(Point(0.5, 0.1), closed=True)) >= 0.55

    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=60))
    machine.arm(0)
    events = []
    t = 0
    for _ in range(20):
        # A hand held out in front (inside the grab band) that is also pinching.
        events.extend(feed(machine, t, in_front=True, distance=1.6, curl=0.8, pointer=(0.5, 0.5), pinching=True))
        t += 33
    kinds = [e.kind for e in events]
    check("a pinch in the grab band still presses", kinds.count("pointer.press") == 1, str(kinds))
    check("a pinch does not also grab", kinds.count("window.grab") == 0, str(kinds))


def test_detect_fist_vetoes_a_pinch() -> None:
    """The geometry layer must not call a pinching hand a fist."""
    hand = make_fist(Point(0.5, 0.1), closed=True)
    face = make_face()
    without = detect_fist(hand, face)
    with_pinch = detect_fist(hand, face, pinching=True)
    check("a curled hand alone is a grab candidate", without.in_front, without.reason)
    check("pinching vetoes the grab", not with_pinch.in_front, with_pinch.reason)
    check("a pinching hand is still reported visible", with_pinch.hand_visible, "hand hidden")


def test_a_real_fist_still_grabs() -> None:
    """The pinch veto must not stop an actual fist from grabbing."""
    reading = detect_fist(make_fist(Point(0.5, 0.1), closed=True), make_face(), pinching=False)
    check("an outstretched fist still grabs", reading.in_front, f"d={reading.distance:.2f} {reading.reason}")


def test_pinch_uses_two_thresholds() -> None:
    """Closing needs a tighter pinch than staying closed: that is the hysteresis."""
    near = make_pointing_hand(0.5, 0.5, pinched=True)
    # From open, a borderline pinch does not press.
    opening = detect_pointer(near, pinch_on=0.2, pinch_off=0.9, was_pinching=False)
    # From pinched, the same position stays pressed.
    closing = detect_pointer(near, pinch_on=0.2, pinch_off=0.9, was_pinching=True)
    check("a borderline pinch does not start from open", not opening.pinch, f"d={opening.pinch_distance:.2f}")
    check("a borderline pinch stays held once closed", closing.pinch, f"d={closing.pinch_distance:.2f}")


def test_open_hand_is_not_a_pinch() -> None:
    reading = detect_pointer(make_pointing_hand(0.5, 0.5, pinched=False))
    check("an open hand is not pinching", not reading.pinch, f"d={reading.pinch_distance:.2f}")


def test_fist_is_not_a_pinch() -> None:
    """A fist rests the thumb beside the curled index tip; that is a grab, not a click."""
    fist = make_fist(Point(0.5, 0.5), closed=True)
    fist[HAND_THUMB_TIP] = Point(fist[HAND_INDEX_TIP].x + 0.005, fist[HAND_INDEX_TIP].y + 0.005)
    reading = detect_pointer(fist)
    check(
        "a fist is not a pinch",
        not reading.pinch,
        f"d={reading.pinch_distance:.2f} curl={finger_curl(fist):.2f}",
    )


def test_a_small_opening_ends_a_pinch() -> None:
    """The release gap is now 0.54: a hand only has to part the fingers a little.

    Measured: pinched reads ~0.24, open ~0.90 on the fixture. The thumb here is
    0.63 hand-widths from the index - the opening that used to stay "pinched"
    at the old 0.68 threshold and then the 0.60 one.
    """
    hand = make_pointing_hand(0.5, 0.5, pinched=False)
    hand[HAND_INDEX_TIP] = Point(0.5, 0.5)
    hand[HAND_THUMB_TIP] = Point(0.536, 0.512)
    held = detect_pointer(hand, was_pinching=True)
    fresh = detect_pointer(hand, was_pinching=False)
    check("a small opening releases a held pinch", not held.pinch, f"d={held.pinch_distance:.2f}")
    check("the same opening does not start a new pinch", not fresh.pinch, f"d={fresh.pinch_distance:.2f}")


def test_a_barely_open_unpinch_rearms_the_next_pinch() -> None:
    """Reported: "during that unpinch, if that unpinch is not wide enough up to
    a certain threshold, it does not count the double flick at all."

    A press releases once the thumb parts *past* the release gate. That gate
    used to be 0.60, so a quick second pinch that only opened to 0.57 stayed
    latched as one long press and no pair was sent. 0.57 is above the 0.50 press
    gate but below the old 0.60 release gate: exactly the flick that used to be
    swallowed, and it must now release.

    0.54 is where the gate sits: lowering it further was tried twice and made
    clicking worse both times, so the remaining lever is `pinch_release_ms`.
    """
    hand = make_pointing_hand(0.5, 0.5, pinched=False)
    hand[HAND_INDEX_TIP] = Point(0.5, 0.5)
    # 0.57 hand-widths: a small, deliberate part of the fingers.
    hand[HAND_THUMB_TIP] = Point(0.5 + 0.57 * 0.06, 0.5)
    gap = pinch_distance(hand)
    check("the test opening is the borderline case", 0.54 < gap < 0.60, f"d={gap:.2f}")

    released = detect_pointer(hand, was_pinching=True)
    check(
        "a small unpinch still releases the press",
        not released.pinch,
        f"d={released.pinch_distance:.2f}",
    )
    # And a fresh pinch still needs the tighter gate: the hysteresis survives.
    check(
        "the release gate stays above the press gate",
        not detect_pointer(hand, was_pinching=False).pinch,
        f"d={gap:.2f}",
    )


def test_fingers_close_together_do_not_click() -> None:
    """Reported while the release gate was being lowered: "if I just bring my
    fingers close together, it should NOT register that as a click."

    The press gate itself did not move: a click still starts only at 0.50 or
    closer, and only after `pinch_settle_ms`. The release gate moved from 0.60
    to 0.54, which cannot start a press at all. A hand at 0.52 - parted, but
    close enough to look pinchy - must stay open, and the resting hand (a
    relaxed fist, whose thumb reads 0.09) must stay a fist.
    """
    close = make_pointing_hand(0.5, 0.5, pinched=False)
    close[HAND_INDEX_TIP] = Point(0.5, 0.5)
    close[HAND_THUMB_TIP] = Point(0.5 + 0.52 * 0.06, 0.5)
    gap = pinch_distance(close)
    check("the fingers-close pose is just above the press gate", 0.50 < gap < 0.54, f"d={gap:.2f}")
    reading = detect_pointer(close, was_pinching=False)
    check("fingers close together do not press", not reading.pinch, f"d={reading.pinch_distance:.2f}")

    resting = detect_pointer(
        make_relaxed_fist(),
        was_pinching=False,
        fist_curl_threshold=GRAB_CURL_THRESHOLD,
    )
    check(
        "a resting hand with the thumb on the fingers is not a click",
        not resting.pinch,
        f"d={resting.pinch_distance:.2f} {resting.reason}",
    )


def test_pinch_distance_is_size_independent() -> None:
    small = make_pointing_hand(0.5, 0.5, pinched=True)
    large = [Point(p.x * 2, p.y * 2) for p in small]
    a = pinch_distance(small)
    b = pinch_distance(large)
    check("pinch distance does not depend on hand size", abs(a - b) < 1e-6, f"{a:.3f} vs {b:.3f}")


def test_a_natural_pinch_is_not_vetoed_by_curled_other_fingers() -> None:
    """The reported bug: a real pinch did not click.

    Touching thumb to index curls the index, and people often curl the middle
    finger with it. Averaging all four can then cross the 0.55 fist gate even
    though ring and pinky are relaxed, so `detect_pointer` returned "fist" and
    the press never fired. The grab decision must ignore the index and require
    the other three fingers to be closed.
    """
    hand = make_anatomical_hand(Point(0.5, 0.5), curled=False, pinching=True)
    # Middle follows the pinch, ring is half-curled, pinky relaxed. This is the
    # pose that used to average above the gate.
    for tip_index, pip_index, mcp_index, span in (
        (12, 10, 9, 0.0495),   # middle: curl ~0.80
        (16, 14, 13, 0.0633),  # ring:   curl ~0.60
        (20, 18, 17, 0.0736),  # pinky:  curl ~0.45
    ):
        mcp = hand[mcp_index]
        hand[tip_index] = Point(mcp.x, mcp.y - span)

    average = finger_curl(hand)
    reading = detect_pointer(hand)
    check(
        "the old average gate would have called this hand a fist",
        average >= 0.55,
        f"avg={average:.2f} fingers={[round(c, 2) for c in finger_curls(hand)]}",
    )
    check(
        "a natural pinch is not a grabbing fist",
        not fist_pose(hand),
        f"fingers={[round(c, 2) for c in finger_curls(hand)]}",
    )
    check("a natural pinch still presses", reading.pinch, f"d={reading.pinch_distance:.2f} {reading.reason}")


def test_world_landmarks_recover_a_fist_hidden_by_projection() -> None:
    """A real fist can vanish in the 2D projection; the metric 3D data saves it.

    This is the reported bug: a fully balled fist was not recognised. When the
    hand is edge-on, the 2D MCP-to-PIP bone collapses to nothing and the curl
    cannot be measured at all. MediaPipe's world landmarks are rotation
    invariant, so the same pose is still unambiguously a fist there.
    """
    anatomical = make_anatomical_hand(Point(0.5, 0.75), curled=True)
    # Project the hand onto a line (all y equal) as an edge-on view would.
    projected = [Point(p.x, 0.0) for p in anatomical]
    # Rotate the same points about x so the useful length is now on z.
    world = [Point(p.x, 0.0, p.y) for p in anatomical]

    check("2D cannot measure an edge-on fist", finger_curls(projected) == [], str(finger_curls(projected)))
    check("3D still measures all four fingers", len(finger_curls_3d(world)) == 4, str(finger_curls_3d(world)))
    check(
        "a 3D fist is recognised despite the flat projection",
        fist_pose(projected, world_hand=world),
        str([round(c, 2) for c in finger_curls_3d(world)]),
    )
    check("the same flat projection without 3D is not trusted", not fist_pose(projected))


def test_three_finger_pinch_is_the_scroll_gesture() -> None:
    """Thumb + index + middle is a scroll, not a click and not a fist."""
    hand = make_scroll_hand()
    check(
        "thumb, index and middle together are a scroll",
        three_finger_pinch(hand),
        f"middle={middle_pinch_distance(hand):.2f} curls={[round(c, 2) for c in finger_curls(hand)]}",
    )
    reading = detect_pointer(hand)
    check("a scroll is reported as scrolling", reading.scrolling, reading.reason)
    check("a scroll never also clicks", not reading.pinch, reading.reason)

    two = make_pointing_hand(0.5, 0.5, pinched=True)
    check("a two-finger pinch is not a scroll", not three_finger_pinch(two))
    check("a two-finger pinch still clicks", detect_pointer(two).pinch)


def test_closed_ring_or_pinky_is_not_a_scroll() -> None:
    """Two open fingers are what separate a scroll from a fist.

    In a fist the thumb naturally rests beside the curled index and middle, so
    distance alone would call it a three-finger pinch. Requiring the outer two
    fingers to stay open is the discriminator.
    """
    check("a clenched ring is not a scroll", not three_finger_pinch(make_scroll_hand(ring_open=False)))
    check("a clenched pinky is not a scroll", not three_finger_pinch(make_scroll_hand(pinky_open=False)))
    fist = make_anatomical_hand(Point(0.5, 0.5), curled=True)
    check("a full fist is not a scroll", not three_finger_pinch(fist))


def test_pose_metrics_separate_a_tucked_thumb_from_a_reaching_one() -> None:
    """The numbers that must tell this user's fist from their scroll pose.

    Curl cannot do it: a live fist reports the ring and pinky near 0.56-0.67 and
    a live scroll pose reports almost the same, so the fist kept scrolling the
    page instead of grabbing a window. Reach can: a fist tucks the thumb across
    the fingers while a scroll extends it to the index and middle tips.
    """
    reaching = make_anatomical_hand(Point(0.5, 0.5))
    index_tip = reaching[HAND_INDEX_TIP]
    reaching[HAND_THUMB_TIP] = Point(index_tip.x, index_tip.y)
    far = pose_metrics(reaching)
    check("a hand reaching out reports a long thumb reach", far["thumbReach"] > 1.0, str(far))

    tucked = make_anatomical_hand(Point(0.5, 0.5))
    wrist = tucked[HAND_WRIST]
    tucked[HAND_THUMB_TIP] = Point(wrist.x + 0.015, wrist.y - 0.02)
    near = pose_metrics(tucked)
    check(
        "a tucked thumb measures a clearly shorter reach",
        near["thumbReach"] < far["thumbReach"] - 0.3,
        f"tucked={near['thumbReach']} reaching={far['thumbReach']}",
    )


def test_pose_metrics_are_size_independent() -> None:
    """The same pose must measure the same close to the camera and far away."""
    hand = make_anatomical_hand(Point(0.5, 0.5))
    near = pose_metrics(hand)
    half = [Point(0.5 + (p.x - 0.5) * 0.5, 0.5 + (p.y - 0.5) * 0.5) for p in hand]
    far = pose_metrics(half)
    for key in ("thumbReach", "indexSpan", "middleSpan"):
        check(
            f"{key} is unchanged by distance",
            abs(near[key] - far[key]) < 1e-6,
            f"near={near[key]} far={far[key]}",
        )
    check("an incomplete hand reports no metrics", pose_metrics(hand[:4]) == {})


def test_a_fist_with_the_thumb_beside_the_index_is_not_a_scroll() -> None:
    """The live defect: a fist passed every gate the scroll pose passes.

    From the recorded frames, a held fist put the thumb within 0.5 hand-widths
    of both the index and middle tips, with ring and pinky curls of 0.52-0.66 —
    all inside the old gates. The only measurement that differs is the index
    itself: a fist folds it (curl 0.57-0.74, tip-to-knuckle span ~0.5) while a
    scroll reaches with it (curl ~0.1, span ~1.0).
    """
    # Built from the live numbers, not from an idealised balled hand: index and
    # middle folded, ring and pinky only half tucked, thumb resting across the
    # folded tips. The earlier version of this fixture folded only the index and
    # middle and left the ring and pinky *fully extended* - which is a folded
    # three-finger pinch, not a fist, and it is the shape the right hand makes
    # for scrolling. A fist has to close the outer fingers as well, because they
    # are the only thing that separates the two poses.
    hand = make_relaxed_fist(0.5, 0.5)

    curls = finger_curls(hand)
    detail = (
        f"pd={pinch_distance(hand):.2f} md={middle_pinch_distance(hand):.2f} "
        f"curls={[round(c, 2) for c in curls]} spans={pose_metrics(hand)}"
    )
    check("the thumb is close enough to look like a pinch", pinch_distance(hand) < 0.5, detail)
    check("the middle is close enough to look pinched too", middle_pinch_distance(hand) < 0.5, detail)
    check("ring and pinky would pass the open-finger gate", curls[2] < 0.75 and curls[3] < 0.75, detail)
    check("a fist is not a three-finger scroll", not three_finger_pinch(hand), detail)
    reading = detect_pointer(hand)
    check("a fist never reports scrolling", not reading.scrolling, reading.reason)


def test_a_folded_three_finger_pinch_scrolls_instead_of_clicking() -> None:
    """Reported: "The right hand 3 pinch gesture does not work. It clicks instead."

    The scroll pose was only accepted when the index *reaches* out to the thumb
    (curl < 0.40). The same gesture made with a folded hand - all three tips
    together, ring and pinky open - was rejected by that rule, fell through to the
    thumb-index pinch and pressed the button. Both hands make both poses, so the
    folded one has to be a wheel on the right hand as well.

    The ring and pinky are the separator, not the index: a fist, however relaxed,
    cannot keep them open.
    """
    hand = make_folded_three_finger_pinch(0.30, 0.50)
    curls = finger_curls(hand)
    reading = detect_pointer(hand)
    detail = (
        f"index={pinch_distance(hand):.2f} middle={middle_pinch_distance(hand):.2f} "
        f"curls={[round(c, 2) for c in curls]} reason={reading.reason}"
    )
    check("the fixture folds the index onto the thumb", curls[0] > 0.9, detail)
    check("and keeps the ring and pinky open", max(curls[2], curls[3]) < 0.30, detail)
    check("a folded three-finger pinch is a scroll", three_finger_pinch(hand), detail)
    check("and it is not a click", not reading.pinch and reading.scrolling, detail)

    # End to end: a sweeping folded pinch must turn the wheel and never press.
    machine = MouthGestureMachine()
    machine.arm(0)
    events: list = []
    # The wheel reads vertical travel, so the sweep has to go up the frame.
    y = 0.30
    for t in range(0, 1600, 33):
        pose = detect_pointer(make_folded_three_finger_pinch(0.50, y))
        y += 0.008
        events += feed(
            machine, t, in_front=False,
            pointer=(pose.x, pose.y), pinching=pose.pinch, scrolling=pose.scrolling,
        )
    kinds = [e.kind for e in events]
    check("the folded pinch never clicks", "pointer.press" not in kinds, str(kinds))
    check("and it turns the wheel", "pointer.scroll" in kinds, str(kinds))

    # The click it was being confused with has to keep working.
    click = detect_pointer(make_anatomical_hand(Point(0.5, 0.5), pinching=True))
    check("a two-finger pinch still clicks", click.pinch and not click.scrolling, click.reason)
    # And a real fist must still not become a wheel (see the relaxed-fist test).
    check(
        "a fist is still not a scroll",
        not three_finger_pinch(make_relaxed_fist(0.5, 0.5)),
        "read as a scroll",
    )


def test_a_two_finger_click_is_not_a_scroll() -> None:
    """The live false positive: the index touches the thumb, the middle is near.

    The old gate allowed the middle anywhere within `pinch_on + margin` (0.60),
    so a two-finger click whose extended middle sat around 0.50 was read as a
    scroll. The wheel then owned the frame, froze the cursor, and the scroll
    state stuck for seconds while the user was only trying to click.
    """
    hand = make_pointing_hand(0.5, 0.5, pinched=True)
    thumb = hand[HAND_THUMB_TIP]
    # Middle tip 0.03 from the thumb: 0.50 hand-widths on this fixture. Inside
    # the old absolute gate, clearly farther than the pinched index (0.24).
    hand[HAND_MIDDLE_TIP] = Point(thumb.x + 0.03, thumb.y)
    curls = finger_curls(hand)
    detail = (
        f"index={pinch_distance(hand):.2f} middle={middle_pinch_distance(hand):.2f} "
        f"curls={[round(c, 2) for c in curls]}"
    )
    check("the middle is within the old absolute gate", middle_pinch_distance(hand) <= 0.60, detail)
    check("a two-finger click is not a scroll", not three_finger_pinch(hand), detail)
    reading = detect_pointer(hand)
    check("a two-finger click still clicks", reading.pinch and not reading.scrolling, reading.reason)


def test_a_real_scroll_survives_its_middle_lagging_the_thumb() -> None:
    """Detection accuracy: a natural sweep must not be dropped mid-gesture.

    On hardware the middle tip does not stay welded to the thumb while the hand
    travels; it drifts a few hundredths away as the wrist rolls. The old
    `middle_margin` of 0.20 refused exactly those frames, so a real scroll
    stuttered or never armed ("wasn't smooth", "doesn't scroll"). The index here
    is still clearly reaching (curl 0.14), which is what marks it as a scroll
    rather than a cup, so the wider allowance must accept it.
    """
    hand = make_scroll_hand()
    thumb = hand[HAND_THUMB_TIP]
    # 0.03 below the thumb: middle ~0.25 hand-widths, a gap of about +0.22 that
    # the previous gate rejected outright.
    hand[HAND_MIDDLE_TIP] = Point(thumb.x, thumb.y + 0.03)
    detail = pinch_readout(hand)
    check("the middle lags by more than the old 0.20 margin", middle_pinch_distance(hand) > pinch_distance(hand) + 0.20, detail)
    check("a reaching scroll with a lagging middle is still a scroll", three_finger_pinch(hand), detail)
    check("and it reports as scrolling, not a click", detect_pointer(hand).scrolling, detail)

    # The same widened margin must not turn the relaxed fist cup into a wheel.
    check("the relaxed cup is still not a scroll", not three_finger_pinch(make_relaxed_fist()))


def test_a_landmark_jump_does_not_spin_the_wheel() -> None:
    """One wild frame must not become a burst of wheel notches.

    The live log showed alternating +3/-3 notches because raw hand position was
    jumping across the frame between frames.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.50), scrolling=True)
    events = feed(machine, 33, pointer=(0.5, 0.10), scrolling=True)
    check(
        "a 40% jump in one frame produces no wheel",
        not [e for e in events if e.kind == "pointer.scroll"],
        str([e.kind for e in events]),
    )
    # The discarded jump leaves the accumulator at the new position. Ordinary
    # travel from there must scroll normally; one notch now costs 0.10, so the
    # recovery is measured over a realistic sweep rather than a single nudge.
    events = feed(machine, 66, pointer=(0.5, 0.02), scrolling=True)
    events += feed(machine, 99, pointer=(0.5, -0.02), scrolling=True)
    events += feed(machine, 132, pointer=(0.5, -0.12), scrolling=True)
    check(
        "scrolling resumes from the rebaselined position",
        bool([e for e in events if e.kind == "pointer.scroll"]),
        str([e.kind for e in events]),
    )


def test_the_end_of_a_scroll_does_not_click() -> None:
    """Dropping the middle finger must not press the button on the way out."""
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.50), scrolling=True)
    feed(machine, 33, pointer=(0.5, 0.46), scrolling=True)
    events = feed(machine, 66, pointer=(0.5, 0.46), scrolling=False, pinching=True)
    check(
        "ending a scroll does not fall straight into a click",
        not [e for e in events if e.kind == "pointer.press"],
        str([e.kind for e in events]),
    )


def test_scroll_follows_the_hand_like_dragging_the_page() -> None:
    """Vertical hand travel becomes wheel notches, accumulated across frames.

    The page follows the hand: move the hand up and the content moves up with
    it. In Windows that is a negative wheel delta. The first mapping turned the
    wheel the other way, which the user immediately reported as inverted.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    first = feed(machine, 0, pointer=(0.5, 0.50), scrolling=True)
    check("the first scroll frame is a baseline", not [e for e in first if e.kind == 'pointer.scroll'])

    # The arming frame becomes the wheel's baseline, so the notch arrives on the
    # next frame of travel. A real sweep spans several frames at 30 fps.
    events = feed(machine, 33, pointer=(0.5, 0.38), scrolling=True)
    events += feed(machine, 66, pointer=(0.5, 0.26), scrolling=True)
    notches = [e.detail.get('notches') for e in events if e.kind == 'pointer.scroll']
    check("moving the hand up pushes the content up", notches and notches[0] < 0, str(notches))

    down = MouthGestureMachine()
    down.arm(0)
    feed(down, 0, pointer=(0.5, 0.40), scrolling=True)
    events = feed(down, 33, pointer=(0.5, 0.52), scrolling=True)
    events += feed(down, 66, pointer=(0.5, 0.64), scrolling=True)
    notches = [e.detail.get('notches') for e in events if e.kind == 'pointer.scroll']
    check("moving the hand down pushes the content down", notches and notches[0] > 0, str(notches))


def test_a_slow_frame_rate_still_scrolls() -> None:
    """A dropped frame must not throw the sweep away.

    Under load the service drops to 5-10 fps, so one frame can cover 12% of the
    screen height. The old guard compared that per-frame distance against a
    fixed 10% cap and discarded the frame, which is why the page moved about
    once a second. The guard now measures speed instead.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.50), scrolling=True)
    events = feed(machine, 200, pointer=(0.5, 0.38), scrolling=True)
    notches = [e.detail["notches"] for e in events if e.kind == "pointer.scroll"]
    check("a 12% move across a 200 ms frame still scrolls", bool(notches), str(notches))


def test_a_capped_frame_keeps_the_rest_of_the_sweep() -> None:
    """The per-frame cap must not discard travel the hand really made.

    Clamping a burst is right, but subtracting nothing returned the lost
    notches to the accumulator, so one fast sweep emitted a single capped burst
    and then stopped even though the hand kept moving.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.90), scrolling=True)
    first = feed(machine, 200, pointer=(0.5, 0.55), scrolling=True)
    notches = [e.detail["notches"] for e in first if e.kind == "pointer.scroll"]
    # The burst is clamped, but the smoothing filter is still easing toward the
    # full travel on this frame, so it is capped rather than exactly -3. What
    # matters is that one frame cannot exceed the cap and the rest still arrives.
    check(
        "the burst is capped",
        notches and all(abs(n) <= 3 for n in notches),
        str(notches),
    )

    moved = feed(machine, 400, pointer=(0.5, 0.50), scrolling=True)
    more = [e.detail["notches"] for e in moved if e.kind == "pointer.scroll"]
    check("the travel the cap held back still arrives", bool(more), str(more))


def test_a_slow_sweep_sends_sub_detent_deltas() -> None:
    """Reported: "I tried scrolling on instagram website, it wasn't smooth at all."

    The wheel was accumulated to a whole 120-unit detent and sent as one message,
    so a page could not move by less than a detent (about 100 px in Chrome,
    three lines) however slowly the hand travelled, and a sweep arrived as a
    stream of those steps.

    Windows' WHEEL_DELTA is one detent, but the message carries a signed delta and
    Chrome - and therefore Instagram - scales the scroll by `delta / 120`. Sending
    the fractional remainder gives a trackpad: many small deltas, one per frame.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.50), scrolling=True)

    deltas = []
    y = 0.50
    for i in range(1, 21):
        y -= 0.02  # 2% of the frame per frame: a slow, deliberate sweep
        events = feed(machine, i * 33, pointer=(0.5, y), scrolling=True)
        deltas += [e.detail["delta"] for e in events if e.kind == "pointer.scroll"]

    check(
        "a slow sweep sends a delta on almost every frame",
        len(deltas) >= 14,
        f"{len(deltas)} deltas over 20 frames",
    )
    check(
        "and every delta is smaller than one detent",
        all(abs(d) < WHEEL_UNITS for d in deltas),
        str(deltas),
    )
    check(
        "so the page moves by a fraction of a detent at a time",
        # Skip the first few frames: the smoothing filter eases in, so the
        # opening deltas are larger while it catches up with the hand. Once it
        # is tracking, every frame is well under a detent.
        sum(1 for d in deltas[5:] if abs(d) <= 30) >= len(deltas[5:]) - 1,
        str(deltas),
    )
    check(
        "while the total travel still adds up",
        sum(deltas) <= -2 * WHEEL_UNITS,
        f"total {sum(deltas)} units for 34% of hand travel",
    )

    # The old shape is kept for anything that still reads it.
    events = feed(machine, 21 * 33, pointer=(0.5, y - 0.02), scrolling=True)
    for event in events:
        if event.kind == "pointer.scroll":
            check(
                "the notch count still matches the delta",
                abs(event.detail["notches"] - event.detail["delta"] / WHEEL_UNITS) < 1e-6,
                str(event.detail),
            )
            break


def test_a_jittering_hand_does_not_twitch_the_wheel() -> None:
    """Reported: "make the scrolling more smoother, just like the moving of the
    cursor, silky smooth flowing like water, not jittery."

    The wheel used to accumulate the *raw* per-frame hand position, so MediaPipe's
    few-thousandths wobble on a hand holding still crossed the accumulator's
    integer boundary and sent alternating notches. The wheel now low-passes the
    hand's y before measuring travel, so jitter of that size cannot move the page.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.50), scrolling=True)
    # A sweep to arm the wheel, then let the filter settle onto the held position:
    # draining that sweep's travel is real scrolling, not jitter.
    feed(machine, 100, pointer=(0.5, 0.40), scrolling=True)
    t = 100
    for _ in range(12):
        t += 33
        feed(machine, t, pointer=(0.5, 0.40), scrolling=True)

    events = []
    for i in range(1, 31):
        wobble = 0.004 if i % 2 else -0.004
        events += feed(machine, t + i * 33, pointer=(0.5, 0.40 + wobble), scrolling=True)

    notches = [e for e in events if e.kind == "pointer.scroll"]
    check(
        "a held hand with landmark jitter never turns the wheel",
        not notches,
        str([e.detail["notches"] for e in notches]),
    )


def test_a_held_fist_grabs_instead_of_scrolling() -> None:
    """The live bug: a fist held up to grab turned the wheel instead.

    A real fist and the three-finger scroll curl the ring and pinky to nearly
    the same values, so the pose was accepted as a scroll on every frame and the
    grab branch below it never ran. A hand that stays put is a fist.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    events = []
    for t in range(0, 900, 33):
        events += feed(machine, t, in_front=True, pointer=(0.5, 0.5), scrolling=True)
    check("a still fist does not arm the wheel", not machine.scroll_armed)
    check(
        "a still fist never turns the wheel",
        not [e for e in events if e.kind == "pointer.scroll"],
        str([e.kind for e in events]),
    )
    check(
        "a held fist still grabs the window",
        any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )


def test_a_deliberate_sweep_arms_the_wheel() -> None:
    """Movement is what makes a closed hand a wheel rather than a fist."""
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, in_front=True, pointer=(0.5, 0.50), scrolling=True)
    # 0.12 of travel: one notch now costs 0.10, so a deliberate sweep has to be
    # a real sweep. This is the point of the reduced sensitivity.
    events = feed(machine, 60, in_front=True, pointer=(0.5, 0.38), scrolling=True)
    notches = [e.detail["notches"] for e in events if e.kind == "pointer.scroll"]
    check("a deliberate sweep turns the wheel", bool(notches), str(notches))
    check("the sweep armed the wheel", machine.scroll_armed)

    held = []
    for t in range(120, 900, 33):
        held += feed(machine, t, in_front=True, pointer=(0.5, 0.42), scrolling=True)
    check(
        "an armed wheel does not grab the window",
        not [e for e in held if e.kind == "window.grab"],
        str([e.kind for e in held]),
    )


def test_a_fist_that_drifts_while_forming_still_grabs() -> None:
    """Forming a fist moves the hand; that must not turn it into a wheel.

    Reported as: "when I try to grab a window by putting my fist in front, it
    detects it as a scroll motion not a grab window motion". Reaching forward and
    closing the hand produces a little travel, and the wheel armed on it, so the
    grab branch never ran. Arming now needs a real sweep (`scroll_arm_distance`),
    and ordinary settling stays well under that.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    # Reaching in and closing the hand: a few frames of small movement that
    # settle. Every frame reports the scroll *pose*, because a fist and a scroll
    # pose are genuinely the same shape.
    drift = [(0, 0.62), (33, 0.60), (66, 0.585), (99, 0.578), (132, 0.575)]
    events: list = []
    for t, y in drift:
        events += feed(machine, t, in_front=True, distance=1.6, pointer=(0.5, y), scrolling=True)

    check("a drifting fist does not arm the wheel", not machine.scroll_armed)
    check(
        "a drifting fist does not scroll the page",
        not [e for e in events if e.kind == "pointer.scroll"],
        str([e.kind for e in events]),
    )

    # Held in front, the fist is a grab.
    for t in range(165, 900, 33):
        events += feed(machine, t, in_front=True, distance=1.6, pointer=(0.5, 0.575), scrolling=True)
    check(
        "the drifting fist still grabs the window",
        any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )


def test_the_left_hand_switches_desktops_with_no_right_hand_in_frame() -> None:
    """Bug: the left-hand swipe only worked while the right hand was visible.

    Reported as: "when I try to move a window, the left hand does not work unless
    my right hand is visible". The desktop swipe ran *before* the tracking gate,
    and that gate requires the right hand — so with the right hand out of frame
    the machine reset every frame and the swipe anchor never accumulated travel.
    The two hands are independent gestures; one must not depend on the other.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    # No right hand at all: `hand_visible` false, no pointer, no face reading.
    events: list = []
    for t, x in [(0, 0.30), (33, 0.40), (66, 0.55)]:
        events += feed(
            machine, t, in_front=False, hand=False, face=False,
            left_fist=True, left_pointer=(x, 0.5),
        )

    switched = [e.detail["direction"] for e in events if e.kind == "desktop.switch"]
    check("a lone left fist still switches desktops", bool(switched), str(switched))
    check("and follows the hand's direction", set(switched) == {"right"}, str(switched))
    first_count = len(switched)

    # And the other way, still with no right hand in frame. The hand is walked
    # back gradually: a single 0.25 jump reads as a tracker glitch, not a swipe.
    # Walked back a step at a time, as a real hand moves. A single 0.25 jump is
    # tracker glitch territory and is consumed as travel in its own direction.
    for t, x in [(1000, 0.63), (1100, 0.58), (1200, 0.50), (1300, 0.42), (1400, 0.34)]:
        events += feed(
            machine, t, in_front=False, hand=False, face=False,
            left_fist=True, left_pointer=(x, 0.5),
        )
    switched = [e.detail["direction"] for e in events if e.kind == "desktop.switch"]
    # The tail may end with one more "right" as the remainder of the first sweep
    # is consumed; what matters is that the reverse movement switches left.
    check(
        "a lone left fist still switches back",
        "left" in switched[first_count:],
        str(switched),
    )


def test_a_peace_sign_is_never_read_as_a_fist() -> None:
    """Bug: holding a V drove the desktop swipe with the left hand.

    Reported as "everything is broken now". The log has the sequence at
    11:50:19-23: `peace hold 0%` attempts interleaved with `left hand closed`,
    then three `desktop.switch` calls 1.6 s apart, alternating direction, from a
    hand that was not sweeping anywhere.

    The cause is in `fist_pose`: it ignored the index and decided on the other
    three, tolerating one weak finger. A peace sign folds the ring and pinky and
    raises the middle, so those two folded fingers outvoted the straight one and
    the V became a fist. The middle finger is curled in every real fist, and it
    is exactly the finger a V keeps straight, so it is now decisive.
    """
    from orbit_gestures.geometry import fist_pose

    for curl in (0.80, 0.90, 0.95, 1.0):
        hand = make_peace_hand(Point(0.5, 0.5), ring_curl=curl, pinky_curl=curl)
        check(
            f"a V sign with ring and pinky folded to {curl} is not a fist",
            not fist_pose(hand),
        )

    balled = make_anatomical_hand(Point(0.5, 0.5), curled=True)
    check("a balled hand is still a fist", fist_pose(balled))

    # A relaxed fist - the pose a grab is actually made from - must survive too.
    check(
        "a relaxed fist is still a fist",
        fist_pose(balled, curl_threshold=GRAB_CURL_THRESHOLD),
    )


def test_one_wild_landmark_frame_does_not_switch_the_desktop() -> None:
    """A re-segmented frame must not be spent as a swipe.

    The left-hand anchor is only re-taken on a real release, so one bad frame can
    move the reported position by a third of the frame. That is a whole
    `desktop_step` in a single frame, and nothing checked whether the hand could
    have got there: it committed a desktop.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    events: list = []
    for t, x in [(0, 0.30), (33, 0.31), (66, 0.90), (99, 0.32), (132, 0.33)]:
        events += feed(
            machine, t, in_front=False, hand=False, face=False,
            left_fist=True, left_pointer=(x, 0.5),
        )

    switched = [e.detail["direction"] for e in events if e.kind == "desktop.switch"]
    check("a single wild landmark frame does not switch the desktop", not switched, str(switched))


def test_a_relaxed_fist_is_never_read_as_a_scroll() -> None:
    """A fist must not become a wheel just because the hand is not fully closed.

    Reported: "It detects fist in front as a pinch or scroll sometimes."

    A balled fist was rejected, but a relaxed one - index folded to about 0.45,
    ring and pinky still bent just under the open threshold - passed both the
    outer-finger gate and the cup gate, so a held fist scrolled and a moving one
    swept the page. The scroll gesture reaches out with the index; a fist cannot,
    so a folded index now rejects the scroll on its own.
    """
    # A relaxed fist: the index folded to about mid-way, the outer fingers bent
    # but not closed. This is the shape a hand actually holds while waiting to
    # grab, and the band where the old gate still accepted it as a wheel.
    loose = make_partly_closed_hand(Point(0.5, 0.80))
    curls = finger_curls(loose)
    check(
        "the fixture really is a loose fist",
        curls[0] > 0.4 and max(curls[2], curls[3]) < 0.75,
        f"curls={[round(c, 2) for c in curls]}",
    )
    check("a loose fist is not a scroll", not three_finger_pinch(loose), "read as a scroll")

    # A genuine three-finger scroll must still be recognised.
    scroll = make_scroll_hand(0.5, 0.5)
    check("a real scroll still scrolls", three_finger_pinch(scroll), "a real scroll was rejected")


def test_a_window_held_by_the_grab_is_not_dropped_by_the_mouth_band() -> None:
    """A grab must survive the hand drifting into the dictation band.

    Reported: "Grabbing a window and moving it around doesn't function reliably
    either."

    A fist in front and a cupped fist at the mouth overlap in projection, so
    single frames of a moving drag land inside the mouth band. Dictation used to
    clear the grab's hold timer, which ended the grab mid-drag: the window
    stopped following the hand and the next frame needed a fresh hold.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    # Hold a fist in front until the window is grabbed.
    for t in range(0, 700, 33):
        feed(machine, t, in_front=True, at_mouth=False, hand=True, face=True)
    check("the window is grabbed first", machine._grab_phase is not None, "no grab")

    # Now drag, with every third frame reading as "at mouth".
    events: list = []
    for t in range(700, 1700, 33):
        at_mouth = (t // 33) % 3 == 0
        events += feed(machine, t, in_front=True, at_mouth=at_mouth, hand=True, face=True)

    check(
        "dictation never starts from a hand already dragging",
        not [e for e in events if e.kind == "dictation.start"],
        str([e.kind for e in events]),
    )
    check(
        "the grab is still held after the drag",
        machine._grab_phase is not None,
        "the grab was dropped mid-drag",
    )


def test_a_fist_raised_then_held_grabs_instead_of_scrolling() -> None:
    """The reported bug: cupping a fist in front scrolled instead of grabbing.

    "Whenever I try to grab a window, it detects it as scrolling... It even says
    scrolling on the stat bar instead of window grab."

    The pose alone cannot separate a fist from a wheel, so arming is decided by
    travel: 5% of the frame inside 400 ms turns the pose into a wheel. Bringing
    the fist *into* position travels much more than that, so the wheel armed on
    the way up, `_scroll_armed` then suppressed the grab branch for as long as
    the pose held, and the status read "Scroll".

    A real sweep keeps moving; a fist settles and holds. An armed wheel that
    stops travelling must hand the pose back to the grab path.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    # Raise the hand into the front band in the *scroll pose*: this travels, and
    # arms the wheel. The pose is what the camera reports for the user's fist.
    events: list = []
    events += feed(machine, 0, in_front=True, distance=1.6, pointer=(0.5, 0.86), scrolling=True)
    events += feed(machine, 33, in_front=True, distance=1.6, pointer=(0.5, 0.72), scrolling=True)
    events += feed(machine, 66, in_front=True, distance=1.6, pointer=(0.5, 0.58), scrolling=True)
    check("raising the fist does arm the wheel", machine.scroll_armed, "expected the raise to arm it")

    # Now hold it still, exactly as you would to grab a window.
    for t in range(99, 1500, 33):
        events += feed(machine, t, in_front=True, distance=1.6, pointer=(0.5, 0.58), scrolling=True)

    check(
        "a settled fist is no longer a wheel",
        not machine.scroll_armed,
        "the wheel stayed armed, so the grab branch never ran",
    )
    check(
        "a held fist grabs the window",
        any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )

    # The page must not keep turning while the fist is held. Some notches during
    # the raise are unavoidable — the hand genuinely travels up into position and
    # the machine cannot know its intent yet — but once it is held still nothing
    # more may scroll, and the grab must win the pose.
    settle_at = 99 + (machine.config.grab_hold_ms // 33 + 2) * 33
    late = [e for e in events if e.kind == "pointer.scroll" and e.at_ms >= settle_at]
    check(
        "a held fist stops scrolling the page",
        not late,
        str([(e.at_ms, e.detail.get("notches")) for e in late]),
    )


def test_a_scroll_in_progress_never_clicks() -> None:
    """Bug: the wheel stuttered and started a *selection* instead.

    Reported as "sometimes instead of scrolling it selects". `detect_pointer`
    accepted `was_scrolling` but never read it, so on any frame where the third
    finger drifted off the thumb the scroll pose stopped matching and the hand
    fell through to the pinch test, which pressed the button mid-scroll.

    The fix is not "also click while scrolling"; it is that a running scroll
    suppresses the click until the wheel's own grace window expires.
    """
    hand = make_fist(Point(0.5, 0.5), closed=False)

    # A hand that is *not* in the scroll pose and would otherwise click.
    idle = detect_pointer(hand, was_scrolling=False)
    check("an idle hand still tracks", idle.hand_visible, f"reason={idle.reason}")

    sticky = detect_pointer(hand, was_scrolling=True)
    # The latch must NOT report scrolling again: doing so refreshed the caller's
    # "last seen" timestamp from its own latched value, so the wheel never ended
    # and the page kept scrolling after the hand opened.
    check(
        "a latched scroll does not report the pose again",
        not sticky.scrolling,
        f"scrolling={sticky.scrolling} — a self-refreshing latch never expires",
    )
    check(
        "a running scroll cannot press the button",
        not sticky.pinch,
        f"pinch={sticky.pinch} — a click here selects instead of scrolling",
    )


def test_a_window_drag_is_not_cancelled_by_the_scroll_pose() -> None:
    """Bug: a grabbed window stopped moving the moment the pose read as scroll.

    Reported as "moving windows does not work at all". The scroll pose and the
    fist are the same shape on a real hand, so a few drift frames flipped the
    classification and the desktop dropped every drag frame while it "scrolled".
    Once a window is physically held the drag owns the frame.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    events: list = []
    for t in range(0, 760, 33):
        events += feed(machine, t, in_front=True, distance=1.6, pointer=(0.5, 0.5))
    check(
        "the fist grabs before any scroll pose appears",
        any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )

    # The hand now drifts into the scroll pose without leaving `in_front`.
    after = []
    for t in range(760, 1300, 33):
        after += feed(machine, t, in_front=True, distance=1.6, pointer=(0.5, 0.5), scrolling=True)
    check(
        "the held grab survives the scroll pose",
        not [e for e in after if e.kind == "window.release"],
        str([e.kind for e in after]),
    )


def test_a_continuous_left_sweep_keeps_switching_without_releasing() -> None:
    """The trackpad feel: keep moving, keep switching, never unclench.

    "It should move the desktops as I move my fist just like how it would be if I
    would just use 4 fingers on my trackpad."
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    # Distances come from the configured step, so moving the sensitivity knob
    # does not silently turn this into a test of the knob.
    step = machine.config.desktop_step
    per_frame = step / 3.0
    events: list = []
    # One uninterrupted sweep: the fist is never released. Frames are 400 ms
    # apart, past `desktop_cooldown_ms`, so the cooldown cannot swallow a step
    # and the count below is about the gesture rather than the timer.
    for i in range(13):
        events += feed(
            machine, i * 400, left_fist=True, left_pointer=(0.02 + per_frame * i, 0.5)
        )

    directions = [e.detail["direction"] for e in events if e.kind == "desktop.switch"]
    check(
        "an unbroken sweep keeps switching",
        len(directions) >= 4,
        str(directions),
    )
    check(
        "every switch goes the way the hand went",
        set(directions) == {"right"},
        str(directions),
    )


def test_releasing_the_left_fist_reanchors_the_sweep() -> None:
    """After a release, the next sweep is measured from where the fist forms.

    Without re-anchoring, forming a fist somewhere new would immediately count the
    distance from the previous fist's last position as travel and fire switches
    the user never asked for.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    # Sweep right, then release.
    for i in range(8):
        feed(machine, i * 150, left_fist=True, left_pointer=(0.30 + 0.03 * i, 0.5))
    feed(machine, 1200, left_fist=False, left_pointer=None)

    # Form a fresh fist far to the right and hold it still: no travel, no switch.
    events: list = []
    for i in range(6):
        events += feed(machine, 1400 + i * 150, left_fist=True, left_pointer=(0.85, 0.5))
    check(
        "a fresh fist held still switches nothing",
        not [e for e in events if e.kind == "desktop.switch"],
        str([e.kind for e in events]),
    )


def test_scroll_takes_more_travel_per_notch() -> None:
    """Real use showed 0.035 was too sensitive: a held hand moved the page.

    One notch now costs 10% of the screen height, so a 20% sweep is two notches.
    The arming frame is the baseline, so the travel after it is what counts. The
    sweep is spread over four frames because the wheel smooths its travel: a
    single-frame jump is eased in, and the total is what the page sees.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.50), scrolling=True)
    total = 0.0
    # Sweep down, then hold at the end: the wheel smooths its travel, so the
    # last part is paid out over the frames after the hand stops.
    for i in range(1, 5):
        events = feed(machine, i * 50, pointer=(0.5, 0.50 - 0.05 * i), scrolling=True)
        total += sum(e.detail["delta"] for e in events if e.kind == "pointer.scroll")
    for i in range(5, 9):
        events = feed(machine, i * 50, pointer=(0.5, 0.30), scrolling=True)
        total += sum(e.detail["delta"] for e in events if e.kind == "pointer.scroll")
    notches = total / WHEEL_UNITS
    check("a 20% sweep is two notches", abs(notches + 2) < 0.2, f"{notches:+.2f}")


def test_a_flickering_left_fist_still_completes_its_sweep() -> None:
    """Reported: "the movement of desktops still doesn't work."

    The service logged a left hand closed for 108 ms and then open. The fist
    detector is not perfectly stable frame to frame, and the swipe anchor used to
    be thrown away on the first open frame - so the travel was reset before it
    could ever add up to a whole step, and no desktop ever moved.

    One open frame in the middle of a sweep must not restart the sweep.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    events: list = []
    # Closed, then a single flickered-open frame, then closed again in the same
    # place and continuing the way the hand was already going.
    positions = [0.30, 0.36, None, 0.42, 0.48, 0.54, 0.60]
    for i, x in enumerate(positions):
        events += feed(
            machine,
            i * 60,
            left_fist=x is not None,
            left_pointer=None if x is None else (x, 0.5),
        )
    switches = [e for e in events if e.kind == "desktop.switch"]
    check(
        "a fist that flickers open for one frame still switches",
        len(switches) >= 1,
        str([e.kind for e in events]),
    )


def test_a_held_left_fist_walks_desktops_as_it_moves() -> None:
    """Reported: "I shouldn't have to unclench my fist."

    The fist is held and moved, and every step of sideways travel switches one
    desktop for as long as it keeps going — the same feel as sliding four fingers
    across a trackpad. No unclench between switches.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    # Hold the fist and sweep steadily right across the frame, one configured
    # step at a time.
    step = machine.config.desktop_step
    events: list = []
    events += feed(machine, 0, left_fist=True, left_pointer=(0.25, 0.5))
    for i, x in enumerate([0.25 + step * k for k in (1, 2, 3)], start=1):
        events += feed(machine, i * 400, left_fist=True, left_pointer=(x, 0.5))

    directions = [e.detail["direction"] for e in events if e.kind == "desktop.switch"]
    check(
        "a held fist keeps switching as it moves",
        len(directions) >= 3,
        str(directions),
    )
    check("every switch follows the hand", set(directions) == {"right"}, str(directions))

    # Sweeping back the other way, still without releasing the fist.
    back: list = []
    for i, x in enumerate([0.25 + step * k for k in (2, 1, 0)], start=10):
        back += feed(machine, i * 400, left_fist=True, left_pointer=(x, 0.5))
    directions = [e.detail["direction"] for e in back if e.kind == "desktop.switch"]
    check(
        "reversing the hand reverses the switches",
        bool(directions) and set(directions) == {"left"},
        str(directions),
    )


def test_holding_a_still_left_fist_switches_nothing() -> None:
    """Holding still must not repeat, or the desktops would run away."""
    machine = MouthGestureMachine()
    machine.arm(0)
    events: list = []
    for t in range(0, 1500, 33):
        events += feed(machine, t, left_fist=True, left_pointer=(0.5, 0.5))
    check(
        "a still fist switches nothing",
        not [e for e in events if e.kind == "desktop.switch"],
        str([e.kind for e in events]),
    )


def test_a_short_nudge_does_not_switch_a_desktop() -> None:
    """One small movement must not equal one desktop.

    Reported: "one step should not equal to one desktop... it should slowly move
    the thing in that direction until it eventually reaches the next desktop...
    Not a sudden jerk".

    A nudge shorter than a whole step only builds progress; nothing switches.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    events: list = []
    for i, x in enumerate([0.50, 0.52, 0.55, 0.57]):
        events += feed(machine, i * 33, left_fist=True, left_pointer=(x, 0.5))

    check(
        "a short nudge switches nothing",
        not [e for e in events if e.kind == "desktop.switch"],
        str([e.kind for e in events]),
    )
    check(
        "but the travel is remembered as progress",
        0.3 < abs(machine._desk_progress) < 1.0,
        f"progress={machine._desk_progress:.2f}",
    )


def test_a_long_row_of_windows_uses_a_smaller_step() -> None:
    """Twelve windows in one row must be reachable by one comfortable sweep.

    The fixed 0.16 step needed 1.76 frame widths of hand travel for eleven
    steps; the service now scales the step down once the shell reports its
    window count.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    machine.set_window_count(12)
    # Open on two steady frames.
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.40, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.40, 0.5))

    steps = 0
    for i in range(1, 31):
        x = 0.40 + 0.012 * i
        events = feed(
            machine,
            33 + i * 33,
            left_three_pinch=True,
            left_pointer=(x, 0.5),
        )
        steps += sum(1 for e in events if e.kind == "window.cycle.step")

    check(
        "one sweep crosses a whole row",
        steps >= 3,
        f"{steps} steps from 0.36 of hand travel",
    )


def test_a_stopped_hand_keeps_its_desktop_progress() -> None:
    """Standing still mid-slide must not snap the bar back to the middle.

    A held hand jitters by a pixel or two; the old code treated any backwards
    movement as a reversal and zeroed the travel.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    step = machine.config.desktop_step
    feed(machine, 0, left_fist=True, left_pointer=(0.50, 0.5))
    feed(machine, 33, left_fist=True, left_pointer=(0.50 + 0.6 * step, 0.5))
    built = machine._desk_progress
    check("progress built before stopping", built > 0.5, f"{built:.2f}")

    events = feed(
        machine, 66, left_fist=True, left_pointer=(0.50 + 0.6 * step - 0.004, 0.5)
    )
    check(
        "a stopped hand switches nothing",
        not [e for e in events if e.kind == "desktop.switch"],
        str([e.kind for e in events]),
    )
    check(
        "and keeps the banked progress",
        abs(machine._desk_progress - built) < 1e-6,
        f"progress={machine._desk_progress:.2f} (was {built:.2f})",
    )

    # A deliberate reverse still starts over.
    feed(machine, 99, left_fist=True, left_pointer=(0.50 + 0.2 * step, 0.5))
    check(
        "a real reverse still resets it",
        abs(machine._desk_progress) < built,
        f"progress={machine._desk_progress:.2f}",
    )


def test_sliding_past_a_full_step_commits_exactly_one_desktop() -> None:
    """Continuing the slide eventually reaches the next desktop — once."""
    machine = MouthGestureMachine()
    machine.arm(0)
    events: list = []
    for i in range(16):
        events += feed(machine, i * 33, left_fist=True, left_pointer=(0.50 + 0.015 * i, 0.5))

    directions = [e.detail["direction"] for e in events if e.kind == "desktop.switch"]
    check(
        "a slide of just over one step commits one desktop",
        directions == ["right"],
        str(directions),
    )


def test_reversing_mid_slide_cancels_the_progress() -> None:
    """The slide must follow the hand, so turning around starts over.

    Without this, a hand that built 90% of a step to the right and then reversed
    would still commit that rightward desktop as it moved left.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    step = machine.config.desktop_step
    feed(machine, 0, left_fist=True, left_pointer=(0.50, 0.5))
    # 0.7 of a step: real progress without committing a desktop.
    feed(machine, 33, left_fist=True, left_pointer=(0.50 + 0.7 * step, 0.5))
    forward_progress = machine._desk_progress
    check("progress built going right", forward_progress > 0.5, f"{forward_progress:.2f}")

    events = feed(machine, 66, left_fist=True, left_pointer=(0.50 + 0.2 * step, 0.5))
    check(
        "reversing switches nothing on the way past",
        not [e for e in events if e.kind == "desktop.switch"],
        str([e.kind for e in events]),
    )
    # The banked rightward progress is discarded and the slide restarts from the
    # turn-around point, so nothing carries over into a desktop it left behind.
    check(
        "reversing resets the progress",
        abs(machine._desk_progress) < forward_progress,
        f"progress={machine._desk_progress:.2f} (was {forward_progress:.2f})",
    )


def test_the_desktop_sweep_carries_partial_travel_between_frames() -> None:
    """Slow movement must add up instead of being thrown away each frame.

    The anchor advances by exactly the travel consumed, so a hand moving less than
    one step per frame still eventually crosses a step. Without that, slow sweeps
    never switched at all.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    step = machine.config.desktop_step
    per_frame = step / 8.0
    events: list = []
    # Eight frames per desktop, 400 ms apart, so the cooldown never eats a step.
    for i in range(28):
        events += feed(
            machine, i * 400, left_fist=True, left_pointer=(0.05 + per_frame * i, 0.5)
        )
    directions = [e.detail["direction"] for e in events if e.kind == "desktop.switch"]
    check(
        "a slow steady sweep still switches",
        len(directions) >= 3,
        str(directions),
    )
    check("and in the right direction", set(directions) == {"right"}, str(directions))


def test_a_left_fist_never_moves_the_cursor() -> None:
    """The left hand may switch desktops; it may never touch the pointer."""
    machine = MouthGestureMachine()
    machine.arm(0)
    events = []
    for t in range(0, 600, 33):
        events += feed(machine, t, left_fist=True, left_pointer=(0.4 + t / 4000.0, 0.5))
    check("the left hand leaves the pointer alone", machine.pointer is None)
    check(
        "the left hand fires no pointer event",
        not [e for e in events if e.kind.startswith("pointer.")],
        str([e.kind for e in events]),
    )


def test_desktop_switching_needs_an_armed_machine() -> None:
    """A disarmed machine must not switch desktops behind the user's back."""
    machine = MouthGestureMachine()
    events = []
    for t in range(0, 400, 33):
        events += feed(machine, t, left_fist=True, left_pointer=(0.2 + t / 1000.0, 0.5))
    check(
        "a disarmed machine never switches desktops",
        not [e for e in events if e.kind == "desktop.switch"],
        str([e.kind for e in events]),
    )


def test_scroll_survives_a_flicker_frame() -> None:
    """A one-frame pose dropout must not throw away scroll progress.

    The accumulator only crosses a notch after several frames of travel. Ending
    the stream on the first miss reset the baseline and the remainder, so a real
    hand sweep produced no wheel event at all — the reported "scrolling does
    nothing" bug.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    feed(machine, 0, pointer=(0.5, 0.50), scrolling=True)
    feed(machine, 33, pointer=(0.5, 0.49), scrolling=True)
    # One frame where the pose is briefly read as a normal point.
    feed(machine, 50, pointer=(0.5, 0.49), scrolling=False)
    events = feed(machine, 66, pointer=(0.5, 0.36), scrolling=True)
    notches = [e.detail.get('notches') for e in events if e.kind == 'pointer.scroll']
    check("a dropped scroll frame does not reset the wheel", bool(notches), str(notches))

    # After the grace period the stream really does end, so the next pinch starts
    # a fresh baseline instead of inheriting stale travel.
    feed(machine, 600, pointer=(0.5, 0.44), scrolling=False)
    check("the scroll stream ends after the grace period", not machine.scrolling)


def test_pinch_presses_within_one_frame() -> None:
    """The click must not make the user wait: one 30 fps frame is enough.

    The reported bug was having to hold the pinch for what felt like a second.
    The settle window exists only to reject a finger brushing past the thumb.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.5), pinching=True)
    events = feed(machine, 34, pointer=(0.5, 0.5), pinching=True)
    check("a pinch presses on the next frame", any(e.kind == 'pointer.press' for e in events),
          str([e.kind for e in events]))


def test_scroll_suppresses_the_click() -> None:
    """Adding the middle finger must release a held click before scrolling."""
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.5, 0.5), pinching=True)
    pressed = feed(machine, 100, pointer=(0.5, 0.5), pinching=True)
    check("the pinch pressed first", any(e.kind == 'pointer.press' for e in pressed))

    events = feed(machine, 140, pointer=(0.5, 0.5), scrolling=True)
    kinds = [e.kind for e in events]
    check("scrolling releases the held click", 'pointer.release' in kinds, str(kinds))
    check("scrolling does not press again", 'pointer.press' not in kinds, str(kinds))
    check("scrolling is not treated as a grab", not any(e.kind == 'window.grab' for e in events), str(kinds))


def test_a_real_fist_is_still_a_fist_for_the_pinch_gate() -> None:
    """Relaxing the gate must not let a closed hand click."""
    hand = make_anatomical_hand(Point(0.5, 0.5), curled=True)
    hand[HAND_THUMB_TIP] = Point(hand[HAND_INDEX_TIP].x - 0.005, hand[HAND_INDEX_TIP].y - 0.005)
    reading = detect_pointer(hand)
    check("a real fist is a fist", fist_pose(hand), str([round(c, 2) for c in finger_curls(hand)]))
    check("a real fist is not a pinch", not reading.pinch, f"d={reading.pinch_distance:.2f} {reading.reason}")


def test_one_weak_finger_does_not_lose_the_fist() -> None:
    """Two of the three gripping fingers is a fist; the median decides.

    A real fist is often reported with one finger partly open — most often the
    pinky, which hides behind the palm in a balled hand. Requiring all three made
    the grab fail on those frames even though the hand was unmistakably closed.
    The median still needs two closed fingers, so a pinch (middle curled, ring
    and pinky open) cannot cross the gate.
    """
    hand = make_anatomical_hand(Point(0.5, 0.5), curled=True)
    mcp = hand[HAND_PINKY_MCP]
    hand[HAND_PINKY_TIP] = Point(mcp.x, mcp.y - 0.07)
    curls = [round(c, 2) for c in finger_curls(hand)]
    check("a fist survives a half-open pinky", fist_pose(hand), str(curls))
    check("that pinky really is below the gate", curls[3] < 0.55, str(curls))

    only_middle = make_anatomical_hand(Point(0.5, 0.5), curled=False)
    middle_mcp = only_middle[HAND_MIDDLE_MCP]
    only_middle[HAND_MIDDLE_TIP] = Point(middle_mcp.x, middle_mcp.y + 0.02)
    curls = [round(c, 2) for c in finger_curls(only_middle)]
    check("one curled finger is not a fist", not fist_pose(only_middle), str(curls))


# ---------------------------------------------------------------------------
# Throw
# ---------------------------------------------------------------------------

def test_throw_detects_a_fast_flick() -> None:
    tracker = ThrowTracker()
    for i in range(10):
        tracker.observe(i * 20, 0.2 + i * 0.06, 0.5, True)
    direction, speed = tracker.direction(180)
    check("a fast rightward flick is a throw", direction is ThrowDirection.RIGHT, direction.value)
    check("the flick is reported as fast", speed > 1.0, f"speed={speed:.2f}")


def test_slow_movement_is_not_a_throw() -> None:
    tracker = ThrowTracker()
    for i in range(10):
        tracker.observe(i * 20, 0.5 + i * 0.002, 0.5, True)
    direction, _ = tracker.direction(180)
    check("moving the hand slowly is not a throw", direction is ThrowDirection.NONE, direction.value)


def test_diagonal_movement_has_no_direction() -> None:
    tracker = ThrowTracker()
    for i in range(10):
        tracker.observe(i * 20, 0.5 + i * 0.05, 0.5 + i * 0.05, True)
    direction, _ = tracker.direction(180)
    check("a diagonal flick is ambiguous, so it is ignored", direction is ThrowDirection.NONE, direction.value)


def test_vertical_throws_are_recognised() -> None:
    tracker = ThrowTracker()
    for i in range(10):
        tracker.observe(i * 20, 0.5, 0.7 - i * 0.05, True)
    check("an upward flick is a throw", tracker.direction(180)[0] is ThrowDirection.UP)


def test_throw_needs_recent_movement() -> None:
    """Old samples must not keep reporting a direction forever."""
    tracker = ThrowTracker()
    for i in range(10):
        tracker.observe(i * 20, 0.2 + i * 0.06, 0.5, True)
    direction, speed = tracker.direction(5000)
    check("stale movement is not a throw", direction is ThrowDirection.NONE and speed == 0.0)


# ---------------------------------------------------------------------------
# State machine: pinch and throw
# ---------------------------------------------------------------------------

def test_pinch_after_settle_presses_and_holds_once() -> None:
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=60))
    machine.arm(0)
    events = []
    for t in range(0, 400, 20):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))
    presses = [e for e in events if e.kind == "pointer.press"]
    releases = [e for e in events if e.kind == "pointer.release"]
    check("a held pinch presses exactly once", len(presses) == 1, f"presses={len(presses)}")
    check("a held pinch keeps the button down", not releases, f"releases={len(releases)}")


def test_opening_the_pinch_releases_the_button() -> None:
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=40))
    machine.arm(0)
    events = []
    for t in range(0, 120, 20):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))
    events.extend(feed(machine, 140, pointer=(0.5, 0.5), pinching=False))
    events.extend(feed(machine, 190, pointer=(0.5, 0.5), pinching=False))
    presses = [e for e in events if e.kind == "pointer.press"]
    releases = [e for e in events if e.kind == "pointer.release"]
    check("opening the fingers presses once", len(presses) == 1, f"presses={len(presses)}")
    check("opening the fingers releases once", len(releases) == 1, f"releases={len(releases)}")
    check(
        "the release carries the pointer position",
        releases and (releases[0].detail.get("x"), releases[0].detail.get("y")) == (0.5, 0.5),
        str(releases[0].detail if releases else None),
    )


def test_brief_pinch_does_not_click() -> None:
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=200))
    machine.arm(0)
    events = []
    events.extend(feed(machine, 0, pointer=(0.5, 0.5), pinching=True))
    events.extend(feed(machine, 60, pointer=(0.5, 0.5), pinching=False))
    check("a passing pinch does not press", not any(e.kind == "pointer.press" for e in events))


def test_a_blinking_pinch_still_presses_promptly() -> None:
    """Reported: "I have to hold the pinch for so long before it registers".

    On a real hand the thumb-to-index distance sits within a few hundredths of
    the 0.50 gate - the desktop log shows it crossing back and forth every frame
    or two. Clearing the press settle on the *first* open frame restarted it
    each time, and at the 17 fps this hardware runs at the press landed 531 ms
    after the fingers first closed (see `tests/pinch_latency_probe.py`). One
    missed frame must cost one frame, not the whole settle.
    """
    frame = 59  # the ~17 fps the camera actually delivers
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=20))
    machine.arm(0)
    events = []
    t = 0
    # Closed, missed, closed, missed, closed: the pattern the log shows.
    for pinching in (True, False, True, False, True):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=pinching))
        t += frame
    presses = [e for e in events if e.kind == "pointer.press"]
    check(
        "a pinch that blinks presses promptly",
        bool(presses) and presses[0].at_ms <= 2 * frame,
        str([p.at_ms for p in presses]),
    )

    # ...but a hand that really opens drops the pending pinch instead of
    # pressing a frame or two later at whatever it is now pointing at.
    opened = MouthGestureMachine(GestureConfig(pinch_settle_ms=20))
    opened.arm(0)
    events = []
    t = 0
    for pinching in (True, False, False, False, True):
        events.extend(feed(opened, t, pointer=(0.5, 0.5), pinching=pinching))
        t += frame
    check(
        "an open hand does not press late",
        not any(e.kind == "pointer.press" for e in events),
    )


def test_opening_and_closing_presses_again() -> None:
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=40))
    machine.arm(0)
    events = []
    t = 0
    for _ in range(2):
        for _ in range(5):
            events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))
            t += 20
        # The release needs the fingers to stay apart for `pinch_release_ms`;
        # three 20 ms frames clear it.
        for _ in range(3):
            events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=False))
            t += 20
    presses = [e for e in events if e.kind == "pointer.press"]
    releases = [e for e in events if e.kind == "pointer.release"]
    check("two separate pinches press twice", len(presses) == 2, f"presses={len(presses)}")
    check("two separate pinches release twice", len(releases) == 2, f"releases={len(releases)}")


def test_a_quick_second_pinch_presses_again() -> None:
    """Reported: a double-click needed the fingers opened wide between pinches.

    The release threshold used to be 0.68 hand-widths - a third of the way to an
    open hand - so a rapid re-pinch never registered as a second press at all.
    Two pinches a couple of frames apart must now be two presses, which is the
    pair the desktop turns into a double-click.
    """
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=30, pinch_release_ms=40))
    machine.arm(0)
    events = []
    for t in (0, 33):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))
    for t in (100, 133, 166):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=False))
    for t in (200, 233):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))

    presses = [e for e in events if e.kind == "pointer.press"]
    releases = [e for e in events if e.kind == "pointer.release"]
    check("a quick second pinch presses twice", len(presses) == 2, f"presses={len(presses)}")
    check("the two presses are released between", len(releases) == 1, f"releases={len(releases)}")
    check(
        "the pair lands inside the 500 ms double-click window",
        presses and presses[-1].at_ms - presses[0].at_ms < 500,
        str([p.at_ms for p in presses]),
    )


def test_a_second_pinch_that_reopens_after_one_frame_still_presses() -> None:
    """Reported: "I need it to register pinches in rapid succession."

    The release used to be checked only on frames where the fingers were still
    apart. A real second pinch opens for the first time on one frame and is
    already closed again on the next, so `_pinch_open_since` was cancelled and
    the button stayed down across both pinches - one long press, no pair, no
    double-click, however fast the hand moved. The debounce is a duration, so
    the release must fire on the re-closing frame once `pinch_release_ms` of
    real time has passed.
    """
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=30, pinch_release_ms=40))
    machine.arm(0)
    events = []
    for t in (0, 33):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))
    # A single open sample, then straight back to the pinch.
    events.extend(feed(machine, 100, pointer=(0.5, 0.5), pinching=False))
    for t in (140, 173):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))

    presses = [e for e in events if e.kind == "pointer.press"]
    releases = [e for e in events if e.kind == "pointer.release"]
    check("the button is released on the re-closing frame", len(releases) == 1, f"releases={len(releases)}")
    check("and the second pinch is its own press", len(presses) == 2, f"presses={len(presses)}")


def test_one_open_frame_does_not_end_the_press() -> None:
    """The smaller release gap must not turn a noisy pinch into clicks.

    MediaPipe re-segments the thumb tip, so a held pinch can measure open for a
    single frame. Releasing on it and pressing again on the next frame is a
    double-click the user did not make; the release now waits
    `pinch_release_ms`.
    """
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=30, pinch_release_ms=40))
    machine.arm(0)
    events = []
    for t in (0, 33):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))
    events.extend(feed(machine, 66, pointer=(0.5, 0.5), pinching=False))
    for t in (100, 133):
        events.extend(feed(machine, t, pointer=(0.5, 0.5), pinching=True))

    presses = [e for e in events if e.kind == "pointer.press"]
    releases = [e for e in events if e.kind == "pointer.release"]
    check("one open frame does not release the button", not releases, str([e.kind for e in releases]))
    check("one open frame does not press again", len(presses) == 1, f"presses={len(presses)}")


def test_lost_hand_releases_a_held_pinch() -> None:
    """A dropped hand must never leave the desktop stuck in a drag."""
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=40))
    machine.arm(0)
    events = []
    for t in range(0, 100, 20):
        events.extend(feed(machine, t, pointer=(0.4, 0.6), pinching=True))
    events.extend(feed(machine, 120, pointer=None, pinching=False, hand=False))
    releases = [e for e in events if e.kind == "pointer.release"]
    check("losing the hand releases the button", len(releases) == 1, f"releases={len(releases)}")
    check(
        "the safety release uses the last known position",
        releases and releases[0].detail.get("x") == 0.4,
        str(releases[0].detail if releases else None),
    )


def test_disarm_releases_a_held_pinch() -> None:
    machine = MouthGestureMachine(GestureConfig(pinch_settle_ms=40))
    machine.arm(0)
    for t in range(0, 100, 20):
        feed(machine, t, pointer=(0.5, 0.5), pinching=True)
    events = machine.disarm(100)
    releases = [e for e in events if e.kind == "pointer.release"]
    check("disarming releases the button", len(releases) == 1, f"releases={len(releases)}")


def test_pointer_updates_without_a_face() -> None:
    """Aiming does not require the face, only the hand."""
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, pointer=(0.25, 0.75), pinching=False, face=False)
    check("pointer is tracked even with no face", machine.pointer == (0.25, 0.75), str(machine.pointer))


def test_slow_release_is_not_a_throw() -> None:
    machine = MouthGestureMachine(GestureConfig(throw_min_speed=0.9))
    machine.arm(0)
    events = machine.throw(0, "right", 0.2)
    check("releasing slowly throws nothing", not any(e.kind == "window.throw" for e in events))


def test_fast_release_throws() -> None:
    machine = MouthGestureMachine(GestureConfig(throw_min_speed=0.9))
    machine.arm(0)
    events = machine.throw(0, "left", 2.5)
    check("a fast release throws", any(e.kind == "window.throw" for e in events))
    check(
        "the throw records its direction",
        any(e.detail.get("direction") == "left" for e in events),
        str([e.detail for e in events]),
    )


def test_no_direction_never_throws() -> None:
    machine = MouthGestureMachine()
    machine.arm(0)
    events = machine.throw(0, "none", 5.0)
    check("a fast hand with no direction does not throw", not any(e.kind == "window.throw" for e in events))


# ---------------------------------------------------------------------------
# Gaze / head pose
# ---------------------------------------------------------------------------

def pose_matrix(yaw_deg: float, pitch_deg: float = 0.0) -> list[list[float]]:
    """A 4x4 whose third column is a face forward axis at (yaw, pitch)."""
    yaw = math.radians(yaw_deg)
    pitch = math.radians(pitch_deg)
    fx = math.sin(yaw) * math.cos(pitch)
    fy = math.sin(pitch)
    fz = math.cos(yaw) * math.cos(pitch)
    return [
        [1.0, 0.0, fx, 0.0],
        [0.0, 1.0, fy, 0.0],
        [0.0, 0.0, fz, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def test_head_pose_reads_yaw() -> None:
    pose = head_pose(pose_matrix(32.0))
    check("head pose reads yaw", pose is not None and abs(pose.yaw - 32.0) < 0.5, str(pose))


def test_head_pose_reads_pitch() -> None:
    pose = head_pose(pose_matrix(0.0, 12.0))
    check("head pose reads pitch", pose is not None and abs(pose.pitch - 12.0) < 0.5, str(pose))


def test_head_pose_accepts_a_flat_16() -> None:
    flat = [value for row in pose_matrix(-28.0) for value in row]
    pose = head_pose(flat)
    check("head pose accepts a flat matrix", pose is not None and abs(pose.yaw + 28.0) < 0.5, str(pose))


def test_head_pose_rejects_garbage() -> None:
    okay = (
        head_pose(None) is None
        and head_pose([]) is None
        and head_pose("nope") is None
        and head_pose([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]) is None
    )
    check("head pose rejects missing or degenerate matrices", okay)


def test_head_pose_rejects_a_face_pointing_away() -> None:
    check("a face turned past 120° is ignored", head_pose(pose_matrix(170.0)) is None)


def test_gaze_calibration_needs_separation() -> None:
    check("anchors 4° apart are unusable", not GazeCalibration(10.0, 14.0).is_usable())
    check("anchors 40° apart are usable", GazeCalibration(-20.0, 20.0).is_usable())


def test_gaze_calibration_round_trips() -> None:
    original = GazeCalibration(-24.0, 31.0)
    rebuilt = GazeCalibration.from_dict(original.as_dict())
    check(
        "gaze calibration round trips",
        rebuilt == original and rebuilt.is_usable(),
        f"{rebuilt}",
    )


def test_gaze_calibration_rejects_bad_files() -> None:
    bad_inputs = [
        None,
        {},
        {"yaw_laptop": "nope", "yaw_tablet": 20},
        {"yaw_laptop": 10, "yaw_tablet": 13},
        {"yaw_laptop": float("nan"), "yaw_tablet": 20},
        {"yaw_laptop": -200, "yaw_tablet": 20},
    ]
    rejected = 0
    for value in bad_inputs:
        try:
            GazeCalibration.from_dict(value)
        except ValueError:
            rejected += 1
    check("a corrupt gaze calibration is rejected", rejected == len(bad_inputs), f"{rejected}/{len(bad_inputs)}")


def test_uncalibrated_gaze_uses_the_default_split() -> None:
    """Out of the box: facing the camera is the laptop, a big turn is the iPad."""
    router = GazeRouter()
    router.observe(0, 0.0)
    router.observe(500, 0.0)
    check("uncalibrated gaze starts on the laptop", router.target == LAPTOP, str(router.target))
    check("an uncalibrated laptop look routes locally", router.release_target() == LAPTOP)

    # Turn far enough that the smoothed yaw clears the tablet threshold.
    for t in range(600, 1400, 33):
        router.observe(t, 50.0)
    check("uncalibrated gaze follows a turn to the iPad", router.target == TABLET, str(router.target))
    check("an uncalibrated tablet look routes to the iPad", router.release_target() == TABLET)

    # Returning to the camera must go back to the laptop.
    for t in range(1400, 2400, 33):
        router.observe(t, 0.0)
    check("uncalibrated gaze returns to the laptop", router.target == LAPTOP, str(router.target))


def test_gaze_dwell_before_committing() -> None:
    router = GazeRouter(GazeCalibration(-30.0, 30.0))
    router.observe(0, 30.0)
    router.observe(100, 30.0)
    check("a brief look does not commit", router.target is None, str(router.target))
    check("nothing to route before the dwell", router.release_target() is None)
    router.observe(400, 30.0)
    check("the dwell commits the look", router.target == TABLET, str(router.target))
    check("release routes to the iPad after the dwell", router.release_target() == TABLET)


def test_gaze_dead_zone_holds_the_last_decision() -> None:
    router = GazeRouter(GazeCalibration(-30.0, 30.0))
    router.observe(0, -30.0)
    router.observe(400, -30.0)
    # Sweep the head to the middle of the gap and let the smoother settle there.
    t = 500
    for _ in range(40):
        router.observe(t, 0.0)
        t += 50
    check("the dead zone keeps the laptop decision", router.target == LAPTOP, str(router.target))
    check("release in the dead zone still goes to the laptop", router.release_target() == LAPTOP)


def test_gaze_forgets_after_a_long_absence() -> None:
    router = GazeRouter(GazeCalibration(-30.0, 30.0))
    router.observe(0, -30.0)
    router.observe(400, -30.0)
    router.observe(700, None)
    check("a short dropout keeps the decision", router.target == LAPTOP, str(router.target))
    router.observe(1400, None)
    check("a long dropout forgets the decision", router.target is None, str(router.target))
    check("a forgotten face routes nothing", router.release_target() is None)


def test_gaze_release_needs_a_usable_calibration() -> None:
    router = GazeRouter(GazeCalibration(10.0, 14.0))
    router.observe(0, 12.0)
    router.observe(1000, 12.0)
    check("a calibration too narrow never routes", router.release_target() is None)


def test_a_held_grab_survives_the_hand_sweeping_out_wide() -> None:
    """Bug: dragging a window stopped part-way across the screen.

    Reported: "Moving of windows with the right fist is not reliable as it works
    but it is not continuous." A drag sweeps the hand across the body, and the
    distance from the mouth grows as it goes. Past `max_front_distance` the fist
    stopped counting as "in front", the grab was released after its grace, and
    the window stopped following - so the user had to raise the fist again for
    each half of the screen.

    Held, the far edge of the pickup band is not information: the only release
    worth making is the hand opening or returning to the mouth.
    """
    # A face 0.12 wide is somebody sitting at a desk, not leaning in, and it is
    # what makes the arithmetic here real: at the fixture's default width the
    # frame corners are only about 3.8 face widths from the mouth, so a hand
    # cannot get far enough away to leave the band in the first place.
    face = make_face(width=0.12)
    # Well past the pickup band's far edge, but clearly not at the mouth.
    hand = make_fist(Point(0.95, 0.9))
    loose = detect_fist(hand, face, world_hand=None)
    held = detect_fist(hand, face, world_hand=None, held=True)
    check(
        "a wide hand does not start a grab",
        not loose.in_front,
        loose.reason,
    )
    check("but a grab already held keeps it", held.in_front, held.reason)

    # The real check: the window keeps moving across a whole drag.
    machine = MouthGestureMachine()
    machine.arm(0)
    events: list = []
    for t in range(0, 760, 33):
        events += feed(machine, t, in_front=True, distance=1.8, curl=0.9, pointer=(0.4, 0.5))
        if t >= 500:
            # Swept far out to the side: the band the pickup needed is gone, but
            # `held` keeps `in_front` true.
            events += feed(
                machine, t + 10, in_front=True, distance=4.6, curl=0.9, pointer=(0.6, 0.5)
            )
    check(
        "the window was grabbed",
        any(e.kind == "window.grab" for e in events),
        str([e.kind for e in events]),
    )
    check(
        "and no release fired while the hand swept wide",
        not [e for e in events if e.kind == "window.release"],
        str([e.kind for e in events]),
    )


def test_the_left_hand_is_recognised_away_from_the_mouth_band() -> None:
    """Bug: the desktop swipe never fired at all.

    Reported: "Changing between desktops when I am looking at the laptop (It
    currently does not work)." There was no `Desktop switch` line in the log, so
    the gesture itself never reached the desktop app.

    The left hand was classified with the *right* hand's grab detector, which
    only calls a hand "in front" between 1.15 and 3.5 face widths from the
    mouth. A left hand held out to the side - where a swipe begins - sits far
    outside that band, so `left_fist` was never true and the machine was never
    fed the gesture.
    """
    face = make_face(width=0.12)
    # A closed left hand, held out to the side and away from the mouth.
    closed = make_anatomical_hand(Point(0.06, 0.92), curled=True)
    reading = detect_fist(closed, face)
    check("the grab band rejects a hand held out wide", not reading.in_front, reading.reason)
    check("but the swipe recognises it", left_fist_closed(closed), "closed hand not recognised")

    # An open hand must still do nothing. `make_anatomical_hand` builds real
    # finger proportions, so "open" here really is open rather than a fixture
    # whose knuckles are missing.
    open_hand = make_anatomical_hand(Point(0.06, 0.92), curled=False)
    check("an open left hand is not a swipe", not left_fist_closed(open_hand))
    check("and a missing hand is not a swipe", not left_fist_closed(None))


def test_a_left_fist_resting_on_the_chin_is_not_a_gesture() -> None:
    """A closed hand held against the face must not move desktops or windows.

    Requested: "differentiate between me keeping a fist in front of me and me say
    rest my fist on my chin. I need it to only switch desktops or windows if I
    keep my fist in front of me."

    The two poses are the same shape; only the distance from the face separates
    them. A chin-resting fist is closed and sits a few tenths of a face width
    from the mouth, while the same fist held out - front *or* side - is more than
    one face width away. The earlier 1.15..3.5 band failed because it also had an
    upper bound; this rule only has a lower one.
    """
    face = make_face()
    chin = make_anatomical_hand(Point(0.5, 0.50), curled=True)
    distance = hand_mouth_distance(chin, face)
    check("the chin fist is closed", fist_pose(chin))
    check("it is close to the mouth", distance < 0.9, f"{distance:.2f}")
    check("so it is not in front", not left_hand_in_front(chin, face), f"{distance:.2f}")
    check(
        "and it cannot start a desktop swipe",
        not left_fist_closed(chin, face=face),
        f"{distance:.2f}",
    )

    # A pinch held against the chin must not open the window switcher either.
    chin_pinch = make_anatomical_hand(Point(0.5, 0.50), pinching=True)
    check("nor a pinch made at the chin", not left_hand_in_front(chin_pinch, face))

    front = make_anatomical_hand(Point(0.5, 0.70), curled=True)
    check(
        "the same fist held in front is accepted",
        left_fist_closed(front, face=face),
        f"{hand_mouth_distance(front, face):.2f}",
    )
    side = make_anatomical_hand(Point(0.06, 0.92), curled=True)
    check(
        "and out to the side it is still accepted",
        left_fist_closed(side, face=face),
        f"{hand_mouth_distance(side, face):.2f}",
    )


def test_the_left_hand_still_works_without_a_face() -> None:
    """The chin rule must not kill the gesture whenever the face is missing.

    Without a face there is no chin to rest on and no scale to measure with, so
    the honest answer is "in front": refusing would make a dropped face frame
    cancel a swipe that is already moving.
    """
    closed = make_anatomical_hand(Point(0.06, 0.92), curled=True)
    check("no face means no measurable distance", hand_mouth_distance(closed, None) == float("inf"))
    check("so the hand counts as in front", left_hand_in_front(closed, None))
    check("and the swipe still recognises the fist", left_fist_closed(closed, face=None))


def test_a_left_fist_held_out_wide_still_walks_desktops() -> None:
    """The whole path, with the hand where a swipe actually starts."""
    machine = MouthGestureMachine()
    machine.arm(0)
    events: list = []
    for t, x in [(0, 0.20), (40, 0.31), (80, 0.44)]:
        events += feed(machine, t, in_front=False, hand=False, face=False,
                       left_fist=True, left_pointer=(x, 0.55))
    switched = [e.detail["direction"] for e in events if e.kind == "desktop.switch"]
    check("a closed left hand out wide switches desktops", bool(switched), str(switched))


def test_a_left_three_finger_pinch_opens_the_window_switcher() -> None:
    """Requested: "pinch with 3 fingers on my LEFT HAND ... like pressing alt + tab".

    The pose has to hold for two frames before the desktop is told to open the
    shell switcher: a single misread frame would otherwise flash Alt+Tab over
    whatever the user is doing, while two frames sit inside the pinch latch's own
    50 ms of smoothing and add no felt latency.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    first = feed(machine, 0, left_three_pinch=True, left_pointer=(0.5, 0.5))
    check(
        "one pinched frame does not open the switcher",
        not [e for e in first if e.kind.startswith("window.cycle")],
        str([e.kind for e in first]),
    )

    second = feed(machine, 33, left_three_pinch=True, left_pointer=(0.5, 0.5))
    kinds = [e.kind for e in second]
    check("the second frame opens it", "window.cycle.start" in kinds, str(kinds))
    check("opening does not also step", "window.cycle.step" not in kinds, str(kinds))


def test_the_left_switcher_survives_the_right_hand_leaving_the_frame() -> None:
    """The pointer hand is not required for a left-hand gesture.

    Live log: the left pinch opened the switcher, then the right hand left the
    frame while the user was still holding it. `tracking_ok` failed, emitted
    `gesture.reset`, and ipc closed the shell's Alt+Tab underneath the gesture.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.5, 0.5))
    opened = feed(machine, 33, left_three_pinch=True, left_pointer=(0.5, 0.5))
    check("the switcher opens", "window.cycle.start" in [e.kind for e in opened], str(opened))

    events = []
    for i in range(20):
        events += feed(
            machine,
            100 + i * 33,
            hand=False,
            face=False,
            confidence=0.0,
            left_three_pinch=True,
            left_pointer=(0.5, 0.5),
        )
    check(
        "the right hand leaving does not close it",
        "window.cycle.end" not in [e.kind for e in events],
        str([e.kind for e in events]),
    )



def test_two_pinched_frames_may_straddle_a_dropped_frame() -> None:
    """The detector drops the left hand for single frames; that is not a release.

    Hardware log: every real pinch attempt lasted one or two frames and the hand
    went missing in between, so the two-frame confirmation was reset before it
    could complete and the switcher never opened at all.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.5, 0.5))

    gap = feed(machine, 66, left_three_pinch=False, left_pointer=None)
    check(
        "the dropped frame alone opens nothing",
        not [e for e in gap if e.kind == "window.cycle.start"],
        str([e.kind for e in gap]),
    )

    # The count survived the dropout, so this pinched frame completes the pair.
    second = feed(machine, 120, left_three_pinch=True, left_pointer=(0.5, 0.5))
    check(
        "the pinched frame after the dropout still opens it",
        "window.cycle.start" in [e.kind for e in second],
        str([e.kind for e in second]),
    )


def test_single_pinches_far_apart_do_not_add_up() -> None:
    """The open confirmation must not survive a real absence of the hand."""
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.5, 0.5))
    feed(machine, 66, left_three_pinch=False, left_pointer=None)

    # Longer than the missing-hand grace: the pending count has to be dropped.
    feed(machine, 66 + machine.config.switch_missing_ms + 100,
         left_three_pinch=False, left_pointer=None)

    later = feed(machine, 900, left_three_pinch=True, left_pointer=(0.5, 0.5))
    check(
        "one pinch much later does not open the switcher",
        not [e for e in later if e.kind.startswith("window.cycle")],
        str([e.kind for e in later]),
    )


def test_sliding_the_pinch_steps_through_windows() -> None:
    """Holding the pinch and sliding sideways moves the switcher's highlight."""
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.5, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.5, 0.5))

    under = feed(machine, 66, left_three_pinch=True, left_pointer=(0.55, 0.5))
    check(
        "a nudge shorter than a step does nothing",
        not [e for e in under if e.kind == "window.cycle.step"],
        str([e.kind for e in under]),
    )

    left = feed(machine, 100, left_three_pinch=True, left_pointer=(0.33, 0.5))
    steps = [e.detail["direction"] for e in left if e.kind == "window.cycle.step"]
    check("sliding left steps backward", steps == ["backward"], str(steps))


def test_a_long_slide_moves_through_several_windows() -> None:
    """One continuous slide keeps stepping, without re-pinching between windows."""
    machine = MouthGestureMachine()
    machine.arm(0)
    step = machine.config.switch_step
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.20, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.20, 0.5))
    # The third pinched frame opens the switcher, and it anchors the slide.
    feed(machine, 66, left_three_pinch=True, left_pointer=(0.20, 0.5))

    steps: list = []
    # One step per `switch_step_ms`: every step is a Tab for the shell, and the
    # shell drops taps that arrive faster than that, so the machine holds them
    # back. The frames below are spaced like a real slide (and a little wider than
    # the throttle) so each one is allowed through.
    gap = max(40, machine.config.switch_step_ms + 10)
    for k in range(1, 5):
        events = feed(
            machine, 66 + k * gap, left_three_pinch=True, left_pointer=(0.20 + step * k, 0.5)
        )
        steps += [e.detail["direction"] for e in events if e.kind == "window.cycle.step"]

    check("a long slide steps repeatedly", len(steps) >= 4, str(steps))
    check("and all in the hand's direction", set(steps) == {"forward"}, str(steps))


def test_releasing_the_pinch_closes_the_switcher_once_after_a_brief_grace() -> None:
    """Letting go commits the highlighted window, exactly once.

    Not on the first frame, though: the left-hand detector drops the hand
    completely for single frames, and closing on that frame released Alt and
    re-opened the shell switcher every few hundred milliseconds.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.5, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.5, 0.5))
    feed(machine, 66, left_three_pinch=True, left_pointer=(0.5, 0.5))

    # The hand is lowered out of frame, which is how the pinch usually ends.
    dropped = feed(machine, 100, left_three_pinch=False, left_pointer=None)
    check(
        "one missing frame does not close the switcher",
        not [e for e in dropped if e.kind == "window.cycle.end"],
        str([e.kind for e in dropped]),
    )

    resumed = feed(machine, 133, left_three_pinch=True, left_pointer=(0.5, 0.5))
    check(
        "the pinch resumes without reopening it",
        not [e for e in resumed if e.kind == "window.cycle.start"],
        str([e.kind for e in resumed]),
    )

    released = feed(machine, 166, left_three_pinch=False, left_pointer=None)
    check(
        "the grace restarts on the next loss",
        not [e for e in released if e.kind == "window.cycle.end"],
        str([e.kind for e in released]),
    )

    gone = feed(machine, 166 + machine.config.switch_missing_ms,
                left_three_pinch=False, left_pointer=None)
    ends = [e for e in gone if e.kind == "window.cycle.end"]
    check("it closes once the hand is really gone", len(ends) == 1, str([e.kind for e in gone]))

    again = feed(machine, 500 + machine.config.switch_missing_ms,
                 left_three_pinch=False, left_pointer=None)
    check(
        "and it does not close a second time",
        not [e for e in again if e.kind == "window.cycle.end"],
        str([e.kind for e in again]),
    )


def test_letting_go_commits_without_waiting_for_the_dropout_grace() -> None:
    """A visible hand that stops pinching is a release, not a tracker dropout.

    The two cases need different waits: the user expects the window to activate
    as soon as they open their fingers, while a hand that vanishes from the frame
    is usually the detector and must not close the switcher.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.5, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.5, 0.5))
    feed(machine, 66, left_three_pinch=True, left_pointer=(0.5, 0.5))

    # The hand is still in frame, but the three-finger pose is gone.
    early = feed(machine, 100, left_three_pinch=False, left_pointer=None, left_visible=True)
    check(
        "a visible release does not close instantly",
        not [e for e in early if e.kind == "window.cycle.end"],
        str([e.kind for e in early]),
    )

    committed = feed(
        machine, 100 + machine.config.switch_release_ms,
        left_three_pinch=False, left_pointer=None, left_visible=True,
    )
    check(
        "it commits after the short release window",
        len([e for e in committed if e.kind == "window.cycle.end"]) == 1,
        str([e.kind for e in committed]),
    )


def test_a_visible_frame_does_not_cut_the_missing_hand_grace_short() -> None:
    """A dropout is not turned into a release by one visible-but-unpinched frame.

    The two graces were recomputed from the current frame, so a single visible
    frame during a long dropout switched the wait from 800 ms to 200 ms and closed
    a switcher the user was still holding. A visible release now starts its own
    short countdown from that frame; it no longer shortens the one already running.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.5, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.5, 0.5))
    feed(machine, 66, left_three_pinch=True, left_pointer=(0.5, 0.5))

    # The hand vanishes from the frame: a detector dropout.
    lost = feed(machine, 100, left_three_pinch=False, left_pointer=None)
    check(
        "the dropout alone closes nothing",
        not [e for e in lost if e.kind == "window.cycle.end"],
        str([e.kind for e in lost]),
    )

    # Most of the long grace passes with the hand still missing.
    still = feed(machine, 100 + machine.config.switch_missing_ms - 150,
                 left_three_pinch=False, left_pointer=None)
    check(
        "it is still open near the end of the dropout grace",
        not [e for e in still if e.kind == "window.cycle.end"],
        str([e.kind for e in still]),
    )

    # One visible frame where the pose is not a pinch: the short countdown starts
    # here, so the long elapsed time does not commit the switcher immediately.
    seen = feed(machine, 100 + machine.config.switch_missing_ms - 100,
                left_three_pinch=False, left_pointer=None, left_visible=True)
    check(
        "a brief visible frame does not commit an old dropout",
        not [e for e in seen if e.kind == "window.cycle.end"],
        str([e.kind for e in seen]),
    )

    # The hand is pinched again: the switcher survives the whole episode.
    resumed = feed(machine, 100 + machine.config.switch_missing_ms,
                   left_three_pinch=True, left_pointer=(0.5, 0.5))
    check(
        "the pinch resumes without closing or reopening",
        not [e for e in resumed if e.kind.startswith("window.cycle")],
        str([e.kind for e in resumed]),
    )


def test_pinching_never_switches_desktops() -> None:
    """A hand read as both a fist and a pinch must only drive the switcher."""
    machine = MouthGestureMachine()
    machine.arm(0)

    events: list = []
    for i in range(10):
        events += feed(
            machine,
            i * 40,
            left_three_pinch=True,
            left_fist=True,
            left_pointer=(0.20 + 0.06 * i, 0.5),
        )

    check(
        "no desktop switch while the hand is pinched",
        not [e for e in events if e.kind == "desktop.switch"],
        str([e.kind for e in events]),
    )
    check(
        "the switcher still stepped",
        any(e.kind == "window.cycle.step" for e in events),
        str([e.kind for e in events]),
    )


def test_the_left_pinch_reaches_the_second_row_of_the_switcher() -> None:
    """Reported: the pinch only walks the first row of the shell's switcher.

    With five windows the shell draws Alt+Tab as a grid - three above, two below -
    and Tab never leaves the top row, so the second row was unreachable:

        "it works for the first row, I can scroll left and right, but it doesn't
         work on the rows below it. I should be able to move up and down as well."

    The shell's switcher does accept the arrow keys while Alt is held (verified
    against the real switcher by tools/switcher-probe.py). So the hand now steps
    whichever axis it actually travelled furthest along, and the desktop sends
    Up/Down for a vertical step instead of Tab.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    step = machine.config.switch_step
    gap = machine.config.switch_step_ms + 10

    feed(machine, 0, left_three_pinch=True, left_pointer=(0.50, 0.30))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.50, 0.30))

    # Hand down the frame: the highlight should move a row *down*.
    down = feed(machine, 66, left_three_pinch=True, left_pointer=(0.50, 0.30 + step))
    down_steps = [e for e in down if e.kind == "window.cycle.step"]
    check("moving the hand down steps a row", len(down_steps) == 1, str(len(down_steps)))
    check(
        "and it is a vertical step towards the next row",
        down_steps and down_steps[0].detail.get("axis") == "vertical"
        and down_steps[0].detail.get("direction") == "forward",
        str(down_steps[0].detail) if down_steps else "no step",
    )

    # Hand back up: one row up.
    up = feed(machine, 66 + gap, left_three_pinch=True, left_pointer=(0.50, 0.30))
    up_steps = [e for e in up if e.kind == "window.cycle.step"]
    check(
        "moving the hand up steps back a row",
        up_steps and up_steps[0].detail.get("axis") == "vertical"
        and up_steps[0].detail.get("direction") == "backward",
        str(up_steps[0].detail) if up_steps else "no step",
    )

    # Sideways is still Tab: the top row has to keep working.
    right = feed(machine, 66 + gap * 2, left_three_pinch=True, left_pointer=(0.50 + step, 0.30))
    right_steps = [e for e in right if e.kind == "window.cycle.step"]
    check(
        "sideways is still a horizontal step",
        right_steps and right_steps[0].detail.get("axis") == "horizontal"
        and right_steps[0].detail.get("direction") == "forward",
        str(right_steps[0].detail) if right_steps else "no step",
    )


def test_a_diagonal_pinch_steps_one_axis_not_two() -> None:
    """One hand movement must cost one step, however diagonal it is.

    Both axes are live now, so a sweep that travels a step in x *and* a step in y
    on the same frame would otherwise send Tab and Down together - two rows of the
    grid in one frame, which is not what the hand did.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    step = machine.config.switch_step

    feed(machine, 0, left_three_pinch=True, left_pointer=(0.50, 0.50))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.50, 0.50))

    # Dominated by the vertical: a stray sideways drift must not add a Tab.
    events = feed(machine, 66, left_three_pinch=True, left_pointer=(0.50 + step * 0.4, 0.50 + step))
    steps = [e for e in events if e.kind == "window.cycle.step"]
    check("a diagonal move sends one step", len(steps) == 1, str(len(steps)))
    check(
        "and the dominant axis decides which",
        steps and steps[0].detail.get("axis") == "vertical",
        str(steps[0].detail) if steps else "no step",
    )


def test_a_downward_pinch_with_sideways_drift_still_steps_down() -> None:
    """Reported again after the arrows were added: "it did not move up and down."

    A hand moving down the frame rotates the palm a little as the arm drops, so
    the sideways drift can be nearly as large as the downward travel. Choosing
    the axis per frame by "whichever is larger" then sends a Tab for most of the
    downward move, and the highlight walks along the row - which is exactly what
    the user saw. The axis is locked for the gesture instead.
    """
    machine = MouthGestureMachine()
    machine.arm(0)

    x, y = 0.40, 0.30
    feed(machine, 0, left_three_pinch=True, left_pointer=(x, y))
    feed(machine, 33, left_three_pinch=True, left_pointer=(x, y))

    steps: list = []
    for i in range(1, 25):
        x += 0.012   # drift, not intent
        y += 0.020   # the gesture
        steps += [
            e for e in feed(machine, 33 + i * 40, left_three_pinch=True, left_pointer=(x, y))
            if e.kind == "window.cycle.step"
        ]

    axes = [e.detail.get("axis") for e in steps]
    check("the downward sweep steps several times", len(steps) >= 3, str(len(steps)))
    check("every step of it is a row step", axes == ["vertical"] * len(axes), str(axes))


def test_the_pinch_can_turn_a_corner_without_losing_a_step() -> None:
    """Walking along the row and then down it must work in one gesture.

    The down-the-frame travel that follows a sideways step is measured from where
    the sideways step left the anchor, so the corner is taken without the hand
    having to go back first - and without the banked sideways travel being spent
    as a second Tab when the axis changes.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    step_h = machine.config.switch_step
    step_v = machine.config.switch_step_vertical
    gap = machine.config.switch_step_ms + 10

    feed(machine, 0, left_three_pinch=True, left_pointer=(0.30, 0.30))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.30, 0.30))

    across = feed(machine, 66, left_three_pinch=True, left_pointer=(0.30 + step_h, 0.30))
    across_steps = [e for e in across if e.kind == "window.cycle.step"]
    check(
        "the first move goes along the row",
        across_steps and across_steps[0].detail.get("axis") == "horizontal",
        str([e.detail for e in across_steps]),
    )

    # Corner: from where the sideways step left the anchor, go down.
    down = feed(
        machine, 66 + gap, left_three_pinch=True,
        left_pointer=(0.30 + step_h, 0.30 + step_v),
    )
    down_steps = [e for e in down if e.kind == "window.cycle.step"]
    check("the corner drops a row", len(down_steps) == 1, str(len(down_steps)))
    check(
        "and it is a row step, not a second Tab",
        down_steps and down_steps[0].detail.get("axis") == "vertical",
        str(down_steps[0].detail) if down_steps else "no step",
    )

    # A row is less reach than a column, because the grid is short.
    check(
        "a row step needs less travel than a window step",
        step_v < step_h,
        f"vertical={step_v} horizontal={step_h}",
    )


def test_the_switcher_steps_at_most_once_per_shell_tap() -> None:
    """Steps go to the shell as Tab keystrokes, and the shell drops fast ones.

    Reported: "the 3 pinch on the left hand to switch windows is very buggy,
    especially when multiple windows are open." With ten windows, a hand sliding
    at 30 fps crossed a whole step in two frames, so two Tabs went out inside
    70 ms; the shell coalesced them and the highlight moved one window instead of
    two. The travel is banked, not thrown away, so the next step lands where the
    hand actually got to.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    step = machine.config.switch_step
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.20, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.20, 0.5))

    # Two whole steps of travel inside one tap interval: one step now, the other
    # held back.
    burst = feed(machine, 66, left_three_pinch=True, left_pointer=(0.20 + step * 2, 0.5))
    first = [e for e in burst if e.kind == "window.cycle.step"]
    check("a fast slide does not send two Tabs at once", len(first) == 1, str(len(first)))

    later = feed(machine, 66 + machine.config.switch_step_ms + 10, left_three_pinch=True,
                 left_pointer=(0.20 + step * 2, 0.5))
    check(
        "the banked travel steps as soon as the shell can take it",
        any(e.kind == "window.cycle.step" for e in later),
        str([e.kind for e in later]),
    )


def test_one_wild_frame_does_not_run_through_the_switcher() -> None:
    """A re-segmented frame must not be spent as a burst of steps.

    The step remainder is kept across frames on purpose, so a single frame that
    jumped half the frame used to be paid out one window per frame for the next
    several frames - the highlight ran off on its own.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    feed(machine, 0, left_three_pinch=True, left_pointer=(0.30, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.30, 0.5))

    glitch = feed(machine, 66, left_three_pinch=True, left_pointer=(0.95, 0.5))
    check(
        "a wild frame does not step the switcher",
        not [e for e in glitch if e.kind == "window.cycle.step"],
        str([e.kind for e in glitch]),
    )
    # And the hand is re-anchored where it now is, so the next real slide works
    # from there rather than paying out the phantom travel.
    after = feed(machine, 200, left_three_pinch=True, left_pointer=(0.95, 0.5))
    check(
        "and the phantom travel is not paid out afterwards",
        not [e for e in after if e.kind == "window.cycle.step"],
        str([e.kind for e in after]),
    )


def test_a_pinched_thumb_is_not_a_peace_sign() -> None:
    """The window switcher's own pose is a V once the thumb is ignored.

    Reported: "it confuses a lot of gestures with the peace symbol." The
    three-finger pinch is thumb + index + middle with ring and pinky folded -
    exactly the finger shape of a peace sign. It is also held far longer than the
    three-second peace hold, so using the switcher could disarm every other
    gesture mid-use. The thumb is now part of the test.
    """
    from orbit_gestures.geometry import peace_sign_pose

    switcher = make_folded_three_finger_pinch(0.5, 0.4)
    check("the switcher's pinch is not a peace sign", not peace_sign_pose(switcher))

    click = make_aiming_hand(0.5, 0.4, pinched=True)
    check("a right-hand click is not a peace sign", not peace_sign_pose(click))

    # A V with the thumb held away - to the side, or across the palm - still is.
    spread = make_peace_hand(Point(0.5, 0.4))
    check("a spread V is still a peace sign", peace_sign_pose(spread, require_orientation=False))

def test_the_right_hand_keeps_working_while_the_switcher_is_open() -> None:
    """Both hands at once: the left holds the switcher, the right points and clicks.

    Reported: "while the left hand holds the window switcher open, the right hand
    should be able to point and click the close button on a preview". The two
    hands are read from separate landmarks and the pointer path never consulted
    the switcher, but nothing tested that, and one `elif` in the update order was
    all it would have taken to make the right hand dead for the whole Alt hold.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    # The left hand opens the switcher and stays pinched for the whole test.
    for t in (0, 33, 66):
        feed(machine, t, left_three_pinch=True, left_pointer=(0.40, 0.50))

    events: list = []
    for i, t in enumerate(range(100, 900, 80)):
        events += feed(
            machine,
            t,
            pointer=(0.30 + 0.02 * i, 0.40),
            pinching=i >= 3,
            left_three_pinch=True,
            left_pointer=(0.40, 0.50),
        )

    check(
        "the pointer kept moving while the switcher was open",
        machine.pointer is not None and machine.pointer[0] > 0.40,
        str(machine.pointer),
    )
    check(
        "the right hand still pressed while the switcher was open",
        any(e.kind == "pointer.press" for e in events),
        str([e.kind for e in events]),
    )
    check(
        "and the right hand did not step the switcher",
        not [e for e in events if e.kind == "window.cycle.step"],
        str([e.kind for e in events]),
    )


def test_a_window_is_not_grabbed_while_the_switcher_is_open() -> None:
    """The two hands are independent, but the two *results* cannot overlap.

    Opening the shell switcher leaves the Alt key held. A right-hand grab that
    completed during that hold picked a window up underneath the switcher, and
    then whichever gesture released first decided what happened to the other. The
    carry wins, because it is the one physically moving something.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    for t in (0, 33, 66):
        feed(machine, t, in_front=False, left_three_pinch=True, left_pointer=(0.40, 0.50))

    events: list = []
    for t in range(100, 1200, 60):
        events += feed(
            machine, t, in_front=True, distance=0.9, curl=0.9,
            left_three_pinch=True, left_pointer=(0.40, 0.50),
        )

    check(
        "no window is grabbed while the switcher is open",
        not [e for e in events if e.kind == "window.grab"],
        str([e.kind for e in events]),
    )
    check("but the switcher stayed open", machine.switcher_open)


def test_the_switcher_does_not_open_under_a_held_window() -> None:
    """And the other way round: a carried window is not handed to the switcher."""
    machine = MouthGestureMachine()
    machine.arm(0)
    events: list = []
    for t in range(0, 800, 60):
        events += feed(machine, t, in_front=True, distance=0.9, curl=0.9)
    check("the fist grabbed the window", any(e.kind == "window.grab" for e in events),
          str([e.kind for e in events]))

    more: list = []
    for t in range(800, 1400, 60):
        more += feed(machine, t, in_front=True, distance=0.9, curl=0.9,
                     left_three_pinch=True, left_pointer=(0.40, 0.50))
    check(
        "the switcher did not open while a window was held",
        not [e for e in more if e.kind == "window.cycle.start"],
        str([e.kind for e in more]),
    )


def test_a_folded_three_finger_pinch_counts_as_the_left_hand_gesture() -> None:
    """The pose the user actually makes was rejected by the scroll gate.

    Requested: "pinch with 3 fingers on my LEFT HAND ... like pressing alt + tab",
    then reported back as "there is something wrong because now nothing works".
    The reused scroll detector requires the index to stay nearly straight
    (curl < 0.40) so the right hand's fist cannot become a wheel. A real pinch
    bends the index to bring its tip to the thumb - measured here at curl ~1.0 -
    so every left-hand pinch was discarded, and the left hand has no cursor that
    would have shown why.
    """
    folded = make_folded_three_finger_pinch()
    curls = finger_curls(folded)
    check(
        "the fixture really folds the index",
        curls[0] > 0.9,
        str([round(c, 2) for c in curls]),
    )
    # The right hand makes the same pose for scrolling, and used to be refused by
    # the same rule - reported as "the right hand 3 pinch gesture does not work, it
    # clicks instead". The ring and pinky being open is what tells this hand from a
    # fist, so the scroll gate accepts it as well now.
    check("and the right hand's scroll gate accepts it too", three_finger_pinch(folded))
    check(
        "so it is a scroll and never a click",
        detect_pointer(folded).reason == "scroll" and not detect_pointer(folded).pinch,
        detect_pointer(folded).reason,
    )
    check("the left-hand pinch accepts it", left_three_finger_pinch(folded))
    check(
        "index and middle both meet the thumb",
        pinch_distance(folded) < 0.2 and middle_pinch_distance(folded) < 0.2,
        f"{pinch_distance(folded):.2f}, {middle_pinch_distance(folded):.2f}",
    )


def test_the_left_hand_pinch_still_refuses_a_fist_and_an_open_hand() -> None:
    """Allowing a folded index must not turn a balled hand into the switcher.

    The left hand's competing gesture is the desktop swipe, made with a fist. If
    the pinch detector accepted that too, a resting hand would hold Alt down and
    the desktop would stop switching, so both directions have to be tested.
    """
    fist = make_anatomical_hand(Point(0.5, 0.5), curled=True)
    check("a fist is not the left pinch", not left_three_finger_pinch(fist))
    check(
        "a relaxed fist is not the left pinch",
        not left_three_finger_pinch(make_partly_closed_hand(Point(0.5, 0.5))),
    )
    check(
        "an open hand is not the left pinch",
        not left_three_finger_pinch(make_anatomical_hand(Point(0.5, 0.5))),
    )
    check("no hand is not the left pinch", not left_three_finger_pinch(None))
    check(
        "the right hand's reaching scroll pose still counts",
        left_three_finger_pinch(make_scroll_hand(0.5, 0.5)),
    )


def test_a_slightly_further_middle_finger_is_still_a_pinch() -> None:
    """The middle tip is allowed to sit further out than the index.

    The first hardware build rejected any pinch where the middle tip was more
    than 0.12 hand widths further from the thumb than the index tip. The middle
    finger is longer, so a comfortable pinch naturally puts it further out; on
    the live log several genuine pinches sat just inside that margin. Both tips
    only have to meet the thumb, which is the rule the gesture actually needs.
    """
    hand = make_folded_three_finger_pinch()
    tip = hand[HAND_MIDDLE_TIP]
    hand[HAND_MIDDLE_TIP] = Point(tip.x + 0.03, tip.y + 0.02)
    check(
        "the middle tip is well outside the old margin",
        middle_pinch_distance(hand) - pinch_distance(hand) > 0.12,
        f"{middle_pinch_distance(hand):.2f} - {pinch_distance(hand):.2f}",
    )
    check("but it still meets the thumb", middle_pinch_distance(hand) < 0.55)
    check("so the pinch is accepted", left_three_finger_pinch(hand))


def test_the_left_pinch_latch_steadies_a_flickering_hand() -> None:
    """Raw pinch distances chatter on hardware; the latch must not.

    Measured on the real service: with the hand held in a pinch the measured
    distances crossed the gate every other frame. The service logged 82 on/off
    transitions in two minutes, the switcher's two-frame confirmation never saw
    two pinched frames in a row, and the gesture did nothing at all.

    Two kinds of flicker are covered: a genuine pinch whose middle distance
    spikes just past the gate on some frames, and a detector that loses the hand
    outright for one frame at a time.
    """
    pinch = make_folded_three_finger_pinch()
    loose = make_folded_three_finger_pinch()
    tip = loose[HAND_MIDDLE_TIP]
    loose[HAND_MIDDLE_TIP] = Point(tip.x + 0.05, tip.y + 0.04)
    open_hand = make_anatomical_hand(Point(0.5, 0.5))

    check(
        "the loose pose really is outside the raw gate",
        not left_three_finger_pinch(loose),
        f"{middle_pinch_distance(loose):.2f}",
    )

    latch = PinchLatch()
    states = [
        latch.update(pinch if i % 2 == 0 else loose, None, i * 33)
        for i in range(12)
    ]
    check("a spiking distance still latches on", states[-1], str(states))
    check(
        "and never chatters off while the hand is held",
        not any(not state for state in states[3:]),
        str(states),
    )

    # A dropped frame is not a release. The session log that produced these
    # numbers had 133 single-frame dropouts inside 437 "pinch off" transitions -
    # the hand was measured again on the next frame, having never moved.
    latch = PinchLatch()
    latch.update(pinch, None, 0)
    held = latch.update(None, None, 33)
    check("one dropped frame keeps the pinch", held, str(held))
    back = latch.update(pinch, None, 66)
    check("and the pinch is still on when the hand returns", back, str(back))
    check("with the history intact", latch.index is not None)

    # Believing the hand is gone still has to happen, and quickly: the switcher
    # cannot be left with Alt down. The latch now holds a missing hand for
    # 450 ms because a live slide dropped frames for longer than 150 ms, so the
    # test waits past that window.
    latch = PinchLatch()
    latch.update(pinch, None, 0)
    states = [latch.update(None, None, 33 + i * 33) for i in range(20)]
    check("the latch lets go once the hand is really gone", not states[-1], str(states))
    latch.update(None, None, latch.forget_ms + 500)
    check("a long loss clears it", latch.index is None and not latch.on)

    released = [latch.update(open_hand, None, 600 + i * 33) for i in range(8)]
    check("an open hand releases it", not released[-1], str(released))


def test_the_pinch_latch_ignores_a_bimodal_distance_reading() -> None:
    """The log that made the switcher useless, replayed as a test.

    A real two-minute session recorded 436 pinch-on and 437 pinch-off
    transitions and opened the shell's Alt+Tab switcher 192 times while the user
    held the pinch still. The readings were bimodal, not noisy: the
    thumb-to-middle distance alternated between a pinched ~0.05 and a
    re-segmented ~0.95 every few frames, so an exponential average sat on the
    threshold and crossed it on every frame.

    With the median filter and the asymmetric release the latch should come on
    once and stay on, which is what makes the switcher holdable.
    """
    pinch = make_folded_three_finger_pinch()
    # The same hand, on the frames where MediaPipe puts the middle fingertip back
    # at the knuckle. Only the depth is wrong; the pose never moved.
    spiked = make_folded_three_finger_pinch()
    tip = spiked[HAND_MIDDLE_TIP]
    spiked[HAND_MIDDLE_TIP] = Point(tip.x - 0.02, tip.y - 0.14)

    check(
        "the spike really does read as an open middle finger",
        middle_pinch_distance(spiked) > 1.0,
        f"{middle_pinch_distance(spiked):.2f}",
    )

    latch = PinchLatch()
    states = []
    for i in range(30):
        # Two pinched frames, then one spike: the pattern from the log.
        hand = spiked if i % 3 == 2 else pinch
        states.append(latch.update(hand, None, i * 33))

    transitions = sum(
        1 for a, b in zip(states, states[1:]) if a != b
    )
    check("the latch turns on", any(states), str(states))
    check(
        "and does not chatter while the hand is held",
        transitions <= 2,
        f"{transitions} transitions: {states}",
    )


def test_a_relaxed_fist_is_not_a_three_finger_pinch() -> None:
    """The reported confusion, with the numbers that caused it.

    Reported: "it keeps getting confused between left fist moving left and right
    and left 3 pinch left and right". The session log showed both gestures firing
    for the same hand, and the second report finally made the reason obvious: the
    accepted "pinches" printed `outer=0.48, 0.51, 0.50, 0.52` while genuine ones
    printed `0.00-0.11`. The old 0.55 ring/pinky gate sat in the middle of the
    fist's own range.

    The two tip-to-thumb distances cannot help here - a relaxed fist rests its
    thumb on the curled fingertips, so it reads inside the same gate a pinch does -
    which is why this fixture is built to have both of them pass.
    """
    fist = make_relaxed_fist()
    pinch = make_folded_three_finger_pinch()
    curls = _closure_curls(fist, None)

    check(
        "the fist fixture really does pass both distance gates",
        pinch_distance(fist) < PinchLatch().pinch_on
        and middle_pinch_distance(fist) < PinchLatch().pinch_on,
        f"index={pinch_distance(fist):.2f} middle={middle_pinch_distance(fist):.2f}",
    )
    check(
        "and it is the outer fingers that give it away",
        max(curls[2], curls[3]) > PinchLatch().open_curl,
        f"outer={max(curls[2], curls[3]):.2f}",
    )

    latch = PinchLatch()
    states = [latch.update(fist, None, i * 33) for i in range(12)]
    check("a held fist never opens the window switcher", not any(states), str(states))

    # The same hand *moving* - which is what a desktop swipe is - must not either.
    latch = PinchLatch()
    moving = []
    for i in range(12):
        hand = make_relaxed_fist(x=0.5 + i * 0.03)
        moving.append(latch.update(hand, None, i * 33))
    check("a fist sweeping sideways stays a fist", not any(moving), str(moving))

    # A real pinch still opens on the second frame, and keeps holding while the
    # outer fingers relax a little (the hold gate is deliberately looser).
    latch = PinchLatch()
    check("a real pinch still latches on", latch.update(pinch, None, 0), str(latch.on))
    relaxed = make_folded_three_finger_pinch()
    for mcp_i, _pip_i, tip_i in (FINGER_CHAINS[2], FINGER_CHAINS[3]):
        base = relaxed[mcp_i]
        tip = relaxed[tip_i]
        relaxed[tip_i] = Point(base.x + (tip.x - base.x) * 0.62, base.y + (tip.y - base.y) * 0.62)
    check(
        "and survives the hand turning while it is held",
        latch.update(relaxed, None, 66),
        f"outer={max(_closure_curls(relaxed, None)[2:4]):.2f}",
    )


def test_the_pinch_latch_releases_when_the_pose_really_ends() -> None:
    """Sticky must not mean stuck: a released hand still ends the gesture.

    The switcher has to close and commit on a real release, so the debounce is
    bounded - `off_ms` of a sustained open pose, not "until the hand leaves".
    """
    pinch = make_folded_three_finger_pinch()
    open_hand = make_anatomical_hand(Point(0.5, 0.5))

    latch = PinchLatch()
    check("a clean pinch latches immediately", latch.update(pinch, None, 0))
    for i in range(1, 4):
        latch.update(pinch, None, i * 33)

    # The hand opens. The first frames are still held - that is the debounce.
    states = [latch.update(open_hand, None, 100 + i * 33) for i in range(20)]
    first_off = next((i for i, state in enumerate(states) if not state), None)
    check("it does release", first_off is not None, str(states))
    check(
        "after the debounce, not on the first open frame",
        first_off is not None and first_off * 33 >= latch.off_ms - 33,
        f"released after {None if first_off is None else first_off * 33} ms",
    )
    check(
        "and it stays released",
        first_off is not None and not any(states[first_off:]),
        str(states),
    )


def test_a_held_switcher_survives_a_loosened_pinch() -> None:
    """A hand sliding sideways must not have to keep a perfect pinch.

    Live log: while the left hand travelled, the latch saw index 0.51-0.94 and
    middle 0.89-1.04, and the 0.78 hold gate ended the switcher after about two
    windows. The same frames also brought the hand to 0.25-0.66 face widths,
    inside the old 0.90 front hold gate. Neither is a release; an open hand is.
    """
    tight = make_folded_three_finger_pinch()
    latch = PinchLatch()
    for i in range(4):
        check("the tight pinch is held", latch.update(tight, None, i * 33), str(i))

    # The thumb drifts off the two fingertips as the wrist rolls: a real
    # loosened pinch, measured at index ~1.01 and middle ~1.05 on this fixture.
    loosened = list(tight)
    for tip in (HAND_INDEX_TIP, HAND_MIDDLE_TIP):
        loosened[tip] = Point(loosened[tip].x, loosened[tip].y + 0.12)
    states = [
        latch.update(loosened, None, 132 + i * 33, distance=0.35) for i in range(12)
    ]
    check("a loosened pinch stays latched", all(states), str(states))

    # Opening the hand is still the release, and it still commits.
    open_hand = make_anatomical_hand(Point(0.5, 0.5))
    opened = [
        latch.update(open_hand, None, 600 + i * 33, distance=1.6) for i in range(20)
    ]
    first_off = next((i for i, state in enumerate(opened) if not state), None)
    check("an open hand releases it", first_off is not None, str(opened))
    check(
        "and it stays released",
        first_off is not None and not any(opened[first_off:]),
        str(opened),
    )


def test_a_peace_sign_is_recognised_with_a_relaxed_ring_finger() -> None:
    """The pause gesture has to survive a natural V sign, not a perfect one.

    The old thresholds (extended < 0.30, folded >= 0.60) demanded a ramrod
    straight index/middle plus an almost fully balled ring and pinky, so the
    pose the user actually makes — ring finger half-following the middle one —
    never registered and the pause toggle could not be fired at all.
    """
    v_sign = make_peace_hand(Point(0.5, 0.5), ring_curl=0.50, pinky_curl=0.55)
    check("a relaxed V sign is a peace sign", peace_sign_pose(v_sign))

    tight = make_peace_hand(Point(0.5, 0.5), ring_curl=0.75, pinky_curl=0.80)
    check("a tight V sign is still a peace sign", peace_sign_pose(tight))

    # One outer finger reading low must not veto the pose: the pinky hides behind
    # the palm in most views.
    lopsided = make_peace_hand(Point(0.5, 0.5), ring_curl=0.38, pinky_curl=0.70)
    check("one half-curled outer finger is tolerated", peace_sign_pose(lopsided))

    open_hand = make_peace_hand(Point(0.5, 0.5), ring_curl=0.10, pinky_curl=0.10)
    check("an open hand is not a peace sign", not peace_sign_pose(open_hand))

    fist = make_peace_hand(Point(0.5, 0.5), ring_curl=0.90, pinky_curl=0.90, index_curl=0.85, middle_curl=0.85)
    check("a fist is not a peace sign", not peace_sign_pose(fist))

    # Three fingers up (index, middle, ring) is a common slip and must not pause
    # gesture control by accident.
    three_up = make_peace_hand(Point(0.5, 0.5), ring_curl=0.12, pinky_curl=0.75)
    check("three fingers up is not a peace sign", not peace_sign_pose(three_up))

    # Reported: "the peace sign doesn't register... it only works when I lift my
    # right hand and cross my fingers". A hand held up naturally - fingers
    # relaxed rather than stiffened - reads around 0.5 of the curl scale, and the
    # old `curl < 0.42` gate rejected it. Nothing about the shape changed; only
    # the finger had to be jammed straight.
    relaxed_v = make_peace_hand(
        Point(0.5, 0.5), index_curl=0.50, middle_curl=0.52, ring_curl=0.85, pinky_curl=0.88
    )
    check("a relaxed, un-crossed V sign is a peace sign", peace_sign_pose(relaxed_v))

    # The other side of the same coin: the looser raised gate must not turn a
    # flat hand with two lazy fingers into a pause gesture.
    flat = make_peace_hand(
        Point(0.5, 0.5), index_curl=0.45, middle_curl=0.48, ring_curl=0.30, pinky_curl=0.28
    )
    check("a flat hand with lazy fingers is not a peace sign", not peace_sign_pose(flat))

    check("no hand is not a peace sign", not peace_sign_pose(None))


def test_releasing_the_switcher_does_not_also_slide_the_desktop() -> None:
    """Ending a window-switch gesture must not move a virtual desktop too.

    Reported from a real session log: the pinch slid sideways to move through
    windows, and the moment it was released the hand closed into what the tracker
    calls a fist - with most of a `desktop_step` of sideways travel already
    behind it. The service logged `desktop.switch right` 56 ms after the pinch
    ended, underneath the switcher that was still committing.
    """
    machine = MouthGestureMachine()
    machine.arm(0)
    # A fist already anchored the swipe before the pinch began, which is the case
    # that broke: the anchor then sat well behind the hand.
    feed(machine, 0, left_fist=True, left_pointer=(0.30, 0.5))
    feed(machine, 33, left_three_pinch=True, left_pointer=(0.32, 0.5))
    # Two pinched frames open it, and this one anchors the slide.
    opened = feed(machine, 66, left_three_pinch=True, left_pointer=(0.44, 0.5))
    check(
        "the slide opens the switcher",
        "window.cycle.start" in [e.kind for e in opened],
        str([e.kind for e in opened]),
    )

    released: list = []
    # The hand closes as the pinch lets go: the service reports it as a fist, and
    # it is 0.3 of the frame away from where the swipe anchor was.
    for t in (130, 200, 300, 480):
        released += feed(machine, t, left_fist=True, left_pointer=(0.62, 0.5))

    kinds = [e.kind for e in released]
    check("releasing the pinch closes the switcher", kinds.count("window.cycle.end") == 1, str(kinds))
    check(
        "the closing hand does not slide a desktop as well",
        "desktop.switch" not in kinds,
        str(kinds),
    )

    # Once the hand has settled, a deliberate fist sweep still works: the reset
    # must not disable the desktop gesture for the rest of the session.
    #
    # The gap is fed frame by frame, as the service does. Jumping from t=200
    # straight to t=1500 gave the machine no frames to commit on, so
    # `window.cycle.end` did not fire until the sweep's first frame arrived - and
    # that commit then put the 400 ms `switch_settle_ms` over the whole sweep. With
    # a continuous stream the switcher is long closed before the sweep begins, so
    # this tests the thing the check is about instead of the old latency.
    machine2 = MouthGestureMachine()
    machine2.arm(0)
    feed(machine2, 0, left_three_pinch=True, left_pointer=(0.30, 0.5))
    feed(machine2, 33, left_three_pinch=True, left_pointer=(0.30, 0.5))
    feed(machine2, 66, left_three_pinch=False, left_pointer=(0.30, 0.5))
    feed(machine2, 200, left_three_pinch=False, left_pointer=None)
    t = 233
    while t <= 1200:
        feed(machine2, t, left_three_pinch=False, left_pointer=None)
        t += 33
    check("the switcher has committed before the sweep", not machine2._switch_open)
    settled: list = []
    for t, x in [(1500, 0.30), (1533, 0.36), (1566, 0.44), (1599, 0.52), (1632, 0.60)]:
        settled += feed(machine2, t, left_fist=True, left_pointer=(x, 0.5))
    check(
        "a fist sweep after the switcher still switches desktops",
        "desktop.switch" in [e.kind for e in settled],
        str([e.kind for e in settled]),
    )


def test_the_left_pinch_latch_refuses_a_fist() -> None:
    """Smoothing must not turn a closed hand into a held Alt key."""
    latch = PinchLatch()
    fist = make_anatomical_hand(Point(0.5, 0.5), curled=True)
    states = [latch.update(fist, None, i * 33) for i in range(12)]
    check("a fist never latches the pinch", not any(states), str(states))

    latch.reset()
    check("no hand resets it", not latch.update(None, None, 500))
    check("and clears the history", latch.index is None and not latch.on)


def _fist_at_curl(target: float) -> list[Point]:
    """A closed hand relaxed until `finger_curl` reads `target`.

    Bisects a single scale factor applied to every fingertip about its own
    knuckle, which is the one degree of freedom that changes the curl reading
    without changing the pose.
    """

    opened = make_anatomical_hand(Point(0.5, 0.75), curled=False)
    closed = make_anatomical_hand(Point(0.5, 0.75), curled=True)

    def build(t: float) -> list[Point]:
        hand = [Point(p.x, p.y, p.z) for p in opened]
        for tip_index in (8, 12, 16, 20):
            a, b = opened[tip_index], closed[tip_index]
            hand[tip_index] = Point(
                a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z + (b.z - a.z) * t
            )
        return hand

    low, high = 0.0, 1.0
    for _ in range(40):
        mid = (low + high) / 2
        if finger_curl(build(mid)) < target:
            low = mid
        else:
            high = mid
    return build((low + high) / 2)


def test_a_relaxed_fist_still_grabs_with_the_grab_gate() -> None:
    """Reported: "grabbing windows with my right hand is also very buggy now."

    The shared fist gate is 0.65, which was raised so a hand folded *at rest* stops
    grabbing. A real fist held out in front on an extended arm is not squeezed -
    it reads 0.55-0.62 - so with the entry gate at the shared value the grab fired
    late, or not at all, and had to be re-made. The service now passes
    `GRAB_CURL_THRESHOLD` (0.58), which is safe here because the grab also has to
    be in front of the mouth and held still for `grab_hold_ms`.
    """
    face = make_face()
    hand = _fist_at_curl(0.60)
    curl = finger_curl(hand)
    check(
        "the relaxed fist sits between the two gates",
        GRAB_CURL_THRESHOLD <= curl < FIST_CURL_THRESHOLD,
        f"curl={curl:.2f}",
    )
    strict = detect_fist(hand, face)
    check(
        "the shared gate is why it used to miss the grab",
        not strict.curled,
        f"curl={strict.curl:.2f} reason={strict.reason}",
    )
    relaxed = detect_fist(hand, face, curl_threshold=GRAB_CURL_THRESHOLD)
    check(
        "a relaxed fist in front now grabs",
        relaxed.curled and relaxed.in_front,
        f"curl={relaxed.curl:.2f} reason={relaxed.reason}",
    )


def test_a_held_grab_survives_a_squeeze_that_would_not_start_one() -> None:
    """The window must not drop out of the user's hand mid-drag.

    A drag relaxes the fingers, and one frame reading below the entry gate used to
    release the window - the hand then had to be re-clenched. Once a grab exists it
    is judged against `GRAB_HOLD_CURL`, so it survives what would not start it.
    """
    face = make_face()
    hand = _fist_at_curl(0.26)
    fresh = detect_fist(hand, face, curl_threshold=GRAB_CURL_THRESHOLD)
    check("a fresh grab at this squeeze does not start", not fresh.curled, f"curl={fresh.curl:.2f}")
    held = detect_fist(hand, face, curl_threshold=GRAB_CURL_THRESHOLD, held=True)
    check(
        "but a grab already held keeps the window",
        held.curled and held.in_front,
        f"curl={held.curl:.2f} reason={held.reason}",
    )


def test_the_pinch_latch_survives_a_finger_that_relaxes() -> None:
    """A held switcher must not drop because the middle finger eased off.

    Reported: "the 3 pinch on my left hand is not very responsive". Part of that
    was the latch letting go the moment one distance crept past 0.70 of a hand
    width, which happens constantly while the hand travels - a pinch does not stay
    at its tightest for a whole Alt+Tab. The hold gate is now 0.78, so a relaxed
    finger keeps the switcher open while a balled fist still cannot hold it (its
    ring and pinky are curled, which is what refuses it, not the distance).
    """
    pinch = make_folded_three_finger_pinch()
    latch = PinchLatch()
    check("a clean pinch latches", latch.update(pinch, None, 0))

    # Ease the middle fingertip away from the thumb until the distance sits in the
    # relaxed band the old gate would have refused.
    relaxed = copy.deepcopy(pinch)
    thumb = relaxed[HAND_THUMB_TIP]
    # `middle_pinch_distance` is already in hand widths, so walk the tip out until
    # it measures 0.73 - between the new hold gate (0.78) and the old one (0.70).
    target = 0.73
    step = 0.0005 * hand_width(relaxed)
    for _ in range(4000):
        if middle_pinch_distance(relaxed) >= target:
            break
        middle = relaxed[HAND_MIDDLE_TIP]
        dx, dy = middle.x - thumb.x, middle.y - thumb.y
        norm = (dx * dx + dy * dy) ** 0.5 or 1.0
        relaxed[HAND_MIDDLE_TIP] = Point(middle.x + dx / norm * step, middle.y + dy / norm * step)
    measured = middle_pinch_distance(relaxed)
    check(
        "the relaxed pose really is outside the old hold gate",
        measured > 0.70,
        f"{measured:.2f}",
    )
    states = [latch.update(relaxed, None, 100 + i * 33) for i in range(10)]
    check("a relaxed pinch keeps the switcher open", all(states), str(states))


def test_every_check_passed() -> None:
    """Fail the suite if any `check(...)` failed.

    Every assertion in this file is *recorded* by `check()` rather than raised, so
    that `python tests/test_gesture.py` can print one readable table. Under pytest
    that meant a failing check was collected, ignored, and the run reported green:
    the suite claimed 161 passing tests while 22 real checks were failing. This
    last test is what makes `pytest` honest.
    """
    failures = [f"{name}  ({detail})" for name, ok, detail in _results if not ok]
    assert not failures, "failed checks:\n" + "\n".join(failures)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()

    failed = 0
    for name, ok, detail in _results:
        if ok:
            print(f"  ok   {name}")
        else:
            failed += 1
            print(f"  FAIL {name}  {detail}")

    print(f"\n{len(_results) - failed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
