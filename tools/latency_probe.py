"""Measure where a gesture frame actually goes.

Run from the repo root:

    py -3 tools/latency_probe.py [frames]

The service targets 30 fps, so a frame has 33 ms to spend. This prints how much
of that the two MediaPipe landmarkers take on *this* machine and how much the
pure-Python gesture pipeline adds, which is the difference between "the code got
slower" and "the inference was never fast enough".

Needs no camera: the landmarkers are fed a synthetic frame, so this runs even
while another app holds the webcam.
"""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "gestures"))
sys.path.insert(0, str(ROOT / "services" / "gestures" / "tests"))

import numpy as np  # noqa: E402

import mediapipe as mp  # noqa: E402
from mediapipe.tasks.python import vision  # noqa: E402
from mediapipe.tasks.python.core.base_options import BaseOptions  # noqa: E402

from orbit_gestures.tracker import ensure_models  # noqa: E402
from serve import raise_process_priority  # noqa: E402

MODELS_DIR = ROOT / "services" / "gestures" / "models"

FRAMES = int(sys.argv[1]) if len(sys.argv) > 1 else 30


def build_image(width: int, height: int) -> "mp.Image":
    """A face-and-hand-like image: gradient background plus bright blobs.

    Real content is not needed - the cost of the landmarker is per pixel, not per
    subject - but a flat black frame is refused by the detector, so this keeps the
    work honest.
    """
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    rgb = np.stack(
        [
            (xx / width * 90 + 40),
            (yy / height * 90 + 40),
            ((xx + yy) / (width + height) * 90 + 30),
        ],
        axis=-1,
    )
    cx, cy = width * 0.5, height * 0.45
    blob = np.exp(-(((xx - cx) / (width * 0.10)) ** 2 + ((yy - cy) / (height * 0.16)) ** 2))
    rgb += (blob * 150)[..., None]
    return mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb.astype(np.uint8)))


def time_landmarker(label: str, landmarker, image, frames: int) -> None:
    # A warm-up call: MediaPipe builds graphs on the first frame, and the first
    # one always measures 5-10x the steady state. Timing it would be dishonest.
    landmarker.detect_for_video(image, 0)
    times = []
    for i in range(frames):
        start = time.perf_counter()
        landmarker.detect_for_video(image, (i + 1) * 33)
        times.append((time.perf_counter() - start) * 1000)
    print(
        f"  {label:22s} median {statistics.median(times):6.1f} ms   "
        f"p90 {sorted(times)[int(len(times) * 0.9) - 1]:6.1f} ms   "
        f"max {max(times):6.1f} ms"
    )
    return statistics.median(times)


def time_python_pipeline(frames: int) -> None:
    """The gesture code that runs on top of the landmarks, on fixed input.

    Fed with one synthetic hand so nothing is skipped: if this number is small the
    per-frame work the service added is not what the user is feeling.
    """
    from orbit_gestures.geometry import detect_fist, detect_pointer, peace_sign_pose

    import peace_hand_model as model

    world = model.build_hand(model.V)
    image = model.project(world)
    flat = [(p.x, p.y, p.z) for p in image]
    flat_world = [(p.x, p.y, p.z) for p in world]

    detect_pointer(flat, confidence=1.0, was_pinching=False, world_hand=flat_world)
    times = []
    for _ in range(frames):
        start = time.perf_counter()
        detect_pointer(flat, confidence=1.0, was_pinching=False, world_hand=flat_world)
        detect_fist(flat, None)
        peace_sign_pose(flat, flat_world, handedness="Right")
        times.append((time.perf_counter() - start) * 1000)
    print(
        f"  {'gesture pipeline':22s} median {statistics.median(times):6.2f} ms   "
        f"p90 {sorted(times)[int(len(times) * 0.9) - 1]:6.2f} ms"
    )


def time_sleep_granularity() -> None:
    """How accurate is the call the service paces itself with?

    Windows schedules timers on a 15.625 ms tick, and `asyncio.sleep` goes through
    it. The service sleeps the remainder of every frame's 33 ms budget, so on a
    machine with a 15.6 ms timer the *whole* pipeline quantises: a 21 ms ask
    becomes a 31 ms wait, the loop runs at 23-26 fps instead of 30, and every
    gesture - cursor, pinch, peace hold - inherits the jitter.

    `timeBeginPeriod(1)` is the fix the service now applies for its own lifetime.
    This measures the difference on the machine it runs on.
    """
    import asyncio
    import ctypes

    async def measure(count: int = 40) -> list[float]:
        samples = []
        for _ in range(count):
            start = time.perf_counter()
            await asyncio.sleep(0.020)
            samples.append((time.perf_counter() - start) * 1000)
        return samples

    def describe(label: str, samples: list[float]) -> None:
        samples = sorted(samples)
        print(
            f"  {label:28s} median {samples[len(samples) // 2]:6.2f} ms   "
            f"max {samples[-1]:6.2f} ms"
        )

    try:
        describe("sleep(20 ms), default", asyncio.run(measure()))
        winmm = ctypes.WinDLL("winmm")
        winmm.timeBeginPeriod(1)
        try:
            describe("sleep(20 ms), 1 ms timer", asyncio.run(measure()))
        finally:
            winmm.timeEndPeriod(1)
    except (AttributeError, OSError):
        print("  not Windows: timer granularity is not a concern here")


def main() -> int:
    print(f"scheduler: {raise_process_priority()}")
    paths = ensure_models(MODELS_DIR)
    hand_opts = vision.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(paths["hand"])),
        running_mode=vision.RunningMode.VIDEO,
        num_hands=4,
        min_hand_detection_confidence=0.45,
        min_hand_presence_confidence=0.45,
        min_tracking_confidence=0.45,
    )
    face_opts = vision.FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(paths["face"])),
        running_mode=vision.RunningMode.VIDEO,
        num_faces=1,
        min_face_detection_confidence=0.5,
        min_face_presence_confidence=0.5,
        min_tracking_confidence=0.5,
        output_facial_transformation_matrixes=True,
    )
    hand = vision.HandLandmarker.create_from_options(hand_opts)
    face = vision.FaceLandmarker.create_from_options(face_opts)

    image = build_image(640, 480)
    print(f"\nlandmarkers on 640x480, {FRAMES} frames, warm")
    hand_ms = time_landmarker("hand landmarker", hand, image, FRAMES)
    face_ms = time_landmarker("face landmarker", face, image, FRAMES)
    total = hand_ms + face_ms
    print(
        f"\n  inference total        {total:6.1f} ms per frame  ->  "
        f"{1000 / total:5.1f} fps ceiling for the camera loop"
    )

    print("\nframe pacing: what one `asyncio.sleep` actually costs")
    time_sleep_granularity()

    print("\npure-Python gesture work on top of that")
    time_python_pipeline(FRAMES)

    print(
        "\nThe service also runs, every frame: resize + JPEG encode of the preview,\n"
        "the status JSON, and a websocket send to the desktop. Those are measured\n"
        "by the live status line (`fps`, `previewMs`) rather than here.\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
