"""Diagnostic: how the peace-sign and left-pinch detectors behave on a modelled hand.

Builds the synthetic hand from `services/gestures/tests/peace_hand_model.py`
(metric proportions, bent at the joints), rotates it, and projects it, so the
numbers below are what the detectors see through a camera rather than what they
see on a hand-drawn fixture.

Why: the peace sign was reported as working *only* when the fingers were crossed.
That is a landmark-estimer effect, not a hand effect - a folded fingertip is
hidden behind the palm, so its depth is guessed, and when the guess puts it in
front of the palm the curl ratio calls the folded finger extended. This script
shows the pose detectors with and without that error.

Usage:  python tools/peace_probe.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "gestures"))
sys.path.insert(0, str(ROOT / "services" / "gestures" / "tests"))

import peace_hand_model as model  # noqa: E402
from orbit_gestures import geometry as g  # noqa: E402

ANGLES = (-45, -25, 0, 25, 45)
YAWS = (-20, 0, 20)
ROLLS = (-20, 0, 20)


def scenes(flex, depth_error=False):
    for pitch in ANGLES:
        for yaw in YAWS:
            for roll in ROLLS:
                world = model.rotate(model.build_hand(flex), pitch, yaw, roll)
                if depth_error:
                    world = model.with_depth_error(world)
                yield model.project(world), world


def count(flex, expect, depth_error=False):
    ok = wrong = 0
    first_miss = ""
    for image, world in scenes(flex, depth_error):
        got = g.peace_sign_pose(image, world, handedness="Left")
        if got == expect:
            ok += 1
        else:
            wrong += 1
            if not first_miss:
                first_miss = (
                    f"reach={g.finger_reach(world)} "
                    f"curls={[round(c, 2) for c in g.finger_curls_3d(world)]}"
                )
    return ok, wrong, first_miss


def report(label, flex, expect, depth_error=False):
    ok, wrong, miss = count(flex, expect, depth_error)
    verdict = "PASS" if wrong == 0 else "FAIL"
    print(f"{verdict}  {label:52s} {ok:3d} ok / {wrong:3d} wrong")
    if miss:
        print(f"        first miss: {miss}")


print("peace sign, palm square-on and tipped (the reported failure is the last block)")
report("plain V sign", model.V, True)
report("relaxed V sign", model.V_RELAXED, True)
report("V sign with the ring finger following the middle", model.V_RING_FOLLOWS, True)
report("V sign where the folded tips read as in front (old bug)", model.V, True, depth_error=True)
report("open hand", model.OPEN, False)
report("fist", model.FIST, False)
report("three fingers up", model.THREE_UP, False)

print("\nwhat the old curl-only rule did with the depth error (lower is the bug):")
old_pass = 0
total = 0
for image, world in scenes(model.V, depth_error=True):
    curls = g.finger_curls_3d(world)
    total += 1
    old_pass += bool(
        curls[0] <= 0.55
        and curls[1] <= 0.55
        and min(curls[2], curls[3]) >= 0.37
        and (curls[2] + curls[3]) / 2 >= 0.40
        and ((curls[2] + curls[3]) / 2 - (curls[0] + curls[1]) / 2) >= 0.20
    )
print(f"  curl-only accepted {old_pass}/{total} angles; reach + curl accepts all of them")

print("\nreach, tip-to-wrist in palm lengths (extended ~1.9, folded ~1.0):")
for label, flex in (("V sign", model.V), ("open hand", model.OPEN), ("fist", model.FIST)):
    reach = g.finger_reach(model.build_hand(flex))
    assert reach is not None
    print(f"  {label:10s} index {reach[0]:.2f}  middle {reach[1]:.2f}  ring {reach[2]:.2f}  pinky {reach[3]:.2f}")

print("\nleft-hand switcher pinch: frames until the latch closes on a held pose")
from test_gesture import make_folded_three_finger_pinch  # noqa: E402

for smooth in (50.0, 80.0):
    latch = g.PinchLatch(smooth_ms=smooth)
    pinch = make_folded_three_finger_pinch()
    frames = 0
    while frames < 40:
        frames += 1
        if latch.update(pinch, None, frames * 33):
            break
    print(f"  smooth_ms={smooth:5.1f} -> {frames} frames ({frames * 33} ms) to reach the raw pose")

print("\nWhat actually changed for responsiveness is not the smoothing: a real")
print("three-finger pinch measures 0.04 / 0.08 against an entry gate of 0.50, so the")
print("gate is nowhere near the delay. The blockers that were removed are the left")
print("palm-facing gate (it dropped the whole pinch when the wrist rolled), the")
print("fist veto that fired on the very frames the pinch was forming, and the entry")
print("threshold itself (0.45 -> 0.50, hold 0.70 -> 0.78).")

print("\norientation gate: the same V sign, presented six ways")
for label, (pitch, yaw, roll) in (
    ("palm at the camera, upright", (0, 0, 0)),
    ("tilted 35 degrees off upright", (0, 0, 35)),
    ("held sideways", (0, 0, 90)),
    ("upside down", (0, 0, 180)),
    ("turned away (back of the hand)", (0, 180, 0)),
    ("edge-on", (0, 90, 0)),
):
    world = model.rotate(model.build_hand(model.V), pitch, yaw, roll)
    image = model.project(world)
    ok, palm, tilt = g.peace_orientation(image, world, handedness="Left")
    accepted = g.peace_sign_pose(image, world, handedness="Left")
    print(
        f"  {label:32s} palm {palm:+.2f}  tilt {tilt:5.1f} deg  "
        f"-> {'ACCEPTED' if accepted else 'refused'}"
    )
