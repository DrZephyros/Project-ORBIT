"""ORBIT gesture service.

Captures the laptop camera, runs MediaPipe hand + face landmarks locally, and
publishes a small status stream over a local WebSocket. Nothing visual leaves
this machine: the desktop app receives landmark coordinates and a phase, but the
video frames themselves are never sent anywhere.

Run:
    python services/gestures/serve.py

Environment:
    ORBIT_GESTURE_PORT   WebSocket port (default 8790)
    ORBIT_CAMERA_INDEX   Camera index (default 0)
    ORBIT_GESTURE_DEBUG  Set to 1 to print every event to stdout
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections import deque
from dataclasses import replace as dataclass_replace
from math import isnan
from pathlib import Path
from typing import Any

# Fail with an actionable message instead of a bare ImportError traceback. The
# desktop app surfaces this text directly to the user.
MISSING_DEPS_HINT = (
    "Install the gesture dependencies with:\n"
    "    python -m pip install -r services/gestures/requirements.txt\n"
)

try:
    from websockets.asyncio.server import ServerConnection, serve
except ModuleNotFoundError as exc:  # pragma: no cover - environment dependent
    sys.stderr.write(f"error: missing Python package '{exc.name}'.\n{MISSING_DEPS_HINT}")
    raise SystemExit(2) from exc

sys.path.insert(0, str(Path(__file__).resolve().parent))

from orbit_gestures.geometry import POINTER_CENTER, POINTER_GAIN, POINTER_POSITION_GAIN_X, POINTER_POSITION_GAIN_Y
from orbit_gestures.stability import HandIdentity, PalmStabilizer, ScrollLatch
from orbit_gestures.geometry import (  # noqa: E402
    Point,
    PointerSmoother,
    ThrowTracker,
    detect_fist,
    detect_pointer,
    hand_plausibility,
    hand_mouth_distance,
    left_fist_closed,
    LEFT_HAND_HOLD_MOUTH_DISTANCE,
    LEFT_HAND_MIN_MOUTH_DISTANCE,
    finger_curls,
    finger_curls_3d,
    GRAB_CURL_THRESHOLD,
    landmark_payload,
    mouth_offsets,
    middle_pinch_distance,
    PinchLatch,
    palm_frame,
    palm_camera_dot,
    choose_hand,
    dedupe_hands,
    pinch_readout,
    PEACE_PALM_FACING_MIN,
    PEACE_UPRIGHT_MIN,
    peace_orientation,
    peace_reach_text,
    peace_sign_pose,
    pointer_anchor,
    pose_metrics,
)
from orbit_gestures.machine import GestureConfig, GestureEvent, MouthGestureMachine, Phase  # noqa: E402
from orbit_gestures.dictation_zone import DictationLatch, assess_mouth  # noqa: E402
from orbit_gestures.gaze import (  # noqa: E402
    LAPTOP,
    TABLET,
    GazeCalibration,
    GazeRouter,
    head_pose,
)

try:
    from orbit_gestures.tracker import FrameResult, Tracker  # noqa: E402
except ModuleNotFoundError as exc:
    sys.stderr.write(f"error: missing Python package '{exc.name}'.\n{MISSING_DEPS_HINT}")
    raise SystemExit(2) from exc


PORT = int(os.environ.get("ORBIT_GESTURE_PORT", "8790"))
CAMERA_INDEX = int(os.environ.get("ORBIT_CAMERA_INDEX", "0"))
DEBUG = os.environ.get("ORBIT_GESTURE_DEBUG") == "1"

# Everything the service writes or downloads lives under one writable directory.
#
# These used to be `Path(__file__).parent`, which is fine for a checkout in the
# user's home directory and fatal for an install under `C:\Program Files`, a
# read-only checkout, or a packaged build's `resourcesPath`: the model download
# raises PermissionError and the service dies before the camera is even opened.
# The desktop app passes its userData directory; a bare `python serve.py` keeps
# working from the source tree.
_STATE_DIR = Path(
    os.environ.get("ORBIT_STATE_DIR") or Path(__file__).resolve().parent
)
MODELS_DIR = _STATE_DIR / "models"

# Which head angle counts as "looking at the laptop" and "looking at the iPad".
# Gaze is the one thing that genuinely needs recording: two screens, two head
# angles, and no fixed camera-frame position that could stand in for them.
GAZE_FILE = _STATE_DIR / "gaze_calibration.json"


def load_gaze(path: Path) -> GazeCalibration | None:
    """Read the saved gaze anchors, or None if there is none (or it is corrupt)."""
    try:
        return GazeCalibration.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def save_gaze(path: Path, calibration: GazeCalibration) -> None:
    try:
        path.write_text(json.dumps(calibration.as_dict(), indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"[orbit-gestures] could not save gaze calibration: {exc}", file=sys.stderr)


def migrate_legacy_state(target: Path, *names: str) -> None:
    """Copy state written by an older build into the writable state directory.

    These files used to live next to the source. Moving them to a writable
    directory would otherwise silently discard the gaze anchors the user had
    already recorded.
    """
    legacy = Path(__file__).resolve().parent
    for name in names:
        source = legacy / name
        destination = target / name
        if destination.exists() or not source.exists():
            continue
        try:
            target.mkdir(parents=True, exist_ok=True)
            destination.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"[orbit-gestures] moved {name} into {target}", file=sys.stderr)
        except OSError as exc:
            print(f"[orbit-gestures] could not move {name}: {exc}", file=sys.stderr)

# Target cadence. MediaPipe on CPU handles 30fps for a single hand + face on a
# modern laptop; we cap the broadcast rate separately so the UI is not flooded.
MAX_FPS = 30
STATUS_HZ = 12
# The hand pointer gets its own stream. The desktop main process turns these into
# real OS cursor moves, and 12 Hz reads as a stuttering cursor; 30 Hz matches the
# camera loop and is what the eye expects from a pointer.
#
# 30 → 45 after "the whole thing can be made more faster and less laggier". This is
# an upper bound, not a promise: the pointer goes out once per processed frame, so
# with a 30 fps camera the stream is 30 Hz and a faster device is not throttled by
# this constant. The sends are non-blocking and coalesced (see `broadcast`), so the
# extra volume cannot queue up in the socket.
POINTER_HZ = 45

# How long the scroll pose stays "sticky" after it was last seen. Matches the
# wheel's own `scroll_grace_ms` in machine.GestureConfig: long enough that a
# single dropped frame cannot turn a scroll into a click, short enough that
# opening the hand ends the scroll immediately.
SCROLL_STICKY_MS = 150

# How long after a confirmed right-hand frame the pointer may keep following a
# hand whose label has flipped to the other side.
#
# MediaPipe relabels the right hand `Left` when it travels toward the edge of the
# frame or when a held object confuses the classifier. Refusing every explicit
# Left froze the cursor mid-screen - the reported "invisible barrier" on the
# right - because the hand that had been the cursor was still exactly where it
# was, only the classifier's opinion had changed.
#
# Keeping it unconditionally was worse in the other direction: once the right
# hand actually left the frame, a left hand resting nearby could inherit the
# cursor. A short window is the compromise - a label flicker is ridden out, a
# hand that really is absent loses control a moment later.
POINTER_LABEL_GRACE_MS = 1000

# How often a pinch that did not become a scroll may be described in the log.
# See the `pinch, not scroll:` line.
PINCH_DIAG_MS = 1000
# How often the frozen cursor may be explained in the log. A pinch that does not
# click now looks the same from the outside as one that does: this line says
# whether the palm was outside the gesture zone when the fingers closed.
INTENT_DIAG_MS = 2000

# How far a closed fist may be from the mouth (in face widths) and still be
# described in the log. See the `fist near face:` line.
MOUTH_DIAG_FACE_WIDTHS = 2.0
# How long a "closed" left hand is believed after the last frame that looked
# closed. The detector drops the pose for tens of milliseconds at a time while the
# hand sweeps, and the desktop swipe is measured as accumulated travel - so a
# flickering state meant the travel reset before it ever reached a step.
LEFT_CLOSED_HOLD_MS = 350

# How long the two left-hand gestures refuse to overlap after a desktop switch.
#
# They are the same hand held in two similar shapes, and the log showed them
# interleaving: `desktop.switch left` a third of a second before `left three-finger
# pinch on`. Even with the pose gates separated (see `PinchLatch`) a hand coming out
# of a swipe passes through the pinch shape, so the travel that just committed a
# desktop is evidence that this hand is *swiping*, not pinching. This is the cheapest
# possible guard: a third of a second after a commit, the pinch latch is handed
# nothing at all.
# The reverse direction is already covered - a pinched hand cannot bank swipe travel
# (`machine.update` clears it), so no symmetric constant is needed.
DESK_SWITCH_PINCH_VETO_MS = 350

# How closed the left hand must read to count as a swipe. Looser than the shared
# `FIST_CURL_THRESHOLD` (0.65) on purpose: that number was raised to stop a hand
# *resting* on the desk from grabbing, which is a right-hand risk. The left hand
# has no grab, only a slow, deliberate sideways slide, and a relaxed fist sits at
# 0.55-0.65 - right on the gate, where it flickered in and out of recognition and
# the swipe kept restarting. The pinch latch uses this same threshold to veto a
# fist (see `fist_veto` below): one number decides "this hand is closed", and a
# closed hand cannot also be a three-finger pinch.
LEFT_SWIPE_CURL = 0.52


# When the two hands are this close together (in normalised frame fractions) they
# are almost certainly folded, crossed, or resting on each other. All left-hand
# gestures (desktop switch, window cycle) are suppressed while the hands overlap
# so that a natural resting posture cannot accidentally trigger a swipe or switch.
#
# Deliberately tiny. It used to be 0.18, about one hand-width at a sitting
# distance - which is also the distance between a left hand opening the window
# switcher and a right hand pointing at the same window. Reported: "when I am
# using my left hand to switch between windows, I should be able to point and
# click... with right hand at the same time." At 0.18 the left hand simply
# disappeared whenever the right one came near it. 0.06 only catches genuinely
# coincident detections (one hand seen twice, or hands actually stacked).
HANDS_OVERLAP_DISTANCE = 0.06

# ---------------------------------------------------------------------------
# Intent gate: the hand must be clearly in "mouse grip" position before the
# cursor activates and gestures are accepted.
#
# "Mouse grip in air" = palm tilted toward the camera (the laptop screen).
# When the user holds their hand as if gripping a mouse, the palm faces
# forward — toward the screen, which is also toward the camera. When the
# hand is at rest (typing, in lap, folded, palm inward), the palm either
# faces down, sideways, or toward the user's own face.
#
# We use `palm_camera_dot`: the raw z-component of the palm normal BEFORE
# the forced sign-flip in `palm_frame`. This is the ONLY reliable signal:
#   < 0  →  palm faces the camera  (what we want)
#   ≈ 0  →  palm is edge-on / sideways
#   > 0  →  back of hand faces camera (palm inward, toward user's face)
#
# `palm_normal` (the flipped version) always returns z ≤ 0 regardless of
# orientation — it was useless for this check because it lost the sign.
#
# Two thresholds + hysteresis prevent chatter from a wrist roll:
#   INTENT_DOT_ON   — palm must be this camera-facing to *enter* gesture mode
#   INTENT_DOT_OFF  — stays active until palm rotates past this (less strict)
# Timing is in ms, not frames, so the gate behaves the same at 10 Hz and 30 Hz.
# EXIT is intentionally long (266 ms) so a wrist roll during a pinch doesn't
# drop the cursor mid-click.
#
# Face distance: only used to block a hand resting against the chin/chest.
# Threshold is kept low (0.90) so a pinch at chest height isn't falsely
# blocked. Mouse-grip position typically reads 1.3–2.5 face-widths from mouth.
# ---------------------------------------------------------------------------
# palm_camera_dot must be ABOVE this to enter gesture mode (palm toward camera).
# +1 = palm directly faces camera; 0 = sideways; -1 = back of hand to camera.
# Empirically: mirrored right-hand cross product gives positive z for palm-forward.
#
# 0.40 → 0.65 → back to 0.40, and the enter/exit delays halved.
#
# 0.65 demanded the palm be within about 49 degrees of square-on to the camera
# before the cursor would move at all. A hand held out to use as a mouse is
# naturally tilted and rolls as it travels, so the pointer kept dropping into
# "not in gesture zone" and gestures felt like they needed a deliberate pose to
# wake up. 0.40 still refuses an edge-on or backwards hand while accepting a
# naturally angled one, and the four-frame entry delay below meant the first
# 130-260 ms of every gesture was spent waiting for permission.
INTENT_DOT_ON   = 0.10
# Hysteresis: once active, stay active until dot falls below this.
INTENT_DOT_OFF  = -0.15
# How long the palm must stay in / out of the zone to enter / exit gesture mode.
#
# These used to be frame counts (2 and 8), which made the gate depend on the
# frame rate the machine happens to achieve: at the 10 Hz this service really
# runs at, entering took 200 ms and leaving took 800 ms, so a wrist roll during
# a pinch could strand the cursor for most of a second. Expressed in ms the
# behaviour is the same at 30 Hz and identical on every laptop.
INTENT_ENTER_MS = 33
INTENT_EXIT_MS  = 400  # long enough that a natural sideways tilt keeps the cursor
# How long a hand may be close to the face while the pointer is already active
# before the rest-pose guard applies.
#
# Reported: "as my finger passes in front of my face, the cursor stops working
# until it exits the vicinity." The guard measures hand-to-mouth distance in the
# 2D image, where a raised hand crossing in front of the face is geometrically
# identical to one resting on the chin: both project onto the face. It was
# deactivating the cursor for the whole crossing, and because entry needs the
# hand back out at 0.90 face widths, it stayed dead until the hand left.
#
# The poses differ in *duration*, not in position: a rest is held for seconds,
# a crossing lasts a moment. So a nearby hand no longer counts against an
# already-active cursor until it has stayed there this long. A hand genuinely
# parked at the chin still stops the pointer, just after about a second instead
# of mid-pass.
INTENT_PROXIMITY_GRACE_MS = 1200
# Face distance below this blocks activation (hand resting at chin/chest).
INTENT_MIN_FACE_DISTANCE  = 0.90   # enter threshold
INTENT_HOLD_FACE_DISTANCE = 0.70   # hold threshold (more relaxed once active)

# Peace sign (index+middle up, ring+pinky curled) held for this long toggles
# gestures off and on again.  5 s -> 3 s -> 1.2 s: a long hold on a pose that
# has to be held unnaturally still was reported as unreachable, and the counter
# on screen already says how far along it is.  Requested again after it was
# still being reported as too slow.  The pose is a distinct shape on its own
# (`peace_sign_pose` refuses an open hand and a fist) and `PEACE_GRACE_MS` covers
# a dropped frame, so the shorter hold cannot fire on a hand merely passing
# through it.  "Off" is the machine's own armed flag, which is what the Gestures
# page's Enable gestures box reads, so the gesture and the checkbox can never
# disagree.  Tracking keeps running and the skeleton keeps updating; only acting
# on the hand stops.  Recognised on either hand.
PEACE_HOLD_MS = 1200

# MediaPipe loses a hand for a frame every second or two.  Without this grace
# window a single missed frame reset the whole countdown to zero, so the hold was
# effectively impossible to complete.
PEACE_GRACE_MS = 400

# Frame-health recovery. A Windows camera opened while another process still
# holds it can return a stream that reads successfully but is pure black;
# MediaPipe then finds nothing and the UI looks like "no hand". Measuring the
# frame is the only way to tell that apart from an empty room. If it stays this
# dark for two seconds, reopen the device (rate-limited, because restarting a
# camera is slow and some laptops take a moment to release it).
DARK_FRAME_MEAN = 6.0
DARK_SECONDS_BEFORE_REOPEN = 2.0
REOPEN_COOLDOWN_S = 8.0


class GestureService:
    def __init__(self) -> None:
        migrate_legacy_state(_STATE_DIR, GAZE_FILE.name)
        # `hold_ms` is deliberately left at the machine's default.
        #
        # It used to be pinned to 600 ms here, which silently undid every
        # shortening of the cup hold in `GestureConfig`: the tunable in the
        # machine said 450 and the running service still waited 600, so the
        # dictation gesture kept feeling unresponsive no matter what the
        # defaults said. Only the values that genuinely differ at runtime are
        # overridden now.
        self.machine = MouthGestureMachine(
            GestureConfig(cooldown_ms=1500, lost_tracking_grace_ms=400)
        )
        self.clients: set[ServerConnection] = set()
        # Non-blocking send path.
        #
        # `broadcast` used to `await ws.send(...)` inside the frame loop, so a
        # consumer that was momentarily busy - the desktop main process handling a
        # click, the renderer re-rendering - filled the socket buffer and *blocked
        # the whole pipeline*: no frame, no cursor, no gesture logic, until the
        # consumer drained. That is the "everything momentarily freezes when I
        # click with a pinch" report: the freeze was downstream of the service and
        # the service was waiting for it.
        #
        # Now the loop only drops a message into a structure and returns. A pump
        # task does the awaiting. Snapshots (pointer, status) are *coalesced* by
        # key - only the newest matters, and sending two stale ones is pure
        # latency - while events keep their order in a bounded deque.
        self._snapshots: dict[str, str] = {}
        self._events: deque[str] = deque(maxlen=512)
        self._wake = asyncio.Event()
        self._pump_task: asyncio.Task[None] | None = None
        self.dropped = 0
        self._slow_client_ms = 0
        self.tracker: Tracker | None = None
        self.error: str | None = None
        self.frames = 0
        self.last_status = 0.0
        self.last_pointer = 0.0
        self.running = True
        # The last status frame sent, or empty until the tracker is live. Handed
        # to a client that connects late so it does not have to wait a frame
        # interval, or a whole camera start, to learn where things stand.
        self._last_state: dict[str, Any] = {}
        # Velocity history for throws, and the pinch edge state for release.
        self.throws = ThrowTracker()
        self._was_pinching = False
        # One gesture, one dictation session. See `dictation_zone.DictationLatch`.
        self._mouth_latch = DictationLatch()
        self._require_eye_contact = os.environ.get("ORBIT_DICTATION_EYE_CONTACT", "1") != "0"
        self._hand_open = False
        self._was_scrolling = False
        # Last reported state of the left hand, so its changes are logged once
        # each instead of once per frame.
        self._left_fist_last = False
        # Phantom-hand filter state; see `_drop_implausible_hands`.
        self._plausibility_face: Any = None
        self._plausibility_face_at = float("-inf")
        self._rejected_log_at = float("-inf")
        # Last reported pinch state, so the *pose* is logged once per change. The
        # left hand has no cursor, so without this "the pinch does nothing" cannot
        # be told apart from "the pinch was never seen".
        self._left_pinch_last = False
        # Raw pinch distances chatter between frames on real hardware; this
        # smooths and hysteresis-latches them into one decision per gesture.
        self._left_pinch = PinchLatch()
        # Steady handedness, cursor anchor and scroll pose. See `stability`.
        self._identity = HandIdentity()
        self._palm = PalmStabilizer()
        self._scroll_latch = ScrollLatch()
        # When the left hand was last seen closed. The detector flickers for tens
        # of milliseconds at a time while the hand sweeps, so the closed state is
        # held briefly: the swipe is measured as travel, and travel needs frames.
        self._left_closed_ms = 0
        # When a desktop switch last committed. See DESK_SWITCH_PINCH_VETO_MS.
        self._desk_switch_ms = 0
        # The last position of a closed left hand, so a frame where the detector
        # loses the hand entirely can hold the swipe instead of resetting it.
        self._left_anchor_last: tuple[float, float] | None = None
        # Where the *other* (left-labelled) hand was while a right-labelled one
        # was also present, and when. Used by the label-flip keep so a left hand
        # sitting near the cursor cannot inherit it when the right hand's label
        # changes. Only written when both labels exist, so a lone relabelled
        # right hand does not count as the left hand against itself.
        self._left_seen_anchor: tuple[float, float] | None = None
        self._left_seen_at = 0.0
        # When the scroll pose was last seen. Used to keep the scroll "sticky"
        # across a brief flicker without latching it on forever.
        self._scroll_seen_ms = 0
        # Last time a pinch was reported without a scroll. See PINCH_DIAG_MS.
        self._pinch_diag_ms = -PINCH_DIAG_MS
        # Last time the cursor was frozen for being out of the gesture zone.
        # See INTENT_DIAG_MS.
        self._intent_diag_ms = -INTENT_DIAG_MS
        # Last time a closed fist near the face was described. See
        # MOUTH_DIAG_FACE_WIDTHS and the `fist near face:` line.
        self._mouth_diag_ms = -PINCH_DIAG_MS
        # Where the hand that is driving the cursor was last frame. Used to keep
        # the same hand chosen when a second one also claims to be the right hand.
        self._pointer_anchor: tuple[float, float] | None = None
        # When the chosen pointer hand last carried the preferred label. The
        # label-flip keep only fires for a moment after this; see
        # POINTER_LABEL_GRACE_MS.
        self._pointer_right_at = 0.0
        # Whether the pointer has been visible at least once since launch. Used
        # only by the label-flip keep: there is no cursor to keep before the
        # first frame, and the fixed frame-centre mapping needs no warm-up.
        self._pointer_ready = False
        # When the choice between several detected hands was last described.
        self._pick_log_at = 0.0
        self.pointer: tuple[float, float] | None = None
        self.pinching = False
        # The cursor follows the palm's position in the frame, so it only needs
        # light smoothing to take the edge off landmark jitter.
        self.smoother = PointerSmoother()
        # Palm origin + normal in metres, for the diagnostics panel and the
        # preview's palm marker. It no longer drives the cursor.
        self.ray: dict[str, list[float]] | None = None
        # The mapping is deliberately simple: the camera frame's centre is the
        # screen's centre. No learned origin and no per-seat calibration, so the
        # starting point cannot be dragged left or right by where the hand
        # happened to be at launch.
        # The latest palm centre, for the diagnostics panel and the preview.
        self._last_anchor: tuple[float, float] | None = None
        # The last good face landmarks and when they were seen. Bringing a fist
        # against the mouth can hide the chin from MediaPipe for a frame or two;
        # without a remembered mouth the cup was rejected exactly when it was
        # being formed, which is why dictation felt like it did not work.
        self._last_face: list[object] | None = None
        self._last_face_at = 0.0

        # Intent gate state: tracks how many consecutive frames the palm has
        # been in / out of the gesture-ready zone, to implement entry/exit
        # hysteresis without chattering on a wrist roll.
        self._intent_active = False          # Is the hand currently in gesture mode?
        self._intent_in_since: int | None = None   # When the palm entered the zone
        self._intent_out_since: int | None = None  # When the palm left it
        # When the hand first came close to the face while the cursor was active.
        # See INTENT_PROXIMITY_GRACE_MS.
        self._face_close_since: int | None = None

        # Gesture pause: peace sign held for PEACE_HOLD_MS disarms the machine
        # (the same switch as the Enable gestures checkbox) so the hand stops
        # acting while tracking carries on.  The same gesture re-arms it.
        self._peace_start_ms: int | None = None       # timestamp when hold began
        self._peace_last_seen_ms: int | None = None   # last frame the pose was seen
        # After a toggle the pose is still being held. Without this latch the
        # countdown restarted on the very next frame and toggled straight back
        # after another 5 s, so a long hold undid itself.
        self._peace_latched = False
        # When the hold last completed, so the desktop can tell an actual toggle
        # from a status frame that merely reports the resulting `armed` value.
        # Comparing armed values raced with the desktop's own arm-on-start.
        self._peace_toggle_ms = 0
        # Which gate last refused a correctly shaped sign, and when the hold
        # progress was last logged. Both are throttles: an unchanged reason must
        # not print on every frame.
        self._peace_blocked = ""
        self._peace_progress_log = 0

        # Gaze. The router decides which screen the user has turned to; the
        # anchors are captured one screen at a time, so a half-done calibration
        # is kept in memory but never persisted or trusted.
        self.gaze = load_gaze(GAZE_FILE)
        self.router = GazeRouter(self.gaze)
        self._gaze_anchor: dict[str, float] = {}
        if self.gaze is not None:
            self._gaze_anchor = {"laptop": self.gaze.yaw_laptop, "tablet": self.gaze.yaw_tablet}
        self.pose = None
        # The window currently held by the grab gesture, and where the user was
        # looking when they let go. Reported on release so the desktop can hand
        # the window to the iPad.
        self._grabbed = False
        # Frame health, so "the camera is black" is reported instead of looking
        # like an empty room.
        self.camera_mean = 0.0
        self.camera_dark = False
        self._dark_since: float | None = None
        self._last_reopen = 0.0

    def _tracker_ms(self, name: str) -> float:
        """One of the per-frame costs the tracker measures, or 0 if unavailable."""
        tracker = self.tracker
        return float(getattr(tracker, name, 0.0)) if tracker is not None else 0.0

    def _device_fps(self) -> float:
        """The camera's own delivery rate, or 0 when it cannot be measured."""
        tracker = self.tracker
        if tracker is None:
            return 0.0
        try:
            return float(tracker.device_fps)
        except Exception:  # noqa: BLE001 - diagnostics must never raise
            return 0.0

    # -- plumbing ----------------------------------------------------------
    async def handler(self, ws: ServerConnection) -> None:
        self.clients.add(ws)
        try:
            # Send the current snapshot immediately so a late-joining UI is not
            # blank. Once frames are flowing that is the last real status, so the
            # client learns the camera is live at once instead of waiting for the
            # next one; before the first frame there is nothing to say and the
            # placeholder is deliberately marked so the client keeps waiting.
            await ws.send(json.dumps(self._last_state or {"type": "status", "initial": True}))
            async for raw in ws:
                await self.on_command(raw)
        except Exception:
            pass
        finally:
            self.clients.discard(ws)

    async def on_command(self, raw: str | bytes) -> None:
        try:
            msg = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict):
            return

        kind = msg.get("t")
        now = int(time.monotonic() * 1000)
        events = []
        if kind == "gesture.arm":
            events = self.machine.arm(now)
        elif kind == "gesture.disarm":
            events = self.machine.disarm(now)
        elif kind == "gesture.windows":
            self.machine.set_window_count(msg.get("count"))
        elif kind == "gaze.calibrate":
            events = self._calibrate_gaze(now, str(msg.get("target") or LAPTOP))
        for event in events:
            await self.broadcast(self._event_payload(event))

    def _calibrate_gaze(self, now_ms: int, target: str) -> list[GestureEvent]:
        """Record where the head is pointing right now as one of the two screens.

        Both anchors are captured the same way and neither is treated as
        "straight ahead": the laptop may sit off to one side of the camera, and
        the iPad could be on either side of the laptop. Requiring the user to
        show each screen once is the only way to be sure which is which.
        """
        if target not in (LAPTOP, TABLET):
            target = LAPTOP
        if self.router.yaw is None:
            return [
                GestureEvent(
                    "gaze.calibrate.failed",
                    self.machine.phase,
                    "No face in view — look toward the camera, then press again.",
                    now_ms,
                )
            ]

        self._gaze_anchor[target] = self.router.yaw
        if LAPTOP not in self._gaze_anchor or TABLET not in self._gaze_anchor:
            return [
                GestureEvent(
                    "gaze.calibrate.partial",
                    self.machine.phase,
                    f"Recorded the {target}. Now turn to the other screen and press its button.",
                    now_ms,
                    {"target": target, "yaw": round(self._gaze_anchor[target], 1)},
                )
            ]

        calibration = GazeCalibration(self._gaze_anchor[LAPTOP], self._gaze_anchor[TABLET])
        if not calibration.is_usable():
            # Two anchors on top of each other cannot separate anything, and
            # saving them would make the router flap between screens. Drop the
            # newer one and say why instead of half-working.
            del self._gaze_anchor[target]
            return [
                GestureEvent(
                    "gaze.calibrate.failed",
                    self.machine.phase,
                    f"Those two looked almost the same ({calibration.separation:.0f}° apart). "
                    "Turn your head further toward the iPad and try again.",
                    now_ms,
                )
            ]

        self.gaze = calibration
        self.router.calibration = calibration
        save_gaze(GAZE_FILE, calibration)
        return [
            GestureEvent(
                "gaze.calibrate",
                self.machine.phase,
                "Gaze routing ready. Look at a screen, then release the window to send it there.",
                now_ms,
                {
                    "laptop": round(calibration.yaw_laptop, 1),
                    "tablet": round(calibration.yaw_tablet, 1),
                    "separation": round(calibration.separation, 1),
                },
            )
        ]

    def _annotate(self, event: GestureEvent) -> None:
        """Attach the gaze destination to the end of a grab.

        The decision is made here, at the moment of release, from the target the
        router has been holding all along. Deriving it in the UI instead would
        mean shipping the whole yaw history across the wire and re-deciding it
        there, with two places to get the thresholds wrong.
        """
        if event.kind == "window.grab":
            self._grabbed = True
            return
        if event.kind == "pointer.press":
            # A pinch is a real mouse-down on the screen the head is turned to.
            # The same router that decides window releases decides this, so a
            # press while looking at the iPad is relayed there instead.
            event.detail["gaze"] = self.router.release_target()
            return
        if event.kind == "pointer.release":
            # Annotated separately: the head may have moved since the press.
            # The main process always releases the real button for safety, and
            # only relays to the iPad when the release belongs there.
            event.detail["gaze"] = self.router.release_target()
            return
        if event.kind == "pointer.scroll":
            # The wheel belongs to the screen the head is turned to, exactly
            # like a click. Without this the main process fell back to the last
            # pointer frame, so looking at the iPad still turned the laptop's
            # page under the cursor.
            event.detail["gaze"] = self.router.release_target()
            return
        if event.kind != "window.release":
            return

        self._grabbed = False
        # Whether the camera saw the hand open, as opposed to simply losing it.
        event.detail["handOpen"] = self._hand_open
        # A decided target is enough: without anchors the router uses the
        # camera-relative default, so a fresh install still routes. A stale
        # target left over from before the head left frame is not a decision.
        target = self.router.release_target()
        calibrated = self.router.calibration is not None and self.router.calibration.is_usable()
        event.detail["gaze"] = target
        event.detail["gazeCalibrated"] = calibrated
        event.detail["gazeDefault"] = self.router.uses_default
        event.detail["gazeMode"] = self.router.snapshot()["mode"]
        event.detail["gazeSeen"] = self.router.target
        if target == TABLET:
            event.message = "Window released toward the iPad."
        elif target == LAPTOP:
            event.message = "Window released on the laptop."
        else:
            # Uncalibrated, or no face: stay put. Sending a window somewhere on
            # a guess is far worse than doing nothing.
            event.message = "Window released — nothing to route by, so it stays here."

    async def broadcast(self, payload: dict[str, Any], key: str | None = None) -> None:
        """Queue a message for the clients and return immediately.

        `key` marks a *snapshot*: a message that replaces the previous one with
        the same key rather than following it. The pointer and the status block
        are snapshots - a client that missed one wants the next, not both - and
        coalescing them is what keeps a slow consumer from costing the pipeline
        anything at all.

        With no key the message is an event and its order matters (a press before
        its release), so it goes into a queue; the queue is bounded and drops the
        oldest entry rather than growing without limit if a client stops reading.
        """
        if not self.clients:
            return
        data = json.dumps(payload)
        if key == "status":
            # Remembered, not just sent: a window that connects after the camera
            # is already running used to be sent `{"initial": True}` - a
            # placeholder that was never replaced, because nothing ever assigned
            # `_last_state`. The desktop correctly ignores it and waits for a real
            # status, which is up to STATUS_HZ away; but a *renderer* that reloads
            # while the service is running then saw no camera state at all and
            # re-showed the "Starting the camera" animation over a working camera.
            # Handing over the latest snapshot costs one message.
            self._last_state = payload
        if key is None:
            if len(self._events) == self._events.maxlen:
                self.dropped += 1
            self._events.append(data)
        else:
            self._snapshots[key] = data
        self._wake.set()
        if self._pump_task is None or self._pump_task.done():
            self._pump_task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        """Send queued messages to every client, awaiting at its own pace."""
        while self.running:
            await self._wake.wait()
            self._wake.clear()
            # Events first: they are what the user is waiting on.
            while self._events:
                await self._send_all(self._events.popleft())
            if not self.clients:
                self._snapshots.clear()
                continue
            snapshots = list(self._snapshots.values())
            self._snapshots.clear()
            for data in snapshots:
                await self._send_all(data)

    async def _send_all(self, data: str) -> None:
        # Copy: a client can close while we iterate.
        started = time.monotonic()
        for ws in list(self.clients):
            try:
                await ws.send(data)
            except Exception:
                self.clients.discard(ws)
        # A send that takes real time means the desktop stopped reading. It no
        # longer stalls the pipeline - that is the point of the pump - but it is
        # the witness for a freeze on the other side, so it is worth a line.
        spent_ms = (time.monotonic() - started) * 1000.0
        now_ms = int(time.monotonic() * 1000)
        if spent_ms > 100.0 and now_ms - self._slow_client_ms >= 2000:
            self._slow_client_ms = now_ms
            print(
                f"[orbit-gestures] slow client {spent_ms:.0f} ms "
                f"({len(data)} bytes, queued {len(self._events)})",
                file=sys.stderr,
            )

    def _event_payload(self, event: Any) -> dict[str, Any]:
        return {
            "type": "event",
            "kind": event.kind,
            "phase": event.phase.value,
            "message": event.message,
            "at": event.at_ms,
            "detail": event.detail,
        }

    # -- main loop ---------------------------------------------------------
    def _update_intent(self, now_ms: int, dot: float, fd: float) -> None:
        """Decide whether the right hand is in the gesture zone this frame.

        `dot` is `palm_camera_dot` (positive = palm toward the camera) and `fd`
        is the hand's distance from the mouth in face widths. Entry is strict on
        both; holding is looser, because a wrist roll or a pinch must not end the
        gesture it is in the middle of.

        The one asymmetry beyond the two thresholds is time: a hand close to the
        face is granted a grace period while the cursor is already active, so a
        pass in front of the face is not mistaken for resting on it. See
        INTENT_PROXIMITY_GRACE_MS.
        """
        face_ok_enter = fd == float("inf") or fd >= INTENT_MIN_FACE_DISTANCE
        face_ok_hold = fd == float("inf") or fd >= INTENT_HOLD_FACE_DISTANCE

        if self._intent_active and not face_ok_hold:
            if self._face_close_since is None:
                self._face_close_since = now_ms
        else:
            # Moving away, or the cursor is already off: no crossing to forgive.
            self._face_close_since = None

        crossing = (
            self._face_close_since is not None
            and now_ms - self._face_close_since < INTENT_PROXIMITY_GRACE_MS
        )

        palm_in_zone = (dot > INTENT_DOT_ON) and face_ok_enter
        palm_staying_zone = (dot > INTENT_DOT_OFF) and (face_ok_hold or crossing)

        if self._intent_active:
            # Already active: exit only after INTENT_EXIT_MS out of zone.
            if not palm_staying_zone:
                if self._intent_out_since is None:
                    self._intent_out_since = now_ms
                self._intent_in_since = None
                if now_ms - self._intent_out_since >= INTENT_EXIT_MS:
                    self._intent_active = False
                    self._intent_out_since = None
            else:
                self._intent_out_since = None
        else:
            # Inactive: enter only after INTENT_ENTER_MS in zone. The face
            # grace never helps here - a hand sitting on the chin must not wake
            # the cursor just because it has been there a while.
            if palm_in_zone:
                if self._intent_in_since is None:
                    self._intent_in_since = now_ms
                self._intent_out_since = None
                if now_ms - self._intent_in_since >= INTENT_ENTER_MS:
                    self._intent_active = True
                    self._intent_in_since = None
            else:
                self._intent_in_since = None

    def _freeze_pointer_out_of_zone(
        self,
        pointer: "PointerReading",
        now_ms: int,
        dot: float,
        fd: float,
    ) -> "PointerReading":
        """Freeze the cursor when the palm is not in the gesture zone.

        Returns the reading the machine should see. The *position* is replaced
        with the last in-zone point; nothing else is, so a pinch still presses
        where the cursor already is. See the call site for why each part matters.
        """
        # `self.pointer` is None for a frame after the hand was lost; the filter
        # still knows where the cursor is, and the raw hand must not move it.
        held = self.pointer
        if held is None:
            smoother = getattr(self, "smoother", None)
            held = smoother.value if smoother is not None else None
        frozen = held if held is not None else (pointer.x, pointer.y)
        gated = dataclass_replace(
            pointer,
            x=frozen[0],
            y=frozen[1],
            reason="not in gesture zone",
        )
        if now_ms - self._intent_diag_ms >= INTENT_DIAG_MS:
            self._intent_diag_ms = now_ms
            # Whether a pinch is travelling with the frozen point. The gate used
            # to drop it, so a close that landed while the palm was out of the
            # zone pressed nothing and there was no way to tell that from a
            # pinch the detector never saw. This line separates the two.
            pinch_note = "pinch forwarded" if pointer.pinch else "no pinch"
            print(
                "[orbit-gestures] cursor frozen: palm not in the gesture zone "
                f"(dot={dot:+.2f} need >{INTENT_DOT_ON:.2f}, "
                f"mouth={fd:.2f} need >={INTENT_MIN_FACE_DISTANCE:.2f}, "
                f"{pinch_note})",
                file=sys.stderr,
            )
        return gated

    def _drop_implausible_hands(
        self, result: FrameResult, aspect: float, now: float
    ) -> FrameResult:
        """`result` without detections that cannot physically be a hand.

        `hands`, `world_hands`, `hand_labels` and `hand_scores` stay aligned.
        """
        # A phantom sits on the face, so the check needs one. Keep the last face
        # for a second: the face landmarker drops frames of its own.
        face = result.faces[0] if result.faces else None
        if face is not None:
            self._plausibility_face = face
            self._plausibility_face_at = now
        elif now - self._plausibility_face_at <= 1.0:
            face = self._plausibility_face

        keep: list[int] = []
        rejected: list[str] = []
        for index, hand in enumerate(result.hands):
            ok, why = hand_plausibility(hand, face, aspect)
            if ok:
                keep.append(index)
            else:
                label = result.hand_labels[index] if index < len(result.hand_labels) else "?"
                rejected.append(f"{label}: {why}")
        if not rejected:
            return result

        if now - self._rejected_log_at >= 2.0:
            self._rejected_log_at = now
            print(
                "[orbit-gestures] ignored implausible hand - " + "; ".join(rejected),
                file=sys.stderr,
            )

        def pick(values: list) -> list:
            return [values[i] for i in keep if i < len(values)]

        scores = pick(result.hand_scores)
        return dataclass_replace(
            result,
            hands=pick(result.hands),
            world_hands=pick(result.world_hands),
            hand_labels=pick(result.hand_labels),
            hand_scores=scores,
            hand_confidence=max(scores, default=result.hand_confidence) if keep else 0.0,
        )

    async def _open_tracker(self) -> bool:
        """Open the camera, waiting out another app that still holds it.

        Windows gives the webcam to one process at a time. The old path exited
        the whole service on the first failure, which made the desktop tear
        down and respawn Python (reloading both MediaPipe models) every few
        seconds. When the other app finally closed, the UI had already reported
        a failure and the camera only came back after that restart cycle.

        Retry *in this process* instead. The WebSocket stays connected and the
        desktop keeps the truthful `starting` state - it never sees a status
        frame until a frame is actually being captured - so the loading
        animation stays up until the lens is genuinely free. Errors that are
        not about the camera (a missing model, a broken interpreter) still fail
        fast, because retrying those forever would hide a real installation
        problem.
        """
        delay = 1.0
        # Cleared *before* the camera is touched, not after it opens. Once a new
        # tracker is live the next status is only a frame away, and a client that
        # connects in that gap would otherwise be handed the previous session's
        # snapshot and told the camera was running with numbers it no longer has.
        self._last_state = {}
        while self.running:
            try:
                self.tracker = await asyncio.to_thread(Tracker, MODELS_DIR, CAMERA_INDEX)
                self.error = None
                return True
            except Exception as exc:  # noqa: BLE001 - classified below
                self.error = str(exc)
                camera_related = bool(
                    re.search(
                        r"camera|webcam|video capture|device|privacy|permission",
                        self.error,
                        re.IGNORECASE,
                    )
                )
                if not camera_related:
                    print(f"[orbit-gestures] camera or model failure: {exc}", file=sys.stderr)
                    await self.broadcast({"type": "error", "message": self.error})
                    self.running = False
                    return False
                print(
                    "[orbit-gestures] camera unavailable "
                    f"({self.error.splitlines()[0][:200]}); retrying in {delay:.1f}s",
                    file=sys.stderr,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 1.6, 5.0)
        return False

    async def run(self) -> None:
        if not await self._open_tracker():
            return

        print(
            f"[orbit-gestures] camera open, models in {MODELS_DIR} "
            f"({getattr(self.tracker, 'capture_description', 'unknown')})",
            file=sys.stderr,
        )
        # Measured loop throughput. Timing a single frame around the status block
        # divides by ~0, which is how the preview showed "1000000 fps"; a smoothed
        # frame-to-frame interval reports the real rate.
        last_tick = time.monotonic()
        smooth_fps = 0.0
        self._fps_log_ms = int(time.monotonic() * 1000)
        self._slow_log_ms = 0
        no_frame_started = time.monotonic()
        last_no_frame_log = 0.0
        # Reopen attempts that did not bring frames back. A device wedged by
        # another capture process cannot be cleared from inside this one - only a
        # new process gets a working handle - so after a couple of tries this
        # service exits and lets the desktop restart it.
        stall_reopens = 0
        last_no_frame_reopen = 0.0

        while self.running:
            frame_start = time.monotonic()
            if self.frames > 0:
                dt = frame_start - last_tick
                if dt > 0:
                    instant = 1.0 / dt
                    smooth_fps = instant if smooth_fps == 0.0 else smooth_fps * 0.85 + instant * 0.15
            last_tick = frame_start

            # MediaPipe is synchronous CPU work; keep it off the event loop so
            # arm/disarm commands are never blocked behind inference.
            read_started = time.monotonic()
            # The tracker's own thread, not the loop's shared pool: see
            # `Tracker._infer_pool` for the measured 93 ms inference spikes that
            # made a 30 fps camera run at 10 fps.
            frame, result = await self.tracker.read_async()
            # Split out the wait for the device. It is the camera's cadence, not
            # the pipeline's work, and lumping them together made every frame of a
            # 22 fps device look like a 62 ms hiccup.
            waited_ms = (time.monotonic() - read_started) * 1000.0
            self.frames += 1

            if not result.success:
                now_mono = time.monotonic()
                stalled = now_mono - no_frame_started
                if stalled >= 5.0 and now_mono - last_no_frame_log >= 5.0:
                    last_no_frame_log = now_mono
                    print(
                        f"[orbit-gestures] no camera frames for {stalled:.0f}s "
                        f"(device={self._device_fps():.1f}fps, "
                        f"read failures={getattr(self.tracker.grabber, 'failures', 0)}); "
                        "another app may be holding the camera",
                        file=sys.stderr,
                    )
                if stalled >= 10.0 and now_mono - last_no_frame_reopen >= 30.0:
                    last_no_frame_reopen = now_mono
                    stall_reopens += 1
                    reopened = await asyncio.to_thread(self.tracker.reopen_camera)
                    print(
                        "[orbit-gestures] camera stalled; "
                        + ("reopened the device" if reopened else "reopen failed"),
                        file=sys.stderr,
                    )
                    if reopened:
                        no_frame_started = time.monotonic()
                    if not reopened or stall_reopens >= 2:
                        # Measured on this machine: after a probe process had been
                        # grabbing frames, this service read nothing at all for
                        # minutes (1210 failed reads, 0 fps) while a brand-new
                        # process opened the same camera at 30.5 fps immediately.
                        # Reopening here cannot recover that, so stop holding the
                        # port and let the desktop start a fresh process. The word
                        # "busy" is what makes the desktop retry with its longer
                        # backoff instead of giving up after one attempt.
                        print(
                            "[orbit-gestures] camera busy: the device never "
                            "recovered after reopening; exiting so the desktop "
                            "can restart the service",
                            file=sys.stderr,
                        )
                        self.running = False
                        return
                await asyncio.sleep(0.1)
                continue

            no_frame_started = time.monotonic()
            stall_reopens = 0
            self.camera_mean = round(result.frame_mean, 1)
            self.camera_dark = result.frame_mean < DARK_FRAME_MEAN
            if self.camera_dark and self.frames > 90:
                now_mono = time.monotonic()
                if self._dark_since is None:
                    self._dark_since = now_mono
                elif (
                    now_mono - self._dark_since >= DARK_SECONDS_BEFORE_REOPEN
                    and now_mono - self._last_reopen >= REOPEN_COOLDOWN_S
                ):
                    self._last_reopen = now_mono
                    self._dark_since = None
                    reopened = await asyncio.to_thread(self.tracker.reopen_camera)
                    print(
                        "[orbit-gestures] camera stream was black; "
                        + ("reopened the device" if reopened else "reopen failed"),
                        file=sys.stderr,
                    )
            else:
                self._dark_since = None

            # Drop phantom "hands" before anything can see them: dedupe, hand
            # choice, mouth-cup reclaim, the peace scan, the left-hand gestures,
            # the logs, `handDetected` and the status landmarks all read
            # `result` from here on.
            frame_aspect = result.height / result.width if result.width and result.height else 1.0
            result = self._drop_implausible_hands(result, frame_aspect, time.monotonic())

            # One steady side per physical hand, before anything reads a label.
            result = dataclass_replace(
                result,
                hand_labels=self._identity.assign(
                    [
                        (a.x, a.y) if (a := pointer_anchor(h)) is not None else None
                        for h in result.hands
                    ],
                    result.hand_labels,
                    int(time.monotonic() * 1000),
                    locked=bool(
                        self.machine.grab_active
                        or self.machine.pinching
                        or self.machine.switcher_open
                    ),
                ),
            )

            # Pick the hand to follow. The pointer is deliberately **right-hand
            # only**: `choose_hand` returns None when the right hand is not in
            # frame, even if a left hand is. That keeps the cursor, clicks and
            # grabs idle rather than following the wrong limb. Deliberately not
            # driven by the calibration label either, so a calibration taken in a
            # previous run cannot re-bind control to a left hand.
            preferred_hand = "Right"
            # Where each detected hand is, so the choice between two hands that
            # both claim the label can be made on continuity rather than on
            # MediaPipe's ordering. See `choose_hand`.
            hand_anchors = [
                (a.x, a.y) if (a := pointer_anchor(candidate)) is not None else None
                for candidate in result.hands
            ]
            # Remember where the other hand is while the labels are trustworthy.
            # If the right hand is relabelled Left, this anchor is what tells a
            # genuinely different left hand apart from the same right hand.
            now_mono = time.monotonic()
            right_anchors = [
                hand_anchors[index]
                for index, label in enumerate(result.hand_labels)
                if str(label).strip().lower() == preferred_hand.lower()
                and index < len(hand_anchors)
                and hand_anchors[index] is not None
            ]
            left_anchors = [
                hand_anchors[index]
                for index, label in enumerate(result.hand_labels)
                if str(label).strip().lower() == "left"
                and index < len(hand_anchors)
                and hand_anchors[index] is not None
            ]
            if right_anchors and left_anchors:
                # The genuine other hand is the Left detection farthest from
                # the Right cluster: a duplicate of the right hand can also be
                # labelled Left, and must not become the anchor that blocks the
                # right hand's own label-flip keep.
                def _nearest_right(anchor: tuple[float, float]) -> float:
                    return min(
                        ((anchor[0] - other[0]) ** 2 + (anchor[1] - other[1]) ** 2) ** 0.5
                        for other in right_anchors
                    )

                self._left_seen_anchor = max(left_anchors, key=_nearest_right)
                self._left_seen_at = now_mono
            # A held object makes the detector report two hands where there is
            # one. Collapse them before anything reads the labels.
            distinct = dedupe_hands(
                hand_anchors,
                result.hand_scores,
                labels=result.hand_labels,
            )
            distinct_labels = [result.hand_labels[i] for i in distinct if i < len(result.hand_labels)]
            distinct_anchors = [hand_anchors[i] for i in distinct]
            distinct_scores = [
                result.hand_scores[i] if i < len(result.hand_scores) else 0.0 for i in distinct
            ]
            local_index, hand_choice = choose_hand(
                distinct_labels,
                prefer=preferred_hand,
                anchors=distinct_anchors,
                near=self._pointer_anchor,
                scores=distinct_scores,
                # Only while the cursor has a history and the hand driving it
                # was recently confirmed as the right one. Without that, a lone
                # left hand would start moving the pointer on its own.
                allow_label_flip=(
                    self._pointer_ready
                    and self._pointer_anchor is not None
                    and self._pointer_right_at > 0.0
                    and now_mono - self._pointer_right_at <= POINTER_LABEL_GRACE_MS / 1000.0
                ),
                # Only a fresh left-hand anchor is meaningful; a stale one could
                # block a relabelled right hand that has moved onto that spot.
                avoid=(
                    self._left_seen_anchor
                    if now_mono - self._left_seen_at <= POINTER_LABEL_GRACE_MS / 1000.0
                    else None
                ),
            )
            hand_index = distinct[local_index] if local_index is not None and local_index < len(distinct) else None
            # Two hands and no Right label: MediaPipe sometimes calls both of
            # them Left when one is partly behind the other. Without a fallback
            # the pointer froze and every right-hand gesture stopped for as long
            # as the left hand was in frame. Pick the hand that is *not* where
            # the left hand has been tracking; if there is no left history yet,
            # the one nearest the last cursor. The left-hand gesture selection
            # below skips whichever index is chosen here, so the roles stay apart.
            if hand_index is None and len(distinct) >= 2:
                left_near = self._left_anchor_last
                best: tuple[float, int] | None = None
                for local, anchor in enumerate(distinct_anchors):
                    if not anchor:
                        continue
                    # A third, low-confidence detection beside the two real hands
                    # used to win this fallback for being farthest from the left
                    # hand. It then moved the cursor to the taskbar and pressed
                    # there - the reported taskbar glitch. Only a confident hand
                    # may take over the pointer.
                    if local < len(distinct_scores) and distinct_scores[local] < 0.75:
                        continue
                    d_pointer = (
                        ((anchor[0] - self._pointer_anchor[0]) ** 2 + (anchor[1] - self._pointer_anchor[1]) ** 2) ** 0.5
                        if self._pointer_anchor is not None
                        else 0.0
                    )
                    if left_near is not None:
                        d_left = ((anchor[0] - left_near[0]) ** 2 + (anchor[1] - left_near[1]) ** 2) ** 0.5
                        # Farthest from the left hand wins.
                        rank = -d_left
                    else:
                        rank = d_pointer
                    if best is None or rank < best[0]:
                        best = (rank, distinct[local])
                if best is not None:
                    hand_index = best[1]
                    hand_choice = "fallback (two hands, no right label)"
            # A phone held in the other hand can be detected as a hand, sometimes
            # twice, and then the cursor sits on it while the real hand moves:
            #
            #   "I tried holding a phone on my left hand and move my right hand to
            #    move the mouse pointer. But it didn't work."
            #
            # Which hand was chosen, and out of what, is not visible anywhere
            # else, so it is logged when it is ambiguous - once a second at most.
            labels_right = [
                index
                for index, label in enumerate(distinct_labels)
                if str(label).strip().lower() == preferred_hand.lower()
            ]
            if (
                len(result.hands) > 1
                and time.monotonic() - self._pick_log_at >= 1.0
                and (len(labels_right) != 1 or hand_index is None)
            ):
                self._pick_log_at = time.monotonic()
                described = " ".join(
                    f"[{i}] {result.hand_labels[i] or '?'} "
                    f"score={result.hand_scores[i] if i < len(result.hand_scores) else 0.0:.2f} "
                    f"at={hand_anchors[i][0]:.2f},{hand_anchors[i][1]:.2f}"
                    if hand_anchors[i]
                    else f"[{i}] {result.hand_labels[i] or '?'} no anchor"
                    for i in range(len(result.hands))
                )
                print(
                    f"[orbit-gestures] hand pick: chose {hand_index} of "
                    f"{len(result.hands)} by {hand_choice} ({described})",
                    file=sys.stderr,
                )
            hand_detected = bool(result.hands)
            hand = (
                result.hands[hand_index]
                if hand_index is not None and hand_index < len(result.hands)
                else None
            )
            world_hand = (
                result.world_hands[hand_index]
                if hand_index is not None and hand_index < len(result.world_hands)
                else None
            )
            hand_label = (
                result.hand_labels[hand_index]
                if hand_index is not None and hand_index < len(result.hand_labels)
                else ""
            )
            if hand_label.strip().lower() == preferred_hand.lower():
                self._pointer_right_at = time.monotonic()
            hand_score = (
                result.hand_scores[hand_index]
                if hand_index is not None and hand_index < len(result.hand_scores)
                else 0.0
            )
            # Presence, not the handedness category score. MediaPipe leaves the
            # category unnamed on many frames; that is not a reason to stop
            # tracking a hand whose landmarks are right there.
            hand_confidence = 1.0 if hand is not None else 0.0
            face = result.faces[0] if result.faces else None
            now_face = time.monotonic()
            if face is not None:
                self._last_face = face
                self._last_face_at = now_face
            elif self._last_face is not None and (
                now_face - self._last_face_at <= 1.2
                or (
                    # A fist at the mouth hides the face for as long as it stays.
                    now_face - self._last_face_at <= 6.0
                    and any(hand_mouth_distance(h, self._last_face) <= 1.8 for h in result.hands)
                )
            ):
                # Keep the mouth geometry through a brief occlusion by the hand.
                face = self._last_face

            # A cupped hand at the mouth is dictation no matter which hand the
            # pointer happened to pick.
            #
            # MediaPipe often labels both hands "Left" when one is partly behind
            # the other, and the pointer fallback then keeps the hand it was
            # already following. The right fist brought to the mouth could be the
            # other one, so dictation never fired. Scan the labelled right hand
            # first, then the pointer's choice, and let a mouth cup reclaim the
            # frame.
            if self.machine.armed and face is not None:
                right_candidates = [
                    index
                    for index, label in enumerate(result.hand_labels)
                    if str(label).strip().lower() == preferred_hand.lower()
                ]
                if hand_index is not None and hand_index not in right_candidates:
                    right_candidates.append(hand_index)
                for candidate_index in right_candidates:
                    if candidate_index >= len(result.hands):
                        continue
                    candidate_world = (
                        result.world_hands[candidate_index]
                        if candidate_index < len(result.world_hands)
                        else None
                    )
                    mouth = detect_fist(
                        result.hands[candidate_index],
                        face,
                        frame_aspect=frame_aspect,
                        curl_threshold=GRAB_CURL_THRESHOLD,
                        pinching=False,
                        scrolling=False,
                        world_hand=candidate_world,
                    )
                    claims = mouth.at_mouth
                    zone = assess_mouth(
                        result.hands[candidate_index], candidate_world, face,
                        result.width, result.height, self._require_eye_contact,
                    )
                    if zone is not None:
                        claims = zone.enter or (self.machine.phase is Phase.LISTENING and zone.hold)
                    if claims:
                        hand_index = candidate_index
                        hand = result.hands[candidate_index]
                        world_hand = candidate_world
                        hand_label = (
                            result.hand_labels[candidate_index]
                            if candidate_index < len(result.hand_labels)
                            else ""
                        )
                        hand_score = (
                            result.hand_scores[candidate_index]
                            if candidate_index < len(result.hand_scores)
                            else 0.0
                        )
                        break

            # Remember where the palm is so a calibrate request can capture it.
            anchor = pointer_anchor(hand) if hand else None
            self._last_anchor = None if anchor is None else (anchor.x, anchor.y)
            if anchor is not None:
                self._pointer_anchor = (anchor.x, anchor.y)

            now_ms = int(time.monotonic() * 1000)

            # Head pose for gaze routing. This runs whether or not the gesture
            # machine is armed, so the Gestures tab can show the reading while
            # the user sets the two anchors up.
            matrix = result.face_matrices[0] if result.face_matrices else None
            self.pose = head_pose(matrix)
            self.router.observe(now_ms, self.pose.yaw if self.pose is not None else None)

            # Pointer and pinch. The pinch uses hysteresis internally, so we pass
            # in whether we were pinching on the previous frame.
            #
            # This runs *before* detect_fist because a pinch has to veto the
            # grab: pinching curls the fingers, and a curled hand is otherwise
            # indistinguishable from the fist that starts a grab.
            pointer = detect_pointer(
                hand,
                confidence=hand_confidence if hand else 0.0,
                was_pinching=self._was_pinching,
                # Only sticky for the same short window the wheel itself uses, so
                # a dropped frame cannot click mid-scroll but the scroll still
                # ends promptly once the hand actually opens.
                was_scrolling=(now_ms - self._scroll_seen_ms) <= SCROLL_STICKY_MS,
                world_hand=world_hand,
                # The same closed-hand test the grab uses.
                #
                # `detect_pointer` defaulted to FIST_CURL_THRESHOLD (0.65) while
                # `detect_fist` below is given GRAB_CURL_THRESHOLD (0.52). A
                # natural grab-shaped hand sits in between, so it was a fist to
                # the grab and an open hand to the pointer: the pointer reported
                # a pinch, that pinch vetoed the grab, and the 500 ms grab hold
                # restarted from zero - a grab that only worked when the hand
                # happened to be balled tightly enough.
                fist_curl_threshold=GRAB_CURL_THRESHOLD,
            )
            if not self._pointer_ready and pointer.hand_visible and anchor is not None:
                # Nothing is snapped or sampled here. The mapping is already
                # absolute: the frame centre is the screen centre, so the first
                # visible frame is exactly where the palm is. This flag only
                # enables the label-flip keep for the rest of the run.
                self._pointer_ready = True
                print(
                    "[orbit-gestures] pointer started at the frame-centre mapping "
                    f"(hand x={anchor.x:.3f} y={anchor.y:.3f})",
                    file=sys.stderr,
                )
            # A pinch that is not a scroll is a click, and the two gestures begin
            # in the same place: thumb at the index tip. When the scroll is
            # reported as a click there is nothing in the outcome to say which
            # gate refused it, so print the gates themselves, once a second.
            if (
                pointer.pinch
                and not pointer.scrolling
                and now_ms - self._pinch_diag_ms >= PINCH_DIAG_MS
            ):
                self._pinch_diag_ms = now_ms
                print(
                    f"[orbit-gestures] pinch, not scroll: {pinch_readout(hand, world_hand)}",
                    file=sys.stderr,
                )

            # Cursor position from the whole palm, so a curling hand does not
            # make it zig-zag.
            if hand is not None and pointer.hand_visible:
                steady = self._palm.update(hand, world_hand, now_ms)
                if steady is not None:
                    pointer = dataclass_replace(
                        pointer,
                        x=max(0.0, min(1.0, POINTER_CENTER + (steady[0] - POINTER_CENTER) * POINTER_POSITION_GAIN_X * POINTER_GAIN)),
                        y=max(0.0, min(1.0, POINTER_CENTER + (steady[1] - POINTER_CENTER) * POINTER_POSITION_GAIN_Y * POINTER_GAIN)),
                    )

            if self.machine.grab_active or not self.machine.armed:
                self._scroll_latch.reset()
            elif self._scroll_latch.update(hand, world_hand, pointer.scrolling, now_ms):
                pointer = dataclass_replace(pointer, pinch=False, scrolling=True, reason="scroll")

            fist = detect_fist(
                hand,
                face,
                frame_aspect=frame_aspect,
                curl_threshold=GRAB_CURL_THRESHOLD,
                # The fist owns the hand while a grab is held.
                #
                # Reported: "it doesn't work when I grab it; only as I release
                # the fist it moves briefly." Moving the hand makes the thumb
                # drift next to the index, so `detect_pointer` reports a pinch
                # for a frame or two. Passing that into `detect_fist` made it
                # return `curled=False` on those frames, the 300 ms release grace
                # expired, the window was dropped and the drag stopped - then the
                # next open frame moved it once and the release ended it. A held
                # grab must not be re-judged by a gesture it already owns.
                pinching=pointer.pinch and not self.machine.grab_active,
                # Same rule for the wheel: once the window is held, a transient
                # scroll pose cannot cancel the drag.
                scrolling=(
                    pointer.scrolling
                    and self.machine.scrolling
                    and not self.machine.grab_active
                ),
                world_hand=world_hand,
                # Once a window is held, the fist owns the frame: the far edge of
                # the pickup band must not end the drag when the hand sweeps out
                # to the side. See `detect_fist`'s `held` note.
                held=self.machine.grab_active,
                # A cup that has already started is judged against the looser
                # exit depth, so leaning forward in the chair does not shrink
                # the measured depth past the entry gate and drop dictation
                # mid-sentence. See `detect_fist`'s `mouth_exit_depth`.
                mouth_active=self.machine.mouth_active,
            )

            # Dictation is decided in 3D: is the fist in front of the lips, and
            # are the eyes on the camera? This replaces the flat box `detect_fist`
            # uses, whenever the face carries the full landmark set.
            zone = assess_mouth(
                hand, world_hand, face, result.width, result.height, self._require_eye_contact
            )
            if not self.machine.grab_active and (zone is not None or face is None):
                listening = self.machine.phase is Phase.LISTENING
                at_mouth = self._mouth_latch.update(now_ms, zone, hand is not None, listening)
                near_face = zone is not None and (zone.near_face or zone.hold)
                fist = dataclass_replace(
                    fist,
                    at_mouth=at_mouth,
                    curled=fist.curled or at_mouth,
                    # A closed hand around the face is never a window grab.
                    in_front=fist.in_front and not at_mouth and not near_face,
                    # The machine holds a running session longer while this is small.
                    distance=0.5 if at_mouth else max(fist.distance, 2.0) if zone is not None else fist.distance,
                    reason=zone.reason if zone is not None else fist.reason,
                )
            curls = (finger_curls_3d(world_hand) or finger_curls(hand)) if hand else []
            self._hand_open = bool(curls) and max(curls) < 0.35

            # What the mouth test actually measured, once a second while a closed
            # fist is near the face.
            #
            # "The dictation gesture does nothing at the mouth" has two very
            # different causes - the hand never being read as closed, and the
            # hold landing just outside the sideways limit - and from the outside
            # they look identical. Printing distance and lateral offset makes
            # `detect_fist`'s decision readable, and those two numbers are what
            # the threshold should be set from. Throttled, and only near the
            # face, so an ordinary pointing hand adds nothing to the log.
            if (
                self.machine.armed
                and fist.curled
                and now_ms - self._mouth_diag_ms >= PINCH_DIAG_MS
            ):
                offsets = mouth_offsets(hand, face)
                if offsets is not None and offsets[0] <= MOUTH_DIAG_FACE_WIDTHS:
                    self._mouth_diag_ms = now_ms
                    print(
                        "[orbit-gestures] fist near face: "
                        f"distance={offsets[0]:.2f} lateral={offsets[1]:.2f} "
                        f"depth={offsets[2]:.2f} vertical={offsets[3]:.2f} "
                        f"at_mouth={str(fist.at_mouth).lower()} ({fist.reason})",
                        file=sys.stderr,
                    )

            # A hand at the mouth is dictation, never a pointer click or a
            # wheel. The closed fingers can produce a pinch-shaped reading on
            # the very same frame, so the pointer flags are cleared here before
            # the machine sees them. Without this, `pinching` returned early in
            # `machine.update` and dictation never started even though
            # `fist.at_mouth` was true.
            if fist.at_mouth and (pointer.pinch or pointer.scrolling):
                pointer = dataclass_replace(
                    pointer,
                    pinch=False,
                    scrolling=False,
                    reason="cupped at mouth",
                )

            # ------------------------------------------------------------------
            # Intent gate: only activate when the palm is in "mouse grip"
            # position — tilted toward the camera, hand raised from the body.
            #
            # Uses palm_camera_dot: the RAW z of the palm normal BEFORE the
            # forced sign-flip in palm_frame. Negative = palm faces camera.
            # palm_normal() (the flipped version) always returns z ≤ 0 and
            # was useless here — it lost the distinction between camera-facing
            # and face-inward orientations.
            # ------------------------------------------------------------------
            dot: float = 0.0  # 0 = unknown / edge-on
            if world_hand is not None:
                dot = palm_camera_dot(world_hand)   # > 0 = palm toward camera

            # Face-distance guard: block a hand resting at the chin/chest.
            # Two thresholds: stricter to enter, more relaxed to hold, so a
            # pinch at chest height doesn't drop the cursor mid-click. The
            # hold side also ignores a brief pass in front of the face; see
            # INTENT_PROXIMITY_GRACE_MS.
            fd = hand_mouth_distance(hand, face) if (hand is not None and face is not None) else float("inf")
            self._update_intent(now_ms, dot, fd)

            # Suppress the *pointer* when the palm is not in the gesture zone.
            # Exception: once a grab is already active, keep it alive so the
            # user does not drop a window by rolling their wrist mid-drag.
            #
            # Closed-hand gestures are deliberately not gated here. A fist made
            # to grab, or a cupped hand at the mouth, holds the palm edge-on or
            # facing away, so `palm_camera_dot` is near zero or negative even
            # though the gesture is perfectly deliberate. Suppressing
            # `in_front`/`at_mouth` with the pointer meant the intent gate - added
            # to stop a resting open hand from moving the cursor - also refused
            # the grab and the dictation it was meant to enable. The pointer is
            # still frozen while the palm is out of zone; a curled hand simply
            # keeps its ability to grab or dictate.
            #
            # The press must survive the gate too. Zeroing `pinch` and hiding
            # the hand made a real pinch read as "hand left the frame" to the
            # machine, which released the button and dropped the click. Aiming
            # with a mouse grip rolls the wrist, so the palm is often just
            # outside the zone exactly when the fingers close - reported as
            # "clicks don't register". Freeze the position at the last point the
            # cursor was allowed to be, and keep the pinch and the hand: the
            # cursor cannot wander under a resting hand, but a deliberate pinch
            # still presses exactly where the cursor already is.
            #
            # A press also keeps the gate open. With the pinch forwarded but the
            # cursor frozen, a pinch that closed just outside the zone pressed
            # and then every following frame reported the same position, so the
            # hand could not drag the thing it had just picked up. Holding the
            # gate open for the duration of the press is what makes a click that
            # lands also become a drag; letting go of the pinch ends it.
            #
            # Reported as clicks that "register not at all or intermittently":
            # the cursor then froze a few pixels from the target and the next
            # pinch pressed there instead of where the user was aiming.
            pressing = bool(pointer.pinch or self.machine.pinching)
            if not self._intent_active and not self.machine.grab_active and not pressing:
                pointer = self._freeze_pointer_out_of_zone(pointer, now_ms, dot, fd)
                if not fist.curled:
                    fist = dataclass_replace(fist, in_front=False, at_mouth=False)

            # ── Peace-sign pause toggle ───────────────────────────────────────
            # Index + middle up, ring + pinky curled, held for PEACE_HOLD_MS →
            # toggle gesture control.
            #
            # EVERY detected hand is scanned, not just the right one. The cursor
            # is bound to the right palm, so an earlier version (which only had
            # `hand` available here) could not see a left-hand peace sign at all.
            #
            # The palm-direction gate that used to be here is gone. It required
            # `palm_camera_dot` on the correct side of zero with the opposite sign
            # per hand (the two hands wind in opposite directions), and in practice
            # a hand held up to the side - where a V sign naturally sits - reads
            # near zero or past it, so the pose was only accepted when the palm was
            # squarely at the camera. Reported: "the peace sign doesn't register...
            # only works when I cross my fingers." Two fingers up with two folded
            # is a distinct enough shape on its own; `peace_sign_pose` rejects an
            # open hand and a fist without any orientation input.
            peace_now = False
            peace_pose_ok = False
            peace_hand = ""
            # Finger reach of the best candidate hand, for the diagnostics panel.
            # "no V sign" plus "2.0 1.9 1.7 1.0" says *which* finger disagreed,
            # which is the only way to tune this without sitting in front of the
            # camera with the user. The palm value and the tilt answer the other
            # half of the question: whether the hand was *presented* at all.
            peace_reach = ""
            peace_palm = float('nan')
            peace_tilt = float('nan')
            # Why the sign was not taken, in one string. The gesture is refused
            # by one of two different gates, and from the outside the two look
            # identical - "my peace sign does nothing" - so the reason is logged
            # (throttled) and published rather than left to guesswork.
            peace_blocked = ""
            peace_shape_ok = False
            # A pinch is not a peace sign, and the service knows the difference
            # better than the shape test can: the three-finger pinch that drives
            # the window switcher, the right-hand click and the wheel all hold
            # their fingers in a V-like shape. Reported: "it confuses a lot of
            # gestures with the peace symbol." While any of them owns the hands,
            # the peace hold is neither accumulated nor allowed to complete - so
            # holding the switcher for a few seconds cannot disarm the gestures
            # the user is using.
            holding_other_gesture = bool(
                self._left_pinch.on
                or self.machine.pinching
                or self.machine.scrolling
                or self.machine.switcher_open
            )
            if not self.machine.grab_active and not holding_other_gesture:
                for index in range(len(result.hands)):
                    h = result.hands[index]
                    h_world = (
                        result.world_hands[index]
                        if index < len(result.world_hands)
                        else None
                    )
                    label = (
                        result.hand_labels[index]
                        if index < len(result.hand_labels)
                        else ""
                    )
                    # The label is needed, not just for reporting: "palm towards
                    # the camera" has opposite signs on the two hands, so without
                    # it the back of a hand passes the same test as the palm.
                    shape_ok = peace_sign_pose(
                        h, h_world, handedness=label, require_orientation=False
                    )
                    orient_ok, palm, tilt = False, float("nan"), float("nan")
                    if shape_ok:
                        orient_ok, palm, tilt = peace_orientation(h, h_world, handedness=label)
                    pose = shape_ok and orient_ok
                    if not peace_reach:
                        peace_reach = peace_reach_text(h_world)
                        peace_palm, peace_tilt = palm, tilt
                    peace_shape_ok = peace_shape_ok or shape_ok
                    peace_pose_ok = peace_pose_ok or pose
                    if pose:
                        peace_now = True
                        peace_hand = str(label or "unknown")
                        break
                    if shape_ok and not orient_ok and not peace_blocked:
                        # A V sign was made, and it was refused for how it was
                        # presented. Name the half that failed and the number it
                        # failed on, so the gate can be judged from a real hand.
                        if isnan(palm):
                            why = "no world landmarks to read the palm from"
                        elif abs(palm) < PEACE_PALM_FACING_MIN:
                            # Signed: positive is palm-forward for a right hand,
                            # negative for a left one.
                            why = (
                                f"edge-on (palm={palm:+.2f}, hand={label}, "
                                f"need {PEACE_PALM_FACING_MIN} toward the camera)"
                            )
                        else:
                            why = f"back of the hand (palm={palm:+.2f})"
                        peace_blocked = (
                            f"{why}, tilt={tilt:.0f} deg "
                            f"(need {PEACE_UPRIGHT_MIN:.2f} of vertical) hand={label or 'unknown'}"
                        )

            # Dropout grace: track when the pose was last seen and only reset the
            # countdown once it has genuinely been gone for PEACE_GRACE_MS.
            # While latched (right after a toggle) the hold is not restarted, so
            # holding the sign does not flip the state back and forth.
            if peace_now:
                self._peace_last_seen_ms = now_ms
                if self._peace_start_ms is None and not self._peace_latched:
                    self._peace_start_ms = now_ms
            elif (
                self._peace_last_seen_ms is not None
                and now_ms - self._peace_last_seen_ms > PEACE_GRACE_MS
            ):
                # Genuinely released: forget the hold and re-arm the toggle.
                self._peace_start_ms = None
                self._peace_last_seen_ms = None
                self._peace_latched = False

            if peace_blocked != self._peace_blocked:
                self._peace_blocked = peace_blocked
                if peace_blocked:
                    print(
                        f"[orbit-gestures] peace sign refused: {peace_blocked}",
                        file=sys.stderr,
                    )

            peace_progress = 0.0
            if self._peace_start_ms is not None:
                held_peace = now_ms - self._peace_start_ms
                peace_progress = min(1.0, held_peace / PEACE_HOLD_MS)
                if now_ms - self._peace_progress_log >= 500:
                    self._peace_progress_log = now_ms
                    print(
                        f"[orbit-gestures] peace hold {peace_progress * 100:.0f}% "
                        f"(hand={peace_hand or 'unknown'} reach={peace_reach or '--'})",
                        file=sys.stderr,
                    )
                if held_peace >= PEACE_HOLD_MS:
                    # Flip the machine's armed flag, not a private pause flag:
                    # that is the switch the Gestures page shows and the desktop
                    # already honours (it drops pointer frames and releases
                    # anything held when `armed` is false).  Disarming emits the
                    # pointer/window resets itself, so nothing is left pressed.
                    toggled = (
                        self.machine.disarm(now_ms)
                        if self.machine.armed
                        else self.machine.arm(now_ms)
                    )
                    for event in toggled:
                        await self.broadcast(self._event_payload(event))
                    self._peace_start_ms = None
                    self._peace_latched = True
                    self._peace_toggle_ms = now_ms
                    peace_progress = 0.0
                    print(
                        f"[orbit-gestures] gestures "
                        f"{'OFF' if not self.machine.armed else 'ON'} via peace sign",
                        file=sys.stderr,
                    )

            # Nothing below needs a pause check: a disarmed machine returns no
            # events at all (`machine.update`) and the desktop drops the pointer
            # frames, so the hand keeps being tracked but cannot act.

            if pointer.hand_visible:
                self.pointer = self.smoother.update(
                    (pointer.x, pointer.y), now_ms, calm=min(1.0, self._palm.curl * 2.5)
                )
            else:
                # Hold the filter's value rather than resetting it.
                #
                # A single frame outside the intent zone - the palm rolling off
                # camera for a moment, one lost face detection - used to reset
                # the smoother, so the next visible frame snapped the cursor
                # straight onto the raw target instead of easing into it. The
                # filter's own `max_gap_ms` still snaps after a real absence and
                # its jump guard still rejects a teleport, so nothing is lost.
                self.pointer = None
            self.pinching = pointer.pinch

            # High-rate pointer stream, separate from the 12 Hz status block.
            # The desktop main process feeds these straight into the Windows
            # cursor; the renderer never sees them, so the OS pointer stays
            # smooth without re-rendering React 30 times a second.
            pointer_now = time.monotonic()
            if pointer_now - self.last_pointer >= 1.0 / POINTER_HZ:
                self.last_pointer = pointer_now
                await self.broadcast(
                    {
                        "type": "pointer",
                        "x": None if self.pointer is None else round(self.pointer[0], 4),
                        "y": None if self.pointer is None else round(self.pointer[1], 4),
                        "handVisible": pointer.hand_visible,
                        "pinch": pointer.pinch,
                        # Sticky by a few frames: the scroll accumulator survives
                        # a pose flicker, so the cursor must stay frozen for the
                        # same window instead of stuttering.
                        "scrolling": pointer.scrolling or self.machine.scrolling,
                        # Lets the desktop suppress cursor movement while hand
                        # control is disarmed, without losing the position the
                        # preview still wants to draw.
                        "armed": self.machine.armed,
                        # Whether the router actually has a face this frame. The
                        # gaze target below is held through a short lost-face
                        # grace, so it alone cannot tell "the user is still here"
                        # from "the user turned and the router is holding its old
                        # answer". The desktop uses this to decide when the iPad
                        # is allowed to be the witness instead.
                        "faceVisible": self.pose is not None,
                        "gaze": self.router.release_target(),
                        # Only meaningful without saved anchors, where 0 is "facing this camera".
                        "yaw": (
                            round(self.router.yaw, 1)
                            if self.router.uses_default and self.router.yaw is not None
                            else None
                        ),
                        "peaceProgress": round(peace_progress, 2),
                        "paused": not self.machine.armed,
                        "at": now_ms,
                    },
                    key="pointer",
                )

            # The palm normal, kept only for the diagnostics panel. It no longer
            # drives the cursor — the hand cannot yaw a palm that faces the
            # camera, so orientation aiming could never reach the sides of the
            # screen.
            self.ray = None
            if world_hand and self.pointer is not None:
                palm = palm_frame(world_hand)
                if palm is not None:
                    _origin, _u, normal = palm
                    self.ray = {
                        "normal": [round(normal.x, 4), round(normal.y, 4), round(normal.z, 4)],
                        "hit": [round(self.pointer[0], 4), round(self.pointer[1], 4)],
                    }

            # Remember recent positions so a release can be judged as a throw.
            if pointer.hand_visible:
                self.throws.observe(now_ms, pointer.x, pointer.y, pointer.pinch)
            else:
                self.throws.reset()

            # Left hand: a fist held out switches virtual desktops, the way a
            # four-finger trackpad swipe does. Read separately so it works with
            # no right hand in frame, and it never touches the cursor: the
            # pointer stays bound to the right palm.
            # Same continuity rule as the cursor hand: two hands can both be
            # labelled Left (a phone in one of them), and taking the first one
            # each frame made the left-hand gestures jump between two objects.
            local_left, _left_choice = choose_hand(
                distinct_labels,
                prefer="Left",
                anchors=distinct_anchors,
                near=self._left_anchor_last,
                scores=distinct_scores,
            )
            left_index = distinct[local_left] if local_left is not None and local_left < len(distinct) else None
            left_fist = False
            left_pointer: tuple[float, float] | None = None
            left_hand = None
            left_world = None
            if not self.machine.armed:
                # Reset the pinch latch cleanly and skip all left-hand gesture
                # processing while gestures are off, so re-enabling does not
                # resume a half-finished swipe.
                self._left_pinch.update(None, None, now_ms, float("inf"))
                left_index = None
            left_dot = 0.0   # palm_camera_dot for the left hand; set below if visible
            if (
                left_index is not None
                and left_index != hand_index
                and left_index < len(result.hands)
            ):
                left_hand = result.hands[left_index]
                left_world = (
                    result.world_hands[left_index]
                    if left_index < len(result.world_hands)
                    else None
                )
                # Overlap guard: when both hands are detected and their centroids
                # are very close, they are most likely folded or crossed. Suppress
                # all left-hand gestures in that case — the user is at rest, not
                # deliberately gesturing.
                if hand is not None:
                    r_anchor = pointer_anchor(hand)
                    l_anchor = pointer_anchor(left_hand)
                    if r_anchor is not None and l_anchor is not None:
                        dx = r_anchor.x - l_anchor.x
                        dy = r_anchor.y - l_anchor.y
                        if (dx * dx + dy * dy) ** 0.5 < HANDS_OVERLAP_DISTANCE:
                            left_hand = None
                            left_world = None
                # Palm orientation, recorded but no longer used to delete the
                # hand. The left hand has OPPOSITE cross-product winding to the
                # right one (different chirality), so `palm_camera_dot` returns a
                # NEGATIVE value when the left palm faces the camera.
                #
                # This used to suppress the whole left hand above 0.30, which
                # is squarely inside the range a hand sweeps through while the
                # wrist turns during a sideways swipe. The fist vanished for a
                # few frames mid-gesture and the travel reset - the reported
                # "flickering-ish detection". Only the window-switcher pinch
                # needs the palm to face forward, because its pose can otherwise
                # be confused with the back of a half-closed hand; the fist
                # swipe works at any angle and is left alone.
                if left_hand is not None and left_world is not None:
                    left_dot = palm_camera_dot(left_world)
            # Three fingers pinched on the left hand opens the window switcher.
            # Requested: "pinch with 3 fingers on my left hand... like pressing
            # alt + tab". It is the same three fingertips as the right hand's
            # scroll, read by a left-hand variant that allows a folded index - a
            # real pinch bends it, and the scroll gate rejects exactly that (see
            # geometry).
            #
            # Requested: "ensure that it can differentiate between me keeping a
            # fist in front of me and me say rest my fist on my chin. I need it to
            # only switch desktops or windows if I keep my fist in front of me."
            # A hand resting against the chin is 0.6-0.9 face widths from the
            # mouth; anything held out - front or side - is further than that.
            # There is no upper bound, because the earlier 1.15..3.5 band threw
            # away the wide fist that starts a swipe.
            #
            # The latch judges this, not a bare threshold: the measured distance
            # on a real pinch crossed 1.10 between frames while the hand stayed
            # in front, and a single gate closed the switcher mid-hold. Entering
            # needs `LEFT_HAND_MIN_MOUTH_DISTANCE`, staying needs the lower hold
            # value - the same hysteresis the pinch itself has.
            left_distance = hand_mouth_distance(left_hand, face)

            # Compute fist BEFORE the pinch latch so a closed fist cannot also
            # fire the window switcher. In a balled fist the thumb rests beside
            # the curled fingertips; thumb-to-index/middle distances are small and
            # the pinch latch would fire if it saw the raw hand data. Passing None
            # tells the latch "no measurable hand this frame", which immediately
            # sets `on = False` and prevents the conflict.
            #
            # Two thresholds, deliberately. A *swipe* only needs the hand to be
            # closed enough that it is clearly not pointing, so it uses the
            # looser `LEFT_SWIPE_CURL` - a relaxed fist sits at 0.55-0.65 and the
            # shared 0.65 gate made it flicker in and out frame by frame, which
            # is the reported "sometimes it doesn't even pick up the gesture".
            # The *veto* that keeps the pinch latch from firing on a fist needs
            # to be certain, so it uses the stricter default: a three-finger
            # pinch curls its fingers enough to read as a half-closed hand, and a
            # loose veto closed the switcher as it was opening.
            if left_hand is not None:
                mouth_floor = (
                    LEFT_HAND_HOLD_MOUTH_DISTANCE
                    if self._left_fist_last
                    else LEFT_HAND_MIN_MOUTH_DISTANCE
                )
                raw_closed = left_fist_closed(
                    left_hand,
                    curl_threshold=LEFT_SWIPE_CURL,
                    world_hand=left_world,
                    face=face,
                    min_mouth_distance=mouth_floor,
                )
                if raw_closed:
                    self._left_closed_ms = now_ms
            else:
                raw_closed = False

            held_closed = (
                self._left_closed_ms > 0
                and now_ms - self._left_closed_ms <= LEFT_CLOSED_HOLD_MS
            )

            # Pass None to the pinch latch while the hand is a fist so it cannot
            # simultaneously fire as a window-switcher pinch.
            #
            # Only while the pinch is *not already held*, though. The three-finger
            # pinch bends the index and middle toward the thumb - which is the same
            # shape the fist detector measures - so it reports a fist for a frame
            # here and there in the middle of a held pinch. Treating every one of
            # those as a veto turned the switcher off and on again about once a
            # second in a real session, and the shell's Alt+Tab flashed with it.
            # Once `on`, the latch only lets go when the fingertips actually move
            # away from the thumb.
            #
            # The palm-direction gate that used to sit here (`left_dot <= 0.30`)
            # is gone. It suppressed the whole pinch whenever the wrist rolled,
            # which a three-finger pinch does naturally as the hand travels, and
            # `left_dot` measured on the metric landmarks is the least steady
            # number of the set. What the gate was protecting against - the back of
            # a half-closed hand - is already excluded by the pinch's own metrics:
            # thumb-to-index and thumb-to-middle distances in hand widths, plus the
            # ring/pinky curl. Orientation told us nothing those do not. Reported:
            # "the 3 pinch on my left hand is not very responsive".
            #
            # `left_dot` is still computed and published for the diagnostics page,
            # so it is available if the pose ever needs it again.
            # The veto uses the *looser* swipe threshold, not the strict fist one.
            #
            # Reported: "the app keeps confusing between left hand gestures 3
            # pinch and fist - whenever I try to scroll between desktops it also
            # moves windows (Alt + Tab)." A relaxed fist sits at 0.55-0.65 of curl,
            # so a 0.72 veto never saw it; its ring and pinky are bent and its
            # thumb rests beside the curled index, which is exactly the shape the
            # pinch latch measures. `raw_closed` (0.52) is the threshold that
            # already recognises the swipe, so the two gestures now exclude each
            # other by construction instead of by hope.
            #
            # A real three-finger pinch cannot trip it: the ring and pinky are
            # extended there, and `fist_pose` needs them closed. Verified on the
            # fixtures - the pinch reads ring/pinky curl 0.0, a fist 1.0.
            #
            # A hand that has *just* committed a desktop switch is swiping, whatever
            # shape it passes through next. Measured in a real session: the pose
            # gate alone still let a hand going from swipe to pinch open the
            # switcher a third of a second after the desktop had already moved, and
            # the two effects landing together is exactly the "it keeps getting
            # confused between left fist and left 3 pinch" report.
            just_swiped = (
                self._desk_switch_ms > 0
                and now_ms - self._desk_switch_ms <= DESK_SWITCH_PINCH_VETO_MS
            )
            fist_veto = (raw_closed and not self._left_pinch.on) or just_swiped
            pinch_hand  = None if fist_veto else left_hand
            pinch_world = None if fist_veto else left_world

            # This runs even when the hand is not visible, because a missing hand
            # has to reset the latch; and it is the *latch* that decides, not the
            # raw pose. On hardware the raw distances crossed the threshold every
            # other frame, which is why the switcher never opened at all.
            left_three_pinch = self._left_pinch.update(
                pinch_hand, pinch_world, now_ms, left_distance
            )
            left_in_front = bool(left_hand is not None and self._left_pinch.in_front)
            if left_three_pinch != self._left_pinch_last:
                self._left_pinch_last = left_three_pinch
                # One line per change, never per frame. The left hand has no
                # cursor, so this is the only way to tell "the pose is not
                # recognised" from "the pose is recognised and nothing happened".
                # Print the *smoothed* values that the latch actually judged;
                # printing raw ones showed numbers that contradicted the result.
                label = (
                    result.hand_labels[left_index]
                    if left_index is not None and left_index < len(result.hand_labels)
                    else None
                )
                if self._left_pinch.index is None:
                    detail = "hand lost"
                else:
                    dist_text = (
                        "--" if left_distance == float("inf") else f"{left_distance:.2f}"
                    )
                    detail = (
                        f"index={self._left_pinch.index:.2f} "
                        f"middle={self._left_pinch.middle:.2f} "
                        f"outer={self._left_pinch.outer:.2f} "
                        f"dist={dist_text}"
                    )
                print(
                    "[orbit-gestures] left three-finger pinch "
                    f"{'on' if left_three_pinch else 'off'} "
                    f"(hand={label!r} {detail})",
                    file=sys.stderr,
                )
            if left_hand is not None:
                if left_three_pinch:
                    # Cycling windows owns the hand while it is pinched; treating
                    # it as a fist as well would switch desktops underneath it.
                    # (The reverse - fist suppresses pinch - is handled above by
                    # passing None to the pinch latch when raw_closed is set.)
                    raw_closed = False
                    self._left_closed_ms = 0
                    # The switcher measures sideways travel from the hand, so it
                    # needs an anchor on every pinched frame. A pinched hand is
                    # deliberately *not* reported as a fist below, so without
                    # this its position would never be sampled and the gesture
                    # would open nothing at all.
                    switch_anchor = pointer_anchor(left_hand)
                    if switch_anchor is not None:
                        left_pointer = (switch_anchor.x, switch_anchor.y)
                if raw_closed or held_closed:
                    left_anchor = pointer_anchor(left_hand)
                    if left_anchor is not None:
                        left_fist = True
                        self._left_anchor_last = (left_anchor.x, left_anchor.y)
                        left_pointer = self._left_anchor_last
            elif held_closed and self._left_anchor_last is not None:
                # The hand dropped out of the frame while it was closed. Holding
                # the closed state is not enough on its own: with no anchor the
                # machine reset its travel, and the next frame with the hand back
                # re-armed it, which double-stepped the desktop. Keep the last
                # position for the hold window; without travel this switches
                # nothing, and a real resume is measured from where the hand was.
                left_fist = True
                left_pointer = self._left_anchor_last

            # One line per change, not per frame: the left hand is the only part
            # of this gesture with no visual confirmation until a desktop has
            # already moved, and "it does nothing" is otherwise unanswerable from
            # the log.
            if left_fist != self._left_fist_last:
                self._left_fist_last = left_fist
                # How far the swipe had got when the hand opened. Without this a
                # swipe that fell short and a swipe that was never seen look
                # exactly the same in the log - which is what "desktop switching
                # is not confident" looks like from the outside. One line per
                # gesture, never per frame.
                if not left_fist:
                    reached = self.machine.desk_progress
                    step = self.machine.config.desktop_step
                    print(
                        "[orbit-gestures] left hand open "
                        f"(swipe travelled {abs(reached) * step:.2f} of {step:.2f} "
                        "of the frame)",
                        file=sys.stderr,
                    )
                else:
                    print("[orbit-gestures] left hand closed", file=sys.stderr)

            events = self.machine.update(
                now_ms,
                at_mouth=fist.at_mouth,
                in_front=fist.in_front,
                hand_visible=fist.hand_visible,
                face_visible=fist.face_visible,
                distance=fist.distance,
                confidence=hand_confidence if hand else 0.0,
                curl=fist.curl,
                pointer=self.pointer,
                pinching=pointer.pinch,
                scrolling=pointer.scrolling,
                # The wheel accumulates the *raw* hand travel. The smoothed
                # pointer deliberately lags, so feeding it to the scroll made a
                # fast sweep arrive as a slow one and the page barely moved.
                scroll_pointer=(pointer.x, pointer.y) if pointer.hand_visible else None,
                left_fist=left_fist,
                left_pointer=left_pointer,
                left_three_pinch=left_three_pinch,
                left_visible=left_hand is not None,
            )

            # A throw is a pinch that ends while the hand is still moving fast.
            # A scroll also ends the pinch, but that is a deliberate wheel
            # gesture, not a flick, so it must not throw the window.
            if self._was_pinching and not pointer.pinch and not pointer.scrolling:
                direction, speed = self.throws.direction(now_ms)
                events.extend(self.machine.throw(now_ms, direction.value, speed))
            self._was_pinching = pointer.pinch
            self._was_scrolling = pointer.scrolling
            if pointer.scrolling:
                self._scroll_seen_ms = now_ms

            for event in events:
                self._annotate(event)
                # Dictation is silent: unlike a click there is no on-screen
                # feedback until the microphone opens, and the service and the
                # desktop log to different files. A single line per start, stop,
                # hold and cancel is what tells "the cup was never recognised"
                # apart from "the desktop dropped the event".
                if event.kind.startswith("dictation") or event.kind in (
                    "gesture.hold",
                    "gesture.cancel",
                ):
                    print(
                        f"[orbit-gestures] {event.kind}: {event.message}",
                        file=sys.stderr,
                    )
                if event.kind == "desktop.switch":
                    # Remember it for DESK_SWITCH_PINCH_VETO_MS: the same hand must
                    # not open the window switcher straight afterwards.
                    self._desk_switch_ms = now_ms
                    print(
                        f"[orbit-gestures] desktop.switch {event.detail.get('direction')}",
                        file=sys.stderr,
                    )
                if event.kind.startswith("window.cycle"):
                    # The switcher is drawn by the shell, so without a line here
                    # the service's own log would show nothing at all for the
                    # gesture. Kept next to the desktop swipe for the same reason.
                    # The axis is in the line because a step that goes down a
                    # row and a step that goes along one are indistinguishable
                    # from the outside, and the only way to tell "the switcher
                    # never sent Up" from "the shell ignored it" is to show which
                    # key was asked for.
                    print(
                        "[orbit-gestures] "
                        + f"{event.kind} {event.detail.get('direction', '')} "
                        + f"{event.detail.get('axis', '')}".rstrip(),
                        file=sys.stderr,
                    )
                if DEBUG:
                    print(f"[orbit-gestures] {event.kind}: {event.message}", file=sys.stderr)
                await self.broadcast(self._event_payload(event))

            # Throttle status frames; events always go out immediately.
            now = time.monotonic()
            if now - self.last_status >= 1.0 / STATUS_HZ:
                self.last_status = now
                middle_distance = middle_pinch_distance(hand) if hand else float("inf")
                hand_payloads = [landmark_payload(points) for points in result.hands]
                await self.broadcast(
                    {
                        "type": "status",
                        "machine": self.machine.snapshot(),
                        "atMouth": fist.at_mouth,
                        "inFront": fist.in_front,
                        "curled": fist.curled,
                        "curl": round(fist.curl, 3),
                        "fingerCurls": [round(c, 3) for c in finger_curls(hand)] if hand else [],
                        "fingerCurls3d": (
                            [round(c, 3) for c in finger_curls_3d(world_hand)] if world_hand else []
                        ),
                        "pinch": pointer.pinch,
                        "scrolling": pointer.scrolling,
                        # Scale-free reach measurements, published so the
                        # fist-versus-scroll gates can be tuned from a real hand
                        # instead of guessed from a projection.
                        "pose": pose_metrics(hand, world_hand),
                        "pinchDistance": (
                            None if pointer.pinch_distance == float("inf") else round(pointer.pinch_distance, 3)
                        ),
                        "middlePinchDistance": (
                            None if middle_distance == float("inf") else round(middle_distance, 3)
                        ),
                        "pointer": (
                            None if self.pointer is None else [round(self.pointer[0], 4), round(self.pointer[1], 4)]
                        ),
                        "pointerReason": pointer.reason,
                        "ray": self.ray,
                        "palm": (
                            None
                            if self._last_anchor is None
                            else [round(self._last_anchor[0], 4), round(self._last_anchor[1], 4)]
                        ),
                        "distance": None if fist.distance == float("inf") else round(fist.distance, 3),
                        "reason": fist.reason,
                        "handVisible": fist.hand_visible,
                        "handDetected": hand_detected,
                        "rightHand": hand_index is not None,
                        "leftFist": left_fist,
                        # Whether the left hand is clear of the face. A fist
                        # resting on the chin is closed but *not* in front, and
                        # must not move anything; publishing both the verdict and
                        # the distance makes a "why did nothing happen?" report
                        # answerable from the log instead of by guessing.
                        "leftInFront": left_in_front,
                        "leftDistance": (
                            None
                            if left_distance == float("inf")
                            else round(left_distance, 3)
                        ),
                        # The window switcher is open and following this hand.
                        "leftThreePinch": left_three_pinch,
                        # Palm-facing value of the left hand. No longer gates the
                        # switcher (see the pinch comment above); published so a
                        # pinch that will not fire can be told apart from a palm
                        # the old gate would have refused.
                        "leftPalmDot": round(left_dot, 3),
                        # How far the left fist has slid toward the next screen,
                        # so the UI can follow the hand instead of only reacting
                        # at the moment it commits.
                        "deskProgress": round(self.machine.desk_progress, 3),
                        "faceVisible": fist.face_visible,
                        "handLabel": hand_label,
                        "gaze": {
                            **self.router.snapshot(),
                            "pitch": None if self.pose is None else round(self.pose.pitch, 1),
                        },
                        "confidence": round(hand_confidence, 3),
                        "handScore": round(hand_score, 3),
                        "landmarks": {
                            "hand": (
                                hand_payloads[hand_index]
                                if hand_index is not None and hand_index < len(hand_payloads)
                                else landmark_payload(hand)
                            ),
                            "face": landmark_payload(face),
                            # Every hand the tracker found, so the preview can draw
                            # both skeletons. `hand` above is only the one driving
                            # the cursor (the right hand), and drawing just that
                            # made the left hand look untracked even though it was
                            # being detected and used for the desktop swipe.
                            "hands": [
                                {
                                    "label": (
                                        result.hand_labels[i]
                                        if i < len(result.hand_labels)
                                        else ""
                                    ),
                                    "points": hand_payloads[i],
                                }
                                for i in range(len(result.hands))
                            ],
                        },
                        "resolution": [result.width, result.height],
                        "frames": self.frames,
                        "fps": round(min(smooth_fps, MAX_FPS + 5.0), 1),
                        "camera": getattr(self.tracker, "capture_description", ""),
                        "cameraMean": self.camera_mean,
                        "cameraDark": self.camera_dark,
                        "error": self.error,
                        "paused": not self.machine.armed,
                        "peaceProgress": round(peace_progress, 2),
                        "peaceToggle": self._peace_toggle_ms,
                        "peacePoseOk": peace_pose_ok,
                        "peaceReach": peace_reach,
                        # Signed palm-facing value and tilt from upright, as
                        # measured on the first hand in the frame. A V sign that
                        # is refused for its orientation looks exactly like one
                        # that is refused for its shape, and these say which.
                        "peacePalm": (
                            None if peace_palm != peace_palm else round(peace_palm, 2)
                        ),
                        "peaceTilt": (
                            None if peace_tilt != peace_tilt else round(peace_tilt, 0)
                        ),
                        # Which hand made the V, so "the left one does nothing"
                        # can be answered from the page instead of guessed at.
                        "peaceHand": peace_hand,
                        # Which gate refused a sign that had the right shape,
                        # e.g. "back of the hand (palm=+0.93)". Empty when the
                        # pose is accepted or no V-shaped hand is in frame.
                        "peaceBlocked": peace_blocked,
                        "peaceShapeOk": peace_shape_ok,
                    },
                    key="status",
                )

            # A frame that took far longer than a frame interval says the
            # service itself hiccuped, and the numbers either side of it say
            # where. Without this the only evidence of a freeze was the user
            # saying "it froze", which cannot be told apart from a downstream
            # stall - and a downstream stall is exactly what the coalescing send
            # path above now prevents.
            total_ms = (time.monotonic() - frame_start) * 1000.0
            work_ms = max(0.0, total_ms - waited_ms)
            # Two different faults, two different lines. `work` is this pipeline
            # being slow; `wait` is the device not delivering. Reporting the split
            # is the only way to tell "make the code faster" from "this webcam does
            # 22 fps", which is what the log showed the first time it was measured.
            if (work_ms > 60.0 or waited_ms > 90.0) and now_ms - self._slow_log_ms >= 2000:
                self._slow_log_ms = now_ms
                # `mean` is the frame brightness: a webcam in a dim room
                # lengthens its exposure and drops its frame rate, which is a
                # device decision this service cannot cancel. Without it, "10 fps"
                # cannot be told apart from "the machine is busy".
                print(
                    f"[orbit-gestures] slow frame: work {work_ms:.0f} ms, "
                    f"waited {waited_ms:.0f} ms (fps {smooth_fps:.1f}, "
                    f"camera {self._device_fps():.1f} fps, "
                    f"frame-wait {self._tracker_ms('last_wait_ms'):.0f} ms, "
                    f"pre {self._tracker_ms('last_preprocess_ms'):.0f} ms, "
                    f"hand {self._tracker_ms('last_hand_ms'):.0f} ms, "
                    f"face {self._tracker_ms('last_face_ms'):.0f} ms, "
                    f"convert {self._tracker_ms('last_convert_ms'):.0f} ms, "
                    f"infer {self._tracker_ms('last_infer_ms'):.0f} ms, "
                    f"hands={len(result.hands)}, mean={self.camera_mean})",
                    file=sys.stderr,
                )

            # One line a minute with the measured frame rate. Every gesture
            # shares it, so "everything is slow" is either this number or it is
            # not the service at all; without it there was no way to tell.
            if now_ms - self._fps_log_ms >= 60_000:
                self._fps_log_ms = now_ms
                print(
                    f"[orbit-gestures] fps {smooth_fps:.1f} "
                    f"frames={self.frames} hands={len(result.hands)} "
                    # The device's own rate, measured in the capture thread. If
                    # this is also low, the camera is the limit; if it is high
                    # while `fps` is low, this loop is the limit.
                    f"camera={self._device_fps():.1f}",
                    file=sys.stderr,
                )

            # No pacing sleep. `MAX_FPS` used to be enforced with
            # `asyncio.sleep(remaining)`, and on Windows that call is quantised to
            # the 15.6 ms timer tick: measured here, asking for 20 ms took 31 ms.
            # The loop therefore ran at 21-23 fps *even when it had nothing to do*,
            # which is the "everything is slow" the user reported. It also could
            # not be fixed by raising the timer resolution - that was tried and
            # measured, and it changed nothing for `asyncio.sleep` on this machine.
            #
            # The camera is the clock now: `Tracker.read()` waits for the next
            # grabbed frame on a background thread, so the loop turns over at the
            # device's own rate (30 fps here) and a fast camera simply means more
            # frames, not a sleep that overshoots. `MAX_FPS` remains the size of
            # `frame_interval`, which is still used to space the pointer stream.

    async def stop(self) -> None:
        self.running = False
        if self.tracker:
            self.tracker.release()


