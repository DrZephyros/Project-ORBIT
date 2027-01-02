"""Where "right fist in front of the mouth" really is, in three dimensions.

The old test was a flat box around the mouth in the picture. It could not tell a
fist in front of the lips from one resting on a cheek, and it assumed the head
was square to the camera: turn a little and a fist in front of the mouth moves
sideways in the picture, out of the box.

This module rebuilds the scene in camera space (centimetres):

* the face's own axes come from its landmarks, so "in front of the mouth" means
  the direction the face points, whichever way that is;
* the fist is a ray from the camera through its knuckles. It passes if that ray
  crosses the short corridor running forward from the lips;
* the fist's distance, solved from MediaPipe's metric world landmarks, must
  agree with where the ray crosses the corridor. That rejects hands that only
  line up by chance (a far cheek, a hand behind the head);
* the eyes (head yaw plus iris position) must be on the camera.

Nothing here imports MediaPipe, so it is tested with synthetic faces and hands.
`packages/receiver/src/lib/mouth-zone.ts` is the same maths for the second device.

Camera space: x right, y down, z away from the camera.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Sequence

from .geometry import _as_point, finger_curls, finger_curls_3d, fist_pose

Vec = tuple[float, float, float]

# Focal length as a fraction of frame width: a ~64 degree webcam.
FOCAL_RATIO = 0.8
# Real distance between face landmarks 234 and 454.
FACE_WIDTH_CM = 14.0
# How far in front of the lips the corridor runs.
CORRIDOR_CM = 18.0

# How far the fist may miss the corridor, sideways and up/down (cm).
ENTER_LATERAL_CM = 6.0
ENTER_ABOVE_CM = 5.0
ENTER_BELOW_CM = 7.0
ENTER_DEPTH_CM = 12.0
# Looser limits to keep a session that is already running.
HOLD_LATERAL_CM = 10.0
HOLD_ABOVE_CM = 9.0
HOLD_BELOW_CM = 11.0
HOLD_DEPTH_CM = 18.0

ENTER_CURL = 0.52
HOLD_CURL = 0.30
# An index finger straighter than this is pointing or pinching, not a fist.
POINTING_CURL = 0.40

MAX_HEAD_YAW_DEG = 55.0
EYE_CONTACT_DEG = 20.0
# Iris offset (fraction of eye width) to eye rotation: half eye width / eyeball radius.
IRIS_GAIN = 2.6
# A blink or one noisy iris reading must not break eye contact.
EYE_CONTACT_MEMORY_MS = 500

# The hand has to be gone, open or away this long before dictation can start again.
REARM_MS = 500

_KNUCKLES = (5, 6, 9, 10, 13, 14, 17, 18)
_IRIS_LANDMARKS = 478


@dataclass(frozen=True)
class MouthReading:
    enter: bool
    """A fist is in front of the mouth and the eyes are on the camera."""
    hold: bool
    """A hand is still close enough to keep a running session alive."""
    near_face: bool
    """A closed hand is around the face (so it is not a window grab)."""
    eye_contact: bool
    reason: str
    lateral_cm: float = 0.0
    vertical_cm: float = 0.0


def _add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _mul(a: Vec, k: float) -> Vec:
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _length(a: Vec) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a: Vec) -> Vec | None:
    n = _length(a)
    return None if n < 1e-9 else _mul(a, 1.0 / n)


@dataclass(frozen=True)
class FaceFrame:
    mouth: Vec
    right: Vec
    """Face's horizontal axis, pointing toward image right."""
    down: Vec
    forward: Vec
    """Out of the face."""
    eye_mid: Vec
    eye_yaw: float
    """Rotation of the eyes within the head, degrees, positive to image right."""

    @property
    def head_yaw(self) -> float:
        return math.degrees(math.atan2(self.forward[0], -self.forward[2]))

    def eye_contact(self) -> bool:
        to_camera = _unit(_mul(self.eye_mid, -1.0))
        if to_camera is None:
            return False
        camera_yaw = math.degrees(math.atan2(to_camera[0], -to_camera[2]))
        return abs(self.head_yaw + self.eye_yaw - camera_yaw) <= EYE_CONTACT_DEG


