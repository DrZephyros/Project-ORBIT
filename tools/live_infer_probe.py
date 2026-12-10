"""What the hand landmarker does on *live* frames, before the tracker filters.

The service log says a frame with a hand in view takes 78-110 ms of inference
while `tools/latency_probe.py` measures the same model at ~13 ms on a synthetic
image. The difference is not the machine - it is that MediaPipe runs the
landmarker *once per detected hand box*, and the tracker asks for
`num_hands=4` with a loose 0.45 detection threshold. The log shows frames
reporting `hands=1` that cost 46 ms and frames reporting `hands=2` that cost
94 ms, and frames reporting `hands=0` that still cost 78 ms - the third of those
cannot be a real hand, only palm boxes found in the scene and thrown away later.

This probe opens the camera and prints, per frame, how many detections
MediaPipe produced and how long the call took, so the cost can be attributed to
detections rather than guessed at.

    py -3 tools/live_infer_probe.py [frames]

Stop the gesture service (or the app) first: only one process can hold the
webcam.
"""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "gestures"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import mediapipe as mp  # noqa: E402
from mediapipe.tasks.python import vision  # noqa: E402
from mediapipe.tasks.python.core.base_options import BaseOptions  # noqa: E402

from orbit_gestures.tracker import ensure_models  # noqa: E402

MODELS_DIR = ROOT / "services" / "gestures" / "models"
FRAMES = int(sys.argv[1]) if len(sys.argv) > 1 else 60
DETECTION_CONFIDENCE = float(sys.argv[2]) if len(sys.argv) > 2 else 0.45
# What `tracker.py` resizes to before inference; the probe must feed the same size
# or it measures a different workload.
TARGET_W, TARGET_H = 640, 480


def main() -> int:
    paths = ensure_models(MODELS_DIR)
    landmarker = vision.HandLandmarker.create_from_options(
        vision.HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(paths["hand"])),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=4,
            min_hand_detection_confidence=DETECTION_CONFIDENCE,
            min_hand_presence_confidence=DETECTION_CONFIDENCE,
            min_tracking_confidence=DETECTION_CONFIDENCE,
        )
    )

    capture = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    capture.set(cv2.CAP_PROP_FPS, 30)
    if not capture.isOpened():
        print("camera busy or missing")
        return 1

    samples: list[tuple[int, float]] = []
    stamp = 0
    source_shape = None
    for _ in range(FRAMES + 3):  # three warm-up frames, discarded
        ok, frame = capture.read()
        if not ok:
            continue
        # The service resizes every frame to 640x480 before inference, so a probe
        # that feeds the camera's native size measures a different workload. This
        # was the whole of a "the model is 5x slower in the app" difference: the
        # device here hands out 1280x720 unless asked twice.
        if source_shape is None:
            source_shape = frame.shape[1], frame.shape[0]
        if (frame.shape[1], frame.shape[0]) != (TARGET_W, TARGET_H):
            frame = cv2.resize(frame, (TARGET_W, TARGET_H), interpolation=cv2.INTER_AREA)
        stamp += 33
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        start = time.perf_counter()
        result = landmarker.detect_for_video(image, stamp)
        elapsed = (time.perf_counter() - start) * 1000
        if len(samples) < FRAMES and _ > 2:
            samples.append((len(result.hand_landmarks), elapsed))
    capture.release()

    if not samples:
        print("no frames")
        return 1

    for count, elapsed in samples:
        print(f"  detections={count}  {elapsed:5.1f} ms{'  <- multiple landmarker runs' if count > 1 else ''}")

    times = [elapsed for _, elapsed in samples]
    by_count: dict[int, list[float]] = {}
    for count, elapsed in samples:
        by_count.setdefault(count, []).append(elapsed)
    print(
        f"\nsource {source_shape[0]}x{source_shape[1]} -> {TARGET_W}x{TARGET_H} "
        f"(the service's size), {FRAMES} frames"
    )
    print(
        f"median {statistics.median(times):.1f} ms, ",
        f"p90 {sorted(times)[int(len(times) * 0.9) - 1]:.1f} ms, ",
        f"frames with >1 detection: {sum(1 for c, _ in samples if c > 1)}/{len(samples)}",
    )
    for count in sorted(by_count):
        print(f"  {count} detection(s): median {statistics.median(by_count[count]):.1f} ms "
              f"({len(by_count[count])} frame(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
