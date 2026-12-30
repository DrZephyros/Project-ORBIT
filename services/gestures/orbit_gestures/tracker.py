"""Camera capture and MediaPipe landmark extraction.

Runs entirely on this laptop. No frame, landmark or image ever leaves the
device — the only thing that goes over the wire is a small JSON status message.

Model files are downloaded once into `models/` and cached. They are the official
MediaPipe float16 bundles.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import vision
from mediapipe.tasks.python.core.base_options import BaseOptions

from .exposure import AUTO, ExposureGovernor
from .geometry import swap_handedness

MODELS = {
    "hand": (
        "hand_landmarker.task",
        "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task",
    ),
    "face": (
        "face_landmarker.task",
        "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
    ),
}


@dataclass
class FrameResult:
    """What one processed frame produced."""

    hands: list[list[Any]] = field(default_factory=list)
    world_hands: list[list[Any]] = field(default_factory=list)
    """Metric 3D landmarks in metres, origin at the hand's centre.

    The normalised `hands` are 2D-plus-relative-depth in image space, which is not
    enough to know which way the palm faces. These are real 3D, so the palm's
    surface normal can be computed and a ray cast from it.
    """
    faces: list[list[Any]] = field(default_factory=list)
    face_matrices: list[Any] = field(default_factory=list)
    """Per-face 4x4 pose matrix, aligned with ``faces``.

    Maps MediaPipe's canonical face model into camera space, so its third column
    is the direction the face is pointing. This is the only reliable way to get
    a head *orientation* — landmark positions give a shape, not a pose, and a
    face turned to the side looks much like a narrower face.
    """
    hand_labels: list[str] = field(default_factory=list)
    """MediaPipe's handedness label per detected hand, e.g. ``"Right"``.

    Aligned with ``hands`` and ``world_hands``. The pointer follows the right
    palm specifically, so the caller needs to know which entry is which rather
    than assuming index 0.
    """
    hand_scores: list[float] = field(default_factory=list)
    """Confidence of each hand, aligned with ``hand_labels``."""
    hand_confidence: float = 0.0
    face_confidence: float = 0.0
    width: int = 0
    height: int = 0
    success: bool = False
    frame_mean: float = 0.0
    """Mean brightness (0-255) of the frame the landmarkers just saw.

    Windows can hand a process a stream that reads successfully but contains
    nothing but black frames — typically when another app still holds the camera
    at the moment we open it. MediaPipe then finds no hand and no face, which is
    indistinguishable from "nobody is at the desk" unless the frame itself is
    measured. The service watches this value and reopens the device when it
    stays at zero.
    """


def ensure_models(models_dir: Path) -> dict[str, Path]:
    """Download model bundles on first use, atomically, and cache them."""
    import urllib.request

    models_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for key, (filename, url) in MODELS.items():
        target = models_dir / filename
        paths[key] = target
        if target.exists() and target.stat().st_size > 100_000:
            continue
        tmp = target.with_suffix(target.suffix + ".part")
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - fixed official URL
            data = response.read()
        if len(data) < 100_000:
            raise RuntimeError(f"Model download for {key} looked truncated ({len(data)} bytes)")
        tmp.write_bytes(data)
        tmp.replace(target)
    return paths


# Never hand out frames faster than this. Some devices deliver 60 fps and the
# landmarkers cost ~12 ms each, so processing all of them is a pinned core -
# which reads as the whole machine stuttering rather than as a gesture bug. The
# grabber still reads every frame; it just holds one back until the interval has
# passed, and the wait overlaps the next read.
CAMERA_FRAME_INTERVAL_MS = 1000.0 / 30.0

# Frame sizes to negotiate, largest first.
#
# Measured on this machine: 640x480 in YUY2 delivered **21.6 fps** while the
# driver reported 30, and the frame-time split put the blame on the device
# (`waited 45 ms`, `work 12 ms`). 640x480 raw is ~18 MB/s, which many USB webcams
# cannot push at 30 fps, so they quietly run slower. MJPG would fix it and this
# camera refuses MJPG (it negotiated back to fourcc=YUY2), so the remaining lever
# is the frame size: the same camera at a smaller size fits the link.
#
# The landmarkers do not care about the extra pixels - MediaPipe rescales to its
# own input either way - and a hand covers a larger share of a smaller frame, so
# detection is not worse. The cost is a softer camera preview.
CAMERA_SIZES = ((640, 480), (480, 360), (320, 240))
CAMERA_TARGET_FPS = 30.0
# Below this the device did not really grant the rate it reported, so the next
# smaller size is tried. 25 leaves room for frame-to-frame jitter around 30.
CAMERA_MIN_USABLE_FPS = 25.0
# How long a candidate may take to prove itself.
#
# The size negotiation used to read 16 frames from every candidate with no
# bound at all. A driver that was still releasing the device answered about one
# frame per second, so *one* candidate took 16 seconds, the three of them took
# most of a minute, and the desktop's 30 s connect timeout fired while the
# camera was still being negotiated. That is why the app reported a failed
# gesture service and then "magically" connected a minute later. Measuring for
# at most this long, and falling back to the first stream that opened, keeps
# startup to a second or two whatever the driver does.
CAMERA_MEASURE_BUDGET_S = 1.2
CAMERA_MEASURE_FRAMES = 10
# Hard ceiling on the whole size negotiation, warm-up included.
#
# In a dark room this camera spends about a second per frame (the driver trades
# frame rate for exposure), and the warm-up reads used to happen *outside* the
# measurement budget: four blocking reads per candidate, a retry, three
# candidates, and startup reached 38 s - past the desktop's 30 s connect timeout
# again. A single deadline covers opening, warm-up, measurement and retry, so the
# service comes up and lets the frame grabber's recovery handle a bad device.
CAMERA_NEGOTIATE_BUDGET_S = 5.0
# A stream that cannot even produce this many frames in the budget is not usable;
# keep the first stream that opened rather than burning the whole budget on
# every size.
CAMERA_MIN_MEASURED_FPS = 3.0
# The face landmarker runs on its own thread, in parallel with the hand
# landmarker, and only every Nth frame.
#
# Live measurement on this machine: hand 62-94 ms and face 16-47 ms per frame,
# run back to back, which is 13-21 fps for a 30 fps camera. Nothing about the
# gestures needs the face at 30 Hz - the gaze router dwells for hundreds of
# milliseconds and the mouth-distance guard has its own hysteresis - so the face
# cost is taken off the critical path entirely: it runs alongside the hand, and
# the last reading is reused on the frames in between. Both landmarkers still
# see the same monotonically increasing video timestamps.
FACE_INTERVAL_FRAMES = 3


class FrameGrabber:
    """Reads the camera on its own thread and hands out only the newest frame.

    Two numbers explain why this exists. `capture.read()` blocks until the device
    delivers a frame (33 ms at 30 fps), and the two landmarkers need another
    ~10-15 ms. Doing both in sequence means a frame can never be processed more
    often than once per ~45 ms - **22 fps whatever the code does** - and every
    gesture inherits that latency on top of its own thresholds. That is the
    mechanical reason "all the commands are slow": nothing was wrong with the
    gesture logic, the pipeline simply could not turn over faster.

    With a grabber the wait and the work overlap, and because only the newest
    frame is kept, a slow inference pass cannot build a backlog: the next
    `next_frame()` returns the frame that is current *now*, not the one queued
    behind it.

    Reading on a thread also gets rid of the pacing sleep. `asyncio.sleep` on
    Windows is quantised to a 15.6 ms tick - measured on this machine, a 20 ms
    request takes 31 ms - so the old "sleep the remainder of the frame budget"
    loop could not hold 30 fps even with no work to do. Now the camera itself is
    the clock and the loop wakes when a frame lands.
    """

    def __init__(self, read_frame: Callable[[], tuple[bool, Any]]) -> None:
        self._read_frame = read_frame
        # Guards `_frame`; `_has_frame` is set once anything has arrived.
        self._cond = threading.Condition()
        self._frame: Any = None
        self._new = False
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self.reads = 0
        self.failures = 0
        # Device settings waiting to be applied between two reads. OpenCV's
        # capture object is not safe to `set` while another thread reads it.
        self._pending: list[Callable[[], None]] = []
        # How fast the *device* is delivering, measured in the thread that talks
        # to it. This is what separates "the camera is slow" from "our loop is
        # slow": the loop only ever sees the wait for a frame, which is the
        # difference between the two and cannot tell them apart on its own.
        self.interval_ms = 0.0
        self._last_read_at: float | None = None
        # When a frame was last handed to the caller, for `min_interval_ms`.
        self._last_out: float | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopped.clear()
        self._last_out = None
        self._thread = threading.Thread(target=self._loop, name="orbit-frame-grabber", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        with self._cond:
            # Wake a pending `next_frame` so shutdown is not delayed by a full
            # frame interval.
            self._cond.notify_all()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=1.0)

    def submit(self, action: Callable[[], None]) -> None:
        """Run `action` on the grabber thread, between two reads."""
        with self._cond:
            self._pending.append(action)

    def _run_pending(self) -> None:
        with self._cond:
            actions, self._pending = self._pending, []
        for action in actions:
            try:
                action()
            except Exception:  # noqa: BLE001 - a setting must not kill capture
                pass
            # The old rate says nothing about the new setting.
            self.interval_ms = 0.0
            self._last_read_at = None

    def _loop(self) -> None:
        while not self._stopped.is_set():
            self._run_pending()
            try:
                ok, frame = self._read_frame()
            except Exception:  # noqa: BLE001 - a dead device must not kill the thread
                ok, frame = False, None
            self.reads += 1
            now = time.monotonic()
            if self._last_read_at is not None and ok and frame is not None:
                dt_ms = (now - self._last_read_at) * 1000.0
                # Smoothed, but weighted to react within a handful of frames: the
                # question this answers is "did the rate just drop", and a long
                # time constant would hide exactly that.
                self.interval_ms = (
                    dt_ms if self.interval_ms == 0.0 else self.interval_ms * 0.7 + dt_ms * 0.3
                )
            self._last_read_at = now
            if not ok or frame is None:
                self.failures += 1
                # A camera that has been taken away returns errors immediately in
                # a loop; without this pause that is a busy spin on one core.
                self._stopped.wait(0.01)
                continue
            with self._cond:
                self._frame = frame
                self._new = True
                self._cond.notify_all()

    def next_frame(self, timeout: float = 2.0, min_interval_ms: float = 0.0) -> Any:
        """Block until the next frame, or return None if one does not arrive.

        Only frames that arrived *after* the previous call are returned, so the
        caller processes each new frame exactly once. If two arrived while it was
        busy, it gets the second: the older one is stale and dropping it is what
        keeps latency down.

        `min_interval_ms` holds a frame back until at least that long since the
        last one was handed out. The camera does not always run at 30 fps - some
        devices deliver 60 - and processing every frame at 12 ms of inference is
        a pinned core, which shows up as the whole desktop becoming sluggish
        rather than as anything wrong with a gesture. Unlike a sleep after the
        work, this wait costs no latency: it happens *before* the frame is taken,
        so the remaining wait overlaps the grabber's own read of the next frame.
        """
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                if time.monotonic() >= deadline:
                    return None
                if not self._new:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or self._stopped.is_set():
                        return None
                    self._cond.wait(min(remaining, 0.25))
                    continue
                if min_interval_ms > 0 and self._last_out is not None:
                    wait = (self._last_out + min_interval_ms / 1000.0) - time.monotonic()
                    if wait > 0:
                        if self._stopped.is_set():
                            return None
                        self._cond.wait(min(wait, deadline - time.monotonic()))
                        continue
                self._new = False
                self._last_out = time.monotonic()
                return self._frame


def harvest_face(
    future: Any,
    last_faces: list[list[Any]],
    last_matrices: list[Any],
) -> tuple[list[list[Any]], list[Any], float, Any]:
    """Collect a finished face result, or keep the cached one. Never blocks.

    Returns `(faces, matrices, face_ms, future_to_keep)`. `future_to_keep` is the
    same future when it is still running, and None once its result has been taken
    (or it failed), which is the signal to submit the next one.

    The face landmarker is not on the hand's critical path. Blocking on it made
    one frame in three cost as much as the face model, which showed up as a
    periodic stutter in the pointer and in window dragging.
    """
    if future is None:
        return last_faces, last_matrices, 0.0, None
    if not future.done():
        return last_faces, last_matrices, 0.0, future
    try:
        faces, matrices, face_ms = future.result()
    except Exception:  # noqa: BLE001 - a bad face frame must not kill the loop
        return last_faces, last_matrices, 0.0, None
    return faces, matrices, face_ms, None


class Tracker:
    """Owns the camera and both landmarkers."""
    def __init__(self, models_dir: Path, camera_index: int = 0) -> None:
        self.paths = ensure_models(models_dir)
        # Remember which size the device actually delivered at 30 fps last time.
        # Negotiating every launch costs about ten seconds on a cold DirectShow
        # camera: each candidate is opened, measured and released. The choice is
        # only a hint - it is re-measured on every launch and ignored if it can
        # no longer reach the target rate.
        self.camera_choice_file = models_dir / "camera_choice.json"
        if not self.camera_choice_file.exists():
            # First launch after this change: start with the size every webcam
            # supports and let the measurement reject it if this device cannot
            # reach 30 fps there. This avoids paying the full negotiation on
            # that one launch too.
            try:
                self.camera_choice_file.write_text(
                    '{"width": 640, "height": 480}', encoding="utf-8"
                )
            except OSError:
                pass
        hand_opts = vision.HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(self.paths["hand"])),
            running_mode=vision.RunningMode.VIDEO,
            # Two hands, not one: the pointer is bound to the *right* palm, so
            # the left hand has to be visible to the detector in order for the
            # right one to be identified and chosen. Asking for one hand meant
            # the model simply returned whichever scored highest — often the
            # resting left hand — and the cursor followed the wrong limb.
            # Four, not two. A held object - a phone, a tablet, a book - can be
            # detected as a hand *twice*, once for each end of it, so with two
            # slots the object took both and the real hand never reached the
            # landmarker at all:
            #
            #   "I tried holding a phone on my left hand and move my right hand to
            #    move the mouse pointer. But it didn't work."
            #
            # `dedupe_hands` merges the duplicate, but that happens after
            # detection, so the slots still have to exist. Slots are only paid for
            # when they are used: with one hand in frame this costs nothing, and
            # the landmarker is no slower with empty slots.
            num_hands=4,
            min_hand_detection_confidence=0.45,
            min_hand_presence_confidence=0.45,
            min_tracking_confidence=0.45,
        )
        face_opts = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(self.paths["face"])),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
            min_face_detection_confidence=0.5,
            min_face_presence_confidence=0.5,
            min_tracking_confidence=0.5,
            # Head pose for gaze routing. Cheap — the matrix falls out of the
            # fit the landmarker has already done — and it is the only way to
            # tell which screen the user has turned to look at.
            output_facial_transformation_matrixes=True,
        )
        # Open the camera while the models are being built, not after them.
        #
        # The two are independent - one is a blocking DirectShow open and a few
        # timed frame reads, the other is CPU work inside MediaPipe - and they
        # cost about 2.5 s and 1 s respectively. Run back to back that is 3.5 s
        # of the app still saying "starting camera"; overlapped, the camera is
        # ready roughly when the models are. `_open_best_camera` only touches
        # OpenCV, so it cannot race the landmarkers.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="orbit-camera") as camera_pool:
            camera_future = camera_pool.submit(
                self._open_best_camera, camera_index, self.camera_choice_file
            )
            self.hand = vision.HandLandmarker.create_from_options(hand_opts)
            self.face = vision.FaceLandmarker.create_from_options(face_opts)
            (
                self.capture,
                self.capture_description,
                self.measured_fps,
            ) = camera_future.result()
        if self.capture is None:
            # Windows gives a webcam to one process at a time. The most common
            # cause is a hidden leftover process (often an earlier ORBIT
            # service) still holding the device, which is not obvious from the
            # privacy-settings wording, so name the possibilities instead of
            # asserting one.
            raise RuntimeError(
                f"Could not open camera {camera_index}. Windows returned no usable stream "
                "after trying DirectShow and Media Foundation. The device may be held by "
                "another app or a leftover ORBIT service (Zoom, Teams, a browser tab), "
                "disabled in Settings > Privacy > Camera, or disconnected. Close other "
                "camera apps, then press Restart camera."
            )

        self.camera_index = camera_index
        self.exposure = ExposureGovernor()
        # Exposure control is only meaningful on the Windows backends.
        # ORBIT_CAMERA_EXPOSURE=auto leaves the camera entirely alone.
        self.exposure_enabled = (
            sys.platform == "win32"
            and os.environ.get("ORBIT_CAMERA_EXPOSURE", "").strip().lower() != "auto"
        )
        # One dedicated thread for inference, for the life of the tracker.
        #
        # `asyncio.to_thread` hands work to the loop's *default* executor, which
        # has up to `cpu + 4` threads and no affinity: consecutive frames could
        # land on different ones. TFLite/XNNPACK keep per-thread state (arena
        # buffers, the worker pool that belongs to the calling thread), so a fresh
        # thread pays for rebuilding it. Measured in the live service: inference
        # spiked to **93 ms** on some frames while an isolated probe on the same
        # machine took 12.6 ms - the difference between a 30 fps loop and a 10 fps
        # one, which is what the user reported as "the frame rate drops".
        #
        # A single dedicated thread removes the variable: every frame is inferred
        # on the same warm thread.
        self._infer_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orbit-infer")
        # The face landmarker gets its own thread so it can run *alongside* the
        # hand landmarker instead of after it. See FACE_INTERVAL_FRAMES.
        self._face_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orbit-face")
        self._face_frame = 0
        # The face task that has been submitted and not yet collected. Exactly one
        # is ever in flight; see `harvest_face`.
        self._face_future: Any = None
        # Last face read, reused on the frames the face landmarker is skipped.
        self._last_faces: list[list[Any]] = []
        self._last_matrices: list[Any] = []
        # Per-frame costs, for the frame-rate line. See `read`.
        self.last_wait_ms = 0.0
        self.last_infer_ms = 0.0
        self.last_preprocess_ms = 0.0
        self.last_hand_ms = 0.0
        self.last_face_ms = 0.0
        self.last_convert_ms = 0.0
        # How often the loop may take a frame.
        #
        # This used to be a flat 33.3 ms cap. Against a device that really runs at
        # 33.9 ms that is a *beat*: half the waits finish a fraction of a
        # millisecond before the next frame lands, so the loop waits a whole extra
        # interval, and the pair alternates 33/66 ms. Measured on this machine:
        # `measured=29.5fps` straight after the open, then a sustained `fps 22.0`
        # - the cap was throwing away eight frames a second of a camera that was
        # delivering them.
        #
        # So the cap is only used when the device is genuinely faster than the
        # loop wants (a 60 fps camera would otherwise run two inference passes per
        # 33 ms and pin a core). At 30 fps or slower, every frame is processed:
        # the camera is the clock and there is nothing to drop.
        self.min_frame_interval_ms = (
            CAMERA_FRAME_INTERVAL_MS if self.measured_fps > 32.0 else 0.0
        )
        # The device is the clock: capture runs on its own thread so that waiting
        # for the next frame and running the landmarkers overlap. See FrameGrabber.
        self.grabber = FrameGrabber(self.capture.read)
        self.grabber.start()
        self._start = time.monotonic()
        # Handedness labels from the previous frame, per detected hand slot.
        # Some frames omit the category while still returning landmarks; the
        # hand must not lose its identity (and the pointer its control) there.
        self._last_labels: list[str] = []
        self._last_scores: list[float] = []

    @classmethod
    def _open_best_camera(
        cls, index: int, choice_file: Path | None = None
    ) -> tuple[cv2.VideoCapture | None, str, float]:
        """Open the device at the largest size that really reaches 30 fps.

        The driver's report cannot be trusted: this camera answers `fps=30.0` and
        then delivers 21.6. So each size is *measured* - a handful of frames are
        read and timed - and the first one that actually reaches the target is
        kept. If none does, the fastest is kept, which can only ever be better
        than not looking.
        """
        # A previous launch already found a size that reaches 30 fps. Try it
        # first: one open and one short measurement instead of opening and
        # releasing every candidate. The rate is still measured, so a camera
        # that has changed (or is now failing) falls through to the full
        # negotiation rather than being accepted on trust.
        if choice_file is not None:
            try:
                cached = json.loads(choice_file.read_text(encoding="utf-8"))
                if not isinstance(cached, dict):
                    raise ValueError("camera choice is not an object")
                size = (int(cached["width"]), int(cached["height"]))
                cached_rate = float(cached.get("fps", CAMERA_TARGET_FPS))
            except (OSError, ValueError, KeyError, TypeError):
                size = None
                cached_rate = CAMERA_TARGET_FPS
            if size in CAMERA_SIZES:
                capture = cls._open_camera(index, size)
                if capture is not None:
                    # The cache was written only after this size measured at a
                    # usable rate. Trust it: one frame proves the device opened
                    # and is delivering, and saves the ~1.2 s measurement that
                    # otherwise sat in front of the first gesture every launch.
                    # A camera that has changed and now produces nothing falls
                    # through to the normal negotiation below.
                    ok, _ = capture.read()
                    if ok:
                        description = cls._describe_capture(capture)
                        description += (
                            f" measured={cached_rate:.1f}fps (cached size)"
                        )
                        return capture, description, cached_rate
                    capture.release()
                    time.sleep(0.35)

        best: tuple[float, tuple[int, int], str] | None = None
        negotiate_deadline = time.monotonic() + CAMERA_NEGOTIATE_BUDGET_S
        for width, height in CAMERA_SIZES:
            remaining = negotiate_deadline - time.monotonic()
            if remaining <= 0.2:
                break
            capture = cls._open_camera(index, (width, height))
            if capture is None:
                # The device itself would not open; trying smaller sizes cannot
                # fix that and each attempt costs a retry delay.
                break
            description = cls._describe_capture(capture)
            rate = cls._measure_rate(
                capture,
                deadline=min(negotiate_deadline, time.monotonic() + CAMERA_MEASURE_BUDGET_S),
            )
            # Release every probe before the next open. Windows hands a webcam to
            # one handle at a time, and keeping an earlier candidate alive while
            # opening the next one invalidated it: the function returned a stream
            # that measured 11 fps and then read 0/60 frames, which is exactly the
            # "cam aint working" report. Probe, release, remember the best *size*,
            # then open the winner once at the end.
            capture.release()
            time.sleep(0.35)
            if best is None or rate > best[0]:
                best = (rate, (width, height), description)
            if rate >= CAMERA_MIN_USABLE_FPS:
                break
            if rate < CAMERA_MIN_MEASURED_FPS:
                break
        if best is None:
            return None, "unknown", 0.0

        rate, size, _ = best
        # One fresh handle for the stream the grabber will actually use.
        capture = cls._open_camera(index, size)
        if capture is None:
            return None, "unknown", 0.0
        # Give a just-opened DirectShow handle a moment before timing it.
        time.sleep(0.2)
        description = cls._describe_capture(capture)
        rate = cls._measure_rate(
            capture,
            deadline=min(negotiate_deadline, time.monotonic() + CAMERA_MEASURE_BUDGET_S),
        )
        description += f" measured={rate:.1f}fps"
        if choice_file is not None and rate >= CAMERA_MIN_USABLE_FPS:
            try:
                choice_file.write_text(
                    json.dumps(
                        {"width": size[0], "height": size[1], "fps": round(rate, 1)}
                    ),
                    encoding="utf-8",
                )
            except OSError:
                pass
        if rate < CAMERA_MIN_MEASURED_FPS:
            # A device still releasing the previous probe can answer one frame
            # per second. Give it the half second measured on this camera, then
            # try once more before declaring it dead.
            capture.release()
            time.sleep(0.6)
            capture = cls._open_camera(index, size)
            if capture is None:
                return None, "unknown", 0.0
            description = cls._describe_capture(capture)
            rate = cls._measure_rate(
                capture,
                deadline=min(negotiate_deadline, time.monotonic() + CAMERA_MEASURE_BUDGET_S),
            )
            description += f" measured={rate:.1f}fps"
        return capture, description, rate

    @staticmethod
    def _measure_rate(
        capture: cv2.VideoCapture,
        frames: int = CAMERA_MEASURE_FRAMES,
        budget_s: float = CAMERA_MEASURE_BUDGET_S,
        deadline: float | None = None,
    ) -> float:
        """What the device actually delivers, in frames per second.

        The first frames are discarded: a freshly opened stream is still settling
        exposure and the driver has not started pacing yet, and timing those is
        how a 30 fps camera measures as 8 fps.

        Bounded in time, not just in frame count. A driver that is still
        releasing the device can answer one frame per second, and the old
        unbounded twelve-frame measurement turned that into twelve seconds per
        candidate. A budget keeps the worst case to about a second, and a stream
        that cannot produce any frame inside it is reported as zero so the open
        path can retry instead of accepting a dead device.
        """
        # A freshly opened DirectShow stream can fail its very first read while
        # the driver finishes the handshake - observed on this machine: the open
        # probe reported 0.0 fps and the very next read returned a good frame.
        # Retry briefly instead of declaring the device dead.
        ok = False
        for _ in range(4):
            ok, _ = capture.read()
            if ok:
                break
            time.sleep(0.1)
        if not ok:
            return 0.0
        # The warm-up is part of the budget. It is three more blocking reads and
        # on a dark, exposure-limited stream each one costs a second.
        warm_deadline = min(
            deadline if deadline is not None else float("inf"),
            time.monotonic() + budget_s,
        )
        for _ in range(3):
            if time.monotonic() >= warm_deadline:
                break
            capture.read()
        started = time.monotonic()
        got = 0
        while got < frames:
            now = time.monotonic()
            if now - started > budget_s or (deadline is not None and now >= deadline):
                break
            ok, _frame = capture.read()
            if not ok:
                # A stream that stops mid-measurement is dead, not slow. Reporting
                # the frames it managed to deliver divided by a few milliseconds
                # gave ~476,000 fps and selected a dead size as the best one.
                return 0.0
            got += 1
        elapsed = time.monotonic() - started
        return got / elapsed if elapsed > 0 and got > 0 else 0.0

    @staticmethod
    def _configure_capture(capture: cv2.VideoCapture, size: tuple[int, int] = (640, 480)) -> None:
        """Ask the device for `size` at 30 fps, compressed.

        Measured on this machine: the loop held **21-22 fps** with frames=1274
        after a minute, and the new frame-time split showed why - `waited 45 ms`
        to the device against `work 12 ms` in the pipeline. The camera, not the
        code, was the ceiling.

        A 640x480 stream in raw YUY2 is ~18 MB/s. Many USB webcams advertise 30
        fps at that size but cannot fit the uncompressed stream down the link, so
        the driver silently settles for a lower rate - 22 fps is a typical result,
        and it is exactly what this device did. MJPG is the same picture
        compressed, so the full rate fits; it has to be requested explicitly
        because OpenCV asks the driver for a default format otherwise.

        Order matters: the fourcc decides the format, and the format decides which
        frame rates the driver will offer for the size, so the format is set
        before the size and the rate.
        """
        fourcc = getattr(cv2, "VideoWriter_fourcc", None)
        if fourcc is not None:
            capture.set(cv2.CAP_PROP_FOURCC, fourcc(*"MJPG"))
        width, height = size
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        capture.set(cv2.CAP_PROP_FPS, CAMERA_TARGET_FPS)
        # Manual exposure can outlive the process that set it (the service is
        # killed, not asked to exit), so every open starts from automatic.
        if sys.platform == "win32":
            capture.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)

    @staticmethod
    def _describe_capture(capture: cv2.VideoCapture) -> str:
        """What the device actually agreed to, not what was requested.

        A driver that refuses MJPG or caps the rate returns its own answer, and
        without this line the negotiated rate is invisible - which is how "the
        camera does 22 fps" stayed a mystery through several passes.
        """
        try:
            code = int(capture.get(cv2.CAP_PROP_FOURCC))
            letters = "".join(chr((code >> (8 * i)) & 0xFF) for i in range(4))
            letters = "".join(c if c.isprintable() else "?" for c in letters)
            return (
                f"{int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))}x"
                f"{int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))} "
                f"fps={capture.get(cv2.CAP_PROP_FPS):.1f} fourcc={letters}"
            )
        except Exception:  # noqa: BLE001 - diagnostics must never raise
            return "unknown"

    def reopen_camera(self) -> bool:
        """Release and reopen the capture device; True when a stream is open.

        A stream opened while another process was still releasing the camera can
        read successfully but deliver only black frames for as long as it lives.
        Closing and reopening once the other app has let go recovers it. The
        MediaPipe video timestamps are left alone: they must keep increasing
        across a reopen or `detect_for_video` rejects the frame.
        """
        # The grabber owns a blocking read on the old device; stopping it first is
        # what makes the release reliable. A thread still inside `read()` would
        # otherwise keep the handle open and the reopen would fail.
        self.grabber.stop()
        try:
            self.capture.release()
        except Exception:  # noqa: BLE001 - a dead device must not block the retry
            pass
        capture, description, rate = self._open_best_camera(
            self.camera_index, self.camera_choice_file
        )
        if capture is None:
            return False
        self.capture_description = description
        self.measured_fps = rate
        self.capture = capture
        self.exposure.reset()
        self.grabber = FrameGrabber(self.capture.read)
        self.grabber.start()
        return True

    @classmethod
    def _open_camera(cls, index: int, size: tuple[int, int] = (640, 480)) -> cv2.VideoCapture | None:
        """Open the webcam with a short retry across Windows backends.

        DirectShow is the reliable path on Windows, but a device that has just
        been released by another process sometimes fails the first attempt and
        succeeds moments later. Trying Media Foundation and the platform default
        as well means a single backend quirk does not present as "camera busy".
        """
        backends = []
        for name in ("CAP_DSHOW", "CAP_MSMF"):
            value = getattr(cv2, name, None)
            if value is not None:
                backends.append(value)
        backends.append(cv2.CAP_ANY)

        for backend in backends:
            for _ in range(2):
                capture = cv2.VideoCapture(index, backend)
                if capture.isOpened():
                    # Configured before it is handed back, because the size and
                    # rate have to be in place before the first frame is read to
                    # be measured honestly.
                    cls._configure_capture(capture, size)
                    return capture
                capture.release()
                # Give a process that is mid-release a moment to let go.
                time.sleep(0.35)
        return None

    async def read_async(self) -> tuple[np.ndarray | None, FrameResult]:
        """`read` on the tracker's own inference thread, not the loop's pool."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._infer_pool, self.read)

    @property
    def device_fps(self) -> float:
        """What the camera itself is delivering, averaged over recent frames."""
        interval = getattr(self.grabber, "interval_ms", 0.0)
        return 1000.0 / interval if interval > 0 else 0.0

    def _detect_face(
        self, image: "mp.Image", timestamp_ms: int
    ) -> tuple[list[list[Any]], list[Any], float]:
        """Run the face landmarker. Called on its own thread, alongside the hand."""
        started = time.monotonic()
        face_result = self.face.detect_for_video(image, timestamp_ms)
        elapsed_ms = (time.monotonic() - started) * 1000.0
        faces = [
            [(lm.x, lm.y, lm.z) for lm in face]
            for face in (face_result.face_landmarks or [])
        ]
        # Older MediaPipe builds do not expose the attribute at all, and it is
        # absent when no face was found, so both cases have to fall back to an
        # empty list rather than raising on every frame.
        matrices = [
            np.asarray(m, dtype=float).reshape(4, 4).tolist()
            for m in (getattr(face_result, "facial_transformation_matrixes", None) or [])
        ]
        return faces, matrices, elapsed_ms

    def read(self) -> tuple[np.ndarray | None, FrameResult]:
        # Waits for the *next* frame the grabber saw, not for the device: by the
        # time inference for one frame is done, the next is usually already here,
        # so this returns immediately and the 33 ms capture wait disappears from
        # the frame time.
        wait_started = time.monotonic()
        frame = self.grabber.next_frame(min_interval_ms=self.min_frame_interval_ms)
        self.last_wait_ms = (time.monotonic() - wait_started) * 1000.0
        if frame is None:
            return None, FrameResult()

        preprocess_started = time.monotonic()
        # Mirror so the preview matches the user's expectation and left/right
        # mapping is intuitive if we add handed calibration later.
        frame = cv2.flip(frame, 1)
        # Cheap frame-health signal. A black stream still returns ok=True, so
        # this is the only way to tell "camera delivered nothing" from "nobody
        # is in front of it".
        frame_mean = float(frame.mean())
        if self.exposure_enabled:
            self._govern_exposure(frame_mean)
            # A short exposure is darker; lift it for the landmarkers. The
            # reported `frame_mean` stays that of the real picture.
            if self.exposure.manual and 0.0 < frame_mean < 90.0:
                frame = cv2.convertScaleAbs(frame, alpha=min(1.8, 100.0 / frame_mean))
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        self.last_preprocess_ms = (time.monotonic() - preprocess_started) * 1000.0

        timestamp_ms = int((time.monotonic() - self._start) * 1000)

        # Hand and face are independent models on independent threads. Running
        # them one after the other added their costs together (live: 78-140 ms
        # per frame, 13-21 fps). The face model only runs every
        # FACE_INTERVAL_FRAMES frame - gaze and the mouth-distance guard do not
        # need 30 Hz - and its last result is reused in between.
        #
        # The result is *collected* whenever it happens to be ready, never waited
        # for. Awaiting it on the frame it was submitted made every third frame as
        # slow as the face model (live log: two 30-46 ms frames, then a 94 ms
        # one - the pointer and the window stuttered every third sample). A face
        # reading one or two frames old is indistinguishable to its consumers:
        # the gaze router dwells for hundreds of ms and the mouth guard has a
        # 1.2 s grace.
        self._face_frame += 1
        infer_started = time.monotonic()
        hands_result = self.hand.detect_for_video(image, timestamp_ms)
        hand_finished = time.monotonic()
        self.last_hand_ms = (hand_finished - infer_started) * 1000.0

        faces, matrices, self.last_face_ms, self._face_future = harvest_face(
            self._face_future, self._last_faces, self._last_matrices
        )
        self._last_faces = faces
        self._last_matrices = matrices
        if self._face_future is None and self._face_frame % FACE_INTERVAL_FRAMES == 0:
            self._face_future = self._face_pool.submit(self._detect_face, image, timestamp_ms)
        face_finished = time.monotonic()
        self.last_infer_ms = (face_finished - infer_started) * 1000.0
        convert_started = time.monotonic()

        hands = [
            [(lm.x, lm.y, lm.z) for lm in hand]
            for hand in (hands_result.hand_landmarks or [])
        ]
        world_hands = [
            [(lm.x, lm.y, lm.z) for lm in hand]
            for hand in (hands_result.hand_world_landmarks or [])
        ]

        hand_labels: list[str] = []
        hand_scores: list[float] = []
        for entry in hands_result.handedness or []:
            # MediaPipe returns a list of categories per hand; the first is the
            # winner. The Task API sometimes returns a hand with an empty
            # category on a marginal frame — seen on this laptop as
            # `label='Right'` for one frame and `label=''` for the next ten.
            if entry and entry[0].category_name:
                hand_labels.append(str(entry[0].category_name))
                hand_scores.append(float(entry[0].score))
            else:
                hand_labels.append("")
                hand_scores.append(0.0)

        # Carry a missing label *and* its score forward per slot. MediaPipe is
        # still returning full landmarks for that hand; only the handedness
        # classifier omitted its answer. Dropping control on those frames reset
        # every hold — the pinch had to be re-earned, the 450 ms fist hold never
        # completed, and the scroll accumulator restarted before it could reach
        # a notch.
        for index, label in enumerate(hand_labels):
            if (
                not label
                and index < len(self._last_labels)
                and index < len(self._last_scores)
            ):
                hand_labels[index] = self._last_labels[index]
                hand_scores[index] = self._last_scores[index]
        self._last_labels = list(hand_labels)
        self._last_scores = list(hand_scores)

        # Undo the mirror for the labels. MediaPipe's Task API reports handedness
        # for the *subject's* hands and explicitly documents that a horizontally
        # mirrored input inverts Left/Right. Because `cv2.flip` above mirrors the
        # frame, the user's right hand arrives labelled "Left"; the pointer then
        # followed the left hand and ignored the right one entirely.
        hand_labels = swap_handedness(hand_labels)

        # Confidence here means "there is a hand", not "the handedness category
        # was named". The category score is 0 whenever MediaPipe omits the label,
        # and treating that as low confidence made the machine declare
        # tracking lost on half the frames while the hand was perfectly visible —
        # which ended the window grab through ipc on almost every frame.
        hand_conf = 1.0 if hands else 0.0

        # FaceLandmarker does not emit a per-face score unless blendshapes are
        # enabled, which we do not need. Presence is the signal we care about;
        # a detected face means the landmarker was confident enough to emit one.
        face_conf = 1.0 if faces else 0.0

        height, width = frame.shape[:2]
        self.last_convert_ms = (time.monotonic() - convert_started) * 1000.0
        return frame, FrameResult(
            hands=hands,
            world_hands=world_hands,
            faces=faces,
            face_matrices=matrices,
            hand_labels=hand_labels,
            hand_scores=hand_scores,
            hand_confidence=hand_conf,
            face_confidence=face_conf,
            width=width,
            height=height,
            success=True,
            frame_mean=frame_mean,
        )

    def _govern_exposure(self, frame_mean: float) -> None:
        fps = self.device_fps
        action = self.exposure.observe(time.monotonic(), fps, frame_mean)
        if action is None:
            return
        capture = self.capture
        governor = self.exposure
        print(
            f"[orbit-gestures] camera exposure -> {action} "
            f"(camera {fps:.1f} fps, mean {frame_mean:.0f})",
            file=sys.stderr,
        )

        def apply() -> None:
            if action == AUTO:
                capture.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)
            elif not capture.set(cv2.CAP_PROP_EXPOSURE, action):
                governor.reject()
                print(
                    "[orbit-gestures] this camera does not accept manual exposure",
                    file=sys.stderr,
                )

        self.grabber.submit(apply)

    def release(self) -> None:
        try:
            self.grabber.stop()
            if self.exposure.manual:
                self.capture.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)
            self.capture.release()
        finally:
            self.hand.close()
            self.face.close()
            self._infer_pool.shutdown(wait=False)
            self._face_pool.shutdown(wait=False)