def face_frame(face: Sequence[Any] | None, width: int, height: int) -> FaceFrame | None:
    """Build the face's pose, or None when the landmarks cannot support it."""
    if face is None or len(face) < _IRIS_LANDMARKS or width <= 0 or height <= 0:
        return None

    def px(index: int) -> Vec:
        p = _as_point(face[index])
        return (p.x * width, p.y * height, p.z * width)

    cheek_a, cheek_b = px(234), px(454)
    across = _sub(cheek_b, cheek_a)
    if across[0] < 0:
        across = _mul(across, -1.0)
    span = _length(across)
    right = _unit(across)
    if right is None or span < 0.04 * width:
        return None
    vertical = _sub(px(152), px(10))
    down = _unit(_sub(vertical, _mul(right, _dot(vertical, right))))
    if down is None:
        return None
    forward = _unit(_cross(down, right))
    if forward is None:
        return None
    if forward[2] > 0:
        forward = _mul(forward, -1.0)

    focal = FOCAL_RATIO * width
    cm_per_px = FACE_WIDTH_CM / span
    face_z = focal * cm_per_px
    mid_z = (cheek_a[2] + cheek_b[2]) / 2.0

    def to_cm(point: Vec) -> Vec:
        z = max(5.0, face_z + (point[2] - mid_z) * cm_per_px)
        return ((point[0] - width / 2.0) * z / focal, (point[1] - height / 2.0) * z / focal, z)

    mouth = to_cm(_mul(_add(px(13), px(14)), 0.5))

    eye_yaws: list[float] = []
    eye_points: list[Vec] = []
    for a, b, iris in ((33, 133, 468), (362, 263, 473)):
        pa, pb, pi = px(a), px(b), px(iris)
        eye_width = _length(_sub(pb, pa))
        if eye_width < 2.0:
            continue
        centre = _mul(_add(pa, pb), 0.5)
        offset = _dot(_sub(pi, centre), right) / eye_width
        eye_yaws.append(math.degrees(math.asin(max(-1.0, min(1.0, offset * IRIS_GAIN)))))
        eye_points.append(to_cm(centre))
    if not eye_yaws:
        return None
    eye_mid = eye_points[0]
    if len(eye_points) == 2:
        eye_mid = _mul(_add(eye_points[0], eye_points[1]), 0.5)
    return FaceFrame(mouth, right, down, forward, eye_mid, sum(eye_yaws) / len(eye_yaws))


def hand_depth_cm(
    hand: Sequence[Any],
    world_hand: Sequence[Any] | None,
    width: int,
    height: int,
) -> float | None:
    """Distance of the knuckles from the camera.

    With world landmarks (metres) this solves the pinhole translation that best
    maps them onto the picture. Without them it falls back to palm length.
    """
    focal = FOCAL_RATIO * width
    points = [_as_point(p) for p in hand]
    if len(points) < 21:
        return None
    if world_hand is not None and len(world_hand) >= 21:
        world = [_as_point(p) for p in world_hand]
        # Least squares over rows  f*tx - a*tz = a*Z - f*X  (and the same for y).
        m = [[0.0] * 3 for _ in range(3)]
        v = [0.0] * 3
        for p, w in zip(points, world):
            X, Y, Z = w.x * 100.0, w.y * 100.0, w.z * 100.0
            a = p.x * width - width / 2.0
            b = p.y * height - height / 2.0
            for row, rhs in (((focal, 0.0, -a), a * Z - focal * X), ((0.0, focal, -b), b * Z - focal * Y)):
                for i in range(3):
                    v[i] += row[i] * rhs
                    for j in range(3):
                        m[i][j] += row[i] * row[j]

        def det(x: list[list[float]]) -> float:
            return (
                x[0][0] * (x[1][1] * x[2][2] - x[1][2] * x[2][1])
                - x[0][1] * (x[1][0] * x[2][2] - x[1][2] * x[2][0])
                + x[0][2] * (x[1][0] * x[2][1] - x[1][1] * x[2][0])
            )

        base = det(m)
        if abs(base) > 1e-6:
            replaced = [[m[i][j] if j != 2 else v[i] for j in range(3)] for i in range(3)]
            z = det(replaced) / base + sum(world[i].z for i in _KNUCKLES) * 100.0 / len(_KNUCKLES)
            if 5.0 < z < 300.0:
                return z
    palm_px = math.hypot((points[9].x - points[0].x) * width, (points[9].y - points[0].y) * height)
    return None if palm_px < 4.0 else focal * 8.5 / palm_px


