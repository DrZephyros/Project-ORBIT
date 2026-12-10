"""Does running the face landmarker on its own thread actually overlap the hand?

`tracker.py` moves the face landmarker to a second thread so the two run
"alongside" each other, and reuses the last face on the frames in between
(`FACE_INTERVAL_FRAMES = 3`). The live log says the hand's inference time is
46 ms alone but **94 ms** on every face frame:

    slow frame: ... fps 22.2 ... hand 94 ms, face 0 ms ... hands=1

94 = 46 + 48. That is the signature of the two calls *serialising*, not
overlapping - most likely the GIL, which pybind11 holds across a `detect_*`
call unless the binding explicitly releases it. If that is what happens, the
second thread buys nothing and costs a doubled frame every third frame; running
the face serially every sixth frame would be strictly better.

This probe measures it directly with the real models:

    py -3 tools/infer_concurrency_probe.py [frames]

It needs no camera (the landmarkers are fed the same synthetic frame as
`latency_probe.py`), so it can run while the app is using the webcam.
"""

from __future__ import annotations

import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "gestures"))
sys.path.insert(0, str(ROOT / "services" / "gestures" / "tests"))
sys.path.insert(0, str(ROOT / "tools"))

import numpy as np  # noqa: E402

import mediapipe as mp  # noqa: E402
from mediapipe.tasks.python import vision  # noqa: E402
from mediapipe.tasks.python.core.base_options import BaseOptions  # noqa: E402

from latency_probe import build_image  # noqa: E402
from orbit_gestures.tracker import ensure_models  # noqa: E402

MODELS_DIR = ROOT / "services" / "gestures" / "models"
FRAMES = int(sys.argv[1]) if len(sys.argv) > 1 else 20


def hand_opts() -> "vision.HandLandmarkerOptions":
    return vision.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(ensure_models(MODELS_DIR)["hand"])),
        running_mode=vision.RunningMode.VIDEO,
        num_hands=4,
        min_hand_detection_confidence=0.45,
        min_hand_presence_confidence=0.45,
        min_tracking_confidence=0.45,
    )


def face_opts() -> "vision.FaceLandmarkerOptions":
    return vision.FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(ensure_models(MODELS_DIR)["face"])),
        running_mode=vision.RunningMode.VIDEO,
        num_faces=1,
        min_face_detection_confidence=0.5,
        min_face_presence_confidence=0.5,
        min_tracking_confidence=0.5,
        output_facial_transformation_matrixes=True,
    )


def median(times: list[float]) -> float:
    return statistics.median(times)


def main() -> int:
    image = build_image(640, 480)
    hand = vision.HandLandmarker.create_from_options(hand_opts())
    face = vision.FaceLandmarker.create_from_options(face_opts())
    # Warm both graphs. The first call builds the XNNPACK arena and is 5-10x the
    # steady state; timing it would dominate a 20-frame run.
    for i in range(3):
        hand.detect_for_video(image, i * 33)
    t = 0
    for i in range(3):
        face.detect_for_video(image, (i + 1) * 33)

    hand_only: list[float] = []
    for i in range(FRAMES):
        start = time.perf_counter()
        hand.detect_for_video(image, (i + 10) * 33)
        hand_only.append((time.perf_counter() - start) * 1000)

    face_only: list[float] = []
    for i in range(FRAMES):
        start = time.perf_counter()
        face.detect_for_video(image, (i + 40) * 33)
        face_only.append((time.perf_counter() - start) * 1000)

    # Exactly what the tracker does: submit the face, then block on the hand.
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="probe-face")
    concurrent: list[float] = []
    totals: list[float] = []
    for i in range(FRAMES):
        stamp = (i + 100) * 33
        start = time.perf_counter()
        future = pool.submit(face.detect_for_video, image, stamp)
        hand.detect_for_video(image, stamp)
        concurrent.append((time.perf_counter() - start) * 1000)
        future.result()
        totals.append((time.perf_counter() - start) * 1000)
    pool.shutdown(wait=True)

    # The alternative: no thread, the face skipped on most frames.
    serial_face = median(face_only)
    serial_hand = median(hand_only)
    print(f"\nlandmarkers on 640x480, {FRAMES} frames, warm")
    print(f"  hand alone             median {serial_hand:6.1f} ms")
    print(f"  face alone             median {serial_face:6.1f} ms")
    print(f"  hand while face thread median {median(concurrent):6.1f} ms "
          f"(p90 {sorted(concurrent)[int(len(concurrent) * 0.9) - 1]:.1f})")
    print(f"  both finished          median {median(totals):6.1f} ms")
    print()
    if median(concurrent) > serial_hand * 1.5:
        print(
            "VERDICT: the two calls serialise - the second thread overlaps nothing.\n"
            f"         A face frame costs {median(concurrent):.0f} ms of hand latency\n"
            f"         instead of {serial_hand:.0f} ms. Run the face on the hand thread,\n"
            "         less often, and the hand frames stay flat."
        )
    else:
        print(
            "VERDICT: they overlap - the second thread does help, and a slow face\n"
            "         frame is not stealing hand latency."
        )
    return 0


if __name__ == "__main__":
    t0 = time.perf_counter()
    code = main()
    print(f"\ntotal {time.perf_counter() - t0:.1f} s")
    raise SystemExit(code)
