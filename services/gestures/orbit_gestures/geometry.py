"""Geometry for the ORBIT hand-near-mouth detector.

Pure functions only: no camera, no MediaPipe import. That keeps the detector
unit-testable without hardware, which matters because a gesture that misfires is
worse than one that does not exist.

Coordinate conventions
----------------------
MediaPipe returns normalised landmarks (x, y in [0, 1], z relative depth). The
camera frame is mirrored with `cv2.flip` *before* it is handed to MediaPipe (see
`tracker.py`), so every landmark this module sees — image and metric world alike
— already uses the user's own left/right: +x is the user's right, the same
direction the mirrored preview draws in. Nothing here may flip x again; doing so
is what made the pointer aim backwards.

Distances are normalised by face width (or hand width) so a threshold means the
same thing whether you sit close to the laptop or lean back.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from math import acos, degrees, exp, isfinite, isnan
from typing import Iterable, Sequence

# MediaPipe landmark indices (canonical model layout).
HAND_WRIST = 0
HAND_THUMB_TIP = 4
HAND_INDEX_TIP = 8
HAND_MIDDLE_TIP = 12
HAND_RING_TIP = 16
HAND_PINKY_TIP = 20

# The index finger's middle joint. Used both by the curl measurement and, via
# `detect_pointer`, to keep a fist from being mistaken for a pinch.
HAND_INDEX_PIP = 6
HAND_INDEX_MCP = 5
HAND_MIDDLE_MCP = 9
HAND_PINKY_MCP = 17

# Each finger as (MCP, PIP, TIP). The tip-to-MCP span shrinks as the finger
# curls, while MCP-to-PIP is a fixed bone that gives the ratio its scale. Working
# inside one finger keeps the measurement independent of wrist proportions and of
# how far away the hand is: an extended index is roughly twice its proximal
# phalanx, a closed one is well under it.
FINGER_CHAINS = (
    (HAND_INDEX_MCP, HAND_INDEX_PIP, HAND_INDEX_TIP),
    (9, 10, 12),  # middle
    (13, 14, 16),  # ring
    (17, 18, 20),  # pinky
)

# Ratio of tip-to-MCP over MCP-to-PIP for a fully open finger, and for a closed
# one. These are anatomical, not tuned to a particular camera: real open fingers
# land near 1.8-2.2 and a fist lands near 0.5-0.8.
FINGER_OPEN_RATIO = 1.9
FINGER_CLOSED_RATIO = 0.65

# Finger curl at which a hand counts as closed. Shared by the grab detector and
# the pinch gate so "this is a fist" means the same thing in both places.
# Raised 0.55 → 0.65: a hand folded at rest (fingers lightly curled against the
# palm) sits at ~0.45–0.57 curl. A deliberate fist exceeds 0.68. The gap was
# too narrow and folded hands triggered desktop switches and grabs.
FIST_CURL_THRESHOLD = 0.65

# How closed the strongest of ring/pinky must be before the other may be weak.
# A real fist often reports one of them (usually the pinky, hidden behind the
# palm) as only partly closed, while the other stays firmly folded; a pinch never
# gets either finger near this value, so it still cannot become a grab.
#
# Lowered 0.80 → 0.70 → 0.30 from live data. A grab-shaped hand in the session log
# measured middle=0.32-0.72 with ring/pinky as low as 0.08, so the old bars
# refused every natural grab and `detect_pointer` fell through to the
# thumb-index distance and pressed the button instead. A pinch or an open hand
# reads 0.00-0.05 on both outer fingers, so 0.30 is still well clear of them.
FIST_STRONG_CURL = 0.30

# The same bar for the *shared* fist gate (`FIST_CURL_THRESHOLD`, 0.65), which is
# what stops a resting hand and what decides that a natural pinch is not a grab.
# It stays high: lowering it to 0.70 let a partly-closed left hand count as a
# swipe and made the desktop switch chatter. The right-hand grab uses the lenient
# path, so this can stay strict without hurting the grab.
FIST_STRICT_CURL = 0.80

# The curl a *held* grab needs once it exists.
#
# Reported: "grabbing windows with my right hand is also very buggy now." The
# shared gate is 0.65, which was raised so a hand folded at rest stops grabbing -
# but a real fist held out in front is often only 0.55-0.62 once the arm is
# extended and the fingers are not being squeezed, so the grab fired late, dropped
# mid-drag when one frame read 0.62, and had to be re-made. Entering still needs
# the full gate; staying only needs this, the same hysteresis the pinch latch uses.
# Lowered 0.45 → 0.22 after live grab attempts measured 0.32-0.72: dragging a
# window sweeps the hand and relaxes the fingers, and a 0.45 hold dropped it.
GRAB_HOLD_CURL = 0.22

# The curl a *fresh* grab needs. Lower than the shared gate for the same reason:
# a deliberate grab is already qualified by where the hand is (1.15-3.5 face
# widths in front of the mouth) and by holding still for `grab_hold_ms`, so it does
# not need to be as strict as "this is a fist, do not slide the desktop".
# Lowered 0.58 → 0.52 → 0.30. The live session that reported "grabbing windows
# does not work" measured middle curls of 0.32, 0.47, 0.52, 0.58, 0.60, 0.65 and
# 0.72 on seven genuine grab attempts, so even 0.52 refused half of them. An open
# hand, a pinch and a V sign all sit at or below 0.20 on the middle finger, which
# is what this gate has to stay above.
GRAB_CURL_THRESHOLD = 0.30

# FaceMesh indices.
FACE_NOSE_TIP = 1
FACE_UPPER_LIP = 13
FACE_LOWER_LIP = 14
FACE_LEFT_CHEEK = 234
FACE_RIGHT_CHEEK = 454

# Smallest cross-product length accepted when building the palm plane, in m².
# Twice the area of the wrist/index/pinky triangle; a real palm gives ~1.5e-3,
# so this only rejects frames where the landmarks collapsed onto a line.
PALM_PLANE_MIN_AREA = 1.0e-4

# Pointer mapping: where the palm is, scaled up around the camera frame centre.
#
# This is a *position* device, like a trackpad: move the hand and the cursor
# follows. It replaced an attempt to aim by the palm's surface normal, and the
# reason that failed is anatomy rather than maths.
#
# A palm held facing the camera cannot be yawed by the wrist. Pronation turns it
# about the camera axis, which does not change where it points at all; radial
# and ulnar deviation turn it about its own normal, which also does not. The only
# way to yaw a palm is to swing the whole forearm from the elbow or shoulder, and
# in practice the measured yaw drifts by well under a degree while the hand moves
# around normally. So a normal-based cursor can move up and down (wrist flexion
# is easy and does change pitch) but never sideways — which is exactly how it
# behaved in use: stuck left, unreachable right edge.
#
# POINTER_POSITION_GAIN_X / _Y: screen fractions of travel per frame-width of
#   hand travel. A hand sweep of about 0.14 of the frame then covers half the
#   screen, so the whole screen is reachable without leaving the camera's view.
#   The gain was raised from 2.5/2.7 after use: the sweep felt too slow.
#   Y is slightly higher because a hand travels less far vertically than it does
#   horizontally, and the screen is taller per unit of frame height.
#   POINTER_GAIN is the one knob to turn if this feels too twitchy or too slow.
POINTER_CENTER = 0.5
POINTER_POSITION_GAIN_X = 3.5
POINTER_POSITION_GAIN_Y = 3.8

# Master multiplier over both gains, so sensitivity can be trimmed in one place.
#
# 1.0 was too fast to aim; 0.60 left the cursor needing a large sweep to cross
# the screen, which reads as "slow" and - more importantly - made the right and
# bottom edges unreachable inside a webcam frame. That is the "invisible
# barrier": the cursor stopped before the edge while the hand was still moving.
# 0.75 is the value that was last shipped and used comfortably, and it reaches
# every edge inside a +-0.19 sweep. 0.68 had been tried to calm the aim, but it
# put the edge back at +-0.21, which the hand cannot always cover, so this
# returns to 0.75. Set it with the environment override:
#
#     set ORBIT_POINTER_GAIN=0.9
#     npm start
#
# The position gains below stay fixed; this is the master knob.
def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0.0 else default


# 0.75 -> 0.70 -> 0.62. Reported twice more: "still reduce the sensitivity and
# speed... should feel natural and easy to use for any person." 0.70 was still
# described as quick; 0.62 is a deliberately calm default - a 5% hand move now
# covers about a seventh of the screen instead of a fifth, which is the sort of
# response a newcomer can aim with. The edge is at +-0.23 of the frame, still
# reachable in one comfortable sweep.
POINTER_GAIN = _env_float("ORBIT_POINTER_GAIN", 0.62)

# Exponential smoothing factor for the cursor, per frame at 30 fps. Landmark
# position is far steadier than a derived normal, so this can be light.
# Lower = more responsive, higher = steadier. Tuned down with the gain bump.
POINTER_SMOOTHING = 0.42

# A cursor jump larger than this between frames (in screen fraction) is treated
# as a landmark glitch rather than real movement. Raised so fast intentional
# sweeps are not discarded.
POINTER_MAX_JUMP = 0.55
# The gap `POINTER_MAX_JUMP` was chosen for: one frame at 30 Hz.
POINTER_JUMP_REFERENCE_MS = 33.3
# How far the allowance may grow for a slow stream. The service runs the
# landmarker at 10-27 Hz, so a 100 ms gap is routine, not a stall.
POINTER_JUMP_GAP_SCALE = 3.0
# A jump larger than this in one sample is a teleport whatever the gap was.
POINTER_MAX_JUMP_ABSOLUTE = 1.2


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    z: float = 0.0


@dataclass(frozen=True)
class MouthContact:
    """Result of one frame's geometry check."""

    near: bool
    distance: float
    """Distance from the closest fingertip to the mouth centre, in face widths."""

    hand_visible: bool
    face_visible: bool
    reason: str


@dataclass(frozen=True)
class FistReading:
    """How closed a hand is, and where it is being held."""

    curled: bool
    """True when the fingers are closed into a fist (or a cup)."""

    curl: float
    """0 = fingers fully extended, 1 = tips drawn right back to the wrist."""

    at_mouth: bool
    """A closed hand held close to the mouth."""

    in_front: bool
    """A closed hand held up in front of the body, away from the mouth."""

    distance: float
    """Distance from the fist centre to the mouth, in face widths."""

    hand_visible: bool
    face_visible: bool
    reason: str


def _as_point(value: object) -> Point:
    """Accept a MediaPipe landmark, a dict or a tuple without importing MediaPipe."""
    if isinstance(value, Point):
        return value
    if isinstance(value, dict):
        return Point(float(value["x"]), float(value["y"]), float(value.get("z", 0.0)))
    x = getattr(value, "x", None)
    if x is not None:
        return Point(float(x), float(getattr(value, "y", 0.0)), float(getattr(value, "z", 0.0) or 0.0))
    seq = value  # type: ignore[assignment]
    if isinstance(seq, Sequence) and len(seq) >= 2:
        return Point(float(seq[0]), float(seq[1]), float(seq[2]) if len(seq) > 2 else 0.0)
    raise TypeError(f"cannot read a point from {type(value)!r}")


def face_width(face: Iterable[object]) -> float:
    """Distance between the two cheek landmarks, used as the scale reference."""
    points = face if isinstance(face, Sequence) else list(face)
    if len(points) <= max(FACE_LEFT_CHEEK, FACE_RIGHT_CHEEK):
        return 0.0
    left = _as_point(points[FACE_LEFT_CHEEK])
    right = _as_point(points[FACE_RIGHT_CHEEK])
    return ((left.x - right.x) ** 2 + (left.y - right.y) ** 2) ** 0.5


def mouth_centre(face: Sequence[object] | None) -> Point | None:
    if face is None or len(face) <= FACE_LOWER_LIP:
        return None
    upper = _as_point(face[FACE_UPPER_LIP])
    lower = _as_point(face[FACE_LOWER_LIP])
    return Point((upper.x + lower.x) / 2.0, (upper.y + lower.y) / 2.0, (upper.z + lower.z) / 2.0)


# ---------------------------------------------------------------------------
# Phantom hand rejection
# ---------------------------------------------------------------------------
#
# MediaPipe sometimes reports a tiny, compressed "hand" on top of the face. It is
# a perfectly confident detection as far as the model is concerned, so it used to
# compete with the real hand in `choose_hand`, move the cursor, start dictation
# and suppress peace signs. Only geometry tells it apart.
#
# The size of a hand is the largest distance between its *core* landmarks (wrist,
# knuckles, fingertips), compared with the face width. Not the raw 21-point box:
# one stray joint must not inflate a phantom, and the synthetic test hands leave
# unused landmarks at exactly (0, 0).
#
# A hand that overlaps the face must be in front of it, so it can only look
# *bigger* than life there: a real fist is at least ~0.65 face widths across. The
# phantom in the reported screenshot is about 0.46.
PLAUSIBLE_MIN_SPAN = 0.045        # frame widths; used even without a face
PLAUSIBLE_MIN_FACE_RATIO = 0.35   # anywhere in the frame
PLAUSIBLE_ON_FACE_RATIO = 0.52    # centred near the mouth
PLAUSIBLE_ON_FACE_RADIUS = 1.0    # face widths from the mouth
_CORE_LANDMARKS = (0, 4, 5, 8, 9, 12, 13, 16, 17, 20)


def hand_plausibility(
    hand: Sequence[object] | None,
    face: Sequence[object] | None = None,
    aspect: float = 1.0,
) -> tuple[bool, str]:
    """Whether a detection could physically be a hand: `(ok, why_not)`.

    `aspect` is frame height / width. Normalised y is scaled by it so that both
    axes are measured in the same unit (0.75 for a 640x480 camera).

    Too little information to judge is *not* a rejection.
    """
    if hand is None:
        return False, "no hand"
    points: list[tuple[float, float]] = []
    for index in _CORE_LANDMARKS:
        if index >= len(hand):
            continue
        point = _as_point(hand[index])
        if not (isfinite(point.x) and isfinite(point.y)):
            return False, "non-finite landmarks"
        if point.x == 0.0 and point.y == 0.0:
            continue
        points.append((point.x, point.y * aspect))
    if len(points) < 3:
        return True, ""

    span = max(
        ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
        for i, a in enumerate(points)
        for b in points[i + 1 :]
    )
    if span < PLAUSIBLE_MIN_SPAN:
        return False, f"collapsed (span {span:.3f} of the frame)"

    if face is None:
        return True, ""
    mouth = mouth_centre(face)
    width = face_width(face)
    if mouth is None or width < 0.04:
        return True, ""

    ratio = span / width
    centre_x = sum(p[0] for p in points) / len(points)
    centre_y = sum(p[1] for p in points) / len(points)
    offset = ((centre_x - mouth.x) ** 2 + (centre_y - mouth.y * aspect) ** 2) ** 0.5 / width
    if ratio < PLAUSIBLE_MIN_FACE_RATIO:
        return False, f"too small ({ratio:.2f} face widths)"
    if offset <= PLAUSIBLE_ON_FACE_RADIUS and ratio < PLAUSIBLE_ON_FACE_RATIO:
        return False, f"tiny hand on the face ({ratio:.2f} face widths)"
    return True, ""


