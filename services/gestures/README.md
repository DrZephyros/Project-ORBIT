# ORBIT gesture service

Local camera + MediaPipe hand/face tracking. Runs on the Windows laptop and
publishes a small JSON status stream over a WebSocket on `127.0.0.1:8790`.

**Nothing visual leaves this machine.** The desktop app receives landmark
coordinates and a phase, never a frame or an image.

## Setup

```bash
pip install -r services/gestures/requirements.txt
```

Python 3.10+ is required. Model bundles (~12 MB) are downloaded on first run into
`models/` and cached; they are gitignored.

## Run

```bash
python services/gestures/serve.py
```

Environment:

| Variable | Default | Purpose |
|---|---|---|
| `ORBIT_GESTURE_PORT` | `8790` | WebSocket port |
| `ORBIT_CAMERA_INDEX` | `0` | Which camera to open |
| `ORBIT_POINTER_GAIN` | `0.70` | Cursor sensitivity; higher is faster (e.g. `0.9`) |
| `ORBIT_GESTURE_DEBUG` | unset | `1` prints every event to stderr |

Normally you do not run this by hand: the Electron app starts and stops it from
the **Gestures** page, and stops it on quit so the camera is never left running.

If the camera will not open, check **Settings → Privacy → Camera** and allow
desktop apps.

## The gestures

Two gestures, both requiring a **closed hand**. Proximity alone is never enough.

| Gesture | Condition | Holds for | Fires |
|---|---|---|---|
| Cup at mouth | closed hand within 0.95 face widths of the mouth, at most 0.72 to its side and at least 0.15 *in front* of the mouth plane | 350 ms | `dictation.start` |
| Fist in front | **right** closed hand 1.15 – 3.5 face widths away, held still | 450 ms | `window.grab` |
| Pointer | **right** palm only; its position in the frame maps to the screen | — | status only |
| Pinch to click | thumb–index within 0.50 hand-widths | 30 ms | `pointer.press`, then `pointer.release` |
| Three-finger scroll | thumb + index + middle pinched with the index still **extended** (curl < 0.50), ring and pinky **open**, then swept 5 % of the screen within 400 ms; one notch per 6 % of travel | — | `pointer.scroll` |
| Left-hand fist | **left** closed hand 1.15 – 3.5 face widths away, swept 0.20 screen widths sideways | — | `desktop.switch` |
| Throw | release a pinch while moving fast | — | `window.throw` |

How the decision is made:

1. **Curl first.** Each finger's tip-to-MCP span is compared with its MCP-to-PIP
   bone. An open finger reads ~1.9, a closed one under ~0.65; below the shared
   **0.65** curl gate nothing happens at all, so reaching past your face does not
   trigger anything. The measurement uses MediaPipe's **3D world landmarks** when
   they are available: a projection can make a fully balled, edge-on fist look
   extended, which is exactly why a real fist was missed. The 2D landmarks remain
   the fallback. The grab rule requires the **middle** finger to be closed and
   ignores the index, because a pinch necessarily curls it. The outer two may be
   loose: a grab-shaped hand measures middle 0.32–0.72 and ring/pinky 0.08–0.56
   in the live log, so the grab gate is **0.30** with a 0.10 tolerance on the
   weaker outer finger (or a curled index). The strict gate that keeps a resting
   hand from acting stays at **0.70**. A pinch cannot reach that bar, so it keeps
   the click path. A loose cup with a partly extended index is therefore still a
   grab, not an open hand.
2. **Then position.** A closed hand is a cup or a fist depending on where it is
   relative to the mouth. The two distance bands **do not touch**: 0.95 to 1.15
   face widths is a deliberate dead zone, so the actions cannot flicker into each
   other. The cup band covers a fist held *next to* the mouth, not only one pressed
   against it — but only in front of the mouth: a fist resting on the **cheek** is
   the same distance away and the same shape, and is told apart by its sideways
   offset. Cups are capped at **0.72 to the side**, set from measurements rather
   than from anatomy: the live log put holds the user calls "touching my lips" at
   0.02–0.39, holds they call "a centimetre away" at 0.55–0.70, and a fist resting
   on the cheek at 0.78–0.92. A cheek hold therefore does nothing at all — it does
   not grab either.

   Being sideways is not the whole story: a hand turned flat against the cheek can
   sit almost in front of the mouth and pass the sideways cap while still resting
   *on* the face. The gate is therefore also **in front of the mouth**: the fist
   centre must be at least **0.15 face widths nearer the camera** than the mouth
   (MediaPipe z is negative nearer the camera). A hand held out to talk into reads
   0.2–0.5; one resting on the cheek reads about 0. It was 0.10 until a real hold
   that felt comfortable — a few centimetres out, not touching the lips — fell
   short, so the bar was raised to the edge of the measured in-front range.

   Both earlier caps were wrong because they were guessed: 0.42 refused the real
   gesture, and 0.55 refused it the moment the fist was near the lips instead of
   on them, because pulling the hand back swings the knuckle midpoint sideways.

   The cap stays calibrated from a **log line**, not a guess: while a closed fist
   is near the face the service prints
   `fist near face: distance=… lateral=… depth=… at_mouth=…` once a second, so the
   numbers can be compared for a real mouth hold and a real cheek hold.

   **A cup that already exists is judged more loosely than one that is starting**
   — every gate, not just depth. Starting needs the full bar; staying only needs
   the hand not to have opened:

   | Gate | Starting | Running |
   |---|---|---|
   | Curl | 0.65 (shared gate) | 0.30 (`mouth_hold_curl`) |
   | Sideways | 0.72 face widths | 0.90 (`mouth_hold_lateral`) |
   | Depth | 0.15 (`front_min_depth`) | 0.08 (`mouth_exit_depth`) |

   Reported: "if I move even a little bit the dictation just stops." The live log
   showed the cup true on both sides of every stop, with frames like
   `pinch, not scroll: ... curls=[0.28 0.27 0.25 0.21]` between them: a hand held
   in front of the face relaxes between words, so one frame fell under the 0.65
   start gate and the hold ended. The depth gate is the same idea — leaning forward
   moves the mouth towards the camera and shrinks the measured depth, so a running
   cup uses the looser exit depth. A hand that returns to the cheek (depth ~0) is
   still refused, so loosening these cannot let a resting hand *start* a cup.