def assess_mouth(
    hand: Sequence[Any] | None,
    world_hand: Sequence[Any] | None,
    face: Sequence[Any] | None,
    width: int,
    height: int,
    require_eye_contact: bool = True,
) -> MouthReading | None:
    """Judge one frame. None means "cannot tell" (no usable face)."""
    frame = face_frame(face, width, height)
    if frame is None:
        return None
    eyes = frame.eye_contact() or not require_eye_contact
    if hand is None or len(hand) < 21:
        return MouthReading(False, False, False, eyes, "no hand")

    points = [_as_point(hand[i]) for i in _KNUCKLES]
    u = sum(p.x for p in points) / len(points) * width
    v = sum(p.y for p in points) / len(points) * height
    focal = FOCAL_RATIO * width
    ray = _unit(((u - width / 2.0) / focal, (v - height / 2.0) / focal, 1.0))
    assert ray is not None

    # Closest approach between the camera ray and the corridor mouth -> forward.
    end = _add(frame.mouth, _mul(frame.forward, CORRIDOR_CM))
    end = (end[0], end[1], max(8.0, end[2]))
    best: tuple[float, float, float, Vec] | None = None
    for step in range(25):
        point = _add(frame.mouth, _mul(_sub(end, frame.mouth), step / 24.0))
        miss = _sub(_mul(ray, _dot(point, ray)), point)
        lateral = _dot(miss, frame.right)
        vertical = _dot(miss, frame.down)
        score = (lateral / ENTER_LATERAL_CM) ** 2 + (vertical / ENTER_BELOW_CM) ** 2
        if best is None or score < best[0]:
            best = (score, lateral, vertical, point)
    assert best is not None
    _, lateral, vertical, point = best

    depth = hand_depth_cm(hand, world_hand, width, height)
    depth_error = 0.0 if depth is None else depth - point[2]

    def inside(lat: float, above: float, below: float, deep: float) -> bool:
        limit = below if vertical > 0 else above
        return (lateral / lat) ** 2 + (vertical / limit) ** 2 <= 1.0 and abs(depth_error) <= deep

    in_entry = inside(ENTER_LATERAL_CM, ENTER_ABOVE_CM, ENTER_BELOW_CM, ENTER_DEPTH_CM)
    in_hold = inside(HOLD_LATERAL_CM, HOLD_ABOVE_CM, HOLD_BELOW_CM, HOLD_DEPTH_CM)

    index = (finger_curls_3d(world_hand) or finger_curls(hand) or [0.0])[0]
    closed = fist_pose(hand, ENTER_CURL, world_hand=world_hand) and index >= POINTING_CURL
    still_closed = fist_pose(hand, HOLD_CURL, world_hand=world_hand)

    # "Around the face": within 16 cm of the mouth as the camera sees it.
    mouth_u = width / 2.0 + frame.mouth[0] * focal / frame.mouth[2]
    mouth_v = height / 2.0 + frame.mouth[1] * focal / frame.mouth[2]
    near_face = (still_closed or closed) and math.hypot(u - mouth_u, v - mouth_v) <= 16.0 * focal / frame.mouth[2]

    enter = closed and in_entry and eyes and abs(frame.head_yaw) <= MAX_HEAD_YAW_DEG
    if enter:
        reason = "fist in front of mouth"
    elif not closed:
        reason = "not a fist"
    elif not in_entry:
        reason = "not in front of the lips"
    else:
        reason = "no eye contact"
    return MouthReading(enter, still_closed and in_hold, near_face, eyes, reason, lateral, vertical)


class DictationLatch:
    """One gesture, one session.

    After a session ends, the next one needs a fresh gesture: the hand must be
    seen gone, open, or away from the mouth for `REARM_MS` first. A face that
    cannot be read proves nothing, so it does not re-arm.
    """

    def __init__(self, rearm_ms: int = REARM_MS) -> None:
        self.rearm_ms = rearm_ms
        self.spent = False
        self._was_listening = False
        self._released_since: int | None = None
        self._eyes_at: int | None = None

    def update(
        self,
        now_ms: int,
        reading: MouthReading | None,
        hand_present: bool,
        listening: bool,
    ) -> bool:
        """Return whether the machine should see a hand "at the mouth"."""
        if self._was_listening and not listening:
            self.spent = True
            self._released_since = None
        self._was_listening = listening

        if listening:
            # An unreadable face is the fist hiding it: keep going while a hand is there.
            return hand_present if reading is None else reading.hold

        if self.spent:
            released = not hand_present or (reading is not None and not reading.hold)
            if not released:
                self._released_since = None
            else:
                if self._released_since is None:
                    self._released_since = now_ms
                if now_ms - self._released_since >= self.rearm_ms:
                    self.spent = False
            if self.spent:
                return False

        if reading is None:
            return False
        if reading.eye_contact:
            self._eyes_at = now_ms
        if reading.enter:
            return True
        # Everything but the eyes was right, and they were on us a moment ago.
        recent = self._eyes_at is not None and now_ms - self._eyes_at <= EYE_CONTACT_MEMORY_MS
        return recent and reading.reason == "no eye contact"