def raise_process_priority() -> str:
    """Ask Windows not to slow this process down when ORBIT is not focused.

    Reported: "the frame rate drops instantly when I exit the app and want to
    control the actual laptop."

    That is a Windows behaviour, not a gesture bug. A process with no foreground
    window is eligible for *power throttling* (EcoQoS, surfaced in Task Manager as
    "Efficiency mode"), and a child process inherits its parent's job object, so
    this Python process is throttled exactly as hard as Electron is. The symptom is
    the one reported: everything is smooth while ORBIT is in front, and the moment
    the user switches to the app they are actually driving, the camera thread stops
    being scheduled promptly and the frame rate collapses.

    Two calls:

    * ABOVE_NORMAL instead of NORMAL, so ordinary background work in other
      applications does not win the CPU against a real-time gesture loop.
    * PROCESS_POWER_THROTTLING_EXECUTION_SPEED cleared, which is the documented
      opt-out from Efficiency mode. It is deliberately *not* REALTIME priority: a
      gesture service that can starve the compositor makes the whole desktop
      stutter.

    Returns what happened, so the log says whether this worked rather than leaving
    it to be inferred from the frame rate.
    """
    if sys.platform != "win32":
        return "not windows"
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:  # noqa: BLE001 - diagnostics must never stop the service
        return "ctypes unavailable"

    notes: list[str] = []
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # GetCurrentProcess returns a pseudo-handle, -1.
        current = wintypes.HANDLE(-1).value
        kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetPriorityClass.restype = wintypes.BOOL
        ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
        if kernel32.SetPriorityClass(wintypes.HANDLE(current), ABOVE_NORMAL_PRIORITY_CLASS):
            notes.append("priority=above-normal")
        else:
            notes.append(f"priority=failed({ctypes.get_last_error()})")

        class PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
            _fields_ = [
                ("Version", wintypes.ULONG),
                ("ControlMask", wintypes.ULONG),
                ("StateMask", wintypes.ULONG),
            ]

        PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
        PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
        ProcessPowerThrottling = 4
        # ControlMask names the flags being controlled; StateMask says which of
        # them are switched on. With EXECUTION_SPEED cleared, Windows keeps this
        # process at full speed while it is in the background.
        state = PROCESS_POWER_THROTTLING_STATE(
            PROCESS_POWER_THROTTLING_CURRENT_VERSION,
            PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
            0,
        )
        kernel32.SetProcessInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetProcessInformation.restype = wintypes.BOOL
        ok = kernel32.SetProcessInformation(
            wintypes.HANDLE(current),
            ProcessPowerThrottling,
            ctypes.byref(state),
            ctypes.sizeof(state),
        )
        notes.append("power-throttling=off" if ok else f"power-throttling=failed({ctypes.get_last_error()})")
    except Exception as exc:  # noqa: BLE001 - never stop the service over this
        notes.append(f"error({exc})")
    return ", ".join(notes)


async def main() -> None:
    print(f"[orbit-gestures] scheduler: {raise_process_priority()}", file=sys.stderr)
    service = GestureService()
    try:
        async with serve(service.handler, "127.0.0.1", PORT, max_size=2 * 1024 * 1024):
            print(f"[orbit-gestures] listening on ws://127.0.0.1:{PORT}", file=sys.stderr)
            loop = asyncio.create_task(service.run())
            try:
                await loop
            finally:
                await service.stop()
        # run() returning means the camera or the models failed. Exit non-zero so
        # the desktop app treats it as a crash and retries, instead of holding a
        # bound port with nothing behind it.
        if service.tracker is None:
            raise SystemExit(4)
    except OSError as exc:
        # Almost always a predecessor still holding the port. The desktop app
        # matches this text and retries with backoff instead of giving up, so a
        # clear one-liner here matters more than the traceback.
        sys.stderr.write(f"error: cannot bind port {PORT}: {exc}\n")
        sys.stderr.write("[orbit-gestures] port already in use\n")
        raise SystemExit(3) from exc


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