def hand_is_plausible(
    hand: Sequence[object] | None,
    face: Sequence[object] | None = None,
    aspect: float = 1.0,
) -> bool:
    """See `hand_plausibility`."""
    return hand_plausibility(hand, face, aspect)[0]


def fingertip_points(hand: Sequence[object] | None) -> list[Point]:
    """The three fingertips that a cupped hand presents to the mouth."""
    if hand is None or len(hand) <= HAND_MIDDLE_TIP:
        return []
    return [
        _as_point(hand[HAND_INDEX_TIP]),
        _as_point(hand[HAND_MIDDLE_TIP]),
        _as_point(hand[HAND_THUMB_TIP]),
    ]


def detect_mouth_contact(
    hand: Sequence[object] | None,
    face: Sequence[object] | None,
    max_distance: float = 0.55,
    min_face_width: float = 0.04,
) -> MouthContact:
    """Is a hand held near the mouth this frame?

    `max_distance` is expressed in face widths so it does not depend on how far
    the user sits from the camera. A face narrower than `min_face_width` (in
    normalised image units) is too small or too far away to judge reliably, and
    we report "not near" rather than guessing.
    """

    if face is None:
        return MouthContact(False, float("inf"), hand is not None, False, "no face")

    width = face_width(face)
    if width < min_face_width:
        return MouthContact(False, float("inf"), hand is not None, False, "face too small")

    centre = mouth_centre(face)
    if centre is None:
        return MouthContact(False, float("inf"), hand is not None, False, "face landmarks incomplete")

    if hand is None:
        return MouthContact(False, float("inf"), False, True, "no hand")

    tips = fingertip_points(hand)
    if not tips:
        return MouthContact(False, float("inf"), False, True, "hand landmarks incomplete")

    best = float("inf")
    for tip in tips:
        dx = tip.x - centre.x
        dy = tip.y - centre.y
        # z is noisy on a single webcam; weight it lightly rather than trusting it.
        dz = (tip.z - centre.z) * 0.35
        distance = ((dx * dx + dy * dy + dz * dz) ** 0.5) / width
        best = min(best, distance)

    return MouthContact(best <= max_distance, best, True, True, "near" if best <= max_distance else "far")


def finger_curls(hand: Sequence[object]) -> list[float]:
    """Per-finger curl, in `FINGER_CHAINS` order: index, middle, ring, pinky.

    Returns an empty list when the hand is too incomplete to measure. Each value
    is normalised to 0 (extended) .. 1 (closed).
    """
    points = [_as_point(p) for p in hand]
    if len(points) <= HAND_PINKY_TIP:
        return []

    curls: list[float] = []
    for mcp_index, pip_index, tip_index in FINGER_CHAINS:
        mcp = points[mcp_index]
        pip = points[pip_index]
        tip = points[tip_index]
        bone = ((pip.x - mcp.x) ** 2 + (pip.y - mcp.y) ** 2) ** 0.5
        span = ((tip.x - mcp.x) ** 2 + (tip.y - mcp.y) ** 2) ** 0.5
        if bone <= 1e-6:
            continue
        ratio = span / bone
        curls.append((FINGER_OPEN_RATIO - ratio) / (FINGER_OPEN_RATIO - FINGER_CLOSED_RATIO))

    return [max(0.0, min(1.0, curl)) for curl in curls]


def finger_curls_3d(world_hand: Sequence[object] | None) -> list[float]:
    """Per-finger curl from MediaPipe's metric world landmarks.

    The 2D version measures a projection. When a hand is edge-on or a closed
    fist hides its fingertips behind the palm, that projection can make a
    fully balled finger look partly extended, so the fist never crossed the
    gate. World landmarks are real 3D in metres, independent of camera angle,
    and use the same anatomical ratio: tip-to-MCP over MCP-to-PIP.
    """
    if world_hand is None:
        return []
    points = [_as_point(p) for p in world_hand]
    if len(points) <= HAND_PINKY_TIP:
        return []

    curls: list[float] = []
    for mcp_index, pip_index, tip_index in FINGER_CHAINS:
        mcp = points[mcp_index]
        pip = points[pip_index]
        tip = points[tip_index]
        bone = ((pip.x - mcp.x) ** 2 + (pip.y - mcp.y) ** 2 + (pip.z - mcp.z) ** 2) ** 0.5
        span = ((tip.x - mcp.x) ** 2 + (tip.y - mcp.y) ** 2 + (tip.z - mcp.z) ** 2) ** 0.5
        if bone <= 1e-9:
            continue
        ratio = span / bone
        curls.append((FINGER_OPEN_RATIO - ratio) / (FINGER_OPEN_RATIO - FINGER_CLOSED_RATIO))

    return [max(0.0, min(1.0, curl)) for curl in curls]


def _closure_curls(
    hand: Sequence[object], world_hand: Sequence[object] | None = None
) -> list[float]:
    """The curl values that decide fist/scroll poses.

    Prefer the 3D metric landmarks whenever all four fingers could be measured:
    they are immune to the foreshortening that hides a real fist in the 2D
    projection. Fall back to the image landmarks when world data is missing so
    a camera that does not provide it still works.
    """
    curls_3d = finger_curls_3d(world_hand)
    if len(curls_3d) == len(FINGER_CHAINS):
        return curls_3d
    return finger_curls(hand)


def finger_curl(hand: Sequence[object], world_hand: Sequence[object] | None = None) -> float:
    """How closed the fingers are, from 0 (open) to 1 (fist).

    For each finger, compare the tip-to-MCP span with the MCP-to-PIP bone. Both
    lie inside the same finger, so how far away the hand is cancels out, and an
    edge-on hand does not break the measurement the way a wrist-distance ratio
    did. An extended finger is roughly 1.9 proximal phalanges long; a closed one
    folds the tip back to under 0.65.

    The previous version compared the fingertip with the wrist and used a
    1.9..1.1 band. That band is only right for an MCP, not the PIP it was fed,
    so a normal open hand computed around 0.75 and was classified as a fist. That
    is why every hand in front grabbed the window.

    `world_hand`, when supplied, gives the rotation-invariant 3D measurement.
    """
    curls = _closure_curls(hand, world_hand)
    if not curls:
        return 0.0
    # Average across the four fingers so one badly tracked fingertip cannot
    # decide the pose for the whole hand.
    return sum(curls) / len(curls)


def fist_pose(
    hand: Sequence[object],
    curl_threshold: float = FIST_CURL_THRESHOLD,
    world_hand: Sequence[object] | None = None,
) -> bool:
    """Whether the hand is closed into a grabbing fist.

    Deliberately ignores the index finger. A pinch *must* curl the index to
    bring its tip to the thumb, and many people also curl the middle finger, so
    averaging all four made a natural pinch cross the fist gate. The pinch then
    took the grab path and the click never fired. A real fist curls all three of
    middle, ring and pinky, so requiring those keeps the grab safe without
    vetoing a pinch.

    An incomplete hand falls back to the average, because there is not enough
    evidence to clear the fingers individually.
    """
    curls = _closure_curls(hand, world_hand)
    if not curls:
        return False
    if len(curls) < len(FINGER_CHAINS):
        return (sum(curls) / len(curls)) >= curl_threshold
    # curls[0] is the index; the other three decide.
    #
    # All three closed is a fist. A real balled hand is often reported with one
    # finger partly open — most often the pinky, which hides behind the palm —
    # so a single weak finger is tolerated *only* when the other two are
    # unambiguously closed. A pinch cannot reach that: it closes the middle but
    # leaves the ring and pinky open, so its second-strongest finger stays well
    # below `FIST_STRONG_CURL` and the click path keeps the hand.
    middle, ring, pinky = curls[1], curls[2], curls[3]

    # The *middle* finger decides, and it must be closed.
    #
    # A peace/V sign folds the ring and pinky and leaves the index and middle
    # up. The two folded fingers then outvote the one straight one, and the old
    # "second strongest of middle/ring/pinky" test read the V as a fist - which
    # started a desktop swipe every time the user held the peace sign with their
    # left hand. The log has the sequence: `left hand closed` interleaved with
    # peace-hold attempts and three `desktop.switch` calls inside two seconds.
    #
    # A balled hand always curls the middle finger (it is the most curled finger
    # in every fist), so requiring it costs nothing and a V can never pass.
    if middle < curl_threshold:
        return False
    if ring >= curl_threshold and pinky >= curl_threshold:
        return True
    # One of the two may be weak: a real fist is often reported with the pinky
    # partly open because it hides behind the palm. The middle gate above is what
    # keeps a V sign out, so this can stay tolerant - but not *so* tolerant that
    # a two-finger click (ring bent, pinky extended, index still straight) turns
    # into a fist. Live numbers:
    #
    #   relaxed fist   index 0.61, middle 0.81, ring 0.75, pinky 0.52
    #   click pose     index 0.00, middle 0.67, ring 0.77, pinky 0.02
    #
    # Both have one strong outer finger, so that alone cannot decide. A fist has
    # either the other outer finger partly closed as well, or the index curled;
    # a click has neither.
    strong = max(ring, pinky)
    weak = min(ring, pinky)
    if curl_threshold >= FIST_CURL_THRESHOLD:
        # The shared gate: strict, so a pinch with a following middle finger stays
        # a pinch and only a hand that is genuinely closed counts as a fist.
        return strong >= FIST_STRICT_CURL and (weak >= 0.30 or curls[0] >= 0.65)
    # The grab gate: live grab-shaped hands read as low as 0.32/0.08 here, so it
    # has to be tolerant, but a pinch (both outer fingers at 0.00-0.05) and a
    # two-finger click (index straight, pinky open) are still refused.
    return strong >= FIST_STRONG_CURL and (weak >= 0.10 or curls[0] >= 0.20)


def fist_centre(hand: Sequence[object]) -> Point | None:
    """Approximate middle of the closed hand, between the two knuckles."""
    if len(hand) <= HAND_PINKY_MCP:
        return None
    a = _as_point(hand[HAND_INDEX_MCP])
    b = _as_point(hand[HAND_PINKY_MCP])
    return Point((a.x + b.x) / 2.0, (a.y + b.y) / 2.0, (a.z + b.z) / 2.0)


# How far a fingertip reaches from the wrist, in palm lengths. An extended finger
# reaches about 1.9 palm lengths: the knuckle sits at 1.0 and the three phalanges
# add most of another. A folded one only reaches about 0.9-1.0, because its tip
# curls back to the knuckle it started from. Measured on a projected hand model
# (`tools/peace_probe.py`), and the gap between the two is wider than the noise.
PEACE_EXTENDED_REACH = 1.65
PEACE_FOLDED_REACH = 1.52
# The raised pair must clear the folded pair by this much as well, so a hand with
# every finger half-curled cannot land between the two thresholds and count.
PEACE_REACH_MARGIN = 0.25

# A peace sign only counts when it is *presented*: palm towards the camera and the
# hand upright.
#
# Reported: "it should only work when the P sign is displayed in the proper
# orientation in front of the user. If I just make a 2 with my fingers and put it
# anywhere, it works, like sideways, backwards, any orientation works."
#
# Correct. The pose test only looked at the *shape* of the hand, and a V shape is
# the same shape from the back, from the side and upside down. Using it as a
# switch means it has to be deliberate, so the shape is now only half the test.
#
# `PEACE_PALM_FACING_MIN` is the absolute palm-facing value: 1.0 is palm square to
# the camera, 0.0 is edge-on, and the sign flips between the two hands (opposite
# chirality), so the magnitude is what is comparable. 0.35 is about 70 degrees
# from square-on - enough that the back of the hand (which reads almost the
# negative of the palm) cannot pass, while a sign held comfortably off-centre can.
# How open the ring and pinky have to stay for a *folded* three-finger pinch -
# one where the whole hand folds onto the thumb instead of reaching out - to be
# told apart from a fist. Live fists measure 0.44-0.52 and a pinch keeps them at
# 0.00-0.11, so 0.30 sits in the empty band between the two.
FOLDED_PINCH_OUTER = 0.30

#
# Lowered 0.35 -> 0.20 (about 78 degrees from square-on): natural right-hand signs
# were logged as "edge-on" at +0.08..+0.30. The per-hand sign check is unchanged,
# so the back of the hand is still refused, as is a truly edge-on (~0) hand.
PEACE_PALM_FACING_MIN = 0.20
# How close to vertical the fingers must point, as a cosine. 0.55 is about 57
# degrees off upright, i.e. the hand may be tilted a long way, but a V sign held
# out sideways, downwards or upside down does not count.
PEACE_UPRIGHT_MIN = 0.55

# A thumb touching the raised fingers is a pinch, not a peace sign.
#
# Reported: "it confuses a lot of gestures with the peace symbol." The most
# confused pair is the three-finger pinch that drives the window switcher: thumb
# to index and middle, with the ring and pinky folded. That is the *same shape* as
# a V once the thumb is ignored - which this test used to do on purpose ("thumb
# state is ignored") - and the pinch is held for far longer than the three-second
# peace hold, so holding the switcher disarmed every other gesture.
#
# Thumb-tip distance is normalised by hand width, so 0.42 is the same gesture at
# any distance from the camera. It is measured to *either* raised fingertip
# because a real pinch brings the thumb to both, while a V sign leaves the thumb
# out to the side or across the palm, several hand widths away from those tips.
PEACE_PINCH_VETO = 0.42


def _span(a: object, b: object) -> float:
    """3D distance between two landmarks."""
    pa, pb = _as_point(a), _as_point(b)
    return ((pa.x - pb.x) ** 2 + (pa.y - pb.y) ** 2 + (pa.z - pb.z) ** 2) ** 0.5


def finger_reach(hand: Sequence[object] | None) -> list[float] | None:
    """Tip-to-wrist distance per finger, in palm lengths: index, middle, ring, pinky.

    This is a second, independent reading of "which fingers are up".

    The curl ratio divides two landmarks *inside* one finger, so one badly
    estimated fingertip moves it across half its range - and a folded finger's
    tip is hidden behind the palm, which is exactly where MediaPipe's depth guess
    is worst. A folded fingertip that reads as sitting in front of the palm looks
    *extended* to the curl test, and the whole pose is then thrown out. That is
    the reported failure: a natural V rejects, while a jammed, crossed one - which
    the estimator resolves differently - passes.

    Reach compares every fingertip with the same wrist and the same palm length,
    so one bad tip can only move its own number. Perspective shrinks all four
    fingers of a tipped hand by roughly the same factor, so the ordering survives
    an angle that defeats a ratio taken from a 0.04 m bone.

    Returns None when the landmarks are incomplete.
    """
    if hand is None:
        return None
    points = [_as_point(p) for p in hand]
    if len(points) <= HAND_PINKY_TIP:
        return None
    wrist = points[0]
    palm = _span(points[0], points[HAND_MIDDLE_MCP])
    if palm <= 1e-9:
        return None
    return [
        _span(points[tip], wrist) / palm
        for tip in (HAND_INDEX_TIP, HAND_MIDDLE_TIP, HAND_RING_TIP, HAND_PINKY_TIP)
    ]


