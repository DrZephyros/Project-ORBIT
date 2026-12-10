"""Run the whole gesture frame pipeline without a camera, end to end.

    python tools/pipeline_smoke.py [frames]

The camera may be held by another app, so this replaces `Tracker` with a scripted
hand and drives the *real* `GestureService.run()` loop: every line of per-frame
work, the event decisions, and the status messages, exactly as on hardware.

It exists because two questions kept being answered by guesswork:

1. **Is the service contributing to the lag?** It prints the measured per-frame
   cost with inference taken out.
2. **Does a held pinch still chatter?** A real session logged 436 pinch-on and
   437 pinch-off transitions while the hand was held still, which opened the
   shell's switcher 192 times. The scripted trace repeats that exact reading -
   two pinched frames then one re-segmented spike - and counts what the pipeline
   does with it.

Results go to a JSON report next to the script (Electron on Windows cannot write
console output, and this follows the same convention as the HUD smokes).
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "gestures"))
sys.path.insert(0, str(ROOT / "services" / "gestures" / "tests"))

import peace_hand_model as model  # noqa: E402
import serve  # noqa: E402
from orbit_gestures.tracker import FrameResult  # noqa: E402
from test_gesture import make_folded_three_finger_pinch  # noqa: E402
from orbit_gestures.geometry import HAND_MIDDLE_TIP, Point  # noqa: E402

FRAMES = int(sys.argv[1]) if len(sys.argv) > 1 else 240


def hand_points(hand) -> list[tuple[float, float, float]]:
    return [(p.x, p.y, p.z) for p in hand]


@dataclass
class Script:
    """What the camera "sees", frame by frame.

    Two halves, one after the other, matching the two failures reported together:

    * a left-hand three-finger pinch, held still, with the middle-finger distance
      spiking every third frame exactly as the session log showed;
    * then a presented peace sign for long enough to complete its 3 s hold.
    """

    frames: int = FRAMES
    statuses: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    pointer_frames: int = 0
    snapshots: int = 0

    def result(self, frame: int) -> FrameResult:
        pinch_frames = int(self.frames * 0.55)
        if frame < pinch_frames:
            left = make_folded_three_finger_pinch()
            if frame % 3 == 2:
                # The re-segmentation spike: the middle fingertip is placed back
                # near its knuckle for a single frame. The hand has not moved.
                tip = left[HAND_MIDDLE_TIP]
                left = list(left)
                left[HAND_MIDDLE_TIP] = Point(tip.x - 0.02, tip.y - 0.14)
            return FrameResult(
                hands=[hand_points(left)],
                world_hands=[],
                hand_labels=["Left"],
                hand_scores=[0.9],
                faces=[],
                face_matrices=[],
                success=True,
                frame_mean=118.0,
                width=640,
                height=480,
            )

        # A presented peace sign: index and middle up, palm at the camera,
        # upright. Static, so any failure is the pipeline's, not the model's.
        world = model.build_hand(model.V)
        return FrameResult(
            hands=[hand_points(model.project(world))],
            world_hands=[hand_points(world)],
            hand_labels=["Left"],
            hand_scores=[0.9],
            faces=[],
            face_matrices=[],
            success=True,
            frame_mean=118.0,
            width=640,
            height=480,
        )


class FakeTracker:
    script: Script
    clock: "FakeTime"

    def __init__(self, *_args, **_kwargs) -> None:
        # The camera's own frame counter. Reading `script.frames` here instead
        # pinned every frame to the last scripted pose, which made the pinch half
        # unreachable and the run look like a gesture failure rather than a bug in
        # this harness.
        self.count = 0

    def read(self):
        frame = self.count
        self.count += 1
        # The camera is the clock: a real device hands over a frame every 33 ms,
        # and since the service no longer sleeps to pace itself, this is the only
        # thing that advances time in the harness.
        self.clock.advance(1.0 / 30.0)
        return None, self.script.result(frame)

    async def read_async(self):
        # The service asks the tracker for a frame on its own inference thread
        # (see `Tracker._infer_pool`); this stand-in has no thread, so it just
        # answers. The real call blocks in a worker thread, which is what lets the
        # event loop run anything else - so this must yield at least once or the
        # service loop becomes a tight synchronous loop and starves the harness
        # that is waiting to stop it (it ran 1.4M frames before that was noticed).
        await asyncio.sleep(0)
        return self.read()

    def release(self) -> None:
        pass

    def reopen_camera(self) -> bool:
        return True


class FakeTime:
    """A camera clock: one frame is 33.3 ms, however fast the CPU actually is.

    The service decides everything from `time.monotonic()` - the 2-frame switcher
    confirmation, the 3 s peace hold, the pinch latch's 180 ms release - so a
    harness that ran the loop at full CPU speed would compress the whole script
    into half a second and test none of those timings. This advances the clock by
    the sleep the loop asks for, which is exactly what a real 30 fps camera does.
    """

    def __init__(self) -> None:
        self.ms = 1_000_000.0
        self.ms_at_start = self.ms

    def monotonic(self) -> float:
        return self.ms / 1000.0

    def advance(self, seconds: float) -> None:
        self.ms += seconds * 1000.0


def main() -> int:
    script = Script()
    FakeTracker.script = script
    serve.Tracker = FakeTracker  # type: ignore[assignment]
    serve.MAX_FPS = 30

    clock = FakeTime()
    FakeTracker.clock = clock
    serve.time = type("Time", (), {"monotonic": staticmethod(clock.monotonic)})  # type: ignore[assignment]

    service = serve.GestureService()
    # The real machine starts disarmed and the desktop app arms it from
    # `gestureTrackingEnabled`. Without this the left-hand gestures emit nothing
    # and the run only proves that a disarmed machine is quiet.
    service.machine.arm(0)

    async def capture(payload: dict, key: str | None = None) -> None:
        # `key` marks a coalescable snapshot; the service-facing shape changed
        # when the send path stopped awaiting inside the frame loop, and this
        # stand-in has to accept the same arguments or the run dies in the seam
        # instead of testing the pipeline.
        if key is not None:
            script.snapshots += 1
        if payload.get("type") == "event":
            script.events.append(payload)
        elif payload.get("type") == "status":
            script.statuses.append(payload)
        elif payload.get("type") == "pointer":
            script.pointer_frames += 1

    service.broadcast = capture  # type: ignore[assignment]

    async def drive() -> float:
        task = asyncio.create_task(service.run())
        while service.frames < script.frames and not task.done():
            await asyncio.sleep(0.002)
        service.running = False
        await task
        return 0.0

    started = time.perf_counter()
    asyncio.run(drive())
    elapsed = time.perf_counter() - started

    # CPU cost only: the virtual clock means the run's wall time is the work, not
    # the frame rate.
    per_frame_ms = elapsed / max(1, service.frames) * 1000
    service_seconds = (clock.ms - clock.ms_at_start) / 1000.0
    camera_fps = script.frames / service_seconds if service_seconds else 0.0

    kinds = [event["kind"] for event in script.events]
    starts = kinds.count("window.cycle.start")
    ends = kinds.count("window.cycle.end")
    steps = kinds.count("window.cycle.step")
    desktops = kinds.count("desktop.switch")

    # The peace hold: the script's second half is long enough for a full 3 s hold,
    # and the frames are not real-time, so the toggle is judged by the machine's
    # own armed flag at the end of the run rather than by wall time.
    toggled = not service.machine.armed
    peace_frames = sum(1 for status in script.statuses if status.get("peacePoseOk"))
    peace_seen = peace_frames > 0

    checks: list[tuple[str, bool, str]] = [
        (
            "the pipeline processes every frame",
            service.frames >= script.frames * 0.98,
            f"{service.frames}/{script.frames}",
        ),
        (
            "a held pinch opens the switcher once",
            starts == 1,
            f"{starts} starts",
        ),
        (
            "and does not chatter while the hand is still",
            ends <= 1,
            f"{ends} ends for {starts} starts",
        ),
        (
            "a still pinched hand steps nothing",
            steps == 0,
            f"{steps} steps",
        ),
        (
            "no desktop is switched by the pinch",
            desktops == 0,
            f"{desktops} desktop switches",
        ),
        (
            "the peace sign is recognised",
            peace_seen,
            f"{peace_frames} status frames with the pose",
        ),
        (
            "and its hold disarms the machine",
            toggled,
            "disarmed" if toggled else "machine still armed",
        ),
        (
            "status frames are produced",
            len(script.statuses) > 0,
            f"{len(script.statuses)} status frames",
        ),
        (
            "the per-frame cost is a small part of the 33 ms budget",
            per_frame_ms < 5.0,
            f"{per_frame_ms:.2f} ms/frame",
        ),
    ]

    print(
        f"\npipeline smoke, {script.frames} frames "
        f"({service_seconds:.1f} s of camera time, {camera_fps:.1f} simulated fps)"
    )
    print(f"  measured {per_frame_ms:.2f} ms/frame of Python work (inference excluded)")
    print(
        f"  {len(script.statuses)} status, {script.pointer_frames} pointer, "
        f"{len(script.events)} event messages"
    )
    failed = 0
    for label, ok, detail in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {label:58s} {detail}")
        if not ok:
            failed += 1
    print(f"\n{len(checks) - failed} passed, {failed} failed\n")

    report = ROOT / "tools" / "pipeline-smoke.json"
    report.write_text(
        json.dumps(
            {
                "frames": service.frames,
                "perFrameMs": round(per_frame_ms, 3),
                "kinds": kinds,
                "failed": failed,
                "checks": [{"label": label, "ok": ok, "detail": detail} for label, ok, detail in checks],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"report: {report.relative_to(ROOT)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
