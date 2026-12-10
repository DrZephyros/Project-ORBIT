"""A synthetic hand with real proportions, for testing pose detectors.

Why this exists: the fixtures in `test_gesture.py` are hand-placed landmark
coordinates that sit square to the camera. A pose test written against those
cannot show what happens when a hand is tipped 40 degrees towards the camera,
which is when the projection foreshortens the fingers - and that is exactly the
case that kept being reported as "the peace sign only works if I cross my
fingers".

This model is built the other way round: a metric hand (palm length = 1) whose
finger joints are bent by an angle, rotated in 3D, and only then projected. Depth
errors can be injected too, because MediaPipe's weakest estimate is the fingertip
of a finger folded behind the palm - the fingertip it cannot see.

Not a physical simulation. It is a *plausible* hand: knuckle spacing and
phalange lengths are in the right ratios, flexion is applied at the joints, and
the projection is a real perspective divide.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class P:
    """Minimal landmark: the geometry module only needs x/y/z."""

    x: float
    y: float
    z: float = 0.0


# Knuckles, in palm units, wrist at the origin, +z out of the palm (towards the
# camera). These are the ratios of a real hand: the index knuckle sits about a
# third of a palm width to one side and slightly lower than the middle one.
MCPS = {
    "index": (-0.34, 0.92, 0.05),
    "middle": (0.00, 1.00, 0.00),
    "ring": (0.30, 0.95, 0.00),
    "pinky": (0.56, 0.85, 0.00),
}
SPLAY = {"index": -0.16, "middle": 0.0, "ring": 0.16, "pinky": 0.34}
# Proximal, middle and distal phalanx, again in palm lengths.
SEGMENTS = (0.45, 0.27, 0.20)
THUMB = [(-0.42, 0.30, 0.28), (-0.66, 0.46, 0.34), (-0.80, 0.58, 0.30), (-0.90, 0.66, 0.24)]
FINGER_SLOTS = {
    "index": (5, 6, 7, 8),
    "middle": (9, 10, 11, 12),
    "ring": (13, 14, 15, 16),
    "pinky": (17, 18, 19, 20),
}
TIP_SLOT = {"index": 8, "middle": 12, "ring": 16, "pinky": 20}

# Flexion angles, degrees per joint (knuckle, middle joint, end joint).
STRAIGHT = (4, 4, 4)
FOLDED = (72, 78, 62)
RELAXED_V = (14, 12, 8)


def _norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
    m = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) or 1.0
    return (v[0] / m, v[1] / m, v[2] / m)


def _finger(mcp, splay: float, flex_deg: tuple[float, ...]):
    """Chain of (mcp, pip, dip, tip) for one finger at the given flexion."""
    out = [mcp]
    pos = list(mcp)
    angle = math.radians(flex_deg[0])
    direction = _norm((splay, math.cos(angle), math.sin(angle)))
    for i, length in enumerate(SEGMENTS):
        if i > 0:
            angle += math.radians(flex_deg[i])
            # The splay flattens out down the finger, as a real one does.
            direction = _norm((splay * max(0.0, 1.0 - i / 2), math.cos(angle), math.sin(angle)))
        pos = [
            pos[0] + direction[0] * length,
            pos[1] + direction[1] * length,
            pos[2] + direction[2] * length,
        ]
        out.append(tuple(pos))
    return out


def build_hand(flex: dict[str, tuple[float, ...]]):
    """21 landmarks in MediaPipe order, palm units, +z out of the palm."""
    hand: list[P | None] = [None] * 21
    hand[0] = P(0.0, 0.0, 0.0)
    for name, slots in FINGER_SLOTS.items():
        for slot, point in zip(slots, _finger(MCPS[name], SPLAY[name], flex[name])):
            hand[slot] = P(*point)
    for slot, point in zip((1, 2, 3, 4), THUMB):
        hand[slot] = P(*point)
    return hand


def rotate(points, pitch_deg: float = 0.0, yaw_deg: float = 0.0, roll_deg: float = 0.0):
    """Rotate a hand: roll in the palm plane, pitch towards the camera, yaw edge-on."""
    p, y, r = (math.radians(a) for a in (pitch_deg, yaw_deg, roll_deg))
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    cr, sr = math.cos(r), math.sin(r)
    out = []
    for pt in points:
        x = pt.x * cr - pt.y * sr
        yy = pt.x * sr + pt.y * cr
        z = pt.z
        yy, z = yy * cp - z * sp, yy * sp + z * cp
        x, z = x * cy + z * sy, -x * sy + z * cy
        out.append(P(x, yy, z))
    return out


def project(points, distance: float = 7.0, focal: float = 1.0):
    """Perspective projection to normalised image coordinates, as MediaPipe reports."""
    return [
        P(0.5 + focal * pt.x / (distance + pt.z), 0.5 - focal * pt.y / (distance + pt.z))
        for pt in points
    ]


def with_depth_error(points, fingers=("ring", "pinky"), forward: float = 0.55):
    """Push folded fingertips *towards the camera*, the way a bad depth guess does.

    A finger folded behind the palm has no visible tip, so its estimated depth is
    a guess and it commonly lands in front of the palm instead of behind it. The
    curl ratio then measures a long span through space and calls the folded finger
    extended. This reproduces that exactly.
    """
    out = [P(pt.x, pt.y, pt.z) for pt in points]
    for name in fingers:
        out[TIP_SLOT[name]] = P(out[TIP_SLOT[name]].x, out[TIP_SLOT[name]].y, forward)
    return out


# Named poses, ready to build.
V = {"index": STRAIGHT, "middle": STRAIGHT, "ring": FOLDED, "pinky": FOLDED}
V_RELAXED = {"index": RELAXED_V, "middle": RELAXED_V, "ring": FOLDED, "pinky": FOLDED}
OPEN = {name: STRAIGHT for name in FINGER_SLOTS}
FIST = {name: FOLDED for name in FINGER_SLOTS}
THREE_UP = {"index": STRAIGHT, "middle": STRAIGHT, "ring": STRAIGHT, "pinky": FOLDED}
# Ring finger following the middle one is very common in a real V sign.
V_RING_FOLLOWS = {"index": STRAIGHT, "middle": STRAIGHT, "ring": (40, 45, 35), "pinky": FOLDED}