# A fully balled fist can hide every fingertip behind the palm, and then both
# estimators may report the curled fingers as extended (curl 0). Reach is the
# independent reading that survives it: a tip folded back to the palm is about
# 0.8-1.0 palm lengths from the wrist, while an extended finger reaches 1.6-1.9.
BALLED_FIST_REACH = 1.30
# ...but a deliberate thumb-to-index pinch also brings the tips close to the
# wrist. A pinch below this distance is the click gesture, not a fist. Live
# grab-shaped hands measured 0.37-0.7; a click measures 0.06-0.24.
BALLED_FIST_MAX_PINCH = 0.30
# An open hand holds the thumb well away from the index (1.5+ hand widths); a
# fist keeps it wrapped across the fingers (0.37-0.9). This upper bound is what
# keeps an open hand - including the exaggerated test fixture - out of the
# fallback.
BALLED_FIST_MAX_THUMB = 1.0


def balled_fist(
    hand: Sequence[object] | None,
    world_hand: Sequence[object] | None = None,
) -> bool:
    """A closed hand whose fingertips are all folded back to the palm.

    Used as a *fallback* when the curl ratio cannot see a tight fist because the
    fingertips are occluded. Reach is measured from the wrist to each tip and
    normalised by palm length, so it survives the depth guess that makes a balled
    finger look extended.

    Refused on purpose:

    * an open hand - its reach is 1.6-1.9 palm lengths;
    * a V sign or a three-finger scroll - the raised fingers reach out;
    * a deliberate pinch - its thumb-to-index distance is below
      `BALLED_FIST_MAX_PINCH`, which is what keeps a click clicking.

    The 2D landmarks are used: they are always present, and the reach ratio is
    scale-invariant, so a hand further from the camera measures the same.
    """
    # A collapsed detection has every tip "close to the wrist" and would pass
    # the reach test below with all curls at 0.00.
    if not hand_is_plausible(hand):
        return False
    reach = finger_reach(hand)
    if reach is None or len(reach) < len(FINGER_CHAINS):
        return False
    if max(reach) > BALLED_FIST_REACH:
        return False
    distance = pinch_distance(hand)
    if not (BALLED_FIST_MAX_PINCH < distance <= BALLED_FIST_MAX_THUMB):
        return False
    return True


def peace_reach_text(world_hand: Sequence[object] | None) -> str:
    """The reach reading as one line for the diagnostics panel.

    "2.0 1.9 0.9 1.0" is index, middle, ring, pinky in palm lengths. A hand that
    will not toggle can be read back from the Gestures page: the raised pair
    should sit near 1.9 and the folded pair near 1.0.
    """
    reach = finger_reach(world_hand)
    if reach is None:
        return ""
    return " ".join(f"{value:.1f}" for value in reach)


def peace_orientation(
    hand: Sequence[object] | None,
    world_hand: Sequence[object] | None = None,
    handedness: str = "",
    palm_facing_min: float = PEACE_PALM_FACING_MIN,
    upright_min: float = PEACE_UPRIGHT_MIN,
) -> tuple[bool, float, float]:
    """Is this hand *presenting* a sign to the camera: palm forward, fingers up?

    Returns `(ok, palm_dot, tilt_deg)`. `palm_dot` is the signed palm-facing value
    (1.0 square at the camera for a right hand, -1.0 for a left one, 0.0 edge-on,
    nan when there are no world landmarks to measure it from); `tilt_deg` is how
    far the hand is rotated from upright in the image plane.

    Two orientations are refused, and both matter:

    * **Back of the hand towards the camera.** The palm-facing value flips sign,
      and which sign means "palm forward" depends on the hand: the two hands wind
      in opposite directions through the same landmarks. That is why the caller
      passes `handedness` - a magnitude test cannot tell the palm from the back of
      the hand, and the back of a V sign looks exactly like the front of one.
    * **Not upright.** Rotating the sign on the wrist changes the image direction
      of the wrist-to-knuckle axis, so a sign held sideways or upside down fails a
      cosine test on it.

    The shape test alone cannot tell a sign held up at the user from the same hand
    dangling sideways, seen from behind. A V made from any angle is still a V,
    which is why this exists: the switch has to be deliberate.
    """
    if hand is None:
        return False, float("nan"), float("nan")

    points = [_as_point(p) for p in hand]
    if len(points) <= max(HAND_MIDDLE_MCP, HAND_WRIST):
        return False, float("nan"), float("nan")
    wrist = points[HAND_WRIST]
    knuckle = points[HAND_MIDDLE_MCP]
    dx = knuckle.x - wrist.x
    dy = knuckle.y - wrist.y
    length = (dx * dx + dy * dy) ** 0.5
    if length <= 1e-9:
        return False, float("nan"), float("nan")
    # Image y grows downwards, so "up" is -dy.
    up = -dy / length
    tilt_deg = degrees(acos(max(-1.0, min(1.0, up))))

    palm_dot = palm_camera_dot(world_hand) if world_hand is not None else float("nan")
    # "Palm towards the camera" has opposite signs on the two hands, and the label
    # is what tells us which hand this is. This was briefly changed to a magnitude
    # test after a +0.99 reading was refused; the next live session settled it:
    # a *palm-forward left hand* reads -0.89, while the back of that same hand
    # reads positive. Keep the per-hand sign.
    label = handedness.strip().lower()
    if label.startswith("right"):
        facing = palm_dot
    elif label.startswith("left"):
        facing = -palm_dot
    else:
        facing = abs(palm_dot)
    palm_ok = isnan(palm_dot) or facing >= palm_facing_min
    return bool(palm_ok and up >= upright_min), palm_dot, tilt_deg


def peace_sign_pose(
    hand: Sequence[object] | None,
    world_hand: Sequence[object] | None = None,
    max_raised_curl: float = 0.55,
    min_folded_curl: float = 0.40,
    min_separation: float = 0.20,
    require_orientation: bool = True,
    handedness: str = "",
    pinch_veto: float = PEACE_PINCH_VETO,
) -> bool:
    """Index and middle fingers raised, ring and pinky curled: peace / V sign.

    Used as the gesture-pause toggle. The thumb may be extended or tucked, but it
    must not be *touching* the raised fingers: a thumb-to-fingertip pinch is the
    same finger shape as a V and is vetoed here (see `PEACE_PINCH_VETO`). The pose
    is hand-agnostic: the caller decides which hand to read.

    Reported: *"the peace sign doesn't register... it only works when I lift my
    right hand and cross my fingers."*  Two things were wrong, and this fixes
    the shape half of it:

    * The raised side demanded an almost straight index and middle (curl < 0.42).
      A real V sign is two fingers held up *relaxed*, which sits nearer 0.5, so
      the pose only registered when the fingers were jammed into a rigid, crossed
      shape.  `max_raised_curl` is now 0.55.
    * It is the **difference** between the two halves of the hand that says
      "V sign", not the absolute numbers.  A flat open hand and a balled fist
      both have all four fingers reading alike, so the new `min_separation` check
      (outer fingers at least 0.20 more curled than the raised pair) rejects both
      without needing tight absolute thresholds, which is what lets the absolute
      ones stay loose enough for a natural hand.

    Still rejected on purpose: a third finger up (index+middle+ring), which is a
    common slip near a V, and any hand the detector can only see half of.

    A peace sign is *two fingers up and two fingers down*; that is the whole
    definition. Reported twice: *"it only works when I lift the right hand and
    cross my fingers"*. The bare, spread V is easy for a person and hard for a
    landmark estimator, and this function used to have exactly one way to decide
    it, the curl ratio above. Crossing the fingers changes what the estimator
    resolves, which is why the unnatural pose was the one that registered.

    So the pose is now accepted if **either** reading says "two up, two down":

    * `finger_curls()` - the tip-to-knuckle span against the knuckle bone.
    * `finger_reach()` - every tip against the *same* wrist and palm length, which
      no single fingertip can swing on its own.

    Both reject the same non-V shapes (open hand, fist, three fingers up), so
    accepting either widens the pose without loosening the guards. Reach is only
    trusted from metric world landmarks: in the image projection a hand tipped
    towards the camera foreshortens all four fingers and the numbers stop meaning
    anything, while the curl reading still copes there.
    """
    if hand is None and world_hand is None:
        return False

    # A pinched thumb is not a spread V. Checked first because it is the cheapest
    # and the most decisive: the pinch and the peace sign share their finger
    # shape, and the pinch is the one that is held for a long time.
    if hand is not None and pinch_veto > 0:
        thumb_to_index = pinch_distance(hand)
        thumb_to_middle = middle_pinch_distance(hand)
        if min(thumb_to_index, thumb_to_middle) < pinch_veto:
            return False

    curls = (
        _closure_curls(hand, world_hand)
        if hand is not None
        else finger_curls_3d(world_hand)
    )
    curl_ok = False
    if len(curls) == len(FINGER_CHAINS):
        index_up = curls[0] <= max_raised_curl
        middle_up = curls[1] <= max_raised_curl
        # Outer fingers folded; tolerate one reading low, since the ring finger
        # often half-follows the middle finger and the pinky hides behind the
        # palm. The floor keeps a genuine third finger up (index + middle + ring)
        # from counting as a V.
        #
        # 0.18 → 0.12 of slack: at 0.18 the floor (0.22) let a ring or pinky that
        # was still most of the way open count as folded, and an open hand read
        # as a V. The pinch veto above is the main guard; this narrows the band a
        # genuinely relaxed V still needs.
        outer_floor = min_folded_curl - 0.12
        both_relaxed = min(curls[2], curls[3]) >= outer_floor
        outer_avg = (curls[2] + curls[3]) / 2.0
        raised_avg = (curls[0] + curls[1]) / 2.0
        curl_ok = bool(
            index_up
            and middle_up
            and both_relaxed
            and outer_avg >= min_folded_curl
            and (outer_avg - raised_avg) >= min_separation
        )

    reach = finger_reach(world_hand) if world_hand is not None else None
    reach_ok = bool(
        reach is not None
        and reach[0] >= PEACE_EXTENDED_REACH
        and reach[1] >= PEACE_EXTENDED_REACH
        and reach[2] <= PEACE_FOLDED_REACH
        and reach[3] <= PEACE_FOLDED_REACH
        and (min(reach[0], reach[1]) - max(reach[2], reach[3])) >= PEACE_REACH_MARGIN
    )

    shape_ok = bool(curl_ok or reach_ok)
    if not shape_ok or not require_orientation:
        return shape_ok
    return peace_orientation(hand, world_hand, handedness=handedness)[0]


def mouth_offsets(
    hand: Sequence[object] | None,
    face: Sequence[object] | None,
) -> tuple[float, float, float, float] | None:
    """How far the fist is from the mouth, to its side, how deep it sits, and
    how far above/below the mouth it is.

    Returns `(distance, lateral, depth, vertical)`, or None when the hand or the
    face cannot be measured. All four are in face widths.

    * `lateral` is the absolute horizontal offset: which side of the face the
      mouth is on does not matter, only how far out the hand is.
    * `depth` is *signed*, and negative means the fist is nearer the camera than
      the mouth, i.e. in front of it. MediaPipe's landmark z grows away from the
      camera, so a fist talking into its own palm reads negative while a fist
      resting against the cheek reads about zero.
    * `vertical` is the absolute vertical offset. A fist resting on the chin is
      *below* the mouth by about half a face width; a fist cupped at the mouth is
      only a little below it. That is what tells the two apart when the signed
      depth is too small to use - see `mouth_close_vertical`.

    `detect_fist` decides `at_mouth` on exactly these numbers, and the service
    prints them while a fist is near the face, so the threshold can be set from
    the user's own holds instead of from a guess.
    """
    if hand is None or face is None:
        return None
    width = face_width(face)
    if width < 1e-6:
        return None
    centre = mouth_centre(face)
    fist = fist_centre(hand)
    if centre is None or fist is None:
        return None
    dx = fist.x - centre.x
    dy = fist.y - centre.y
    # z is noisy on a single webcam, so it is weighted lightly for the radial
    # distance but kept at full scale for the sign-and-depth test, which only
    # needs to know which side of the mouth plane the hand is on.
    dz = fist.z - centre.z
    distance = ((dx * dx + dy * dy + (dz * 0.35) ** 2) ** 0.5) / width
    return (distance, abs(dx) / width, dz / width, abs(dy) / width)


