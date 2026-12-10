"""The face landmarker must never delay a frame.

The pointer and the dragged window are driven by the frame loop, so anything the
loop waits for is felt as lag. The live log showed the shape of the bug:

    slow frame: ... fps 22.2 ... hand 94 ms, face 0 ms
    slow frame: ... fps 27.3 ... hand 78 ms ...

94 ms is not a hand inference (a live hand call measures 28 ms). It is the hand's
frame *plus the wait for the face task submitted on the same frame*. Only every
third frame paid it, which is exactly a stutter every third sample: "it feels
like it is trying to react but it is being slowed down by something".

`harvest_face` now takes the result only when it is already finished. These
tests pin that down without a camera or a model.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orbit_gestures.tracker import harvest_face  # noqa: E402

CACHED_FACES = [[("old", 0.5, 0.5)]]
CACHED_MATRICES = [("old-matrix",)]


class FinishedFuture:
    """A task that has already finished successfully."""

    def __init__(self, faces, matrices, ms):
        self._value = (faces, matrices, ms)

    def done(self) -> bool:
        return True

    def result(self):
        return self._value


class FailedFuture:
    def done(self) -> bool:
        return True

    def result(self):
        raise RuntimeError("face model died")


class SlowFuture:
    """A task that is still running; `result()` would block for far too long."""

    def __init__(self, seconds: float):
        self.seconds = seconds

    def done(self) -> bool:
        return False

    def result(self):  # pragma: no cover - the point is that this is never called
        time.sleep(self.seconds)
        return [], [], 0.0


def test_a_running_face_task_is_not_waited_for() -> None:
    future = SlowFuture(seconds=5.0)
    started = time.monotonic()
    faces, matrices, face_ms, keep = harvest_face(future, CACHED_FACES, CACHED_MATRICES)
    elapsed = time.monotonic() - started

    assert elapsed < 0.05, "harvest_face blocked on a running face task"
    assert (faces, matrices) == (CACHED_FACES, CACHED_MATRICES)
    assert face_ms == 0.0
    assert keep is future, "the running task must stay pending, not be resubmitted"


def test_a_finished_face_task_is_taken() -> None:
    faces = [[("new", 0.4, 0.4)]]
    matrices = [("new-matrix",)]
    faces_out, matrices_out, face_ms, keep = harvest_face(
        FinishedFuture(faces, matrices, 41.5),
        CACHED_FACES,
        CACHED_MATRICES,
    )

    assert faces_out == faces
    assert matrices_out == matrices
    assert face_ms == 41.5
    assert keep is None, "a collected task must be replaced by a new one"


def test_a_failed_face_task_keeps_the_cache_and_clears_the_slot() -> None:
    faces, matrices, face_ms, keep = harvest_face(FailedFuture(), CACHED_FACES, CACHED_MATRICES)

    assert (faces, matrices) == (CACHED_FACES, CACHED_MATRICES)
    assert face_ms == 0.0
    assert keep is None


def test_no_task_means_no_change() -> None:
    faces, matrices, face_ms, keep = harvest_face(None, CACHED_FACES, CACHED_MATRICES)

    assert (faces, matrices) == (CACHED_FACES, CACHED_MATRICES)
    assert face_ms == 0.0
    assert keep is None


def test_the_event_loop_thread_is_not_required() -> None:
    # harvest_face must be callable from the inference thread as well as the loop;
    # nothing in it is thread-affine.
    results: list = []

    def run() -> None:
        results.append(harvest_face(FinishedFuture([], [], 12.0), CACHED_FACES, CACHED_MATRICES))

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    assert results[0][2] == 12.0