3. Distances are normalised by face width, so sitting further back does not change
   sensitivity.
4. Releasing emits a stop event and starts a cooldown: **400 ms** after dictation
   (the cup's own hold is what stops a passing hand), **1.5 s** for the other
   gestures, and **400 ms** after a grabbed window is dropped, so a second window
   can be picked up promptly. Holding a fist up grabs once, not repeatedly.

   A cup that has started is always **ended** by whatever the hand does next —
   lowered through the grab band, curled into a pinch, or lost from frame. Those
   paths used to clear the hold silently and leave Windows voice typing recording;
   they now emit `dictation.stop`.
5. If the hand or face is lost mid-hold for more than **400 ms**, the gesture is
   **cancelled**, never fired. A held grab also survives **300 ms** of missing
   `in_front` frames, because a real fist flickers at the edge of the band. A cup
   survives **150 ms** of missing `at_mouth` frames while the hold is counting
   down: the fist is against the face, so one of the two is re-segmented
   regularly, and dictation that ended on a single frame never started at all.

   Once dictation is actually **running**, two longer graces apply, because the
   user is mid-sentence and cutting a word off is worse than stopping a moment
   late:

   * **700 ms** of missing cup frames (`dictation_gap_ms`) instead of 150 ms,
     used only while the hand is still near the mouth (`dictation_near_distance`,
     1.2 face widths). A hand seen well away from the face releases on the
     ordinary 150 ms, so putting it down is still prompt.
   * **1200 ms** of lost tracking (`dictation_tracking_grace_ms`) instead of
     400 ms, and only while the hand is still visible — the fist at the mouth is
     what hides the face from the landmarker, so losing the *face* is not the
     user leaving.

   Because the fist hides the mouth, the frame where the cup is missed often has
   no measurable distance at all. The last good distance is therefore remembered
   for **800 ms** (`mouth_distance_memory_ms`) and used for the near-mouth test,
   so a hidden face is not misread as a lowered hand. A single pinch-shaped frame
   near the mouth is absorbed by the same grace rather than ending the sentence.
6. The pinch is **hysteretic**: press at 0.50 hand-widths, release at 0.54, so a
   click cannot chatter on the boundary. The release also has to *persist* for
   **40 ms**, which lets the two thresholds sit close together: a single frame of
   thumb re-segmentation is not a release, but a deliberate opening is - which is
   what makes a rapid second pinch a double-click instead of requiring the fingers
   to be opened right off the index. The release gate is only 0.04 above the press
   gate, so a second pinch re-arms after the thumb merely stops squeezing. The release is decided from the **duration**
   of the opening, not from catching a frame while the fingers are still apart: at
   the landmarker's 10-27 fps the next frame already shows the second pinch
   closed, and reading the pose again there cancelled the pending release and
   merged both pinches into one long press. The check now runs before the pose
   branch, so a one-frame open followed by a re-close still releases and re-arms.
   The button stays down while the pinch is
   held (that is what makes a drag), and one pinch presses once. While a window is
   being dragged the fist owns the hand: a frame misread as a pinch cannot click,
   scroll, or silently cancel the grab.
7. A **three-finger pinch** (thumb + index + middle) turns the wheel instead of
   clicking. The ring and pinky must stay open, the index must stay **extended**
   (curl < 0.50) because the gesture reaches rather than folds, and the middle
   tip must sit within 0.10 hand-widths of the index's distance from the thumb.
   The page **follows the hand**, like dragging it: travel is accumulated at
   **0.06 screen heights per notch**, so moving the hand up sends a negative
   wheel delta and the content moves up with it. A frame is discarded only when
   its **speed** exceeds 3.5 screen heights per second — a fixed per-frame
   distance silently threw away ordinary sweeps whenever the service dropped to
   5–10 fps, which is why the page moved about once a second. Travel beyond the
   3-notch per-frame cap is kept for the next frame rather than discarded.

   A closed hand is **not** a wheel until it has moved 5 % of the screen height
   within 400 ms. Live data showed a held fist reports ring/pinky curls of
   0.52–0.66 — inside the open-finger gate — so the index curl is what separates
   the poses, and movement is the second backstop: a fist held up to grab stays
   still, a wheel is a deliberate sweep. An armed wheel keeps the pose until the
   hand opens, so slowing down mid-scroll does not turn the drag into a grab.
8. A **throw** is judged only at the moment the pinch is released, using the last
   180 ms of movement. The dominant axis must beat the other by 1.6× so a
   diagonal does not claim a direction. Slow releases drop the panel where it is.
9. The pointer is **right-hand only**. A lone left hand reports no hand, so it
   cannot move the cursor. The camera frame is mirrored before inference, and
   MediaPipe's Task API explicitly reports inverted Left/Right for a mirrored
   image, so `tracker.py` swaps the labels back. Without that swap the cursor
   followed the left hand and the right hand's fist was ignored.
10. A **left-hand fist** held out switches virtual desktops. Sweeping it
    sideways at least 0.20 screen widths fires `desktop.switch`; the desktop
    helper sends Win+Ctrl+Left/Right, the same shortcut the four-finger trackpad
    swipe triggers. One switch per sweep, then an 800 ms cooldown so a wide
    sweep cannot fly through the whole row. The left hand never touches the
    cursor.
11. Gesture control must be **armed**. The desktop app arms it automatically by
    default; the **Enable hand control** toggle on the Gestures page disarms and
    re-arms it, and the choice is remembered. The protocol still requires an
    explicit `gesture.arm`.

Dictation is currently **simulated**: it emits `dictation.start` / `dictation.stop`
messages. No microphone is opened and no text is produced.

Grabbing the fist in front now moves the **real foreground OS window** with the
hand, as well as selecting the panel in the workspace. The Windows helper skips
ORBIT's own process, so if ORBIT is focused it moves the topmost other window. A
maximised window is restored before it moves. Opening the fist stops the move.
No receiver or iPad is required for any of this.

The **left** fist in front is the desktop switcher: sweep it sideways and the
active virtual desktop changes, exactly like the four-finger trackpad swipe.

## Camera health

MediaPipe finding no hand is not the same as "nobody is there": Windows can hand
the service a stream that reads successfully but contains only black frames,
usually when another app was still holding the webcam at startup. The service
measures the mean brightness of every frame and reports it as `cameraMean` /
`cameraDark`. If it stays below 6/255 for two seconds the device is reopened
(rate-limited to once every eight seconds). The Gestures page shows the
brightness and a warning banner while the stream is black.

A black preview in ORBIT is normal at first: the page draws landmarks, not
video. The brightness row and the warning are what distinguish "camera is
dead" from "empty chair".

## Logs

Everything this service writes to stdout and stderr is captured by the desktop
app and appended to its own rotating log, with the `gestures-py` scope:

```
%APPDATA%\@orbit\desktop\orbit\logs\orbit.log
```

That includes the startup lines (`listening on ...`, `camera open ...`), the
`[orbit-gestures] <event>` line for every fired gesture, and any traceback. The
Gestures page has an **Open logs** button for the folder. The file is written
synchronously, so it is still readable after a freeze or a hard kill — which is
the point: before this, all of it went only to the terminal that launched ORBIT.

## Layout

```
orbit_gestures/
  geometry.py   pure landmark maths, no camera or MediaPipe import
  machine.py    the state machine: hold, cooldown, lost-tracking handling
  tracker.py    camera capture + MediaPipe landmarkers
serve.py        WebSocket server and the capture loop
tests/          deterministic tests for geometry and the state machine
```

The split matters: `geometry.py` and `machine.py` have no hardware dependency,
so the behaviour is testable without a camera.

## Tests

```bash
python services/gestures/tests/test_gesture.py
```

Covers scale invariance, the "no face / no hand / face too small" refusals, hold
duration, short passes, cooldown blocking and expiry, lost-tracking cancellation,
single-frame drop tolerance, low confidence, and disarming while listening.

## Protocol

Client → service:

```json
{ "t": "gesture.arm" }
{ "t": "gesture.disarm" }
```

Service → client:

```json
{ "type": "status", "phase": "armed", "near": false, "distance": 1.42,
  "handVisible": true, "faceVisible": true, "confidence": 0.97,
  "landmarks": { "hand": [[x,y], ...], "face": [[x,y], ...] },
  "resolution": [640,480], "frames": 412, "fps": 29.4, "error": null }

{ "type": "event", "kind": "dictation.start", "phase": "listening",
  "message": "...", "at": 123456, "detail": { "distance": 0.22 } }
```

Event kinds: `armed`, `disarmed`, `gesture.hold`, `gesture.cancel`,
`gesture.reset`, `tracking.lost`, `dictation.start`, `dictation.stop`,
`pointer.press`, `pointer.release`, `pointer.scroll`, `window.grab`,
`window.release`, `window.throw`, `desktop.switch`.