def detect_fist(
    hand: Sequence[object] | None,
    face: Sequence[object] | None,
    curl_threshold: float = FIST_CURL_THRESHOLD,
    # 0.95 -> 1.05. Reported: "should detect even if it is 2 cm away". The
    # committed cups measured 0.47-0.76; the refused ones 0.75-0.99, so the
    # entry band has to reach past a face width.
    mouth_max_distance: float = 1.05,
    # How far to the *side* of the mouth a cup may be, in face widths.
    #
    # A fist resting against the cheek is the same distance from the mouth in
    # every other respect - same height, same depth, same closed shape - and only
    # its sideways offset gives it away, so a radial-only limit of 0.95 cannot
    # tell the two apart. That is why dictation started "when I keep my fist next
    # to my cheek".
    #
    # Set from live measurements, not from anatomy. With the service printing
    # `fist near face: distance=… lateral=…` every second, one session produced
    # these holds (distance ≈ lateral, so the offset was almost entirely
    # sideways):
    #
    #   touching the lips        0.02 - 0.39   -> dictation
    #   "a centimetre away"      0.55 - 0.70   -> wanted, refused by 0.55
    #   resting on the cheek     0.78 - 0.92   -> must stay silent
    #
    # The first two attempts were both wrong for the same reason - they were
    # guessed. 0.42 refused the real gesture; 0.55 refused the hand as soon as
    # it was *near* the lips rather than on them, because pulling the fist back
    # swings the knuckle midpoint sideways. 0.72 accepts every hold the user
    # calls "next to the mouth" and still refuses every hold they call "on the
    # cheek".
    # 0.72 -> 1.05. Reported: "in any direction (right, centre or left)". The
    # fists the user actually holds measure lateral 0.42-0.98; 0.72 refused
    # every hold that was not dead centre.
    mouth_max_lateral: float = 1.05,
    # A fist *this* close to the mouth is at the mouth even when its signed depth
    # is small.
    #
    # Reported again and again as "dictation does not work": the hand is visibly
    # cupped at the lips and nothing happens. The live log explains it - two real
    # holds measured
    #
    #   distance=0.42 lateral=0.31 depth=-0.13   (a few centimetres out)
    #   distance=0.28 lateral=0.02 depth=-0.03   (at the lips)
    #
    # and both were refused by the 0.15 depth gate by 0.02 and 0.12. Depth is a
    # poor entry test at contact range: when the fist is against the mouth its
    # knuckles are almost in the face plane by definition, so the *closer* the
    # hand gets, the more surely it fails a test meant to prove it is in front.
    # The depth gate still does its job at the distances where it matters (the
    # 0.8-0.9 face-width cheek rest the user complained about reads depth ~0.0
    # and stays out).
    #
    # Proximity alone is not enough: a hand resting on the chin is also close.
    # `vertical` is what separates them. A cupped fist sits within about a third
    # of a face width of mouth height; a chin rest is half a face width lower.
    # The cup is accepted by proximity only when it is centred on the mouth in
    # both the sideways and vertical axes.
    mouth_close_distance: float = 1.0,
    mouth_close_lateral: float = 0.72,
    mouth_close_vertical: float = 0.47,
    # The same limit above the mouth, where there is no chin to rest on.
    mouth_close_above: float = 0.55,
    # How far in front of the mouth plane the fist has to be, in face widths.
    #
    # The lateral limit still accepted a hold where the hand was turned sideways
    # against the cheek: the knuckle midpoint sits only ~0.4 face widths to the
    # side, so it passed 0.72 while reading as "against the face" rather than
    # "talking into the palm". The distinguishing coordinate is depth. A hand
    # held out to dictate sits 0.2-0.5 face widths nearer the camera than the
    # mouth; a hand resting on the cheek sits at the same depth as the face
    # (~0.0) or slightly behind it. Requiring `depth <= -0.15` accepts the former
    # with a margin wider than a jittering landmark, and refuses the latter
    # without needing the hand to leave the mouth's neighbourhood.
    #
    # Raised from 0.10: reported as "I don't have to hug my lips to get the
    # dictation going". 0.10 let the fist start dictation only when it was
    # almost touching, so the comfortable hold the user actually makes - a few
    # centimetres out - fell short. 0.15 still sits well inside the measured
    # 0.2-0.5 in-front range, so a real dictation hold passes, while a hand
    # pressed against the lips (depth ~0) is still refused.
    # 0.15 -> 0.05. Reported: "I shouldn't have to touch the mouth". Live
    # holds at the moment dictation was wanted measured depth -0.02 to -0.11,
    # so the 0.15 depth gate refused them before the distance ever mattered.
    front_min_depth: float = 0.02,
    # Depth needed to *keep* a cup that is already running, in face widths.
    #
    # Reported: "once I start dictating and then I move slightly forward in my
    # chair, it just stops dictating and then it does not recognize it anymore."
    # Leaning forward moves the mouth towards the camera as well as the hand, so
    # the signed depth shrinks towards the entry threshold; live readings during
    # a held cup sat at -0.14 and -0.15, exactly straddling the 0.15 gate. A
    # single frame on the wrong side ended the hold, and re-starting it needed
    # both the 450 ms cup hold and another comfortable margin.
    #
    # A cup is judged more loosely once it exists. Exit is at half the entry
    # depth, which a real hold keeps (measured -0.14 to -0.21) while a hand
    # resting on the cheek (depth ~0) still falls outside it and releases.
    mouth_exit_depth: float = 0.01,
    # Curl needed to *keep* a cup that is already running.
    #
    # Reported: "Currently if I move even a little bit the dictation just stops."
    # The live log showed the cup still true around each stop, but interleaved
    # `pinch, not scroll: ... curls=[0.00 0.53 0.20 0.00]` frames - a hand held
    # in front of the face relaxes between words, and the shared 0.65 gate is a
    # *start* gate. Entering still needs a real fist; staying only needs a hand
    # that has not opened. `GRAB_HOLD_CURL` is the same idea for drags.
    mouth_hold_curl: float = 0.30,
    # Lateral offset allowed to *keep* a running cup, in face widths.
    #
    # The entry limit (0.72) is what separates a cup from a fist resting on the
    # cheek. A running cup drifts while the user speaks, and the depth gate still
    # refuses a cheek hold (depth ~0), so the sideways limit can be looser once
    # the cup exists without letting a resting hand in.
    mouth_hold_lateral: float = 1.25,
    front_min_distance: float = 1.15,
    max_front_distance: float = 3.5,
    # Far edge of the "still in front" band once a grab is already held. A drag
    # pushes the hand well away from the face; this only has to be beyond any
    # real reach.
    held_max_front_distance: float = 8.0,
    min_face_width: float = 0.04,
    pinching: bool = False,
    scrolling: bool = False,
    world_hand: Sequence[object] | None = None,
    held: bool = False,
    # True while a cup has already started (the machine's mouth hold exists).
    mouth_active: bool = False,
    # Frame height / width, for the plausibility check on the reach fallback.
    frame_aspect: float = 1.0,
) -> FistReading:
    """Classify a closed hand as "cupped at the mouth" or "fist held in front".

    A cup and a fist are the same shape to this detector; what separates them is
    where the hand is relative to the mouth. The two distance bands deliberately
    do not touch, leaving a neutral gap the user must move through, so a hand
    drifting mid-way cannot flicker between the two actions.

    `pinching` and `scrolling` short-circuit the whole thing: both gestures curl
    fingers, so without this a pinching or scrolling hand was reported as a fist
    and the grab fired instead of the click or the scroll. A hand doing either is
    controlling the pointer, never grabbing.
    """

    if hand is None:
        return FistReading(False, 0.0, False, False, float("inf"), False, face is not None, "no hand")
    if face is None:
        # While a window is already held, a missing face must not end the drag.
        #
        # The face is only needed to measure how far the hand is from the mouth,
        # and a hand that is dragging is by definition not returning to it. The
        # hand sweeping across the screen in front of the camera is exactly when
        # MediaPipe is most likely to lose the face - and the old answer of
        # "no face means not in front" ended the grab after its grace window.
        # That is the same occlusion that used to stop the cursor, seen through
        # the grab path. Without a face there is also no chin to rest on.
        if held and (
            fist_pose(hand, min(curl_threshold, GRAB_HOLD_CURL), world_hand=world_hand)
            or balled_fist(hand, world_hand)
        ):
            return FistReading(True, 0.0, False, True, float("inf"), True, False, "holding, no face")
        return FistReading(False, 0.0, False, False, float("inf"), True, False, "no face")

    width = face_width(face)
    if width < min_face_width:
        if held and (
            fist_pose(hand, min(curl_threshold, GRAB_HOLD_CURL), world_hand=world_hand)
            or balled_fist(hand, world_hand)
        ):
            return FistReading(True, 0.0, False, True, float("inf"), True, False, "holding, face too small")
        return FistReading(False, 0.0, False, False, float("inf"), True, False, "face too small")

    centre = mouth_centre(face)
    if centre is None:
        return FistReading(False, 0.0, False, False, float("inf"), True, True, "face landmarks incomplete")

    fist = fist_centre(hand)
    if fist is None:
        return FistReading(False, 0.0, False, False, float("inf"), False, True, "hand landmarks incomplete")

    curl = finger_curl(hand, world_hand)
    offsets = mouth_offsets(hand, face)
    if offsets is None:
        return FistReading(False, 0.0, False, False, float("inf"), False, True, "hand landmarks incomplete")
    distance, lateral, depth, vertical = offsets

    # Use the same three-finger rule as the pinch gate. Averaging the index in
    # made a loose cup (or a pinch with a partly extended index) fall short of
    # the threshold even though the hand was clearly closed. "Fist" must mean
    # one thing everywhere or a shape can be a grab in one path and a click in
    # the other.
    # A grab that already exists is judged more loosely, so a fist that relaxes a
    # little mid-drag keeps the window instead of dropping it and forcing the user
    # to squeeze again. `held` is the caller's own `machine.grab_active`.
    #
    # A cup that already exists is the same idea, with its own looser bar: a hand
    # held in front of the face relaxes between words, and one frame of `curled`
    # going false used to end the dictation. The *entry* still needs the full
    # gate; staying only needs a hand that has not opened. See `mouth_hold_curl`.
    if held:
        threshold = min(curl_threshold, GRAB_HOLD_CURL)
    elif mouth_active:
        threshold = min(curl_threshold, mouth_hold_curl)
    else:
        threshold = curl_threshold
    curled = fist_pose(hand, threshold, world_hand=world_hand)
    if (
        not curled
        and not pinching
        and not scrolling
        and (curl_threshold < FIST_CURL_THRESHOLD or mouth_active)
        and balled_fist(hand, world_hand)
        and hand_is_plausible(hand, face, frame_aspect)
    ):
        # The curl reading missed a tight, occluded fist. Reach still sees it.
        # Only the lenient grab and cup-hold paths use this fallback; the shared
        # strict gate still refuses a resting hand.
        curled = True
    # 0.75 -> 0.95 face widths.
    #
    # Reported: "when I bring my right fist next to my mouth it should turn on
    # dictation", but nothing happened. 0.75 is the distance from the mouth to
    # a fist pressed against it; a fist held *next to* it - the natural way to
    # hold a dictation pose - measures 0.85-0.95 and landed in the dead zone
    # between this band and `front_min_distance` (1.15), so the hand was neither
    # a cup nor a grab. The two bands still do not touch: the gap is now
    # 0.95-1.15, which is narrow but sufficient, and dictation's own hold is what
    # keeps a hand drifting through it from flickering.
    # Depth is judged with hysteresis. A cup that is already running only has to
    # stay on the near side of `mouth_exit_depth`; a cup that is starting still
    # has to reach `front_min_depth`. Without the split, a small lean forward
    # shrank the measured depth under the entry threshold for one frame and the
    # dictation stopped mid-sentence - see `mouth_exit_depth`.
    depth_min = mouth_exit_depth if mouth_active else front_min_depth
    # The sideways limit is loosened for a running cup for the same reason as the
    # curl: the hand drifts as the user speaks, and a single frame just outside
    # 0.72 ended dictation. A cheek hold is still refused by the depth gate, so
    # widening this cannot let a resting hand start a cup - only keep one.
    lateral_max = mouth_hold_lateral if mouth_active else mouth_max_lateral
    # Contact-range cup: proximity plus a centred hold, independent of depth.
    # See `mouth_close_distance`.
    touching = (
        distance <= mouth_close_distance
        and lateral <= mouth_close_lateral
        and (
            vertical <= mouth_close_vertical
            or (fist.y < centre.y and vertical <= mouth_close_above)
        )
    )
    at_mouth = (
        curled
        and lateral <= lateral_max
        and (
            (distance <= mouth_max_distance and depth <= -depth_min)
            or touching
        )
    )

    # A hand at the mouth is dictation, even if the same closed fingers also
    # look like a pinch or a scroll pose to the pointer detector.
    #
    # Reported: "dictation gets confused with all the other gestures." A fist
    # resting against the mouth curls the thumb toward the index, so
    # `detect_pointer` often calls it a pinch on the same frames. This function
    # used to return "pinching" before it ever measured the mouth distance, and
    # the machine then took the pointer path instead of dictation. The mouth is
    # the stronger, unambiguous signal: once the hand is close enough to the
    # mouth, it owns the frame.
    if at_mouth:
        return FistReading(True, curl, True, False, distance, True, True, "cupped at mouth")

    if pinching or scrolling:
        # Still report the hand and face as visible so the machine keeps tracking,
        # but neither grab nor dictation can trigger while the fingers are busy.
        return FistReading(
            False,
            0.0,
            False,
            False,
            float("inf"),
            hand is not None,
            face is not None,
            "scrolling" if scrolling else "pinching",
        )

    # A grab that is already held stays held.
    #
    # Reported: "moving windows with the right fist works but it is not
    # continuous." Dragging a window sweeps the hand across the body, and the
    # distance from the mouth grows with it: past `max_front_distance` the fist
    # stopped reading as "in front", the grab released after its grace window,
    # the window stopped following, and the user had to raise the fist again.
    # Once the grab exists, the far edge of the pickup band is not information
    # any more - the only thing worth releasing on is the hand opening or moving
    # back to the mouth - so the band is lifted for as long as it is held.
    far = max(max_front_distance, held_max_front_distance) if held else max_front_distance
    in_front = curled and front_min_distance <= distance <= far

    if not curled:
        reason = "hand open"
    elif at_mouth:
        reason = "cupped at mouth"
    elif in_front:
        reason = "fist in front"
    elif distance < front_min_distance:
        reason = "between mouth and front"
    else:
        reason = "fist too far"

    return FistReading(curled, curl, at_mouth, in_front, distance, True, True, reason)


# How far the left hand must be from the mouth, in face widths, before it counts
# as "held out in front" rather than resting against the face.
#
# Requested: "ensure that it can differentiate between me keeping a fist in front
# of me and me say rest my fist on my chin. I need it to only switch desktops or
# windows if I keep my fist in front of me."
#
# A fist resting on the chin sits about 0.6-0.9 face widths from the mouth; the
# right hand's grab-to-dictation band already treats 1.15 as the start of "in
# front", and a hand held out to the side - where a swipe starts - is two or more
# face widths away. There is deliberately *no upper* bound: the earlier failure
# was a 1.15..3.5 band that rejected a fist held out wide, so distance may only
# ever exclude the hand resting against the face.
#
# Raised 1.10 → 1.35, then back to 1.15: 1.35 was too strict and blocked a
# hand held out to the side for a swipe (which reads ~1.2–1.4 face widths).
# 1.15 is enough to exclude a resting chin-fist (0.6–0.9) while letting a
# genuine held-out swipe through.
LEFT_HAND_MIN_MOUTH_DISTANCE = 1.15

# The same bound once a gesture is already under way.
#
# Measured on hardware: a genuine pinch in front of the chest read 1.08 face
# widths on one frame and 2.07 on the next - right at the entry gate - so a single
# threshold kept closing the switcher the user was still holding. Entering needs
# `LEFT_HAND_MIN_MOUTH_DISTANCE`; staying only needs this.
# Raised from 0.85 → 1.00, then to 0.90: hold threshold just needs to exclude
# the chin-resting position; a swipe in progress can drift slightly toward body.
LEFT_HAND_HOLD_MOUTH_DISTANCE = 0.90


def hand_mouth_distance(
    hand: Sequence[object] | None,
    face: Sequence[object] | None,
    min_face_width: float = 0.04,
) -> float:
    """Hand centre to mouth centre, in face widths; `inf` when unmeasurable.

    Uses the middle of the closed hand (`fist_centre`) rather than a fingertip:
    the same measurement then works for a fist and for the three-finger pinch,
    and it is not thrown off by the fingers moving into the pinch.
    """
    if hand is None or face is None:
        return float("inf")
    width = face_width(face)
    if width < min_face_width:
        return float("inf")
    mouth = mouth_centre(face)
    centre = fist_centre(hand)
    if mouth is None or centre is None:
        return float("inf")
    dx = centre.x - mouth.x
    dy = centre.y - mouth.y
    # z is noisy on a single webcam; the same light weighting as the grab band.
    dz = (centre.z - mouth.z) * 0.35
    return ((dx * dx + dy * dy + dz * dz) ** 0.5) / width


def left_hand_in_front(
    hand: Sequence[object] | None,
    face: Sequence[object] | None,
    min_distance: float = LEFT_HAND_MIN_MOUTH_DISTANCE,
    min_face_width: float = 0.04,
) -> bool:
    """Whether the left hand is held out in front, not resting against the face.

    A fist on the chin is a normal way to sit and must not move desktops, and a
    pinched hand at the mouth must not open the window switcher. Anything that
    cannot be measured - no face, or a face too far away to be sure of the scale -
    is treated as *in front*: refusing there would kill the gesture whenever the
    face tracker dropped a frame, and without a face there is no chin to rest on.
    """
    distance = hand_mouth_distance(hand, face, min_face_width)
    if distance == float("inf"):
        return True
    return distance >= min_distance


def left_fist_closed(
    hand: Sequence[object] | None,
    curl_threshold: float = FIST_CURL_THRESHOLD,
    world_hand: Sequence[object] | None = None,
    face: Sequence[object] | None = None,
    min_mouth_distance: float = LEFT_HAND_MIN_MOUTH_DISTANCE,
) -> bool:
    """Whether the *left* hand is closed and held out for the swipe.

    The left hand does no pointing, no pinching and no grabbing, so the band
    arithmetic that separates a grab from dictation is not applicable here: it
    *required* the fist to sit between 1.15 and 3.5 face widths from the mouth,
    and a hand held out to the side - which is where a swipe starts - falls
    outside that band and was never recognised. Reported as "changing between
    desktops when I am looking at the laptop does not work", with no `Desktop
    switch` line in the log at all: the gesture never fired.

    What distance *is* good for is excluding a fist resting on the chin, which is
    not a gesture at all. So there is a lower bound and no upper one: see
    `left_hand_in_front`.
    """
    if hand is None:
        return False
    if fist_centre(hand) is None:
        return False
    if not fist_pose(hand, curl_threshold, world_hand=world_hand):
        return False
    return left_hand_in_front(hand, face, min_mouth_distance)


def landmark_payload(points: Sequence[object] | None) -> list[list[float]]:
    """Compact [x, y] pairs for the UI preview."""
    if not points:
        return []
    payload: list[list[float]] = []
    for value in points:
        point = _as_point(value)
        payload.append([round(point.x, 4), round(point.y, 4)])
    return payload


# ---------------------------------------------------------------------------
# Pointer: where the hand is, and whether it is pinching
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PointerReading:
    """Hand position as a cursor, plus pinch state."""

    x: float
    y: float
    """Cursor position in [0, 1], origin top-left, already mirrored for the user."""

    pinch: bool
    """True while the thumb and index finger are close enough to count as a pinch."""

    pinch_distance: float
    """Thumb-tip to index-tip distance, in hand-widths (size independent)."""

    hand_visible: bool
    confidence: float
    reason: str

    scrolling: bool = False
    """True while thumb + index + middle are pinched: the wheel gesture."""


def hand_width(hand: Sequence[object]) -> float:
    """Span between the index and pinky knuckles: a stable size reference."""
    if len(hand) <= HAND_PINKY_MCP:
        return 0.0
    a = _as_point(hand[HAND_INDEX_MCP])
    b = _as_point(hand[HAND_PINKY_MCP])
    return ((a.x - b.x) ** 2 + (a.y - b.y) ** 2) ** 0.5


def _tip_distance(hand: Sequence[object], a_index: int, b_index: int) -> float:
    """Distance between two landmarks, in hand-widths (size independent)."""
    if len(hand) <= max(a_index, b_index, HAND_PINKY_MCP):
        return float("inf")
    index = _as_point(hand[HAND_INDEX_MCP])
    pinky = _as_point(hand[HAND_PINKY_MCP])
    width = ((index.x - pinky.x) ** 2 + (index.y - pinky.y) ** 2) ** 0.5
    if width <= 1e-6:
        return float("inf")
    a = _as_point(hand[a_index])
    b = _as_point(hand[b_index])
    return (((a.x - b.x) ** 2 + (a.y - b.y) ** 2) ** 0.5) / width


def pinch_distance(hand: Sequence[object]) -> float:
    """Thumb-tip to index-tip distance, normalised by hand width.

    Normalising means the same pinch gesture works close to the camera or far
    from it, and the threshold does not need recalibrating per user distance.
    """
    return _tip_distance(hand, HAND_THUMB_TIP, HAND_INDEX_TIP)


def middle_pinch_distance(hand: Sequence[object]) -> float:
    """Thumb-tip to middle-tip distance, in hand-widths.

    The three-finger scroll is thumb + index + middle, so whether the middle
    finger has joined the pinch is what separates scrolling from a two-finger
    click.
    """
    return _tip_distance(hand, HAND_THUMB_TIP, HAND_MIDDLE_TIP)


def pinch_readout(
    hand: Sequence[object] | None,
    world_hand: Sequence[object] | None = None,
) -> str:
    """The numbers that decide scroll-versus-click, formatted for the log.

    Both gestures start with the thumb at the index tip, so when a scroll is
    reported as a click there is nothing in the outcome to say which gate refused
    it. These are the gates: the two tip distances, and the four finger curls.
    """
    if hand is None:
        return "no hand"
    curls = _closure_curls(hand, world_hand)
    shown = " ".join(f"{c:.2f}" for c in curls) if curls else "?"
    index = pinch_distance(hand)
    middle = middle_pinch_distance(hand)
    return (
        f"index={index:.2f} middle={middle:.2f} gap={middle - index:+.2f} "
        f"curls=[{shown}]"
    )


def three_finger_pinch(
    hand: Sequence[object] | None,
    pinch_on: float = 0.50,
    world_hand: Sequence[object] | None = None,
    open_curl: float = 0.75,
    middle_margin: float = 0.30,
    reach_middle_slack: float = 0.12,
    middle_pinch_slack: float = 0.20,
    max_index_curl: float = 0.50,
) -> bool:
    """Thumb + index + middle pinched, with ring and pinky left open.

    This is the scroll gesture. Requiring the ring and pinky to stay open is
    what keeps it distinct from a fist: in a fist those two are curled too, and
    the thumb naturally rests beside the curled index, so distance alone would
    call a closed hand a pinch.

    The middle tip must be *near the thumb*, not merely within a loose absolute
    distance. A normal two-finger click brings the index to the thumb while the
    extended middle stays a little further away; with an absolute gate of
    `pinch_on + middle_margin` that two-finger click was read as a scroll, and
    live data showed the resulting `scrolling` state (and its cursor freeze)
    sticking for seconds. Comparing the two distances is scale-free and matches
    the gesture: in a real three-finger pinch both tips meet the thumb.

    The gap allowance was widened from 0.20 to 0.30 for detection accuracy: on
    hardware the middle tip drifts a few hundredths off the thumb depending on
    hand size and angle, and real scrolls were being refused (reported as "not
    smooth"/"doesn't scroll"). The straight-index rules below still separate a
    real scroll from the two-finger click, so the wider gap does not readmit it.

    A *reaching* scroll gets one further concession (`reach_middle_slack`): when
    the index is clearly straight (a deliberate scroll reach) the middle may sit
    a little farther still, because a hand sweeping sideways naturally lets the
    middle lag the thumb by a fraction. The relaxed-fist cup never reaches with
    the index, so this cannot turn a fist into a wheel.

    The outer fingers stay open (`open_curl`), looser than the fist gate because
    people naturally keep them partly bent. A balled fist still exceeds it on
    both fingers, so it cannot become a scroll.

    The index itself must stay fairly straight (`max_index_curl`). A scroll
    *reaches*: the tip travels out to the thumb while the finger stays extended.
    A fist folds the same finger in, and live data from this user showed the two
    poses are otherwise identical — a held fist reported index curls of 0.57-0.74
    with ispan 0.45-0.58, while their scroll pose reported 0.00-0.12 with ispan
    near 1.0. Without this gate the fist was a wheel on every frame, so the grab
    branch below never ran and the window could not be picked up at all.

    There are two ways to make this pinch and both have to work. The hand that
    drives the cursor *reaches* out with the index; the other hand has no cursor
    to move, so it folds down and puts all three tips together. That folded pose
    has an index curl near 1.0 and was rejected by the straight-index rule alone,
    which is the report: "the right hand 3 pinch gesture does not work, it clicks
    instead" — the pose fell through to the thumb-index pinch below and pressed
    the button. The ring and pinky are what separate the two hands' versions of
    the gesture from a fist: in a folded pinch they stay open (`FOLDED_PINCH_OUTER`)
    where a fist, however relaxed, cannot keep them open. The index curl is only
    required to be low when the outer fingers are ambiguous.
    """
    if hand is None:
        return False
    index = pinch_distance(hand)
    middle = middle_pinch_distance(hand)
    # The middle finger naturally sits a fraction farther from the thumb than
    # the index in a real three-finger scroll (live log: index=0.28..0.43,
    # middle=0.52..0.68, gap=+0.16..+0.27), while a two-finger click keeps the
    # middle extended (middle=1.02..2.03, gap=+0.67..+1.57).
    if index > pinch_on or middle > pinch_on + middle_pinch_slack:
        return False

    curls = _closure_curls(hand, world_hand)
    if len(curls) < len(FINGER_CHAINS):
        return False

    # The middle tip has to be near the thumb, with extra slack either when the
    # index is clearly reaching OR when the outer fingers are clearly open (a
    # folded three-finger pinch, where live readings sit at index=0.02..0.16,
    # middle=0.36..0.47, gap=+0.31..+0.37, outer=0.00..0.25).
    outer_preview = max(curls[2], curls[3])
    slack = (
        reach_middle_slack
        if curls[0] < max_index_curl * 0.6 or outer_preview <= FOLDED_PINCH_OUTER
        else 0.0
    )
    if middle > index + middle_margin + slack:
        return False
    # A folded index means the hand is closed, not reaching.
    # A reaching index stays nearly straight; a fist folds it well past halfway.
    #
    # Measured on the fixtures: a real three-finger scroll sits at about 0.14 and
    # a closed fist at about 0.94. The old gate of 0.50 left a wide band in the
    # middle where a *relaxed* fist - the shape a hand actually holds while
    # waiting to grab - was still accepted as a scroll, which is the "detects
    # fist in front as a pinch or scroll sometimes" report. Lowering it to 0.40
    # keeps every real scroll (they do not fold the index at all) while cutting
    # the fist band roughly in half.
    # curls[2] is the ring, curls[3] the pinky.
    #
    # A cupped fist and a scroll reach nearly the same ring/pinky curl, so the
    # `open_curl` band alone lets a fist through as a wheel — and a fist *in
    # motion* looks like a sweep, which is why cupping while moving scrolled the
    # page instead of grabbing. The remaining difference is how folded the index
    # is: a scroll reaches out with it, a cup folds it in. Requiring a clearly
    # straighter index when the outer fingers are only partly open keeps real
    # scrolls working while a moving cup stops being a wheel.
    outer = max(curls[2], curls[3])
    if outer >= open_curl:
        return False
    # Clearly open ring and pinky: the hand is making the gesture, whatever it
    # does with the index. This is the folded variant above.
    folded = outer <= FOLDED_PINCH_OUTER
    if curls[0] >= 0.40 and not folded:
        return False
    if outer >= open_curl * 0.75 and curls[0] >= max_index_curl * 0.8:
        # Partly-open ring/pinky plus a folded index is the cup, not a reach.
        return False
    # A folded index is decisive on its own, whatever the outer fingers are doing.
    #
    # Reported: "It detects fist in front as a pinch or scroll sometimes."
    #
    # The band above only rejected the cup when the ring or pinky was *partly*
    # open (outer >= 0.75 * open_curl). A relaxed fist often sits just under
    # that - the outer fingers still bent, the index folded to about 0.45 - and
    # slipped through both gates, so a held fist read as a wheel and a moving one
    # scrolled. The scroll gesture reaches out with the index; a fist cannot.
    # Making the index test unconditional closes the gap without touching a
    # genuine three-finger pinch, which never folds it.
    if curls[0] >= max_index_curl * 0.8 and not folded:
        return False
    return True


def left_pinch_metrics(
    hand: Sequence[object] | None,
    world_hand: Sequence[object] | None = None,
) -> tuple[float, float, float] | None:
    """The three numbers the left-hand window-switcher pinch is judged on.

    Returned separately from the decision so the service can smooth them over
    time. On hardware the raw values are not steady enough to threshold: the
    thumb tip moves by most of a hand width between frames when the hand rolls,
    so the gate crossed in and out every 40-80 ms and the switcher never saw the
    two pinched frames it needs. This is the measurement; `PinchLatch` is the
    decision.

    `(index, middle, outer)` are the tip-to-thumb distances in hand widths and
    the larger of the ring and pinky curls. `None` when the hand is missing or
    lacks the landmarks to judge at all.
    """
    if hand is None or len(hand) <= HAND_PINKY_TIP:
        return None
    curls = _closure_curls(hand, world_hand)
    if len(curls) < len(FINGER_CHAINS):
        return None
    return pinch_distance(hand), middle_pinch_distance(hand), max(curls[2], curls[3])


def left_three_finger_pinch(
    hand: Sequence[object] | None,
    pinch_on: float = 0.55,
    world_hand: Sequence[object] | None = None,
    open_curl: float = 0.85,
) -> bool:
    """Thumb + index + middle pinched on the hand that has no cursor.

    The same three fingertips as `three_finger_pinch`, with two deliberate
    differences, because this is a *pinch* rather than the right hand's
    *reach*:

    * **A folded index is allowed.** The scroll gate requires the index to stay
      nearly straight (`curl < 0.40`) because on the right hand a folded index is
      the fist that grabs a window. A real pinch bends the index to bring its tip
      to the thumb - measured on the fixtures, that pose has index curl ~1.0 and
      was rejected by the scroll gate. That is why the left-hand gesture did
      nothing at all on hardware while every test passed.
    * **The ring and pinky only have to sit outside the pinch.** The scroll gate
      is strict about them because it shares the hand with the grab; the left
      hand's competing gesture is the balled fist, in which all four fingers curl
      (measured ~1.0), so a wider gate still excludes it.

    Both tip-to-thumb distances must be inside `pinch_on`, which is what keeps a
    fist out: a balled hand leaves the middle tip at the palm - measured about
    0.70 hand widths from the thumb - while a real pinch brings it in to ~0.08.

    This is the stateless reading, used by tests. The service feeds the live
    measurements through `PinchLatch` instead, because a raw threshold on hardware
    chatters (see `left_pinch_metrics`).
    """
    metrics = left_pinch_metrics(hand, world_hand)
    if metrics is None:
        return False
    index, middle, outer = metrics
    return index <= pinch_on and middle <= pinch_on and outer < open_curl


class PinchLatch:
    """Turns noisy per-frame pinch measurements into one steady on/off state.

    Hardware measurement: with the hand held in a comfortable pinch, the raw
    thumb-to-fingertip distances alternated between ~0.15 and ~0.80 from one
    frame to the next - the thumb tip jumps when MediaPipe re-segments the hand.
    `left_three_finger_pinch` therefore logged 82 on/off transitions in two
    minutes, the machine's two-frame confirmation never saw two pinched frames in
    a row, and the switcher never opened.

    Two things fix that:

    * **Exponential smoothing with a time constant.** Recent frames dominate, but
      one bad frame cannot flip the result. The constant is in milliseconds, so
      the behaviour does not change with the camera's frame rate (the service was
      measured at 8-27 fps).
    * **Hysteresis.** It takes a closer pinch (`pinch_on`) to turn the gesture on
      than to keep it on (`pinch_off`), so a hand that relaxes slightly does not
      release the switcher.

    A missing hand reports off immediately - nothing is measuring a pinch - but
    the smoothed history is kept for `forget_ms`, so a detector that drops the
    hand for a single frame comes back to a sensible value instead of restarting
    from a raw spike.

    **`open_curl` is the gate that separates a pinch from a fist, and it is the
    only measurement that does.** Reported twice: "it keeps confusing between left
    hand gestures 3 pinch and fist - whenever I try to scroll between desktops it
    also moves windows (Alt + Tab)", and later "it keeps getting confused between
    left fist moving left and right and left 3 pinch left and right".

    The second report came with a log, which settled the question. Every accepted
    pinch in that session printed its three smoothed numbers, and they fall into two
    clean groups:

    * real three-finger pinch - `outer=0.11, 0.11, 0.00, 0.00, 0.00, 0.00, 0.00`
    * the same hand in a fist, firing the switcher anyway -
      `outer=0.48, 0.51, 0.50, 0.52`

    The two tip-to-thumb distances were *no help at all*: a relaxed fist rests its
    thumb against the curled index and middle, so it reads `index=0.44-0.49
    middle=0.38-0.50` while a real pinch reads `0.25-0.48`. Those bands overlap
    completely. The ring and pinky tell them apart because a pinch holds them out
    straight and a fist curls them - and the earlier 0.55 gate sat in the middle of
    the fist's own range (0.44-0.80), so every fist that was not balled tight went
    straight through it.

    Entering now needs `outer < 0.30` - below every fist reading in the log and
    above every pinch one, with 0.19 of margin on the pinch side - and holding
    allows `outer < 0.45` so a hand that turns while it travels does not have to
    close the switcher and reopen it. The raw median of the last three frames is
    checked separately at the hold value, because a fist is not a bimodal signal:
    it sits steadily just outside the gate and only an *average* can be dragged
    under it by the frames on either side of it closing.

    The three numbers were tuned for *responsiveness* after the user reported
    "the 3 pinch on my left hand is not very responsive". Measured on the
    fixtures, a real three-finger pinch reads 0.04 / 0.08 on the two distances and
    a fist reads 0.37 / 0.70 with its ring and pinky fully curled. The
    smoothing constant came down from 80 ms to 50 ms because the old value was
    spending three or four frames easing into the threshold, which is exactly what
    "not very responsive" feels like at 15-30 fps.

    The distance from the face is latched here too (see `left_hand_in_front`).
    It needs the same treatment for the same reason: measured on hardware, a
    genuine pinch in front of the chest read 1.08 face widths on one frame and
    2.07 on the next, so a single threshold closed the switcher the user was
    still holding. Entering needs `front_on`; staying only needs `front_off`.

    **Why smoothing alone was not enough.** A real session log (two minutes, one
    user) recorded 436 pinch-on and 437 pinch-off transitions, which opened the
    shell's Alt+Tab switcher **192 times** and switched virtual desktops **110
    times**. The distance readings were not noisy around a mean, they were
    *bimodal*: MediaPipe re-segments the thumb, and the thumb-to-middle distance
    jumped 0.32 -> 0.83 -> 0.36 -> 0.83 between frames while the hand did not
    move. An exponential average of a bimodal signal sits exactly on the
    threshold, so it crosses it every frame no matter how long the time constant
    is. Three guards, each aimed at one thing the log showed:

    * **Median of the last three raw frames** before smoothing. A single
      re-segmented frame cannot move a median of three at all, and the cost is
      one frame of latency instead of the three or four that raising the time
      constant would cost.
    * **Asymmetric release.** Turning *on* is immediate - a real pinch opens the
      switcher on the frame it is made - but turning *off* needs the pose to stay
      off for `off_ms`. Instant to start, sticky to end: that inverts the chatter
      without adding latency to the gesture the user is waiting for.
    * **A missing hand is not a release.** 133 of those 437 "pinch off" lines
      were one-frame dropouts with the pinch metrics still in the log. The latch
      now holds its state for `hold_missing_ms` before believing the hand is
      gone; the *machine* still ends the switcher on its own longer grace, so a
      genuinely absent hand cannot leave Alt held down.
    """

    def __init__(
        self,
        pinch_on: float = 0.50,
        # Holding is deliberately much looser than entering. A hand sliding
        # sideways rolls its wrist and lets the thumb drift off the two fingertips;
        # live readings during a held switcher sat at index 0.51-0.94 and middle
        # 0.89-1.04, all of which the old 0.78 gate called a release after ~120 ms.
        # That is why the switcher only survived two windows. A genuinely open
        # hand measures 1.55 / 1.73 on the fixture, so 1.10 still releases.
        pinch_off: float = 1.10,
        open_curl: float = 0.30,
        open_curl_hold: float = 0.45,
        smooth_ms: float = 50.0,
        forget_ms: float = 400.0,
        # A held switcher must outlast a wobble in the pose: the old 180 ms closed
        # the shell's Alt+Tab while the hand was still travelling. It must not
        # stack with the machine's own release grace, though.
        #
        # 280 -> 80 ms. The two delays are in series - this latch decides the
        # pose is gone, then the machine waits `switch_release_ms` before it
        # commits - and measured end to end they made opening the hand take
        # 627 ms to close the switcher. That is the "takes a while for it to
        # register that I left it" report.
        #
        # Most of that was redundant. Before this delay even starts the smoothed
        # distances have to travel from a pinch (~0.25) across `pinch_off`
        # (1.10), which the median-of-three plus the 50 ms smoothing already make
        # cost ~90 ms of sustained open pose. The 280 ms was guarding against a
        # single misread frame, and that single frame cannot move the median at
        # all. 80 ms is two frames at 25 fps: it keeps the "two frames in a row"
        # guarantee and drops the rest of the wait. The *missing hand* hold below
        # is separate and unchanged - a tracker dropout still has to be survived.
        off_ms: float = 130.0,
        hold_missing_ms: float = 450.0,
        front_on: float = LEFT_HAND_MIN_MOUTH_DISTANCE,
        # Distance from the face only decides whether a pinch may *start*. Once it
        # is open, bringing the hand closer is part of sliding it across the
        # screen; live sessions dropped to 0.25-0.66 face widths mid-gesture and
        # the 0.90 hold gate ended the switcher each time. The pinch distances
        # above are what release it now.
        front_off: float = 0.0,
    ) -> None:
        self.pinch_on = pinch_on
        self.pinch_off = pinch_off
        # Ring/pinky curl gates, entering and holding. Entering needs them
        # clearly extended; holding tolerates the drift a hand has while it
        # travels. See the class docstring for the live numbers.
        self.open_curl = open_curl
        self.open_curl_hold = open_curl_hold
        self.smooth_ms = smooth_ms
        self.forget_ms = forget_ms
        # How long the pose must stay *off* before the latch releases.
        # Asymmetric on purpose: entering is immediate, leaving is not. See the
        # class docstring for the log that made this necessary.
        self.off_ms = off_ms
        # How long a missing hand counts as "no news" rather than "released".
        self.hold_missing_ms = hold_missing_ms
        # The last three raw measurements, for the median filter.
        self._raw: list[tuple[float, float, float]] = []
        # When the pose was first seen outside the gates, while still latched.
        self._off_since_ms: int | None = None
        self.front_on = front_on
        self.front_off = front_off
        self.index: float | None = None
        self.middle: float | None = None
        self.outer: float | None = None
        self.last_ms: int | None = None
        # Smoothed distance from the mouth, in face widths; `None` when it has
        # never been measurable.
        self.distance: float | None = None
        self.distance_ms: int | None = None
        # The steadied answer the service should use.
        self.on = False
        # Whether the hand was clear of the face on the frame that produced
        # `on`. Published so the UI/log can say why a pinch was ignored.
        self.in_front = True

    def reset(self) -> None:
        self.index = None
        self.middle = None
        self.outer = None
        self.last_ms = None
        self.distance = None
        self.distance_ms = None
        self.on = False
        self.in_front = True
        self._raw = []
        self._off_since_ms = None

    def update(
        self,
        hand: Sequence[object] | None,
        world_hand: Sequence[object] | None,
        now_ms: int,
        distance: float | None = None,
    ) -> bool:
        metrics = left_pinch_metrics(hand, world_hand)
        if metrics is None:
            # A dropped frame is not a release. Measured on hardware, 133 of 437
            # "pinch off" transitions were exactly this: the metrics were back on
            # the next frame and the hand had never moved. Hold the state for a
            # short window, then believe it.
            if self.last_ms is None:
                self.on = False
                return False
            gone_ms = now_ms - self.last_ms
            if gone_ms <= self.hold_missing_ms:
                return self.on
            self.on = False
            self._off_since_ms = None
            if gone_ms > self.forget_ms:
                self.reset()
            return False

        # Median of the last three raw frames, column by column. A bimodal
        # reading - the thumb-to-middle distance flipping between two values as
        # MediaPipe re-segments the hand - defeats any amount of smoothing,
        # because the average lands on the threshold; a median ignores a single
        # spike outright.
        self._raw.append(metrics)
        if len(self._raw) > 3:
            del self._raw[0]
        window = self._raw
        index = sorted(row[0] for row in window)[len(window) // 2]
        middle = sorted(row[1] for row in window)[len(window) // 2]
        outer = sorted(row[2] for row in window)[len(window) // 2]

        if self.index is None or self.middle is None or self.outer is None or self.last_ms is None:
            # First frame of a pinch: no history to blend with.
            self.index, self.middle, self.outer = index, middle, outer
        else:
            dt = max(1, now_ms - self.last_ms)
            alpha = 1.0 - exp(-dt / self.smooth_ms)
            self.index += (index - self.index) * alpha
            self.middle += (middle - self.middle) * alpha
            self.outer += (outer - self.outer) * alpha
        self.last_ms = now_ms

        # `distance` is `hand_mouth_distance`; infinite means it could not be
        # measured (no face, or a face too far away to scale against), which is
        # treated as in front - see `left_hand_in_front`.
        if distance is not None and distance != float("inf"):
            if self.distance is None:
                self.distance = distance
            else:
                dt = max(1, now_ms - (self.distance_ms or now_ms))
                alpha = 1.0 - exp(-dt / self.smooth_ms)
                self.distance += (distance - self.distance) * alpha
            self.distance_ms = now_ms
        elif (
            self.distance_ms is not None
            and now_ms - self.distance_ms > self.forget_ms
        ):
            # The face has been unmeasurable long enough that the old value says
            # nothing about where the hand is now.
            self.distance = None
            self.distance_ms = None

        gate = self.pinch_off if self.on else self.pinch_on
        # Entering a pinch needs a clearly out-front hand; keeping it only needs
        # the hand not to be against the face.
        front_gate = self.front_off if self.on else self.front_on
        self.in_front = self.distance is None or self.distance >= front_gate
        # Same hysteresis on the ring/pinky gate, for the same reason: entering
        # has to be unambiguous, holding has to survive the hand turning.
        outer_gate = self.open_curl_hold if self.on else self.open_curl
        # The *raw* median is checked as well as the smoothed value. Smoothing
        # catches a bimodal signal, but a fist is not bimodal - it sits steadily
        # just outside the gate, and an exponential average of it can be dragged
        # under the gate by the frames before the fist closed. The median of the
        # last three raw frames cannot be.
        raw_outer = sorted(row[2] for row in self._raw)[len(self._raw) // 2] if self._raw else None
        forced_off = raw_outer is not None and raw_outer >= self.open_curl_hold
        pose_on = (
            self.index <= gate
            and self.middle <= gate
            and self.outer < outer_gate
            and not forced_off
            and self.in_front
        )

        if pose_on:
            # Entering is immediate: the user is waiting for this, and the median
            # plus the hysteresis already refuse a single bad frame.
            self.on = True
            self._off_since_ms = None
        elif self.on:
            # Leaving is not. A pose that blinks off for a frame or two must not
            # close the switcher the user is holding; only a sustained release
            # commits.
            if self._off_since_ms is None:
                self._off_since_ms = now_ms
            if now_ms - self._off_since_ms >= self.off_ms:
                self.on = False
                self._off_since_ms = None
        else:
            self._off_since_ms = None
        return self.on


def pose_metrics(
    hand: Sequence[object] | None,
    world_hand: Sequence[object] | None = None,
) -> dict[str, float]:
    """Scale-free lengths that tell a fist apart from a three-finger scroll.

    Curl alone cannot do it. In a real fist MediaPipe reports the ring and pinky
    at roughly 0.56-0.67, and a real scroll pose reports almost the same values,
    so every curl gate that accepts one accepts the other. That is why holding a
    fist scrolled the page instead of grabbing the window.

    These three numbers measure where the hand is *reaching* instead:

    * `thumbReach`   thumb tip to wrist
    * `indexSpan`    index tip to index knuckle
    * `middleSpan`   middle tip to middle knuckle

    A fist folds the fingers in and tucks the thumb across them, so all three
    shrink. A scroll extends the thumb out to meet the index and middle tips, so
    all three grow. Metric world landmarks are preferred; the image projection
    inflates an edge-on hand badly enough to invert the comparison.

    Everything is divided by the index-to-pinky knuckle span, so the numbers mean
    the same thing close to the camera and far away.
    """
    source = world_hand if world_hand else hand
    if not source:
        return {}
    points = [_as_point(p) for p in source]
    if len(points) <= HAND_PINKY_MCP:
        return {}
    three_d = bool(world_hand)

    def span(a: Point, b: Point) -> float:
        dz = (a.z - b.z) if three_d else 0.0
        return ((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + dz * dz) ** 0.5

    width = span(points[HAND_INDEX_MCP], points[HAND_PINKY_MCP])
    if width <= 1e-9:
        return {}
    return {
        "thumbReach": round(span(points[HAND_THUMB_TIP], points[HAND_WRIST]) / width, 3),
        "indexSpan": round(span(points[HAND_INDEX_TIP], points[HAND_INDEX_MCP]) / width, 3),
        "middleSpan": round(span(points[HAND_MIDDLE_TIP], points[HAND_MIDDLE_MCP]) / width, 3),
    }


def pointer_anchor(hand: Sequence[object]) -> Point | None:
    """The palm centre, in normalised image coordinates: the point the cursor
    follows.

    Deliberately *not* a fingertip. A pinch is thumb-to-index-tip contact, so the
    index tip physically travels as the user pinches — tracking it dragged the
    cursor every time they clicked. The palm centre is rigid during finger
    flexion: the index and pinky knuckles barely move when the fingers close, so
    the cursor stays still while the pinch opens and closes.

    The midpoint of the two outer knuckles is used rather than the wrist, because
    the wrist swings a lot on forearm rotation and would swing the cursor with it.
    The midpoint is also immune to the knuckle line's tilt, so rolling the hand
    does not drag the cursor sideways.

    The raw value is returned; the gain and the frame centre are applied by
    `pointer_position`, so this stays a pure measurement.
    """
    if len(hand) <= max(HAND_INDEX_MCP, HAND_PINKY_MCP):
        return None
    index = _as_point(hand[HAND_INDEX_MCP])
    pinky = _as_point(hand[HAND_PINKY_MCP])
    return Point((index.x + pinky.x) / 2.0, (index.y + pinky.y) / 2.0)


def palm_frame(world_hand: Sequence[object]) -> tuple[Point, Point, Point] | None:
    """Origin, an in-plane axis, and the outward normal of the palm.

    Built from the *metric 3D* world landmarks (`hand_world_landmarks`), not the
    normalised image ones: image depth is only relative, so it cannot say which
    way the palm faces.

    The plane is spanned by the wrist and the two outer knuckles (index and
    pinky MCP). Those three points are far apart — roughly 9 cm by 6 cm — and
    form a solid triangle across the palm plate, so the normal they produce is
    stable against landmark jitter.

    An earlier version used the three *knuckles* (index, middle, pinky MCP).
    That triangle is nearly degenerate: the three points sit almost on one
    straight line, so the cross product's direction was decided by a 2 mm
    difference in y — the same size as MediaPipe's own noise. The normal's tilt
    was therefore essentially random from frame to frame, which is why the
    cursor wandered and often pointed backwards no matter how the hand was
    held. Including the wrist makes the triangle's area ~25x larger and the
    normal's direction is then set by the pose rather than by noise.

    The normal is forced to point *out of the palm*, i.e. toward the camera,
    which is the -z direction in the camera's frame. The cross product's sign
    depends on the winding of the points, which flips between left and right
    hands, so it is fixed explicitly rather than assumed.
    """
    pts = [_as_point(p) for p in world_hand]
    needed = max(HAND_WRIST, HAND_INDEX_MCP, HAND_MIDDLE_MCP, HAND_PINKY_MCP)
    if len(pts) <= needed:
        return None

    wrist = pts[HAND_WRIST]
    index = pts[HAND_INDEX_MCP]
    middle = pts[HAND_MIDDLE_MCP]
    pinky = pts[HAND_PINKY_MCP]
    origin = middle

    # Two edges of the palm plate, then their cross product: the surface normal.
    u = _sub(index, wrist)
    v = _sub(pinky, wrist)
    raw = _cross(u, v)

    # Reject a degenerate triangle. Its length is twice the palm plate's area;
    # for a real hand that is ~1.5e-3 m², so anything near zero means the
    # landmarks collapsed and the normal would be meaningless.
    if (raw.x * raw.x + raw.y * raw.y + raw.z * raw.z) ** 0.5 < PALM_PLANE_MIN_AREA:
        return None

    normal = _normalise(raw)
    if normal is None:
        return None

    # A palm facing the camera has its normal pointing at the camera, i.e. -z.
    if normal.z > 0:
        normal = _scale(normal, -1.0)

    return (origin, _normalise(u) or u, normal)


def palm_normal(world_hand: Sequence[object]) -> Point | None:
    """The outward palm normal, or None when the landmarks are unusable."""
    frame = palm_frame(world_hand)
    return None if frame is None else frame[2]


def palm_camera_dot(world_hand: Sequence[object]) -> float:
    """How directly the palm faces the camera, in [-1, +1].

    +1  = palm directly faces the camera (e.g. 'stop' hand, or mouse grip
          with the hand raised toward the screen).
    0   = palm is edge-on (sideways).
    -1  = back of hand faces the camera (palm faces the user's own face).

    This is the raw z-component of the palm normal *before* the sign-flip
    that `palm_frame` applies.  `palm_normal` always produces z ≤ 0 because
    it forces the vector to point at the camera; that makes it useless for
    telling «palm toward camera» from «back of hand toward camera».

    The raw cross-product sign carries the information:
      negative z  →  palm faces the camera  (what we want for gesture mode)
      positive z  →  back of hand faces the camera (resting, or palm inward)

    Returns 0.0 when world data is insufficient.
    """
    pts = [_as_point(p) for p in world_hand]
    needed = max(HAND_WRIST, HAND_INDEX_MCP, HAND_PINKY_MCP)
    if len(pts) <= needed:
        return 0.0
    wrist = pts[HAND_WRIST]
    index = pts[HAND_INDEX_MCP]
    pinky = pts[HAND_PINKY_MCP]
    u = _sub(index, wrist)
    v = _sub(pinky, wrist)
    raw = _cross(u, v)
    n = _normalise(raw)
    # Return the raw z — positive means palm faces camera (empirically confirmed).
    return 0.0 if n is None else n.z


def pointer_position(
    hand: Sequence[object],
    world_hand: Sequence[object] | None = None,
    center: float = POINTER_CENTER,
) -> tuple[float, float] | None:
    """Where the hand is, as a cursor position in [0, 1].

    The middle of the camera frame is the middle of the screen. A palm at that
    point maps to (0.5, 0.5), and every later frame is measured as an offset
    from it. The offset is scaled up so a comfortable sweep covers the whole
    screen. There is no learned origin and no per-camera calibration: the same
    hand position always means the same place on screen, whatever size display
    is attached.

    `world_hand` is accepted but not used for the cursor — metric world
    landmarks are hand-centred, so they carry no absolute position. The
    parameter is kept so callers do not have to branch.

    Sign convention: `tracker.py` mirrors the frame with `cv2.flip` *before*
    MediaPipe sees it, so landmark x is already in the user's own left/right
    frame, the same one the mirrored preview draws in. Moving the hand to the
    user's right raises x, which must raise the cursor's x. Nothing here may
    flip it again.

    Returning None means the landmarks were unusable this frame; the caller
    holds the last good position rather than emitting a wild jump.
    """
    anchor = pointer_anchor(hand)
    if anchor is None:
        return None

    # +y is down in image space and on screen, so both axes map straight through.
    #
    # One constant gain for the whole screen, deliberately. A curved response -
    # extra gain towards the edges - reaches the corners with a smaller sweep but
    # makes the hand move the cursor by a different amount in different places,
    # which was reported as "literally at different sensitivities at different
    # points on the screen" and feels wrong to aim with. A position device has to
    # be uniform: the same hand movement is the same cursor movement everywhere,
    # and speed is then one number (`POINTER_GAIN`) that can be set by feel.
    x = center + (anchor.x - center) * POINTER_POSITION_GAIN_X * POINTER_GAIN
    y = center + (anchor.y - center) * POINTER_POSITION_GAIN_Y * POINTER_GAIN
    return (max(0.0, min(1.0, x)), max(0.0, min(1.0, y)))





def _sub(a: Point, b: Point) -> Point:
    return Point(a.x - b.x, a.y - b.y, a.z - b.z)


def _cross(a: Point, b: Point) -> Point:
    return Point(
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    )


def _dot(a: Point, b: Point) -> float:
    return a.x * b.x + a.y * b.y + a.z * b.z


def _scale(a: Point, k: float) -> Point:
    return Point(a.x * k, a.y * k, a.z * k)


def _normalise(a: Point) -> Point | None:
    length = (a.x * a.x + a.y * a.y + a.z * a.z) ** 0.5
    if length <= 1e-9:
        return None
    return Point(a.x / length, a.y / length, a.z / length)


def swap_handedness(labels: Sequence[str]) -> list[str]:
    """Exchange MediaPipe's Left/Right labels.

    MediaPipe's Hand Landmarker documents that handedness describes the
    *subject's* hands and that "passing a horizontally mirrored image will invert
    these outputs". The tracker flips the camera frame with ``cv2.flip`` before
    inference so the preview and the pointer's x-axis match the user, which means
    every label arrives inverted: the user's right hand is returned as "Left".

    Not swapping it bound the pointer to the wrong limb — the cursor followed the
    left hand and the right hand was treated as absent, so its fist could never
    grab. The older MediaPipe *Solutions* API had the opposite convention
    ("assumes mirrored input"), and that is what the code was written against.

    Unknown or empty labels are passed through untouched so a marginal frame
    cannot accidentally become a valid hand.
    """
    swapped: list[str] = []
    for label in labels:
        key = str(label).strip().lower()
        if key == "left":
            swapped.append("Right")
        elif key == "right":
            swapped.append("Left")
        else:
            swapped.append(str(label))
    return swapped


# Two detections closer together than this are the same object seen twice.
# The palm detector does this to big flat things - a phone, a tablet, a book - and
# the duplicate lands within a hundredth of the original:
#
#   hand pick: chose None of 2 ([0] Left 1.00 at=0.03,0.62 [1] Left 1.00 at=0.03,0.64)
#
# Same value as `HANDS_OVERLAP_DISTANCE`, for the same reason.
SAME_HAND_DISTANCE = 0.06


def dedupe_hands(
    anchors: Sequence[Sequence[float] | None],
    scores: Sequence[float] | None = None,
    distance: float = SAME_HAND_DISTANCE,
    labels: Sequence[str] | None = None,
) -> list[int]:
    """Indices of the detections that are distinct objects.

    "It doesn't work when I have something on my hand. It gets confused." A held
    object makes the detector report the hand and the object - or the object twice -
    as separate hands, which spends the detection budget and leaves two labels that
    disagree with each other. Collapsing them to one detection first means the rest
    of the pipeline sees one hand where there is one hand.

    The survivor of a merged pair is the one with the higher score, so a real hand
    and its reflection in a phone screen resolve to the hand.

    A known Left and a known Right are *never* merged, however close they are.
    They cannot be one object: two hands held together, or a hand and the other
    hand's reflection, are two real detections. Merging them kept only the higher
    score, and when that survivor happened to carry the wrong label the pointer
    had no right hand left to follow and froze. Proximity alone is not identity
    when the classifier has given the two detections opposite answers.
    """
    keep: list[int] = []
    for index, anchor in enumerate(anchors):
        if anchor is None:
            keep.append(index)
            continue
        duplicate_of: int | None = None
        for position, kept in enumerate(keep):
            other = anchors[kept]
            if other is None:
                continue
            if _labels_disagree(labels, index, kept):
                continue
            distance_apart = ((anchor[0] - other[0]) ** 2 + (anchor[1] - other[1]) ** 2) ** 0.5
            if distance_apart <= distance:
                duplicate_of = position
                break
        if duplicate_of is None:
            keep.append(index)
            continue
        if scores is not None and len(scores) > index:
            other_score = scores[keep[duplicate_of]] if keep[duplicate_of] < len(scores) else 0.0
            if scores[index] > other_score:
                keep[duplicate_of] = index
    return keep


def _labels_disagree(
    labels: Sequence[str] | None, left_index: int, right_index: int
) -> bool:
    """True when two detections carry opposite, known handedness labels."""
    if labels is None:
        return False
    if left_index >= len(labels) or right_index >= len(labels):
        return False
    first = str(labels[left_index]).strip().lower()
    second = str(labels[right_index]).strip().lower()
    return {first, second} == {"left", "right"}


def choose_hand(
    labels: Sequence[str],
    prefer: str = "Right",
    anchors: Sequence[Sequence[float] | None] | None = None,
    near: Sequence[float] | None = None,
    scores: Sequence[float] | None = None,
    max_jump: float = 0.25,
    allow_label_flip: bool = False,
    avoid: Sequence[float] | None = None,
) -> tuple[int | None, str]:
    """`pick_hand_index`, plus which rule decided. See that function.

    The "why" exists for the log: when a phone and a hand both claim the label,
    the only way to tell a fix from a lucky guess is to see which rule fired.
    """
    if not labels:
        return None, "no hands"
    want = (prefer or "Right").strip().lower()
    candidates = [
        index for index, label in enumerate(labels) if str(label).strip().lower() == want
    ]
    if not candidates:
        # No hand carries the label. That used to mean "no cursor", and a label
        # is exactly what a held object confuses - a phone produces two detections
        # whose labels disagree, and a hand that was driving the cursor one frame
        # ago can come back labelled the other way. The hand that *was* the cursor
        # is still the cursor: same place, next frame, nothing about it changed but
        # a classifier's opinion.
        #
        # Without history (`near` is None) neither rule can fire, so a lone left
        # hand still never starts moving the pointer. A hand with a missing or
        # unknown label must be within half a hand's frame travel of the cursor.
        # An explicitly opposite label is handled separately below, under the
        # tighter conditions the caller controls (`allow_label_flip`, `avoid`).
        if anchors is not None and near is not None and len(anchors) == len(labels):
            # Never keep the *other* hand. The fallback exists for a missing or
            # confused label on the hand that was already the cursor (a phone in
            # the hand makes MediaPipe omit it), not for turning the left hand
            # into the right one. Reported: "Left hand grab should move between
            # desktops but it grabs windows, which is the right hand fist's job."
            other = "left" if want == "right" else "right" if want == "left" else ""
            best_flip: tuple[float, int] | None = None
            for index, anchor in enumerate(anchors):
                if not anchor:
                    continue
                label = str(labels[index]).strip().lower()
                distance = ((anchor[0] - near[0]) ** 2 + (anchor[1] - near[1]) ** 2) ** 0.5
                if other and label == other:
                    # MediaPipe sometimes relabels the hand that is already
                    # driving the cursor: the right hand becomes Left as it
                    # travels toward the edge of the frame, or when a held object
                    # confuses the classifier. Refusing every explicit Left then
                    # froze the pointer mid-screen - the reported "invisible
                    # barrier" on the right.
                    #
                    # The keep is bounded twice. It must be within one frame's
                    # travel of the cursor (`max_jump`; the pointer anchor moves
                    # with the hand every frame it is kept, so a slow sweep stays
                    # tracked), and the caller only enables it for a short grace
                    # after a confirmed right-hand frame. `avoid` is where the
                    # *other* hand was last seen: a candidate that is closer to
                    # that anchor is the left hand, not a relabelled right one,
                    # and must not inherit the cursor.
                    if not allow_label_flip or distance > max_jump:
                        continue
                    if avoid is not None:
                        d_avoid = ((anchor[0] - avoid[0]) ** 2 + (anchor[1] - avoid[1]) ** 2) ** 0.5
                        if d_avoid <= distance:
                            continue
                    if best_flip is None or distance < best_flip[0]:
                        best_flip = (distance, index)
                    continue
                if distance <= max_jump * 0.5:
                    return index, "kept"
            if best_flip is not None:
                return best_flip[1], "kept (label flipped)"
        return None, "no preferred label"
    if len(candidates) == 1:
        return candidates[0], "only"
    if anchors is not None and near is not None and len(anchors) == len(labels):
        best: tuple[float, int] | None = None
        for index in candidates:
            anchor = anchors[index]
            if not anchor:
                continue
            distance = ((anchor[0] - near[0]) ** 2 + (anchor[1] - near[1]) ** 2) ** 0.5
            if distance > max_jump:
                continue
            if best is None or distance < best[0]:
                best = (distance, index)
        if best is not None:
            return best[1], "continuity"
    if scores is not None and len(scores) == len(labels):
        scored = [(scores[index], index) for index in candidates]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[0][1], "score"
    return candidates[0], "first"


def pick_hand_index(
    labels: Sequence[str],
    prefer: str = "Right",
    anchors: Sequence[Sequence[float] | None] | None = None,
    near: Sequence[float] | None = None,
    scores: Sequence[float] | None = None,
    max_jump: float = 0.25,
    allow_label_flip: bool = False,
    avoid: Sequence[float] | None = None,
) -> int | None:
    """Which detected hand should drive the cursor.

    Only the requested hand may drive the pointer. The pointer is bound to the
    user's **right** palm: a second hand (the left, resting or gesturing) must
    not steal the cursor, and a lone left hand must not start moving it either.
    Reporting nothing in that case is deliberate — the service then treats the
    frame as "no hand", so neither the cursor nor a gesture is driven by the
    wrong limb. Previously this fell back to index 0, which meant any left hand
    in view could move the pointer on its own.

    `prefer` is the handedness label MediaPipe reported, compared
    case-insensitively.

    *Two* hands can both claim the label, and picking the first was wrong:

        "I tried holding a phone on my left hand and move my right hand to move
         the mouse pointer. But it didn't work. Only when I put down my phone, the
         mouse pointer moves."

    A phone is a large, flat, roughly rectangular object and the palm detector
    sometimes reports it as a hand - occasionally *twice*, once for each end. When
    that happens the phone takes the slot the cursor hand would have used, the
    label it is given is arbitrary, and the cursor sits on the phone while the real
    hand moves.

    So the choice among candidates is made on evidence rather than on order:
    first the hand that continues the one already being tracked (its anchor is
    within `max_jump` of `near`, the last anchor the cursor used), then the
    highest handedness score. `anchors`, `near` and `scores` are all optional, so a
    caller with only labels still gets the old behaviour.
    """
    return choose_hand(
        labels,
        prefer=prefer,
        anchors=anchors,
        near=near,
        scores=scores,
        max_jump=max_jump,
        allow_label_flip=allow_label_flip,
        avoid=avoid,
    )[0]


# One-Euro cursor filter. A resting hand is filtered at MIN_CUTOFF (steady), and
# every screen-width per second of speed adds BETA hertz (responsive).
# 0.5 -> 1.2 Hz and beta 7.0 -> 12.0. Reported: "the cursor movements are not
# responsive enough ... it should glide like a butterfly". 0.5 Hz is a ~320 ms
# time constant at rest, and the service runs at 17-30 fps, so the cursor sat
# visibly behind the hand on every small move. The filter still gets much
# lighter as the hand speeds up.
POINTER_MIN_CUTOFF_HZ = 1.2
POINTER_SPEED_BETA = 12.0
POINTER_VELOCITY_CUTOFF_HZ = 0.5


def _low_pass_factor(cutoff_hz: float, dt: float) -> float:
    """How far a first-order low-pass moves towards its input in `dt` seconds."""
    return 1.0 - 1.0 / (1.0 + 2.0 * 3.141592653589793 * cutoff_hz * dt)


class PointerSmoother:
    """Speed-adaptive (One-Euro) smoothing for the cursor, with a hold on bad frames.

    Landmark position jitters, and a frame can arrive with incomplete landmarks.
    Rather than freezing the cursor or letting it snap, a rejected frame keeps
    the last good position and the next good frame eases towards the new one.

    Two things make this stable in practice:

    * The smoothing is *time based*, not per-frame. A fixed per-frame factor
      behaves differently at 12 fps and 30 fps, which is why the cursor felt
      twitchy on a fast machine and laggy on a slow one.
    * A single frame that jumps further than any real hand could move is treated
      as a landmark glitch and ignored. Without this, one bad frame teleported
      the cursor across the screen and the next frame dragged it back.
    """

    def __init__(
        self,
        alpha: float | None = None,
        max_jump: float = POINTER_MAX_JUMP,
        max_gap_ms: int = 250,
    ) -> None:
        # An explicit `alpha` means "smooth exactly this much", which is what the
        # tests and any deliberate override want. With no alpha the filter adapts
        # to the hand's own speed: heavy while aiming, light while travelling.
        self.adaptive = alpha is None
        self.alpha = POINTER_SMOOTHING if alpha is None else max(0.05, min(1.0, alpha))
        self.max_jump = max_jump
        self.max_gap_ms = max_gap_ms
        self.value: tuple[float, float] | None = None
        self._last_ms: int | None = None
        self._seen_ms: int | None = None
        # The previous raw sample and its low-passed velocity (screen/s), for the
        # adaptive filter; and a far-away sample waiting to be confirmed.
        self._raw: tuple[float, float] | None = None
        self._velocity = (0.0, 0.0)
        self._suspect: tuple[float, float] | None = None

    def reset(self) -> None:
        self.value = None
        self._last_ms = None
        self._seen_ms = None
        self._raw = None
        self._velocity = (0.0, 0.0)
        self._suspect = None

    def update(
        self,
        target: tuple[float, float] | None,
        now_ms: int | None = None,
        calm: float = 0.0,
    ) -> tuple[float, float] | None:
        """Ease towards `target`. `calm` (0..1) smooths harder, for a curled
        hand whose landmarks are noisier."""
        if target is None:
            # No usable reading this frame: hold, do not jump.
            return self.value

        if self.value is None:
            return self._snap(target, now_ms)

        ax, ay = self.value
        bx, by = target

        # A long gap means tracking was lost and the hand has genuinely moved.
        # Snap to the new position: the jump guard below is for glitches between
        # consecutive frames, not for a hand that reappeared somewhere else.
        gap = None if now_ms is None or self._seen_ms is None else now_ms - self._seen_ms
        self._seen_ms = now_ms
        if gap is not None and gap > self.max_gap_ms:
            return self._snap(target, now_ms)

        # A sample that jumps further than a hand moves between two frames is
        # held back until the next one agrees with it. One bad frame (a second
        # "hand", a mislabelled one) is then invisible, while a real fast move
        # costs a single frame.
        px, py = self._raw if self._raw is not None else self.value
        travel = ((bx - px) ** 2 + (by - py) ** 2) ** 0.5
        allowance = self.max_jump
        if gap is not None:
            allowance = self.max_jump * min(max(gap, 1.0) / POINTER_JUMP_REFERENCE_MS, POINTER_JUMP_GAP_SCALE)
        allowance = min(allowance, POINTER_MAX_JUMP_ABSOLUTE)
        if travel > allowance:
            suspect = self._suspect
            confirmed = suspect is not None and (
                ((bx - suspect[0]) ** 2 + (by - suspect[1]) ** 2) ** 0.5 <= self.max_jump * 0.5
            )
            if not confirmed:
                self._suspect = target
                # `_seen_ms` has still advanced: otherwise a run of rejected
                # frames looked like a long gap and snapped to the glitch anyway.
                return self.value
        self._suspect = None

        # Ease over the whole time since the cursor last moved.
        elapsed = None if now_ms is None or self._last_ms is None else now_ms - self._last_ms
        dt = 1.0 / 30.0 if elapsed is None else max(elapsed, 1) / 1000.0
        if self.adaptive:
            # One-Euro filter: the cutoff rises with the hand's own velocity.
            # The velocity is taken between raw samples and low-passed, so jitter
            # (which alternates in sign) averages out instead of reading as speed.
            blend = _low_pass_factor(POINTER_VELOCITY_CUTOFF_HZ, dt)
            vx, vy = self._velocity
            vx += ((bx - px) / dt - vx) * blend
            vy += ((by - py) / dt - vy) * blend
            self._velocity = (vx, vy)
            cutoff = POINTER_MIN_CUTOFF_HZ * (1.0 - 0.3 * calm) + (
                POINTER_SPEED_BETA * (1.0 - 0.55 * calm) * (vx * vx + vy * vy) ** 0.5
            )
            factor = _low_pass_factor(cutoff, dt)
        else:
            # alpha is defined for a 30 fps frame; scale it by elapsed time.
            factor = 1.0 - (1.0 - self.alpha) ** (dt * 30.0)

        self._raw = target
        self.value = (ax + (bx - ax) * factor, ay + (by - ay) * factor)
        self._last_ms = now_ms
        return self.value

    def _snap(self, target: tuple[float, float], now_ms: int | None) -> tuple[float, float]:
        self.reset()
        self.value = self._raw = target
        self._last_ms = self._seen_ms = now_ms
        return target


def detect_pointer(
    hand: Sequence[object] | None,
    pinch_on: float = 0.50,
    # 0.68 -> 0.60 -> 0.54. Back from 0.52: see below.
    #
    # Reported: "to double click you need to pinch then widen a lot and THEN
    # pinch again; you can't just pinch rapidly without much gap in between your
    # fingers." The release threshold is what decides how far the fingers must
    # part, and 0.68 is a third of the way to an open hand (measured open at
    # 1.03), so a second pinch meant opening the thumb right off the index. The
    # press still needs <= 0.50, so the cycle keeps its hysteresis and cannot
    # chatter on a hand held still - the latch below debounces the release in
    # *time* (see `Machine.pinch_release_ms`), which is what makes the smaller
    # gap safe.
    #
    # 0.54 is a smaller *opening* for the same reason: reported again as "the
    # unpinch has to be wide enough or the double flick does not count." A
    # deliberate second pinch only parts the thumb a little, and 0.60 was asking
    # for more than that, so the two pinches merged into one long press and no
    # double click fired. 0.54 leaves just 0.04 of hysteresis above the press
    # gate, which is safe only because the release is debounced in time rather
    # than trusted on a single frame.
    #
    # 0.54, and it stays there. Two attempts to lower it made clicking worse,
    # not better, and both were reverted at the user's request:
    #
    #   0.54 -> 0.52 with the press gate 0.50 -> 0.48  ("nothing is clicking")
    #   0.54 -> 0.52 with the press gate left at 0.50  ("even worse")
    #
    # So the distance between the fingers is not the knob this needs. The
    # remaining lever is the *time* the thumb must stay open - see
    # `Machine.pinch_release_ms` - because a rapid second pinch can come back
    # together before a one-frame opening has lasted long enough to count.
    #
    # The gate must always stay above `pinch_on` (0.50): a hand resting between
    # the two values would release and re-press on alternating frames and click
    # forever. 0.54 leaves 0.04 of that hysteresis, which is safe only because
    # the release is debounced in time rather than trusted on a single frame.
    pinch_off: float = 0.54,
    min_confidence: float = 0.5,
    confidence: float = 1.0,
    was_pinching: bool = False,
    was_scrolling: bool = False,
    world_hand: Sequence[object] | None = None,
    fist_curl_threshold: float = FIST_CURL_THRESHOLD,
) -> PointerReading:
    """Read the hand as a cursor, with a hysteresis pinch.

    Two thresholds are used instead of one (`pinch_on` < `pinch_off`) so the
    click does not chatter: the finger must come clearly together to press, and
    clearly apart to release. A single threshold would flicker on the boundary
    and emit a stream of clicks.

    A closed hand is *never* a pinch. In a fist the thumb naturally rests beside
    the curled index tip, so thumb-to-index distance alone reports a pinch — and
    that made the grab gesture fire a stray click. The same curl value the grab
    detector uses decides this, so "fist" means one thing across the service.

    Thumb + index + middle together is a scroll. It is checked before the pinch
    so the click path is suppressed on the same frame the third finger arrives;
    otherwise the hand would click and then start scrolling.
    """
    if hand is None:
        return PointerReading(0.0, 0.0, False, float("inf"), False, confidence, "no hand")

    if confidence < min_confidence:
        return PointerReading(0.0, 0.0, False, float("inf"), True, confidence, "low confidence")

    position = pointer_position(hand, world_hand=world_hand)
    if position is None:
        return PointerReading(
            0.0, 0.0, False, float("inf"), False, confidence, "hand landmarks incomplete"
        )

    reason = "point"

    distance = pinch_distance(hand)
    if distance == float("inf"):
        return PointerReading(position[0], position[1], False, distance, True, confidence, "hand landmarks incomplete")

    if three_finger_pinch(hand, pinch_on=pinch_on, world_hand=world_hand):
        return PointerReading(
            position[0], position[1], False, distance, True, confidence, "scroll", True
        )

    # A scroll that is already running stays a scroll through a pose flicker.
    #
    # `was_scrolling` was accepted by this function but never used, so the moment
    # the third finger drifted off the thumb the pose stopped matching and the
    # hand fell straight through to the pinch below — which pressed the button
    # mid-scroll. That is the "instead of scrolling it selects" report: the wheel
    # stuttered and a selection started underneath it.
    #
    # While a scroll is in progress the click must stay suppressed, so the hand
    # falls no further than this.
    #
    # This is deliberately *not* `scrolling=True`. Reporting the pose again here
    # made the caller refresh its "last seen scrolling" timestamp from its own
    # latched value, so the latch re-armed itself every frame and the wheel never
    # ended — the hand opened and the page kept scrolling forever. The caller owns
    # the timing; this only says "do not click".
    if was_scrolling:
        return PointerReading(
            position[0], position[1], False, distance, True, confidence, "scroll", False
        )

    # Suppress the pinch before the hysteresis, so a hand that closes into a fist
    # also releases any pinch that was already held instead of clicking on the way.
    # This must test the *non-index* fingers: pinching curls the index by
    # definition, and averaging it in made a natural pinch look like a fist.
    if fist_pose(hand, fist_curl_threshold, world_hand=world_hand) or (
        fist_curl_threshold < FIST_CURL_THRESHOLD and balled_fist(hand, world_hand)
    ):
        return PointerReading(position[0], position[1], False, distance, True, confidence, "fist")

    # Hysteresis: which threshold applies depends on the current state.
    if was_pinching:
        pinch = distance <= pinch_off
    else:
        pinch = distance <= pinch_on

    return PointerReading(
        position[0],
        position[1],
        pinch,
        distance,
        True,
        confidence,
        "pinch" if pinch else reason,
    )


# ---------------------------------------------------------------------------
# Throw: which way was the hand flicked?
# ---------------------------------------------------------------------------

class ThrowDirection(str, Enum):
    """Coarse flick directions. Coarse on purpose: a fine angle would misfire."""

    LEFT = "left"
    RIGHT = "right"
    UP = "up"
    DOWN = "down"
    NONE = "none"


@dataclass
class _Sample:
    at_ms: int
    x: float
    y: float
    pinching: bool


class ThrowTracker:
    """Detects a deliberate throw from the last moments of hand movement.

    A throw is judged only at the instant the hand opens (the release), using a
    short history of positions. Requiring a pinch beforehand is what separates a
    throw from a hand that merely happens to move quickly, which would otherwise
    fire constantly during normal gesturing.
    """

    def __init__(self, window_ms: int = 180, min_speed: float = 0.9) -> None:
        self.window_ms = window_ms
        # Screen-widths per second. Below this the movement is just repositioning.
        self.min_speed = min_speed
        self._samples: list[_Sample] = []

    def reset(self) -> None:
        self._samples.clear()

    def observe(self, now_ms: int, x: float, y: float, pinching: bool) -> None:
        """Record a frame. Call once per frame, before asking for a direction."""
        self._samples.append(_Sample(now_ms, x, y, pinching))
        # Keep only the recent window; older samples cannot describe a flick.
        cutoff = now_ms - max(self.window_ms * 3, 500)
        while self._samples and self._samples[0].at_ms < cutoff:
            self._samples.pop(0)

    def direction(self, now_ms: int, min_dominance: float = 1.6) -> tuple[ThrowDirection, float]:
        """Return the flick direction and speed, or (NONE, 0) if it was not a throw.

        The dominant axis must beat the other by `min_dominance` so a diagonal
        wobble does not claim a direction it did not really travel in.
        """
        recent = [s for s in self._samples if s.at_ms >= now_ms - self.window_ms]
        if len(recent) < 2:
            return ThrowDirection.NONE, 0.0

        first = recent[0]
        last = recent[-1]
        elapsed_ms = last.at_ms - first.at_ms
        if elapsed_ms <= 0:
            return ThrowDirection.NONE, 0.0

        dx = last.x - first.x
        dy = last.y - first.y
        seconds = elapsed_ms / 1000.0
        speed = ((dx * dx + dy * dy) ** 0.5) / seconds

        if speed < self.min_speed:
            return ThrowDirection.NONE, speed

        adx, ady = abs(dx), abs(dy)
        if adx >= ady * min_dominance:
            return (ThrowDirection.RIGHT if dx > 0 else ThrowDirection.LEFT), speed
        if ady >= adx * min_dominance:
            return (ThrowDirection.DOWN if dy > 0 else ThrowDirection.UP), speed
        return ThrowDirection.NONE, speed
