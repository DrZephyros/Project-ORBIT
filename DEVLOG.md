# ORBIT devlog

A running record of what changed, why, what broke, and what was actually
verified. Written to be honest about the difference between "compiles" and
"works on the hardware".

Newest entries first.

---

## 2026-12-30 — Teleporting cursor, dead dictation, and a soundwave

Reported: the cursor "moves in the net direction of my hand but it teleports
everywhere"; dictation "doesn't function at all"; drop the extra Python
requirements; show a Siri-like wave while dictating.

No runtime log is in the repository (`*.log` is ignored), so this is based on the
code, the devlog and reproductions. The live log is at
`%APPDATA%\<app>\orbit\logs\orbit.log` (ORBIT can open the folder).

### Cursor: two causes

1. **Desktop interpolator (main cause).** `aimCursor` started each 60 Hz segment
   from the *new target* whenever the previous segment had finished - that is,
   whenever a sample arrived slightly later than the one before. Simulated on a
   600 px/s sweep with 40-110 ms samples: steps up to **64 px**, 15 over 30 px.
   Now `main/cursor-motion.ts` always starts from the last drawn point. Same
   sweep: **12 px** maximum, none over 30.
2. **Service filter.** Speed was estimated from the filter's own lag, so jitter
   read as movement (still-hand steps up to 0.030 of the screen). A rejected
   jump also did not advance the clock, so ~250 ms later it snapped there
   anyway. Now a One-Euro filter (still-hand steps ~0.007) plus a two-frame
   confirmation for implausible jumps.

### Dictation

It depended on `faster-whisper` in whichever Python the app picked, and the app
picked interpreters by checking only the camera packages. (`sounddevice` comes
with MediaPipe; `faster-whisper` does not.) That is the likeliest reason it did
nothing on the user's machine - not confirmed from a log.

Replaced: Whisper now runs in an Electron utility process (`transformers.js`,
`main/speech/`), and the laptop microphone is captured by a small click-through,
never-focused overlay window that also draws the soundwave. The iPad shows a
wave too. `dictation.py` and the launcher's pip step for it are gone. Python is
now only for gestures: any 3.10+.

### Found while testing

* `requirements.txt` listed `opencv-python` next to MediaPipe's own
  `opencv-contrib-python`; both provide `cv2` and overwrite each other. Removed.
* An updated checkout would not get new npm packages (launcher only checked that
  `node_modules` existed). It now installs when the voice package is missing.
* Camera packages are now installed automatically on first launch.
* The out-of-zone cursor freeze fell back to the raw hand for one frame after a
  lost hand. It now uses the filter's held position.

### Verified (Linux container, not the Windows laptop)

* Python **290** passed; desktop **61**; server **27**; receiver **10**;
  `npm run build` and `npm run typecheck` clean; latency probe PASS.
* Real gesture service on MediaPipe 1.5.0 fed hand photographs through a fake
  camera: hand detection, pointer stream, pinch press/release and peace-sign
  disarm all fired.
* Real Electron with a fake microphone playing a speech sample: overlay capture ->
  Whisper -> "And so my fellow America asked not what your country can do for
  you, ask what you can do for your country." (one word off).

### Not verified

* Anything that calls Windows: cursor, clicks, scroll, window drag, switcher,
  desktop switch, typing the dictated words, overlay focus behaviour.
* A live hand, a real microphone, and the iPad in Safari.
* First-run model download through a proxy or offline (needs internet once).

---

## 2026-12-15 — Gesture latency: removing debounces that stacked

Reported: "there is a delay when I three pinch to shift windows and I leave it,
it takes a while for it to register that I left it. Increase responsiveness and
decrease latency. Ensure it is the case for everything."

### The measurement, not the constants

The delay was not one number. Each gesture ends through two or three layers, and
tuning one constant in isolation says nothing about the wait the user feels. So
`tests/probe_all_latency.py` times each path end to end through the real machine
and enforces a ceiling per path. It is the thing that made this fixable: two of my
first attempts were reasoned from a wrong assumption, and the probe disproved both.

| path | before | after |
| --- | --- | --- |
| window switcher, pinch to open | 33 ms | 33 ms (unchanged) |
| window switcher, hand opens in frame | 627 ms | 231 ms |
| window switcher, hand out of frame | 825 ms | 462 ms |
| pinch to click press | 33 ms | 33 ms (unchanged) |
| grab release | 330 ms | 132 ms |
| dictation stop | 165 ms | 165 ms (unchanged) |

### What was stacked

* **Switcher, hand opens in frame.** `PinchLatch.off_ms` (280 ms) decided the pose
  was gone, then `switch_release_ms` (260 ms) waited again before committing Alt.
  Both were debouncing an already-debounced signal. Before either window starts,
  the smoothed distances have to travel from ~0.25 across `pinch_off` (1.10), which
  the median-of-three plus 50 ms smoothing already makes cost ~90 ms of sustained
  open pose. The 280 ms was guarding a *single* misread frame, and a single frame
  cannot move a median at all. Now `off_ms` 80 ms (two frames at 25 fps) and
  `switch_release_ms` 60 ms.

* **Grab release.** `grab_release_grace_ms` was 300 ms, written for "a frame or two"
  of `in_front` flicker. At the 17-30 fps this service actually runs, two frames are
  66-118 ms, so 300 ms was five to nine frames — far more than the defect it was
  written for. Now 120 ms, which still covers two consecutive misses at the slowest
  observed rate.

* **Switcher, hand out of frame.** This one took two wrong turns. The first was
  cutting `switch_missing_ms` 800 → 250 ms on the belief that the latch's own
  450 ms `hold_missing_ms` stacked underneath it. The trace showed it does not:
  when the left hand leaves the camera the service passes `left_visible=False` on
  the first missing frame, so the latch's hold never reaches the machine and
  `switch_missing_ms` is the *only* guard. 250 ms would have reintroduced the
  reported "the switcher closed after two windows" (the left hand drops for
  300-400 ms at a time mid-slide on this hardware). Settled at 450 ms: still clears
  the measured dropout by 50-150 ms, and halves the wait when a hand is genuinely
  put down.

### Deliberately not changed

* `pinch_settle_ms` (30 ms) and the two-frame switch confirmation are already one
  frame. A click should not feel like it is waiting for permission.
* `switch_missing_ms` stays well above `switch_release_ms`. The two releases are
  asymmetric on purpose: opening the hand is a commit, a hand vanishing is a
  tracker dropout.
* The absolute hand-to-screen mapping, cursor gain, scroll smoothing, and the
  press pin are untouched — none of them are in the release path.

### One test changed, and why

`test_releasing_the_switcher_does_not_also_slide_the_desktop` jumped from t=200 to
t=1500 with no frames between. With the old slow release the switcher was still
open when the sweep arrived, so the sweep's frames were swallowed by the switcher;
with the faster release the commit landed on the sweep's first frame and its 400 ms
settle suppressed the sweep. The test was passing because of the latency. It now
feeds the gap frame by frame, as the service does, and asserts the switcher has
committed *before* the sweep starts — which is the behaviour the check is about.

### Verified

* `python -m pytest services/gestures/tests -q` → **276 passed**.
* `python services/gestures/tests/probe_all_latency.py` → PASS, every path under
  its ceiling.
* Not yet verified on a live hand: the feel of a 231 ms switcher commit and a
  132 ms grab release.

---

## 2026-12-15 — Clicks that stopped registering, and a hold that vanished

One report, three symptoms: clicks "register not at all or intermittently",
dictation "does not function", and the cursor "jumps" while the hand is still.

### The pinch was thrown away before it could click

The Python files were byte-identical to the working 12-13 session, so this was not
code drift. The log showed the shape: hours of `pinch, not scroll:` lines -
detected pinches - and almost no presses. Presses landed only while the palm
happened to be inside the gesture zone.

The intent gate (added so a resting open hand cannot move the cursor) replaced the
whole reading out of zone: `pinch` was cleared and `hand_visible` set false. To the
machine that is "the hand left the frame", so `_update_pointer` released the button
instead of pressing one. Aiming with a mouse grip rolls the wrist, so the palm sits
just outside the zone exactly when the fingers close.

The gate now freezes only the *position*, at the last in-zone point, and forwards
the real `pinch` and `hand_visible`. A pinch that closed outside the zone presses
exactly where the cursor already is. A press also holds the gate open
(`pointer.pinch or machine.pinching`), because a pinch that lands still has to be
able to become a drag - without that, every following frame reported the same
frozen position and the hand could not move what it had picked up.

A throttled `cursor frozen: … (pinch forwarded|no pinch)` line now says whether a
non-clicking pinch reached the gate at all, so the next report of this kind is
readable from the log instead of guessed at.

### A completed hold released in the gap before its start

`dictation.start` needs a frame where the hand is still at the mouth *after*
`hold_ms`. A dropped frame exactly there let the release find the hold complete,
`was_listening` false, and `held_ms >= hold_ms` - and the old code emitted nothing
at all. Live log 12:39:22 had `gesture.hold` and then silence: a deliberate hold
that simply vanished, which reads as dictation being stuck. That branch now emits
`gesture.cancel` with `reason: "released before start"`.

### A press one row below the display

Every press in the 15 Dec live session logged `y: 864` on a 1536x864 display. A
point is addressed by its top-left, so that display owns rows `0..863`; `864` is
off the bottom. Windows clamped the cursor back to 863, so the click landed a row
below where the hand asked - and the taskbar test (`y >= work.y + work.height`)
then treated those ordinary presses as taskbar presses, which disables
double-click pairing for them.

The mapping arithmetic moved to `main/hand-mapping.ts` (`screenPointForHand`) with
`test/hand-mapping.test.mjs` covering the last row and column, a display that does
not start at the origin, out-of-frame and non-finite samples, and the ordinary
aiming range. `ipc.ts` now calls it, so the clamp cannot drift out of the
hand-to-screen code where it is impossible to test.

### What the press log showed working

Presses now fire on nearly every detected pinch: fifteen presses in three minutes
where the pre-fix session had none in two hours. Grab, fullscreen refusal, the
window switcher and the peace overlay all appear in the same log, so the gate fix
did not cost any of them.

### What was checked

Python suite 276 passed, desktop suite 29/29, `build:main` clean, pointer helper
probe PASS.

The cursor loop was simulated rather than changed: a 30 Hz sample stream with
jitter, drawn at 16 ms, steps at most 30 px per tick on a 600 px/s sweep - the
sample interval's own 20 px plus a 10 px floor from `SEGMENT_MIN_MS`. No restart
jump was found, so nothing in the cursor loop was altered without evidence.

---

## 2026-12-13 — Dragging out of maximized, and a fullscreen window that will not move

Two reports from the same session: dragging ORBIT down from its maximized
caption "freezes and then just goes back to being at maximum size", and grabbing
a fullscreen YouTube window "draws the box but the window does not move".

### ORBIT's own maximized caption drag

The drag started from the maximized rectangle (`-8,-8` plus the frame, as large
as the display) and kept that origin after the window was restored. Its first
downward sample still computed a target at or above the display top, so the
push-up maximize rule fired again, ended the drag, and re-maximized the window -
the freeze followed by the snap back.

`ownCaptionDrag` now records whether the press landed maximized. The first real
movement past the drag slop restores the window once, then re-anchors the drag on
Electron's `getNormalBounds()`: origin, size, cursor offset, segment, and the
display used by the clamp all move to the restored rectangle before any target is
computed. The cursor is carried to the same fraction of the restored caption, and
the next sample drags from there. A stale `top = -8` can no longer re-maximize.

Push-up maximize is untouched for a normal window; after a restore it works from
the restored top like any other deliberate push.

### An application fullscreen window

Chrome's F11 (and most video players and borderless games) is not
`WS_MAXIMIZE`. The app keeps an ordinary window, removes the caption frame and
stretches it over the monitor; `IsZoomed` is false, and while it believes it is
fullscreen Chrome ignores `SetWindowPos`. The helper moved the shell cursor and
the carry ring while the window stayed put.

The helper now recognises that state (no `WS_CAPTION` and covering the monitor),
posts F11 the way the app's own fullscreen key would, waits up to 320 ms for it
to leave, and measures the restored rectangle. If the window refuses, it answers
`FULLSCREEN` instead of `W`: the desktop then flashes **STILL FULLSCREEN** and
starts no carry at all, so there is never a ring around a window that cannot
move. A maximized window still takes the old `ShowWindow(SW_RESTORE)` path.

One more state had to be handled: Chrome returns from F11 to whatever it was
before fullscreen, and that is often a *maximized* window. The maximized flag
read before F11 was stale there, so the helper would have measured the maximized
rectangle and dragged it around while it stayed maximized - the same bug in
another form. After leaving fullscreen the helper now re-reads `IsZoomed`, and
restores a maximized window exactly like a grab of an already-maximized one
before measuring.

### Verified

- `npm run build:main` clean; `npm run test:main` **27 passed** (including the
  new re-anchor assertions); `pytest services/gestures/tests` **274 passed**.
- Real helper probe, borderless fullscreen test window at `0,0 1536x864`:
  `G` posted F11, returned `W` at `100,100 1000x700` in 113 ms, 30 `P` moves
  landed exactly `+240,+90`, `B` answered in 5 ms.
- The same window with F11 ignored: `G -> FULLSCREEN` in 426 ms, no window
  returned, so no carry is started.
- Fullscreen-return probe (a form that leaves F11 into a maximized captioned
  window, measured maximized within 20 ms): before the extra check, `G` returned
  the maximized rectangle and the window stayed maximized while being moved.
  After it, `G` restored it to its normal rectangle and 30 moves landed exactly
  `+240,+90`, ending normal.
- Maximized-window regression probe (ordinary caption, `-8,-8 1552x832`):
  restored to `200,150 700x500`, 30 moves landed exactly `+240,+90`, `B` in
  5 ms. No freeze.
- ORBIT relaunched through `npm run dev`: renderer loaded, gesture service
  connected, camera open, helper space matches the display.
- Not verified live: the actual hand pinch on ORBIT's maximized caption. The
  re-anchor is covered by the unit test and the helper probes, but the feel of
  the first sample after the restore needs a camera test.

---

## 2026-12-13 — The title bar is aimed with the cursor, not the raw hand

Reported: *"Clicks don't work on the top bar of the window... Everything else is
completely fine, don't disturb everything else."*

The log showed the presses meant for the title bar at `y = 50` and `y = 24`,
while ORBIT's window starts at `y = 57`: the raw hand sample was **above** the
window. The cursor is smoothed, so when the hand travels up to the narrow ~30 px
caption the hand sample leads the drawn cursor; the press was hit-tested at the
sample and missed the window entirely. Larger targets still worked, which is why
only the top bar felt dead.

The own-frame hit test now uses the visible cursor point
(`screen.getCursorScreenPoint()`) when it falls on ORBIT's frame. The press is
still passed to `handleOwnFramePress` with the hand position, which is what the
caption drag and resize measure their deltas from. Every other press keeps the
old hand-sample path: no pointer gain, smoothing, pinch gate or general click
behaviour was touched.

Verified: `npm run build:main` clean; `npm run test:main` **27 passed**. Live
camera check pending.

---

## 2026-12-13 — Reverted the press snap and the top-border resize

Reported after the previous entry: *"Right now the clicks don't work, the cursor
is going haywire and even the app window does not maximize when I push it up.
Revert it back to the old version and try again."*

Reverted. The press snap was the wrong tool. It assumed the drawn cursor is
always the point the user means, but a pinch that starts while the hand is still
travelling reaches `press()` before the 60 Hz interpolator has drawn the trip.
The press then landed on the *old* cursor pixel and pinned the press point there,
so the following hand samples were measured against a point the hand had already
left: wrong target, and a cursor that looked pulled around. The 16 px guard was
not enough. The simulation only covered a stationary hand, which is why it
missed this.

What was removed:

* `pressPoint()` / `PRESS_SNAP_PX` / `lastCursorAt`, and every freshness stamp
  in `system-pointer.ts` (`move`, `press`, `click`, `place`,
  `completeDoubleClick`). `press()` is back to following the hand sample, as it
  was before the previous entry.
* `own-frame.ts`, its top-band hit test and the resize display clamp;
  `ownFrameZone` and `beginOwnResize` are back inline in `ipc.ts` with the
  original caption-first order.
* The matching tests, leaving the desktop suite at **27 passed** (the Electron
  stub and its `npm run test:main` script are kept - they are test-only).

Kept: all of the earlier cursor gain/smoothing, scroll smoothing, the 0.50/0.54
pinch gates and the double-click work. The click path is exactly the one that
was working before the regression.

### The window now maximizes when the caption is pushed to the top

The top-border resize was the wrong reading of *"drag the app window up and
just have it enlarged"*. The requested behaviour is Aero Snap: push the window
to the top of the screen and it maximizes.

`stepOwnCaptionDrag` now checks its **unclamped** target against the display
top. Once the hand pushes the caption past it, the in-process drag ends and
`win.maximize()` is called. It is done in-process for the same reason the drag
is: forwarding the press to Windows enters a modal move loop that freezes the
app. Pushing a window that is already maximized does nothing.

### Verified

* `npm run build:main` clean.
* `npm run test:main`: **27 passed**.
* `pytest services/gestures/tests`: **274 passed**.
* ORBIT relaunched on the reverted bundle.
* Not measured: the live feel. The maximize rule is in-process code, not a
  hardware trace; it needs a camera test.

---

## 2026-12-13 — Pinches land on the visible cursor; the top border resizes

> **Reverted later the same day** — see the entry above. Neither the press snap
> nor the top-border resize is in the tree.

### A rapid pinch moved the cursor 5 px right / 2 px up

Reported: *"if I just keep on pinching rapidly sometimes ... the cursor just
teleports a five pixels towards the right or two towards up."*

Closing the fingers shifts the palm by 10-15 px, and that shift reaches the
landmarker **before** the press is classified (`pinch_settle_ms` later). The
press used the raw hand sample for that frame, so it moved the cursor onto the
shifted palm and sent an `M` there: a visible step even though the hand had not
travelled.

A 60 Hz simulation of the real `move`/`press`/`release` state machine with a
3 px palm shift and landmark jitter reproduced **11 presses with a 4-8 px step**
(5-8 px right, 1-4 px up) — the reported direction and size. With the fix the
same run has **zero steps**.

The fix is in `system-pointer.ts` / `click-hold.ts`:

* `move()` records when the cursor was last confirmed (`lastCursorAt`), even on
  a redundant sample.
* `press()` asks the new pure `pressPoint()` where to land. If the cursor was
  confirmed within 120 ms **and** the hand sample is within `PRESS_SNAP_PX` =
  16 px of it, the press lands on that pixel and sends no move; a stale cursor
  (a stopped loop, a hand that just reappeared) falls back to the requested point
  exactly as before.
* The 16 px guard matters in the other direction: a press arriving just after a
  real hand relocation must follow the hand. Snapping every fresh press would
  have clicked the icon the user had just left. The pure tests pin the radius at
  its edge (16 px snaps, 17 px does not) and at 45 px.
* `place()` and `completeDoubleClick()` record their explicit positions too, so
  a press that follows them does not step either.

The click still lands where the user is looking: the drawn cursor *is* the
pointer. `pressPoint()` is unit-tested for fresh, stale, missing and non-finite
cursors; the double-click suite has integration cases where a press arrives
5 px from the cursor and must not move, and 200 px away and must move.

### The top border could not resize, only move

Reported: *"I'm not able to drag the app window up and just have it enlarged."*

On a native window the top sizing border lives **inside** the caption
rectangle. `ownFrameZone` tested the caption first, so every pixel above the
client area was a move and the top edge of the resize branch was unreachable.
This is the top-border **resize**; it is not the drag-to-top maximize that was
rolled back earlier.

`own-frame.ts` now owns the hit test (pure, so it can be tested without
Electron) and claims the top `TOP_RESIZE_BAND` = 10 px as `resize` before the
caption. The border selection is pure too (`ownResizeEdges`): the top band moves
the top edge alone, and a side border beside the title bar moves only that side -
the old `frameTop + grasp` rule also set `top` there, so a sideways resize
twitched vertically. A maximised window is excluded - Windows does not resize
one either - and the resized rectangle is clamped to its display so the top edge
cannot be dragged above the screen and take the caption with it.
`own-frame.test.mjs` covers the band boundary, corners, the client area, side
borders beside the caption, the maximised case and a frameless window.

### Click accuracy was preserved, not traded away

The press gate is **unchanged at 0.50**, and the release gate stays at
**0.54**. This matters: the log's real left-hand pinches read 0.39-0.51, and
earlier attempts at 0.48/0.52 and at an entry gate of 0.35 both stopped clicks
completely. No threshold was touched here.

What *was* added is proof that "fingers close together" does not click:

* A hand at 0.52 (parted, but just above the gate) stays open from an open hand
  - exactly the borderline the release change could not affect.
* The real resting pose - a relaxed fist whose thumb lies across the curled
  fingertips and reads 0.09 hand-widths - is still vetoed as a fist, not read as
  a pinch.
* The 0.57 unpinch release and the rapid-second-pinch tests are untouched, so
  the double-click path is not changed.

### Verified

* **274 pytest pass.**
* `npm run test:main`: **30 passed**, including `double-click-press.test.mjs`
  for the first time. That suite imports the built main bundle, and `log.ts`
  imports Electron, so it had never run under plain Node. `test/electron-stub.mjs`
  and `test/register-electron-stub.mjs` now supply the single `app.getPath` call
  it makes; the real helper is still never spawned.
* `npm run build:main` clean; ORBIT relaunched with the new main bundle.
* Not measured: the live feel on the camera. The press-step and frame-band
  numbers above are simulation/geometry, not a hardware trace.

---

## 2026-12-12 — Pinch gates back to 0.50 / 0.54: lowering them made it worse

Reported, after each of two attempts to lower the release gate: *"nothing is
clicking now"*, then *"it is even worse"*. Both attempts are reverted. The pinch
reads **press at 0.50, release at 0.54** again, exactly as before either try.

A later version (entry gate 0.35 plus an in-process top-edge maximize) was also
rolled back at the user's request, so neither the tighter entry gate nor the
maximize is in the tree.

### The two attempts

1. `pinch_on` **0.50 → 0.48** and `pinch_off` **0.54 → 0.52**, keeping the 0.04
   band. Clicks stopped completely. If this user's pinch measures just under
   0.50, a 0.48 press gate excludes it, and nothing presses at all.
2. `pinch_off` **0.54 → 0.52** alone, `pinch_on` untouched at 0.50. Worse still.

### What that rules out

The distance between the fingers is **not** the knob for this problem. Both of the
values that a rapid double pinch actually passed through moved in the wrong
direction, so the report is not "the gap is too wide to re-arm" — it is that the
smaller band itself destabilises the press. The band is what keeps a hand held
between the two numbers from releasing and re-pressing on alternating frames, and
0.04 of it is evidently being spent on real hand tremor, not slack.

### Next lever

`Machine.pinch_release_ms` in `orbit_gestures/machine.py`, the **time** the thumb
must stay open before the press ends (currently 40 ms). A rapid second pinch can
close again before a one-frame opening has lasted long enough to count — at 30 fps
one open frame is 33 ms, so a single-frame unpinch can never satisfy 40 ms. That
is a plausible reason a fast flick works only half the time. It is not changed
here: it also decides whether one noisy open frame ends a held drag, which is an
explicitly tested behaviour (`test_one_open_frame_does_not_end_the_press`).

### Verified

* **273 pytest, 521 standalone checks pass** at 0.50 / 0.54.
* Nothing was measured on hardware; the two attempts above were reported by the
  user, not reproduced here.

---

## 2026-12-12 — Double-click no longer needs a wide unpinch

Reported: *"when I pinch the first time and then unpinch, if that unpinch is not
wide enough up to a certain threshold, it does not count the double flick at
all. I want you to reduce that threshold."*

### What was wrong

`detect_pointer` uses two pinch gates: a press needs the thumb within
`pinch_on` (0.50), and a release needs the thumb to part past `pinch_off`. The
release gate was **0.60**, so a quick second pinch that only parted the thumb a
little never counted as a release — the two pinches merged into one long press
and no second click was sent, so no double-click.

### The fix

`geometry.py`, `detect_pointer`: `pinch_off` **0.60 → 0.54**. The gap above the
press gate is now 0.04 instead of 0.10, so a deliberately small unpinch re-arms
the next pinch. The tiny hysteresis is still enough because the release is
debounced in *time* (`Machine.pinch_release_ms`, 40 ms), not trusted on a single
frame — one noisy frame still cannot click twice.

### Verified

* New test `test_a_barely_open_unpinch_rearms_the_next_pinch` uses a 0.57 gap —
  above the 0.50 press gate, below the old 0.60 release gate — and asserts it
  now releases while a fresh pinch still needs the tighter gate.
* The small-opening and rapid-second-pinch tests still pass. **273 tests pass.**

---

## 2026-12-12 — Scroll smoothed like the cursor

Reported: *"make the scrolling more smoother, just like the moving of the
cursor, silky smooth flowing like water, not jittery."*

### What was wrong

The wheel was accumulated from the **raw** per-frame hand y. MediaPipe's y
wobbles by a few thousandths even while the hand holds still, and every wobble
that crossed the accumulator's integer boundary became a wheel notch — so the
page twitched back and forth in the scroll pose. The cursor never had this
because it passes through `PointerSmoother`; the wheel had no filter at all.

### The fix

`machine.py`, `MouthGestureMachine._update_scroll`:

* The hand's y is now low-passed with a 60 ms time constant (`scroll_smoothing_ms`),
  the same shape as the cursor filter. Travel is measured between *filtered*
  positions, so a wobble can only shift the output by the wobble's own size and
  cannot accumulate into a drift.
* A position filter — rather than a filter on the per-frame delta — conserves
  travel: the smoothed y always eases onto the real y, so a full sweep still
  moves the page by the distance the hand actually travelled. A first attempt
  filtering the *delta* overshot (a decaying tail added ~30% extra travel); that
  is why the filter is on the position.
* A `scroll_deadband` (0.05 frame-heights/s) drops the residual sub-unit wobble
  left after filtering. It is judged as speed, so the threshold means the same
  at 8 fps and at 30 fps. A deliberate sweep is several times this speed, so no
  real travel is lost.
* The filter is seeded from the arming y so the travel that armed the wheel is
  paid out, and reset at every re-baseline (`_arm_scroll`, the settle-back-to-fist
  path, `_end_scroll`).

### Verified

* A 20-frame sweep with ±0.003 jitter produces **15 deltas, all negative, zero
  sign changes**, totalling the right travel.
* A hand held still with ±0.004 jitter produces **no deltas at all**.
* New test `test_a_jittering_hand_does_not_twitch_the_wheel` pins the held-hand
  case. Three existing scroll tests were re-expressed around cumulative travel
  (the filter spreads a sweep over several frames instead of one) rather than
  exact per-frame deltas. **272 tests pass.**

---

## 2026-12-12 — Cursor calmed a further notch, scroll pose gate widened

Reported: *"still reduce the sensitivity and speed... should feel natural and
easy to use for any person"*, plus *"increase the accuracy as much as possible
for detection of scroll gesture"*.

### Cursor feel

Two knobs, both in `geometry.py`:

| setting | from | to | effect |
|---|---|---|---|
| `POINTER_GAIN` | 0.70 | **0.62** | ~11% shorter cursor travel per hand move; edge now at ±0.23 frame widths, still one comfortable sweep |
| `POINTER_SMOOTHING_SLOW` | 0.55 | **0.45** | calmer anchor while aiming at small targets |
| `POINTER_SMOOTHING_FAST` | 0.78 | **0.72** | a fast sweep takes the last stretch over several frames, so it glides rather than snaps |

The gain is still env-overridable (`ORBIT_POINTER_GAIN`). The medium-gain test
was re-banded to 10–18% per 5% hand move and the uniformity test comment
updated. All 270 pre-existing tests pass.

### Scroll detection accuracy

The pose gate (`three_finger_pinch`) was refusing real scrolls on hardware: as
the hand sweeps, the middle tip drifts a few hundredths off the thumb and the
old `middle_margin = 0.20` rejected exactly those frames, so a scroll stuttered
or never armed.

* `middle_margin` 0.20 → **0.30** — covers that natural lag.
* Added `reach_middle_slack` (0.12) — when the index is *clearly reaching*
  (curl < 0.6 × the fold gate) the middle may lag a little farther still,
  because a deliberate scroll keeps the index nearly straight.
* The straight-index and cup rules are untouched, so a relaxed fist/cup still
  cannot become a wheel — confirmed on the relaxed-fist fixture (outer 0.47).

New test `test_a_real_scroll_survives_its_middle_lagging_the_thumb` pins this:
a reaching scroll whose middle sits 0.25 hand-widths from the thumb now reads as
scrolling, while the relaxed cup is still refused. **271 passed.**

ORBIT was restarted; the log shows `State: starting -> running` and
`Pointer helper space matches the display`.

---

## 2026-12-12 — The invisible box was a pixel space, and a held mode had no exit

The report was specific and it kept coming back: *"the bottom part and the
right side are essentially boxed up and restricted to my mouse pointer, it
cannot move there"*, and in the same breath *"even dictation stops working"*.
It was not the pointer gain, and it was not a clamp in the mapping.

### The helper was working in physical pixels; Electron works in DIP

The pointer helper is a PowerShell process that drives `SetCursorPos`,
`GetWindowRect` and `SetWindowPos`. Those calls use the coordinate space of
whatever DPI-awareness context the process is in. Windows 10 1803+ gives a new
process the context of the thread that created it, and Electron's main process
is per-monitor DPI-aware. The helper therefore inherited **per-monitor v2** and
worked in physical pixels, while every number the desktop sent it came from
`Display.bounds` and `toScreenPoint`, which are **DIP**.

Measured on this machine (125% scaling, 1920×1080 panel):

| query | per-monitor v2 | virtualised (DIP) |
| --- | --- | --- |
| primary screen | 1920 × 1080 | 1536 × 864 |
| ORBIT hwnd 1509544 | 205,195 – 1785,1078 (1580×883) | 164,156 – 1428,862 (1264×706) |

The logged grab of that same window was **1575×878** — the physical rectangle.
At 125%, `SetCursorPos(1536, 864)` puts the cursor at 80% of the physical
screen: exactly the top-left 80% × 80% box the user could reach, with the
right-hand 384 px and bottom 216 px unreachable. Every measured window was 25%
too large, which also explains the drags that ran too far and the grab refit
that made ORBIT grow.

`MakeDpiAware()` existed in the helper but was never called. The intended
invariant ("the helper is DPI-unaware, so its pixels are DIP") was true of the
source and false of the running process.

### The fix is one call, plus a way to prove it never regresses

`PinVirtualisedSpace()` now runs as the first thing after the helper's C# is
compiled and before anything touches the cursor: it calls
`SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_UNAWARE)`, which virtualises
`SetCursorPos`, `GetCursorPos`, `GetWindowRect`, `SetWindowPos` and absolute
`SendInput` coordinates together. The process can stay PMv2; the thread does
the work in DIP.

A new `SP` command answers `SCREEN <w> <h>` from `GetSystemMetrics`. On READY
the desktop sends it, compares the answer with
`screen.getPrimaryDisplay().bounds`, and logs either
`Pointer helper space matches the display.` or an error naming both sizes.
`coordinate-space.ts` is the belt to that braces: if the two ever differ, every
coordinate-bearing command (`M`, `P`, `U`, `DD`, `DC`, `G`, `OWN`) is scaled on the way
out and every rectangle reply (`W`, `BOUNDS`, `TARGET`) on the way back, so the
cursor still reaches the far edge instead of silently shrinking the desktop.

`tools/probe-dpi-parent.ps1` proves the inheritance path end to end: it puts its
own thread into PMv2, starts the helper from that thread, asks `SP`, and
requires the answer to equal the virtualised screen. Current run:

```text
parent (per-monitor v2) sees: 1920x1080
helper SP: SCREEN 1536 864
virtualised space: 1536x864
PASS (this display is scaled: physical 1920x1080 vs DIP 1536x864, so the pin was doing real work)
```

`tools/check-helper.ps1` runs it after the protocol checks, so a future change
that drops the pin fails there rather than in a bug report.

### A held caption/resize mode can no longer swallow the pointer forever

The old "boxed up" episodes that survived a pinch had a second ingredient: the
in-process caption drag or border resize took the frame stream (`return`, before
`aimCursor`) and never let go. Every teardown path called `endOwnCaptionDrag()`
but only some called `endOwnResize()`; a non-finite resize sample could leave
`ownResize` non-null with no timer to clear it. The result was a cursor that
never moved again and dictation that never started, because the gesture machine
was still holding the grab.

`endOwnResize()` is now called everywhere the caption drag is, the resize draw
refuses a non-finite rectangle and ends the mode, and a 500 ms watchdog ends
both modes if no pointer frame has arrived for 1.2 s. `gesture.reset` also
releases the OS button now: a lost hand cannot leave a synthetic button down.

### The freeze now names itself

The 2.6 s stall in the live log happened after a press became a drag, but the
freeze line only had a duration. `log.ts` gained `markPhase()`: suspect calls
(`setBounds` for the own window, the resize, `desktopCapturer.getSources` for a
grab or a window list, press and release) record what the main thread is about
to do, and the freeze line includes `phase` and `phase_ms`. The next stall will
say which call blocked instead of inviting another guess.

### An unfocused ORBIT could still send its own caption to Windows

The in-process caption drag only claimed a press when ORBIT was already focused.
That is the common case while working in ORBIT, but not after clicking another
app - and the next pinch on ORBIT's top bar was forwarded to Windows, entering
the same modal move loop the focused path exists to avoid. The visible symptom
was the old freeze returning exactly after a dictation target had been clicked.

The window under the hand is now asked directly: the helper gained
`OWN <id> <pid> <x> <y>`, answered as `OWN <id> YES|NO` from
`WindowFromPoint`/`GetAncestor`/`GetWindowThreadProcessId`. The answer is cached
for 400 ms (`own-point.ts`) and refreshed by the pointer stream every 200 ms or
on a real move, so the press itself never waits on a round trip.

Three outcomes, and the difference matters:

* a fresh **YES** (or focus) claims the press for the in-process drag/resize and
  focuses ORBIT in the same call;
* a fresh **NO** means another window covers the point, so the press is
  forwarded to that window;
* **no answer** is not permission to risk a freeze. That press is dropped and
  logged once (`Dropped a press on ORBIT's frame before the window under it was
  known.`) instead of being sent into a modal loop blind.

The denial radius is deliberately tighter than a positive one (8 px vs 24 px):
a wrong yes drags the wrong window, but a wrong no can freeze the app.

### Dictation was being cancelled before its hold completed

The user cupped at the mouth twice while this was being investigated; the service
logged `fist near face ... at_mouth=true (cupped at mouth)` and ORBIT logged no
`Dictation started.` at all.

The cup is a fist held against a moving face, and some frames read as a *pinch*
instead. `detect_fist` reports `inf` distance on a pinch frame, so the machine's
`near` test failed, the pinch branch skipped its dropout grace and called
`_release()` immediately. During the 350 ms approach that cancelled the hold and
restarted it from zero; with jitter every few frames, the hold could never
complete. The pinch branch now uses the remembered mouth distance (the same
`mouth_distance_memory_ms` rule `_release_after_grace` already used) and applies
the grace to the approach as well as to a running dictation. A pinch frame
measured genuinely away from the mouth still cancels at once, and a lowered cup
still ends on the 150 ms gap.

The service now prints one line per `gesture.hold`, `gesture.cancel` and
`dictation.start|stop`, and `ipc.ts` logs why a start was ignored (iPad owns the
gesture, hand control off). That makes "the cup was never recognised" and "the
desktop dropped it" distinguishable in the live log without DEBUG.

### Verified

- `npm run build:main` clean.
- Desktop tests: 10 files pass, including the new `own-point.test.mjs` (a fresh
  yes claims, a fresh no denies, both TTLs and both radii fail closed) and
  `coordinate-space.test.mjs` (1.25× mapping in both directions, optional `G`
  point, `OWN` round trip, `NONE` targets, broken sizes degrade to no
  conversion).
- `python -m pytest services/gestures/tests -q` → **267 passed** (two new: a
  pinch-shaped frame during the hold does not cancel, one away from the mouth
  still does).
- `tools/check-helper.ps1` → parse OK, `READY`, `DQ`, `U`/`TARGET` in DIP,
  malformed-line recovery, `OWN` positive/negative/malformed/recovery, and the
  PMv2-parent DPI probe all pass.
- `tools/probe-cursor-reach.ps1` drives the real cursor to each corner in DIP and
  reads it back from a physical-pixel thread:

  ```text
  DIP screen 1536x864, panel 1920x1080
  top-left      DIP    0,0    -> physical    0,0
  top-right     DIP 1535,0    -> physical 1919,0
  bottom-left   DIP    0,863  -> physical    0,1079
  bottom-right  DIP 1535,863  -> physical 1919,1079
  PASS: all four DIP corners are reachable on the physical panel
  ```

- The running app logged `Pointer helper space matches the display.
  {"width":1536,"height":864}` at 17:27 and again at 17:53 on the `OWN` build,
  each time with `Gesture service state: running`.
- Live, on the 17:27 build: pinches on ORBIT's own caption logged `Started
  dragging ORBIT's own window from its caption.` (17:28) with no freeze line, and
  the next gesture frames arrived one and two seconds later.
- Live, on the 17:52 build while the user tested (17:58–17:59): five rapid pinch
  pairs each became exactly one injected double-click, a left-hand three-finger
  pinch opened, stepped and closed the window switcher, and presses landed at
  y=797/799 of 864 DIP — past the old 80% (691 DIP) line. No `freeze` line and
  no `Dropped a press` line appeared in either session.
- Live `OWN` against the real desktop, not a synthetic owner: with Edge covering
  ORBIT, the query at ORBIT's caption answered `NO` for ORBIT's pid and `YES`
  for Edge's. That is the exact case the old code got wrong — a press there must
  be forwarded to the covering window, never fed to Windows as a caption press.
  While ORBIT is focused the press is claimed before the probe is consulted.

Still to feel with the hardware on this build: a full border resize, an
unfocused caption drag (the `OWN` query is proven; the pinch is not), and a
dictation cup. The DPI, protocol, own-window and dictation-hold paths are
proven; those interactions need a hand.

---

## 2026-12-12 — Three regressions: grow-on-grab, click drift, caption resize

Three reports after the size-pin shipped, each traced to a specific line.

### The window still grew — the refit was measured in the wrong units

`pinnedOwnRect` pinned the size at every tick, so the growth had to be entering
through the grab itself. The live log showed it did:

```text
{"before":{"width":1260,"height":702},"after":{"width":1276,"height":721}}
```

The grab rectangle is measured by the PowerShell helper, which is deliberately
DPI-unaware (`Win32 SetCursorPos` interprets virtualised pixels). Electron's
`getBounds`/`setBounds` take DIP. On a scaled display those differ by the scale
factor, so the 220 ms "the grabbed window settled" refit adopted a rectangle a
few percent larger than the real one, and `pinOwnWindow` then enforced it for
the whole hold. The window grew at every grab.

The own window now takes its grab rectangle from Electron, and the refit never
measures or resizes it at all — it only re-reads `own.getBounds()` so the carry
ring fits. Foreign windows keep the helper's rectangle, which is the same space
the helper moves them in.

### The cursor moved during ~10% of clicks

`press()` pins the cursor with an `M`, then waits 24 ms of hover before sending
`D` (the taskbar and the double-click pairing both need that gap). `move()` kept
being called in that gap and ran `holdWhilePressed`, which *walks* the cursor
from its current pixel toward the hand one sample at a time. When a sample
landed in the 24 ms the cursor ended up a few pixels off the press point by the
time the button went down — rare, because it needs a frame in that window, which
is exactly the "10% of the time" report.

A press that has not cleared the drag threshold now leaves the cursor *on* the
press point instead of walking it. Only a hand that clears the threshold makes
the press a drag, and only then does the cursor follow freely.

### Drag-to-enlarge stopped working

The border branch of `handleOwnFramePress` logged "Ignored a hand press on
ORBIT's own window frame" and returned `true` for every resize hit. It is
refused because forwarding the press to Windows enters the modal resize loop on
the main thread — the same freeze the caption press caused. But refusing was the
whole implementation, so the border did nothing at all.

`beginOwnResize`/`stepOwnResize` now resize in-process: the pressed edge(s) are
fixed at the press, the rectangle is computed from the hand's screen point and
applied with `setBounds` at 60 Hz, clamped to the window's minimum size so a
pinch near the top or left border cannot invert it. A release or a service stop
ends it, like the caption drag.

---

## 2026-12-12 — The right-edge fix was a position clamp; the window was *growing*

Reported again after the containment clamp shipped: *"The bug still exists and it
keeps extending infinitely toward the right. I do not know why."* So the clamp
was correct and still not enough, which meant the diagnosis in the entry below
was only half the story.

### Proving it from the log, not assuming

Instrumenting `win.getBounds()` at the grab and on each drag tick showed the
growth happens in two places, and neither is the position:

```text
1260x702  -> 1273x717   (one hold, +13px)
1414x860  -> 1429x872   (next hold, +15px)
```

Each grab started ~140 px larger than the last, and the window also grew ~14 px
*inside* a single hold. A correctly clamped origin therefore still produced a
window whose right edge marched off the display: the size was the writer, not
the x.

An audit confirmed nothing in this process resizes it — no `setSize`,
`setContentSize`, `resizeTo`, `setMinimumSize`, no renderer `app-region` drag, no
`window.resize` handler — and the helper moves foreign windows with
`SetWindowPos(..., SWP_NOSIZE)`. Whatever re-sizes ORBIT's own window, the only
reliable defence is to stop asking it to be any size other than the one it had
when it was picked up.

### The fix

`pinnedOwnRect` in `window-drag-bounds.ts` returns the grab-time rectangle at the
hand's position, and both own-window paths (`stepWindowDrag` for a fist,
`drawOwnCaptionDrag` for the caption) now apply it with `setBounds` instead of
`setPosition`. A held fist can move ORBIT but can never change its width or
height. A maximised window is un-maximised first, because it cannot take an
arbitrary rectangle until it is restored, and a non-finite sample returns `null`
rather than throwing out of the 60 Hz timer.

Foreign windows are untouched: they still use the helper's `SWP_NOSIZE` move.

### Also fixed: the cursor freezing after a sidebar click

Reported as *"whenever I click on the app, especially the left bar, the cursor
just freezes for a while."* The click that opens Workspace makes the page call
`refreshSources(false)` on mount. In `requestSources`, an un-cached,
non-`fresh` request fell through to `captureSources`, and
`desktopCapturer.getSources` blocks the main thread — the same thread that draws
the hand cursor — for 380–525 ms. `handIsIdle()` had just become true once the
click committed, so the guard let it through at exactly that moment.

`requestSources` now only captures inline for an explicit `fresh` ("Refresh
windows"). Every other caller gets the cache (or an empty list) immediately and
the capture happens in the background, announced on `orbit:ev-source-list`.

### Verified

* `node test/window-drag-bounds.test.mjs` — the size is re-applied unchanged at
  every position, non-finite size and position return `null`, whole pixels.
* Full desktop suite: `window-drag-bounds`, `caption-drag-guard`, `click-hold`,
  `drag-segment`, `double-click` (10/10), `carry-bounds`, `carry-routing`,
  `gaze-owner` — all pass.
* `python -m pytest services/gestures/tests -q` — **265 passed**.
* `npm run build:main` — clean.

### Not verified

* No hardware run yet. The size pin is proven by test and by construction; that
  a real fist hold now leaves the window the same size has not been eyeballed.

---

## 2026-12-12 — ORBIT's own window stops escaping to the right

Reported: *"I hold the app with my fist and as I'm holding it, it just extends
infinitely toward the right ... it only happens on the app window."*

Every other window was fine, and that was the clue. A grabbed foreign window is
moved by the helper with `SetWindowPos(..., SWP_NOSIZE)`, so only its origin
changes and Windows keeps the rectangle sane. ORBIT's own window can't use that
path - a real non-client move enters the modal loop on the main thread and
freezes the app - so it is moved in-process with `win.setPosition`.

That in-process move had one clamp, and it was the *foreign-window* rule: keep
72 px visible. For an 800 px app window on a 1536 px screen, that allows the
left edge to reach `1536 - 72 = 1464`, which parks most of a normal-size window
past the right edge. For ORBIT's own ~1260 px window it left more than a full
screen width hanging off the right. The log shows exactly that:

```
Grabbed a window. {"hwnd":"526264","left":138,"top":57,"right":1398,"bottom":759}
...
Grabbed a window. {"hwnd":"526264","left":-166,"top":462,"right":1688,"bottom":1773}
```

Each grab started from a worse position, and the ring kept re-fitting a larger
and larger rect. Holding the fist still didn't help: the clamp permitted a
position that was already mostly off-screen, so the window sat there growing
past the edge.

### The fix

The clamp now lives in `window-drag-bounds.ts` as a pure function and takes an
`own` flag:

* **ORBIT's own window** is clamped *fully* inside the display. The right edge
  is a hard stop, so holding the fist cannot push it further right, and it
  cannot lose its left edge either.
* **Foreign windows** keep the old thin-strip rule, unchanged, so parking
  another app partly off an edge still works.
* A window larger than the display pins to the top-left instead of inverting
  the range and jumping to the far corner.
* Non-finite samples are pinned rather than passed to `setPosition`, which
  throws and used to poison the drag interval.

The in-process caption drag (`drawOwnCaptionDrag`) had its own inline copy of
the same clamp and now shares this one, so the two paths cannot drift apart.

### Verified

* `node test/window-drag-bounds.test.mjs` — own-window containment (including
  the reported hold-right case, an oversized window, and a second display),
  the foreign thin-strip rule, and non-finite input.
* `node test/drag-segment.test.mjs`, `caption-drag-guard`, `click-hold`,
  `double-click` — all pass (10/10 on double-click).
* `python -m pytest services/gestures/tests -q` — **265 passed**.

### Not verified

* No hardware run. The clamp is proven by arithmetic; the feel of holding
  ORBIT at the right edge with a real fist has not been checked.

---

## 2026-12-12 — Dictation that does not stop when the user moves

Reported, twice and specifically:

> "Once I start dictating and then I move slightly forward in my chair, it just
> stops dictating and then it does not recognize it anymore."

> "If I move even a little bit the dictation just stops."

The previous entry treated this as a *depth* problem and gave the depth gate
hysteresis. Re-reading the live log for the whole hold showed that depth was only
one of four ways a running cup was being ended, and that every one of them used a
threshold tuned for *starting* a gesture.

### Four separate leaks

The log around each stop had `at_mouth=true` on both sides, so the cup was not
actually lost - something between two cup frames ended it:

1. **A relaxed hand.** `pinch, not scroll: ... curls=[0.28 0.27 0.25 0.21]`. The
   hand relaxes between words and a single frame falls under the shared 0.65 curl
   gate. A cup that already exists only needs the hand not to have opened:
   `mouth_hold_curl = 0.30`.
2. **A sideways drift.** `mouth_max_lateral = 0.72` was a start gate; drifting
   past it while speaking ended the sentence. A running cup allows
   `mouth_hold_lateral = 0.90`.
3. **A pinch-shaped frame.** When the closed fingers read as thumb-to-index for
   one frame, the pinch branch released the cup instantly. While the hand is
   still near the mouth that frame now goes through the same dropout grace as a
   missed cup.
4. **A hidden face.** The fist at the mouth is what hides the mouth from the face
   landmarker. The grab-tuned `lost_tracking_grace_ms = 400` treated a lost face
   as the user leaving. A running cup gets `dictation_tracking_grace_ms = 1200`,
   but **only while the hand is still visible** - a hand that has gone still
   resets on 400 ms.

Entry gates are unchanged. A hand resting on the cheek or hugging the lips still
cannot *start* a cup; it can only keep one alive.

### Stopping still has to be prompt

A blanket long grace would leave the microphone recording for most of a second
after the hand came down. Instead the long grace is conditional:

* `dictation_gap_ms = 700` applies only while the hand is still near the mouth
  (`dictation_near_distance = 1.2` face widths, just beyond the 0.95 cup band).
  A hand seen well away releases on the ordinary 150 ms.
* Different distance for a *start* (`mouth_gap_ms = 150`) and a *running* cup, so
  the tuning that made starting snappy is untouched.

The measured distance is `inf` on exactly the frames this grace exists for, so the
last good reading is remembered for `mouth_distance_memory_ms = 800` and used for
the near-mouth test. A hidden face is therefore not misread as a lowered hand. The
memory is cleared in `_release`, so it can never make the *next* cup look near.

### A duplicate start was stopping dictation

`dictation.start` in `ipc.ts` had no already-active guard. Every repeat of the
gesture re-sent the push-to-talk chord, and because the chord is a *hold*, the
second press released it: the microphone went quiet mid-sentence while the
machine still believed it was listening. The log had four `Dictation started.`
lines for one hold. It now logs and returns if `dictationActive` is already true -
only the hold's own release ends dictation.

### Verified

`npm run build:main` clean; `caption-drag-guard`, `drag-segment`, `double-click`
(10/10) and `click-hold` desktop tests pass; `pytest services/gestures/tests -q`
-> **265 passed**, including five new tests:

* `test_a_running_cup_survives_a_relaxed_fist`
* `test_a_running_cup_survives_a_sideways_drift`
* `test_dictation_survives_a_short_landmark_dropout`
* `test_a_single_pinch_shaped_frame_does_not_end_dictation`
* `test_lowering_the_hand_still_stops_promptly`
* `test_dictation_survives_a_lost_face_while_the_hand_is_visible`

Not yet verified on the hardware: a few sentences dictated while shifting in the
chair, and the cursor reaching every edge after a caption drag.

---

## 2026-12-12 — The invisible box, and dictation that survived the chair

Two reports, and the first one was a crash we had caused ourselves.

### "There is an invisible box around the cursor again"

Reported after dictating, as a return of an old symptom: the cursor would not
reach the right or the bottom edge. It was not the mapping. The live log had

```
08:36:40.911Z  Started dragging ORBIT's own window from its caption.
08:36:41.819Z  ERROR crash: TypeError: Error processing argument at index 0, conversion failure from
               at drawOwnCaptionDrag (dist/main/ipc.js:1301) / Timeout._onTimeout
```

`drawOwnCaptionDrag` runs on a 60 Hz interval and calls `win.setPosition`. One
non-finite number in the interpolated segment threw out of the interval callback.
The interval was never cleared, so it threw again on every tick; `ownCaptionDrag`
stayed non-null; and the pointer-frame handler's "a caption drag owns the frame"
early return kept firing - `stopCursorLoop()` plus `return`, frame after frame.
The cursor froze wherever it was when the curtain fell. Starting dictation had
nothing to do with it; the caption pinch just before it is what poisoned the
loop, and the user only noticed when they tried to move afterwards.

The fix is defensive at both ends. `stepOwnCaptionDrag` refuses to build a
segment from a non-finite hand sample, and `drawOwnCaptionDrag` refuses to draw a
segment or a window origin that is not finite, and wraps the whole body so any
remaining failure **ends the drag** instead of throwing out of the timer. With
`ownCaptionDrag` cleared, the very next pointer frame takes the normal
`aimCursor` path, so the cursor cannot stay frozen. Sent coordinates are also no
longer recorded before the move succeeds, so a rejected move is retried rather
than being treated as already done.

New test `test/caption-drag-guard.test.mjs` models the draw reduction and pins
that any NaN/Infinity in the endpoints, clock or duration is detected before it
reaches `setPosition`.

### Dictation stopped when the user leaned forward

Reported: "once I start dictating and then I move slightly forward in my chair,
it just stops dictating and then it does not recognize it anymore."

Leaning forward moves the **mouth** towards the camera as well as the hand, so
the hand's signed depth shrinks even though it did not move relative to the face.
Live readings for a held cup sat at `-0.14` and `-0.15` face widths, exactly
straddling the 0.15 entry gate from the previous entry - see
`08:50:33.356Z distance=0.52 lateral=0.06 depth=-0.14 at_mouth=false`. One frame
on the wrong side ended the hold, and re-starting needed the 450 ms cup hold plus
a comfortable margin again.

The depth gate now has hysteresis: **enter at 0.15, exit at 0.08**
(`mouth_exit_depth`). A cup that is already running (`detect_fist(mouth_active=)`,
fed from the new `machine.mouth_active`) is judged against the looser exit depth,
so a chair lean keeps it. A hand that has returned to the face (depth ~0) still
releases, so a cheek hold is still refused. The service passes the machine's own
hold state, so this is a hold property, not a pose threshold.

New tests: `test_a_running_cup_survives_a_chair_lean_forward` (0.12 depth refused
to start, kept while running, 0.05 releases) and
`test_machine_reports_a_mouth_hold_for_hysteresis`.

Verified: `npm run build:main` clean; `caption-drag-guard`, `drag-segment`,
`double-click` (10/10) and `click-hold` desktop tests pass; `pytest
services/gestures/tests -q` -> **259 passed**. Not yet verified on the hardware:
whether 0.08 is loose enough for a real lean, and whether the caption drag now
survives live.

---

## 2026-12-12 — Dictation at a comfortable distance

Reported: "I don't have to hug my lips to get the dictation going" - or rather,
the opposite: the fist had to be pressed against the mouth before dictation
started.

The cup-at-mouth decision has three gates, and only one of them is depth. A fist
resting on the cheek is the same distance from the mouth and the same shape as
one held out to talk into, so it is told apart by depth: the fist centre must
be at least `front_min_depth` face widths **nearer the camera** than the mouth
plane. That was 0.10, which meant a hand a few centimetres out - the pose people
actually hold - fell short, and only one almost touching the lips passed.

Raised to **0.15**. The live measurements that set the other gates put real
"talking into the palm" holds at 0.2-0.5 face widths in front, so 0.15 is just
inside the measured range: every real hold still passes, and a hand hugging the
lips (depth ~0.12) is still refused. A closed fist flat against the mouth
(depth ~0) is refused by a wide margin.

The fixture face is 0.2 wide, so the new boundary is `z=-0.030` for a plain
cubit - the new test straddles it at -0.024 (refused) and -0.036 (accepted),
which is the difference the report was about.

Verified: `pytest services/gestures/tests -q` -> 257 passed. Not yet verified on
the hardware: whether 0.15 is the comfortable distance in live use, or needs one
more notch.

---

## 2026-12-12 — Rapid pinches pair up, and ORBIT's own title bar drags

Two reports, and one honest answer about the webcam.

### A second pinch did not become a double-click

The gesture machine held the button down until it saw a frame where the fingers
were apart. At the hand landmarker's 10-27 fps that window is tiny: by the next
frame a real second pinch has usually closed again, so the pending release was
cancelled and both pinches were merged into one long press. That is exactly the
"click, wait, click again" the report described. The release is now decided from
the **duration** of the opening and the check runs before the pose branch, so a
one-frame open followed by a re-close still releases and re-arms its own settle.
This is not a MediaPipe limit - it is the frame rate of the model plus the hold
and release costs we chose. When the hand moves, the landmarker runs nearer 27
fps; it only sits near 10 fps when the hand is still and inference is quiet.

The desktop half already replays the second click at the first click's pixel
(`DC` inside Windows' own window, `DD` outside it), because Windows requires the
two button-downs within 4 px and a hand never lands that close twice. The bug
was upstream of that: the machine never emitted the second press.

### ORBIT's own title bar could not be dragged

A pinch on ORBIT's own caption was dropped outright. Forwarding it as a synthetic
click enters Windows' modal move loop on Electron's main thread, which froze the
whole app for the length of the hold - the 8.7 s stall in an earlier log. The fix
is in-process: a caption press starts an `ownCaptionDrag`, the window is moved
with `win.setPosition` at 60 Hz between hand samples, and the same click-vs-drag
settle as the pointer keeps a pinch from nudging the window until the hand really
moves. Other apps still use the Win32 path. The `own` flag on `windowDrag` does
the same for a fist grab that happens to land on ORBIT itself.

One more difference showed up immediately: only ORBIT's window left the cursor
behind. A real caption drag is Windows moving both the window and the pointer;
`setPosition` moves the window alone. The cursor's offset inside the window is
recorded at the press and re-applied on every tick, so the pointer stays over
the same spot on the caption exactly as it does on every other window.

Every safety teardown now clears the caption drag too (service stop/error,
disarm, restart, gesture reset, system-pointer off), so a drag cannot outlive the
gesture that started it.

Verified: `npm run build:main` clean; `double-click.test.mjs` 10/10;
`click-hold.test.mjs` passes; gestures `pytest` 256 passed. Not yet verified on
the hardware: a live rapid double-pinch and a live caption drag.

---

## 2026-12-11 — The invisible barrier again, and dictation only in front of the mouth

Two reports, one cause each.

### The cursor could not reach the right and bottom edges

`POINTER_GAIN` defines where the screen edges are: the cursor hits x=1.0 when
the palm is `0.5 / (3.5 * gain)` frame-widths from centre, so **the smaller the
gain, the wider the hand sweep**. The gain had been walked down to 0.68 to calm
aiming, which put the edge at ±0.21 frame widths; live use could not cover that
at the right and bottom, so the cursor stopped short and read as an invisible
barrier. It is now back to **0.75**, where the edge sits at ±0.19 — the last
value that shipped and felt right. Nothing else clamps: `toScreenPoint` uses
`SCREEN_EDGE_INSET = 0`, so the gain is the only reach limit.

The uniformity test's sample points were chosen for 0.68 and lay inside the
newly reached clamp, making their deltas unequal for the wrong reason. They now
sample the linear band (0.34–0.58), which is what the test is actually about.

### Dictation fired with the fist on the cheek

The sideways cap (0.72 face widths) cannot separate the two holds on its own: a
hand turned flat against the cheek sits almost in front of the mouth. What does
separate them is **depth**. `mouth_offsets` now returns a signed `depth` (fist
minus mouth, in face widths, negative = nearer the camera), and `at_mouth`
requires `depth <= -0.10`. A hand held out to dictate reads 0.2-0.5 in front; a
cheek rest reads about 0. The log line gained `depth=` so this can be tuned from
real holds rather than guessed.

Verified: 255 pytest tests pass, including a new case that holds the same fist
at the same lateral offset twice — on the face (silent) and 0.3 face widths in
front (dictates). Not verified with a real hand; the 0.10 depth margin and the
0.75 gain both need a live pass.

---

## 2026-12-11 — Gestures keep working while the iPad is connected

With an iPad paired, the pointer froze in bursts, window drags broke up, and the
carry never completed. Three independent causes, all visible in the log:

1. **The iPad outranked the laptop.** `arbitrateGaze` preferred the tablet's
   opinion whenever it had one. The iPad sits on a stand and often sees a face
   all session, so it answered for the laptop: `true`/`null`/`false` flipped
   about once a second and every flip re-routed the cursor. The laptop's own
   router is now the authority whenever it has an opinion; the iPad is a witness
   only while the laptop camera has no face at all, which is the head-turn. The
   iPad's gaze no longer overwrites `lastPointer.gaze`; the laptop keeps its own
   `laptopOpinion`.

2. **The carry was dropped on the turn.** `window.release` only kept the carry
   when the gaze was exactly `tablet`, and `gesture.reset` cleared it whenever
   the resolved gaze was not `tablet`. The laptop loses the face as the user
   turns, so both paths could cancel the very transfer they were for. A release
   or reset now keeps the window in hand while the laptop has no fresh `laptop`
   opinion and the iPad is not clearly saying the user stayed. The wait is
   bounded (12 s) and cancelled by a hand-off, a new grab, or a return to the
   laptop; dropping it also tells the renderer, so the carry card does not
   linger into the next gesture.

3. **The iPad's open hand was gated on a live gaze.** The receiver returned
   before reporting the fist when its gaze opinion was not `true`, and the
   desktop accepted the open only while `tabletGazeFresh() && looking === true`.
   Both died on the iPad's regular gaze dropouts. The fist transition is now
   reported before the gaze gate; a closed-then-open hand seen by the iPad
   completes the carry. A first "open" after ownership starts is still ignored
   through `tabletSawFist`.

Also:

* The carry overlay is no longer clamped to `display.bounds`; it follows the
  window exactly, even past the edge. The clamp left the ring behind at
  `x = -44` for a window at `-1034`, which is the "outline outside the window"
  report. A new grab also cancels the previous fade-out timer, which used to
  destroy the new ring a moment after it appeared.
* A grab clamps the drag against the display of the *grabbed* window, not
  ORBIT's.
* `resolveGrabSource` no longer falls back to "the first bright window". When the
  grabbed handle is not enumerable it refuses to guess (or uses the single
  unambiguous candidate) instead of sending `hwnd 329546` as `window:394942:0`
  "Task Switching".

Verified: typecheck, full build, 240 pytest, 441 gesture checks, 22 pairing tests,
and the desktop checks (carry routing, carry bounds, gaze arbitration, click-hold,
drag segment) pass. Not verified: the loop on hardware.

---

## 2026-12-11 — Caption presses handled in-process

A hand pinch on ORBIT's own title bar or resize border used to be forwarded to
Windows as a real click. That enters the modal move/resize loop on Electron's
main thread and freezes every gesture until the pinch opens. The non-client
frame is now identified exactly from `getContentBounds` against `getBounds`:
Minimize and Maximize are applied through the Electron API, Close stays refused,
and title-text or border presses are dropped instead of forwarded.

Verified: typecheck, desktop/receiver builds, 240 gesture tests and 22 server
tests all pass.

---

## 2026-12-11 — The camera frame centre is the screen centre, from the first frame

The last of the pointer calibration is gone. There was never a useful pose to
learn: the middle of the camera frame is the middle of the display, whatever
the screen size, and every movement is measured from that fixed origin. A hand
at the frame centre maps to `(0.5, 0.5)`; a hand to the right maps to the right.

Removed:

* The first-frame pin to `(0.5, 0.5)` on the laptop and on the iPad/phone. It
  made the first visible cursor frame disagree with where the hand actually
  was, then jumped on the next frame. The first frame now uses the same
  frame-centre mapping as every later frame.
* The receiver's learned neutral point. It sampled the first eight hand
  positions and moved the centre to wherever the arm happened to rest, which is
  exactly the guessing the fixed mapping avoids. The centre is now a constant
  `0.5`, with only the existing small dead zone for landmark noise.
* `PointerCalibration`, the pointer calibration files, the `gesture.calibrate`
  command and its IPC handler, and the stale "Pointer calibration" status row.
  Gaze calibration is untouched: two screens really do need two recorded head
  angles, and there is no camera-frame position that can stand in for them.

The Windows pointer is still centred once when the gesture service starts, and
the mapping then holds it to the camera frame rather than to a saved pose.

Verified: 441 gesture checks, 240 pytest tests, typecheck, full build, 22
pairing tests and 6 desktop tests pass.

---

## 2026-12-11 — A close Right is still a Right, and a flipped label keeps the cursor

Two separate ways the pointer stopped moving while a perfectly good hand was in
frame. Both were visible in the log as `chose None of 2`:

```
[0] Left score=1.00 at=0.40,0.81 [1] Right score=0.96 at=0.44,0.84
[0] Left score=0.98 at=0.35,0.64 [1] Left score=0.96 at=0.34,0.61
```

1. **Dedupe merged opposite hands.** `dedupe_hands` collapsed anything within
   `0.06` of the frame into one detection, regardless of label. When a Left and
   a Right sat close together it kept the higher-scoring one — often the Left —
   and the pointer had no right hand left to follow. Opposite, known labels now
   never merge: two detections that disagree about handedness are two hands, not
   one object seen twice. Same-label duplicates still merge as before.

2. **A relabelled right hand was refused.** MediaPipe calls the right hand
   `Left` near the edge of the frame, or when a held object confuses it. The
   cursor then froze at its last position until the label came back — the
   "invisible barrier". A candidate with the wrong label is now kept while it is
   within one frame's travel of the cursor **and** the hand driving the cursor
   was confirmed Right in the last second. So a label flicker is ridden out,
   while the left hand cannot inherit the pointer once the right hand is really
   gone. When both hands are visible, the position of the left one is remembered
   and a candidate closer to *that* anchor is still refused, so a genuine left
   hand sitting by the cursor is not mistaken for a flipped right one.

A frame-loop regression test drives ten Right frames followed by ten Left frames
at the same position and asserts the pointer stays visible, and the dedupe and
choice rules have direct unit checks.

Verified: 456 gesture checks, 244 pytest tests, 5 frame-loop tests.

---

## 2026-12-11 — Revert the regressions, restore fixed cursor mapping

Reverted the hand-label continuity change: it could let a hand with the wrong
label take over the pointer, which upset every right-hand action.

The cursor now always uses the fixed frame-centre mapping again. The previous
change captured the first hand pose as the origin, and on the last run that pose
was `x=0.706 y=0.946` — near the bottom-right corner of the camera. That left
only a sliver of the screen reachable, which is the "invisible barrier" and also
made window grabs and clicks land in the wrong place. The first visible frame is
still pinned to dead centre, but the mapping itself stays fixed, so both edges
and both halves of the screen remain reachable whatever pose the hand starts in.

Camera startup stays fast (cached size trusted after one frame). All 243 gesture
tests and typecheck pass.

---

## 2026-12-11 — Faster camera start, centred cursor

* The cached camera size is now trusted after one successful frame instead of
  being measured again. The measurement cost about 1.2 s in front of the first
  gesture on every launch; the cached size was already proven when it was
  written, and a camera that no longer delivers falls through to the normal
  negotiation.
* Removed the middle-of-frame gate that held the pointer at centre until the
  hand happened to enter a band. The first hand of a run now initializes the
  cursor at dead centre immediately, whatever its position; the service no
  longer sits waiting before it will report a usable pointer.
* The real Windows cursor is moved to the centre of the primary display once
  per launch when the gesture service comes up. The HUD dot was centred but the
  OS arrow stayed wherever it was last left.
* On the receiver (phone/tablet), the first hand frame is pinned to the middle
  of the screen before the neutral point is learned, so the local cursor no
  longer appears wherever the hand happened to start.

Verified: typecheck, desktop/receiver builds, 243 gesture tests and 22 server
tests all pass.

---

## 2026-12-11 — Phone cursor and gestures

Three phone-specific causes:

* **Gaze never granted control.** The local tracker required a head-yaw opinion.
  Phones are held in the hand, and in portrait the yaw is noisy enough to read
  as "turned away", so the pointer stayed hidden. A phone with a visible face
  now owns its screen; yaw routing remains for the laptop/tablet pair.
* **Cursor and taps used the layout viewport.** Mobile Safari's visual viewport
  is shorter than `innerHeight` once the browser chrome is showing, so the
  hand cursor and synthetic clicks landed below the point the user saw. All
  pointer/tap math now uses `visualViewport` with its offsets.
* **No cursor over a transferred window.** The local dot was hidden on the
  theory that the captured window already contained the Windows pointer.
  Electron window capture does not include it, so the phone had no cursor at
  all. The dot stays visible.

Also removed a duplicate `activate()` call that made relayed pinch clicks fire
twice.

`npm run typecheck` and the receiver build are clean.

---

## 2026-12-11 — Mobile devices, reliable grabs/dictation, no laptop certificate warning

**Mobile devices.** The Setup tab now says Mobile rather than iPad, and the
receiver has a narrow-screen layout: the pairing code fits a 390px phone, the
workspace bar tightens its spacing and button sizes, and safe-area padding is
preserved. The same receiver serves iPad, phone and laptop.

**Grab.** The shell's Alt+Tab / Task View surface is a titled full-screen
window, so the grab helper was picking "Task Switching" instead of the window
behind it. Moving that overlay does nothing, which read as "the window will not
move". The candidate filter now excludes `TaskSwitcherWnd`,
`MultitaskingViewFrame` and `XamlExplorerHostIslandWindow`.

**Dictation.** A right fist at the mouth is chosen even when MediaPipe labels
both hands Left; the service scans right-labelled hands (then the pointer's
choice) for the cup. A briefly occluded face reuses the last mouth geometry for
1.2 s, so the cup is not rejected exactly while the hand covers the chin.

**First-visit warning.** Laptops now pair over a plain-HTTP receiver address on
port 8788, which serves the app directly instead of redirecting to a
self-signed HTTPS certificate. Mobile devices keep HTTPS because their cameras
need a secure context; the Setup page explains the one-time warning and offers
the local CA install link.

### Verified

* `npm run typecheck`, `npm run build` — clean.
* Gesture tests — **243 passed**.
* Server protocol tests — **22 passed**.
* `curl http://127.0.0.1:8898/r` and `https://127.0.0.1:8899/r` both 200.

---

## 2026-12-11 — Dictation owns the hand at the mouth

A fist brought to the mouth curled the thumb toward the index, so the pointer
detector called the same frames a pinch or a scroll. `detect_fist` returned
"pinching" before it measured the mouth distance, and the machine then took the
pointer path. The result was clicks and wheel gestures instead of dictation.

The mouth check now runs before the pinch/scroll short-circuit. Once a closed
hand is inside the mouth band it reports `at_mouth` regardless of what the
pointer thinks, and the service clears `pinch`/`scrolling` before the machine
sees the frame. Dictation therefore cannot be stolen by a click, a grab or a
scroll from the same pose.

### Verified

* `pytest services/gestures/tests` — **243 passed**.
* `npm run typecheck` and `npm run build` — clean.
* `packages/server/test/pairing.test.mjs` — 22 passed.

---

## 2026-12-11 — Desktop swipe bar matches the hand travel

The left-fist HUD drew its fill as `progress * 100%` of the whole track, but
the fill starts at the middle. A 50% slide therefore filled the entire right
(or left) half and looked complete while the service was still only halfway to
the 0.975 commit threshold — hence "the bar is full but I still have to push".

Each direction now uses half the track (`progress * 50%`), so the bar reaches
its end exactly when the desktop is committed.

`npm run typecheck` and the desktop build are clean.

---

## 2026-12-11 — Camera preview draws again

The landmark preview was blank because the canvas render loop had been removed
while the surrounding page survived. The status stream was healthy — the log
showed frames and hands — but nothing was painting them.

Restored the `requestAnimationFrame` loop: letterboxed camera aspect, face
outline, both hand skeletons, fingertip/palm markers and the palm-to-pointer
line/dot. It reads `statusRef`, so it always paints the newest frame.

`npm run typecheck` and the desktop build are clean.

---

## 2026-12-11 — Second screen: laptops pair through the same receiver

The connection screen now has an **iPad / Laptop** switch. iPads keep the QR
flow. A laptop opens the same receiver address in a browser and types the six
digits (or pastes the copied link, which carries the code in its fragment).
A browser receiver identifies itself as a laptop instead of "Browser".

Two receivers are supported and enforced in the server, not just hidden in the
UI: a third join is rejected with `session-full` and a plain explanation, while
a reconnect of an already-paired device still replaces its own slot. The cap
counts an offline device during the reconnect grace window, so three cannot
sneak in while one is briefly away.

Each connected device is now an explicit hand-off destination. The chosen
device is shown on Setup and on the Workspace page, and the next grabbed
window is assigned to it. WebRTC offers, ICE candidates and stream stops carry
that device id, and the server routes them to that receiver only instead of
broadcasting every stream to both screens.

### Verified

* `npm run typecheck` — clean.
* `npm run build` — clean.
* `packages/server/test/pairing.test.mjs` — **22 passed**, including second
  receiver joins, third refused, targeted offer isolation, and disconnect.

---

## 2026-12-10 (ninety-ninth pass) — Window drags can reach the top snap zone

Reported: dragging a window to the top of the screen never maximised it. Both
the mouse-style drag and the right-fist grab stopped just below the top edge.

Two independent stops caused it:

* `toScreenPoint` inset the hand position by 1.5% on every side, so the OS
  cursor could never reach y = 0. Windows 11's snap-to-maximise target sits at
  the very top edge, so the physical drag never entered the snap zone. The inset
  is now 0; ORBIT's own close/minimise buttons are still protected by
  `blocksOwnCaptionClick`.
* The fist grab moves the window with `SetWindowPos`, which bypasses the shell's
  drag machinery entirely. It also clamped the window's top to the screen top.
  When a drag reaches the top edge now, ORBIT explicitly maximises the grabbed
  window and ends the carry. A window that merely starts at the top (for example
  one restored from maximised) is not re-maximised until the drag has carried it
  at least 40 px below the top.

### Verified

* `npm run typecheck` — clean.
* `packages/desktop/test/*.test.mjs` — all passed.
* `npm run build -w @orbit/desktop` — clean.

---

## 2026-12-10 (ninety-eighth pass) — First pointer frame is dead centre, camera reuses its best size

Reported: *"the cursor starts in the bottom right and the camera takes longer
than usual to start up; before it was instant."*

Both were regressions from the plain frame-centre mapping. The first frame of a
live hand was whatever corner the hand happened to rest in, and because the
mapping is deliberately coarse (one frame width ≈ 2.6 screen widths), a hand at
the lower right mapped straight to the lower-right corner. The camera, in turn,
was opening and measuring all three sizes on every launch.

Fixes:

* **One-shot start origin.** The pointer now waits at dead centre until the
  palm is first seen in the middle of the frame (x 0.32–0.68, y 0.28–0.72).
  At that moment the palm position is captured as the origin and the first
  visible cursor frame is (0.5, 0.5). Later frames move relative to that origin,
  which is never updated again. A hand resting low or at an edge therefore
  cannot throw the cursor into a corner, and once the pointer is running it is
  not re-centred or pulled back.
* **Camera size cache.** The winning size and measured rate are written to
  `models/camera_choice.json`. The next launch opens that one size directly and
  re-measures it; if it cannot still reach 25 fps it falls back to the full
  negotiation. The first launch after this change seeds 640×480 so it does not
  pay the full negotiation either.

### Verified

* `pytest services/gestures/tests` — **242 passed**.
* `python -m py_compile services/gestures/serve.py services/gestures/orbit_gestures/tracker.py` — clean.
* `npm run typecheck` — clean.

---

## 2026-12-10 (ninety-seventh pass) — Calibration removed; frame centre is screen centre

The user asked why this had to be complicated at all: *"When the hand is in the
exact center of the screen, the cursor should be at the exact center of the
screen."*

They were right. Every auto-centre scheme so far tried to infer a "neutral"
palm position, and any bad inference moved the origin — the very thing that
made the cursor start off to one side. It is now a constant:

    pointer x = 0.5 + (palm x - 0.5) * gain
    pointer y = 0.5 + (palm y - 0.5) * gain

`FIXED_CURSOR_CENTRE` is `(0.5, 0.5)`. The middle of the camera frame is the
middle of the screen, on every laptop. There is no sampling, no saved centre,
no start-up ritual and no waiting for a "still" hand.

The desktop page's Calibrate cursor button, help dialog and radar overlay were
removed with it. The old `pointer.calibrate` request is still accepted (and
simply resets the smoother) so an older client cannot break.

### Verified

* `pytest services/gestures/tests` — **242 passed**, including a new mapping
  test (centre in → centre out, right in → right out) and a fixed-origin test.
* `npm run typecheck` — clean.
* `npm run build -w @orbit/desktop` — clean.

---

## 2026-12-10 (ninety-sixth pass) — Cursor origin cannot be learned at the edge

Reported: *"the starting position is way off to the side ... too much toward the
left. It should automatically start properly toward the centre ... for all
laptops."*

The live log showed the reason: auto-centring had learned **x=0.937** as the
neutral palm position. A hand parked at the right edge of the camera frame was
still and was accepted as "the middle". The cursor is hand position scaled
around that origin, so moving back to the middle of the frame produced a large
leftward offset. That is not a tuning problem; the origin itself was invalid.

The sampler now only accepts a hand inside the central band of the frame
(x 0.30–0.70, y 0.25–0.75). An edge-of-frame hand is ignored and the sampler is
cleared, so the first valid neutral point is a genuinely central pose. If the
hand is at the edge, the cursor stays hidden (with the existing "Calibrating
cursor…" indicator) until the hand comes back into the middle and settles.

A regression test feeds eight still frames at x=0.94 and asserts no origin is
learned.

### Verified

* `pytest services/gestures/tests` — **242 passed**.
* `python -m py_compile services/gestures/serve.py` — clean.
* `npm run typecheck` — clean.

---

## 2026-12-10 (ninety-fifth pass) — Startup no longer hangs on a silent bridge

Reported: "the app doesn't seem to be loading properly."

Two ways the first screen could sit forever were removed:

* The renderer's initial `getStatus()` / `getPrefs()` pair was awaited without a
  `catch` or `finally`. One rejected IPC call left `prefsLoaded` false, so the
  camera effect never ran and the page never explained itself. It now falls back
  to defaults, records the failure in the normal error banner, and still lets
  the camera service start.
* The Setup page showed "Code unavailable" and a malformed `http://—/r` while
  the local server was still coming up, which is indistinguishable from a broken
  app. It now shows the standard `BootOrbit` loader and "Starting the local
  ORBIT server…" until the link is online. If a welcome frame is missed after a
  reconnect, it asks for a pairing code once by itself.

This also makes a missing/starting local server visible instead of looking like
a dead pairing code.

### Verified

* `npm run typecheck` — clean.
* `npm run build` — clean.
* Full stack (`npm start` components: server + Vite + Electron) connects and
  shows the live Gestures page with `Camera on`, 640x480 @ 30 fps.
* Not yet re-tested on the iPad.

---

## 2026-12-10 (ninety-fourth pass) — Truthful camera starting, loading orbit, one-shot centring

Reported: after another app releases the webcam, "Restart camera" says running
while the preview stays dead for a while. Also asked for a proper app-wide
loading animation, and for the automatic cursor centring back without the old
rolling re-centre.

### The socket is not the camera

`GestureBridge` set `running` as soon as the local WebSocket connected. Python
binds that port before MediaPipe and DirectShow have opened the device, so the
desktop announced a running camera while `Tracker` was still failing or
negotiating. It now stays in `starting` on connect and only becomes `running` on
the first real `status` frame — which the service only sends after a frame has
been captured and processed.

The Python service also retries a busy camera **in-process** now. It no longer
exits on a camera-held error and forces the desktop to reload both models. It
keeps the socket open, backs off up to 5 s, and clears the stored error as soon
as the device opens. Non-camera failures (missing models, broken interpreter)
still fail immediately.

### The loading animation

`BootOrbit` is the app's single loading language: three counter-rotating arcs
around a breathing core. It is shown in the camera preview while starting, in
the Restart button, and in a floating pill across every page. The pill is driven
by the same `camera === 'starting'` state, so it disappears only when real frames
arrive.

### Auto-centre once, then lock

The neutral point is learned from the first eight still palm sightings **on each
launch**, then fixed for the run. The previously saved point is deliberately not
loaded at startup: a centre from another seating position made the cursor start
far off, and loading it hid the automatic centring. The explicit **Calibrate
cursor** button still starts the same sampler. Once a point is committed,
`_auto_center` is non-null and `_effective_calibration` returns it unchanged, so
the rolling-window pull back to the middle cannot recur. A regression test feeds
a new hand position after the lock and asserts the origin does not move.

### Verified

* `pytest services/gestures/tests` — **241 passed**.
* `npm run typecheck` — clean.
* `python -m py_compile services/gestures/serve.py` — clean.
* Not yet re-tested with a physical camera or the iPad.

---

## 2026-12-09 (ninety-third pass) — Rolled back to the last good build

Requested: roll the code back to when it worked, because the recent changes lost
the pointer-calibration behaviour.

The tree is back to the **pass-88** state:

* The two-hand pointer fallback is restored, exactly as it was in pass 88.
* The overlap pose gate and shared-hand filtering (pass 89) are gone.
* The camera size cache (pass 92) is gone; `camera_choice.json` was deleted.
* Calibration is untouched and still in place: the saved
  `gestures/pointer_center.json` is loaded on launch, the `calibrating` flag is
  published, and the radar ritual in `GesturesPage.tsx` is unchanged.

This is the build the user described as “working much better before” the overlap
fix. Passes 89–92 are discarded; everything up to pass 88 is kept.

### Verified

* `python services/gestures/tests/test_gesture.py` — **447 passed, 0 failed**.
* `pytest services/gestures/tests` — **239 passed**.
* `python -m py_compile serve.py orbit_gestures/tracker.py` — clean.
* `gestures/pointer_center.json` present; calibration code paths intact.

---

## 2026-12-09 (ninety-second pass) — Camera comes up from a cached size

Reported: *“Camera stopped working.”* The service was healthy; the camera was
still negotiating sizes. A cold open measures every candidate and takes **~12 s**
on this laptop. The desktop shows “starting camera” for that long, so a restart
in the middle looks like a dead camera.

The size that worked is now cached in `gestures/camera_choice.json`. On the next
start the camera opens that size directly and is ready in **~2.7 s** (measured),
instead of re-probing 640x480, 480x360 and 320x240. If the cached size fails to
open, the full negotiation still runs and the new winner is saved. A slow first
measurement is still accepted, because the frame grabber recovers a camera that
needs another half second to wake.

### Verified

* Cold start: 8.7 s; cached start: **2.7 s**, `measured=29.6fps`.
* `python services/gestures/tests/test_gesture.py` — **447 passed, 0 failed**.
* `pytest services/gestures/tests` — **239 passed**.

---

## 2026-12-09 (ninety-first pass) — Removed the two-hand pointer fallback

Reported after the overlap revert: still unstable, and gestures firing when no
gesture is being made.

The remaining source was the **two-hand fallback** added for the "both hands
labelled Left" case. It picked whichever hand was nearest the last cursor and let
it drive the right-hand pointer even though it was labelled Left. On an occluded
or resting pair that is exactly a false pointer and false clicks.

Reverted to the pass-77 rule: only a hand labelled **Right** may drive the
pointer. A Left-labelled hand is available to the left-hand gestures only; if
both detections are Left the pointer freezes rather than acting on the wrong
limb. This is quieter than the fallback, at the cost of a frozen cursor in the
rare both-labelled-Left frame.

### Verified

* `python services/gestures/tests/test_gesture.py` — **447 passed, 0 failed**.
* `pytest services/gestures/tests` — **239 passed**.
* `python -m py_compile serve.py` — clean.

---

## 2026-12-09 (ninetieth pass) — Reverted the overlap pose gate

Reported after the previous pass: *“It now detects gestures when I am not even
doing anything. The one before was better.”*

The per-hand `_left_gesture_pose` gate was too eager. It used the loose swipe
fist threshold, so an ordinary open/resting hand could be classified as “left
gesture”, and the pointer fallback then skipped it while the left path took it
over. The result was gestures firing from still hands.

Reverted the whole overlap change in `serve.py`: the helper, the fallback skip,
the shared-hand `left_conflict` path and the event filtering are gone. Pointer
and left-hand selection are back to the previous, quieter behaviour. The rest of
the recent work (grid-scaled switcher, iPad card/gain, calibration, desktop
deadband) is untouched.

### Verified

* `python services/gestures/tests/test_gesture.py` — **447 passed, 0 failed**.
* `pytest services/gestures/tests` — **239 passed**.
* `python -m py_compile serve.py` — clean.

---

## 2026-12-09 (eighty-ninth pass) — The left gesture cannot be stolen by the pointer hand

Reported: *“When my right hand was behind my left, it started bugging out. Same
problem as before emerged where it stopped detecting the gesture.”*

With one hand hidden behind the other, MediaPipe reports two detections at almost
the same place and labels both **Left**. The two-hand pointer fallback picked one
of them, and the left-hand gesture selection then skipped it because it was the
pointer — so the pinch/fist that was actually being made was never used.

Two changes in `serve.py`:

* The pointer fallback now skips any candidate that is currently shaped like a
  left-hand gesture (loose fist or three-finger pinch). A left gesture in progress
  can never be chosen as the right pointer.
* If the only available hand is both the pointer candidate and a left gesture,
  the **left gesture wins** for that frame. The right-hand `pointer.*` and
  `window.grab/release` events produced from the same hand are filtered out, so
  it can switch windows or desktops without also clicking or grabbing.

The ordinary case is unchanged: two distinct hands still follow their labels and
continuity.

### Verified

* `python services/gestures/tests/test_gesture.py` — **447 passed, 0 failed**.
* `pytest services/gestures/tests` — **239 passed**.
* `python -m py_compile serve.py` — clean.
* Not yet re-tested with the hands overlapped.

---

## 2026-12-09 (eighty-eighth pass) — Switcher sensitivity follows the grid, not the total window count

Reported: *“The shifting of the windows is more buggy now. No matter how many
windows are in each row and column, one swipe should traverse the entire length
horizontally or vertically.”*

The previous pass scaled the horizontal step by the **total** window count. With
twelve windows that made each step tiny, so a small hand movement issued several
Tabs and the highlight skated across a row and into the next one.

The step now derives from the switcher's grid shape:

* `columns = ceil(sqrt(count))`, `rows = ceil(count / columns)` — the balanced
  layout Windows uses for the thumbnail grid.
* one horizontal sweep of ~0.32 of the camera frame covers a whole row;
* one vertical sweep of ~0.28 covers a whole column of rows.

A 12-window grid is 4x3, so a single swipe crosses the row in three steps instead
of eleven, and the vertical step is sized to the three rows. The total-count
fallback still applies for the first switcher before the count arrives.

### Verified

* `python services/gestures/tests/test_gesture.py` — **447 passed, 0 failed**.
* `pytest services/gestures/tests` — **239 passed**.
* Desktop TypeScript — clean.
* Check updated: a 0.36 sweep across a 12-window grid emits the row's steps.
* Not yet re-tested on hardware.

---

## 2026-12-09 (eighty-seventh pass) — A professional carry card, a wider iPad cursor, and a switcher that scales with the window count

### Carry card

The emoji card is gone. The iPad carry prompt is now a dark glass panel with a
teal hand glyph drawn as an SVG, a `READY TO TRANSFER` kicker, the window name,
and a quiet scanning line along the bottom. Long titles wrap to three lines with
`overflow-wrap: anywhere` instead of being clipped or widening the card.

### iPad pointer

* Gain raised from 3.1/3.4 to **4.2/4.4**, so a comfortable hand sweep reaches
  every corner; the old mapping left the last part of the screen unreachable.
* Smoothing raised from 0.45 to **0.65**, cutting the felt lag by roughly a camera
  frame while the dead zone keeps a still hand still.

### Window switcher

The desktop now counts the shell's visible top-level windows when Alt+Tab opens
(`COUNT` in the pointer helper) and sends the count to the service. The service
scales its horizontal step by the total count (and the vertical step by the
usual three-column row count), keeping a full traversal inside about 0.6 of the
camera frame. Twelve windows in one row no longer need more travel than an arm
has.

### Verified

* `python services/gestures/tests/test_gesture.py` — **447 passed, 0 failed**.
* `pytest services/gestures/tests` — all pass.
* Desktop main build, receiver TypeScript and `vite build` — clean.
* New check: a 0.36-wide sweep with twelve windows emits at least four steps.
* Not yet re-tested on the iPad.

---

## 2026-12-09 (eighty-sixth pass) — A calibration ritual, a radar, and a desktop bar that stays put

### Calibrate cursor

The procedure is now explicit: gestures must be **off** while the neutral pose is
sampled. Pressing **Calibrate cursor** with gestures on does not start a sample;
it opens a dialog with the three steps and a **Turn off gestures** button. An
**ⓘ** button beside it opens the same instructions at any time.

When a sample runs, a full-page radar overlay spins a conic sweep, pings two
rings and holds a pulsing hand in the crosshair until the service has its eight
steady frames. The result is saved to `pointer_center.json` and reused on later
launches.

### Desktop slide

Stopping mid-slide used to snap the bar back to the middle: any backwards pixel
was treated as a reversal and zeroed the banked travel. A stationary hand now has
a dead band of 12% of a step — jitter keeps the progress exactly where it was,
while a deliberate reverse still resets it.

### Verified

* `python services/gestures/tests/test_gesture.py` — **446 passed, 0 failed**.
* `pytest services/gestures/tests` — **238 passed**.
* Desktop renderer TypeScript and `vite build` — clean.
* New check: a stopped hand keeps its desktop progress; a real reverse clears it.
* Not yet re-tested with a real hand.

---

## 2026-12-09 (eighty-fifth pass) — Calibrate once, save it, and say when it is happening

Requested: *“Make it happen only once when the user first opens the app and then
it stays calibrated. Something should say calibrating while it happens. Same
thing for the centre cursor button — rename it to calibrate cursor.”*

The neutral point is now stored in `pointer_center.json`:

* On the first launch with no saved centre, the service samples the palm for
  eight steady frames, saves the result, and uses it for every later frame.
* On later launches the saved centre is loaded immediately — no sampling, no
  cursor drift, no silent re-centre.
* **Calibrate cursor** clears the active centre and runs the same sampler again;
  it does not grab a single frame while the hand may still be moving.

The service publishes `calibrating` in its status stream. The Gestures page now
shows a **Calibrating cursor…** badge and changes the button to
**Calibrating…** until the sample lands. The button and the diagnostics row are
renamed from “Centre cursor” to “Calibrate cursor”.

The old `calibration.json` is deliberately ignored; it was the stale file that
made the cursor start far from the hand. `pointer_center.json` is the new
authority.

### Verified

* `python services/gestures/tests/test_gesture.py` — **442 passed, 0 failed**.
* Desktop main and renderer TypeScript — clean; renderer build clean.
* Not yet re-tested with a real hand.

---

## 2026-12-09 (eighty-fourth pass) — Stop re-centring the cursor mid-use

Reported immediately after the rolling auto-centre: *“the cursor keeps getting
moved toward the centre every few seconds. I can't even use it.”*

That was exactly what the rolling window did: every two seconds it re-took the
median of the hand positions and moved the origin, so a hand held still on a
target was pulled back toward the middle. The requirement is one good neutral
point at the start, not a continuously moving one.

The auto-centre is now one-shot again: the first eight still sightings of the
palm set the origin, then it stays fixed for the run. “Still” is checked as a
spread of 0.06 of the frame across those samples, so a hand crossing the frame
during startup cannot bake the middle of its sweep in as centre. An explicit
Calibrate still takes over for that run; a restart learns a fresh neutral point.

### Verified

* `python services/gestures/tests/test_gesture.py` — **442 passed, 0 failed**.
* `python -m py_compile serve.py` — clean.
* Not yet re-tested with a real hand.

---

## 2026-12-09 (eighty-third pass) — Tracking defaulted itself back off after a failed start

Reported: *“The camera is not starting and I can't even enable gestures. By
default it should be on.”*

The launch log had no `Starting the gesture service alongside the window` line at
all, and the service only appeared 33 seconds later when the switch was clicked.
That means the stored `gestureTrackingEnabled` was `false`. The Gestures page had
written that `false` itself: when `gestureStart()` returned `not ok` - a busy
camera, a port that had not been released yet, a transient Python start - it set
the checkbox back to off **and persisted it**. Every later launch then skipped
the camera, and pressing Enable could fail against the same transient condition
and write `false` again.

The failure path no longer changes the preference or writes it to disk. It shows
the service's message and leaves tracking enabled, so the bridge's own busy
retries can recover; the Retry camera button is still there for a manual retry.

Settings are bumped to v4 and migrate a stored `false` back to `true` once, which
is the documented default. The Python service itself is healthy - a direct
`python serve.py` opened the camera on this machine in about 12 seconds.

### Verified

* Desktop main build (`tsc`) and renderer `vite build` - clean.
* `pytest services/gestures/tests` - **237 passed**.
* A manual service start opened the camera successfully.

---

## 2026-12-09 (eighty-second pass) — The cursor calibrates itself, and the desktop slider matches the switch

Reported: *“Always automatically calibrate the cursor to my hand without me
having to manually calibrate. Right now it is way off.”* and *“the desktop
slider reaches the end, then I have to move more before it switches.”*

### Cursor

The stored `calibration.json` from an older session was still winning over the
automatic neutral point, so a hand held anywhere else mapped from the wrong
origin. A deliberate Calibrate press now wins only for the run in which it was
made; a file loaded at startup no longer overrides the automatic centre.

The neutral point is no longer a one-shot sample of the first eight frames
either. The service keeps a 240-frame rolling window (about eight seconds) of
neutral-pose palm positions and re-takes the median every two seconds. That
follows a change of chair, desk or camera angle without chasing a single reach.
Samples are only taken when the hand is not pinching, scrolling or holding a
window, and only while the palm is inside the middle 70% of the frame, so a
reach to a screen edge cannot become the new centre.

### Desktop slider

The HUD rounds the bar to twentieths, so `deskProgress = 0.975` already draws it
full, while the machine only committed at `1.0`. That is exactly the extra
movement the user had to make after the bar looked finished. The commit now
happens at **0.975**, the same frame the bar becomes full.

### Verified

* `python services/gestures/tests/test_gesture.py` — **442 passed, 0 failed**.
* `pytest services/gestures/tests` — **237 passed**.
* `python -m py_compile serve.py orbit_gestures/machine.py` — clean.
* Not yet re-tested with a real hand.

---

## 2026-12-08 (eighty-first pass) — A third "hand" on the taskbar, and a left gesture the right hand could cancel

Reported: *“After I tried pinching and dragging on the taskbar, everything just
broke. None of the gestures worked.”*

The live log after the taskbar drag contains both failure modes:

```
hand pick: chose 2 of 3 by fallback (two hands, no right label)
  ([0] Right score=0.95 ... [1] Left score=0.99 ... [2] Left score=0.61 ...)
Pointer press. {"x":1042,"y":816}
```

and, while the left-hand switcher was open:

```
left three-finger pinch off (hand=None hand lost)
ipc: Window switcher closed. {"reason":"gesture reset"}
```

Two fixes:

* The two-hand fallback accepted a **third, low-confidence detection** (score
  0.61) just because it was farthest from the left hand. It is now required to
  score at least 0.75. A shadow hand can no longer move the pointer onto the
  taskbar and press there.
* `tracking_ok` required the **right** hand even while a left-hand gesture owned
  the frame. When the right hand left the picture, `gesture.reset` fired and ipc
  closed the shell's Alt+Tab under the user's hand. A left-hand switcher or
  desktop slide now keeps tracking alive by itself and a reset cannot cancel it;
  its own missing-hand grace ends it.

### Taskbar drags

A press that starts outside the display's work area - the taskbar - is now a
**click-only** press: the system pointer stays on the button until release even
if the hand moves. Taskbar buttons are not window drag targets; handing the mouse
to the shell for a drag lets a jump list/task view own the capture and swallow
the gestures that follow.

### Verified

* `python services/gestures/tests/test_gesture.py` — **442 passed, 0 failed**.
* `pytest services/gestures/tests` — **237 passed**.
* New check: the left switcher stays open while the right hand is out of frame.
* Desktop main build and node tests pass. Not yet tested on hardware.

---

## 2026-12-08 (eightieth pass) — Two hands, a held switcher, the taskbar, and what a release means

Reported in one batch: everything gets worse when both hands are in frame, the
window switcher still closes after two windows, desktop switching feels less
responsive, clicks work everywhere except the taskbar, a window is sent just by
looking at the iPad, and after a transfer the real window is parked in a corner
while the iPad's cursor no longer maps onto it.

### Both hands in frame

The log showed MediaPipe labelling both hands **Left** while two were visible:

```
hand pick: chose None of 2 by no preferred label
  ([0] Left score=1.00 at=0.59,0.49 [1] Left score=0.89 at=0.70,0.51)
```

`choose_hand` deliberately refuses a Left hand for the Right pointer (the fix
from pass 77). With *both* hands carrying the wrong label that meant no pointer
at all, and every right-hand gesture disappeared while the left hand was still
in view. The service now has a two-hand fallback after that refusal: pick the
hand farthest from `_left_anchor_last` as the pointer (or, with no left history,
the one nearest the last cursor). The left-hand gesture selection already skips
the pointer index, so the two roles stay apart.

### The switcher still closed after two windows

The live log showed the pinch latch dropping on a single missing frame mid-slide
(`hand=None`) and the machine committing 120 ms later. The latch now keeps a
missing hand for **450 ms** and the machine waits **260 ms** after a visible
release before committing. A real open hand still ends it; a dropped frame does
not.

### The taskbar ignored clicks

`SystemPointer.press` sent `M x y` and `D` in the same message turn. Ordinary
windows accepted that, but the taskbar only opens after it has seen the pointer
hover over the button. The press now waits **24 ms** after the move before
sending the mouse-down, the same hover that `C` (one-shot click) has always had.

### A window is sent on a real release, not on looking

The laptop's `window.release` fired when the hand left the grab band during a
turn, and that was enough to hand the window over. A release while looking at
the iPad now ends only the *physical* drag: the carry stays alive, the renderer
is not told to clear it, and the transfer waits for the iPad camera's own
`fist -> open` report. Pushing the window past a screen edge no longer sends it
either; the window is clamped on screen until the release.

While the fist is held and the user looks at the iPad, the carry card now sits
above the workspace (it used to appear only on the idle screen), pulses, and
says **Fist held — open your hand while looking here to send it**.

### The transferred window is put back to full screen

A maximised window is restored by the helper so it can be dragged; a normal one
is left wherever the hand stopped. The iPad then mapped its pointer onto that
corner rect, which is why cursor control felt broken. On hand-off the real
window is now maximised by handle (`MAX <hwnd>`) before the panel starts, so the
remote mapping covers the whole display. The window is deliberately **not**
minimised: a minimised window has no capturable surface and no rectangle to aim
at, so the iPad would lose both the picture and the pointer.

### Verified

* `python services/gestures/tests/test_gesture.py` — **440 passed, 0 failed**.
* `pytest services/gestures/tests` — **236 passed**.
* Desktop `tsc -p tsconfig.main.json --noEmit` — clean; main build and
  `node --test packages/desktop/test/*.mjs` — all pass.
* Receiver `tsc` and `vite build` — clean.
* Not yet re-tested with a real hand or the iPad.

---

## 2026-12-07 (seventy-ninth pass) — The window switcher only survived two windows

Reported: *“Switching windows with three finger pinch on left hand doesn't work
properly. Seems to have the same problem that clicking and dragging had. The
maximum the command holds for is two windows then it automatically releases.”*

The live log shows the pinch latch letting go while the hand was still travelling:

```
left three-finger pinch on  (index=0.30 middle=0.28 outer=0.00 dist=1.30)
window.cycle.start forward
window.cycle.step forward horizontal
left three-finger pinch off (index=0.51 middle=1.04 outer=0.00 dist=0.64)
window.cycle.end
```

Two hold gates were calibrated for a hand that had stopped moving:

* `pinch_off = 0.78` — the fingers only have to loosen slightly while sliding,
  and live readings sat at index 0.51-0.94 / middle 0.89-1.04.
* `front_off = 0.90` face widths — bringing the hand closer while sweeping it
  across read 0.25-0.66 and closed the switcher again.

The hold is now deliberately looser than the entry: `pinch_off = 1.10` (an open
hand measures 1.55 / 1.73 on the fixture, so a real release still commits) and
the face distance no longer closes an open switcher at all. The release debounce
went from 180 ms to 280 ms, so a wobble in the pose cannot end the gesture.

### Verified

* `python services/gestures/tests/test_gesture.py` — **440 passed, 0 failed**.
* `pytest services/gestures/tests` — **236 passed**.
* New checks: a loosened pinch (index ~1.01, middle ~1.05) and a hand at 0.35
  face widths keep the switcher open; a fully open hand still releases it and
  stays released. Not yet re-tested with a real hand.

---

## 2026-12-07 (seventy-eighth pass) — A held pinch is a drag, and the iPad keeps the real pointer

Reported in one batch: the Gestures page blurb was broken across lines, a
pinch-drag stopped after a moment, the iPad hand-off was unreliable, and the
blue hand dot doubled the real pointer over a transferred window.

### A held pinch can no longer turn into a click

The pointer log was full of presses that ended by themselves:

```
Pointer press.  ...
Click committed while the hand held still. {"held_ms":192}
```

That auto-commit exists so a tap does not stay pressed forever, but it ran even
while `frame.pinch` was still true. A drag that started slower than ~170 ms was
released by the machine before the hand moved, and the movement that followed
was only a cursor move. It now commits **only after the pinch has ended**; the
gesture service's own `pointer.release` is the real end of a press.

### One rectangle per window, not one per pointer frame

`client.on('remotePointer')` asked the PowerShell helper for the window bounds on
**every** frame. At 24 Hz that is 24 process round trips a second, so the iPad's
cursor visibly trailed the hand. Bounds are now cached per panel for 400 ms and
re-read on a press or release, plus whenever the panel is registered, returned or
closed.

### A successful hand-off no longer reports itself as dropped

The live log showed the transfer completing and then, four seconds later:

```
Window handed to the iPad. {"via":"tablet-fist","hwnd":"265720"}
...
Released a carried window with no iPad connected. {}
```

The late release was the same fist arriving again from the laptop camera. It no
longer re-arms a carry (`window.grab` is ignored while one is held), and it no
longer paints the grey "dropped" indicator over the green "sent" one. A release
that finds no carry is just cleanup.

### The blue dot goes away over a transferred window

A real window already contains the real Windows pointer in its streamed pixels.
The receiver now hides `.hand-cursor` while `remoteWindow` is set, and keeps it
for ORBIT's own UI and the idle screen where there is no pointer to follow.

### Gestures copy

The Gestures page sentence was capped at 62ch next to the action buttons and
wrapped into a ragged three-line block. It is now one short line and the cap is
gone.

### Verified

* `tsc -p tsconfig.main.json --noEmit` and the receiver's `tsc` — clean.
* `vite build` for both the desktop renderer and the receiver — clean.
* `node --test packages/desktop/test/*.mjs` — all pass.
* Not yet re-tested with a real hand; the drag fix is the one to watch.

---

## 2026-12-06 (seventy-seventh pass) — The left hand was being used as the right hand

Reported: *"Left hand grab should move between desktops but it grabs windows,
which is the right hand fist's job. Scrolling is not smooth like before."*

The live log names the cause:

```
hand pick: chose 0 of 2 ... ([0] Left score=1.00 ... [1] Left score=0.50 ...)
```

The pointer was bound to a **Left**-labelled hand. `choose_hand` has a "kept"
fallback for the hand that was already the cursor when its label is missing (a
phone in the hand makes MediaPipe omit it), but it did not exclude a hand that is
explicitly labelled **Left**. Once that happened:

* the right-hand fist/scroll/click logic ran on the **left** hand, so the left
  fist grabbed windows and the right-hand scroll no longer reached the machine;
* the left-hand gestures were skipped because `left_index != hand_index` treats
  the pointer hand as already spoken for.

That is one root cause for all three reports.

### Fix

The "kept" fallback now skips any hand whose label is the **other** hand:
`Left` is never kept for a Right pointer, and `Right` is never kept for a Left
gesture. It still keeps a hand whose label is empty/unknown, which is what the
phone case actually produces. Explicitly labelled hands stay with their own side.

### Verified

* `pytest services/gestures/tests` — **235 passed**.
* `python services/gestures/tests/test_gesture.py` — **433 passed, 0 failed**.
* New check: a Left-labelled hand near the last cursor no longer inherits the
  right-hand pointer; an empty label still does.

Scrolling is part of the same fix - the right hand now owns the pointer that the
wheel reads. If it still feels unsmooth after this, the next thing to inspect is
the scroll accumulator's `scroll_step`, not the hand selection.

---

## 2026-12-06 (seventy-sixth pass) — Left-hand gestures were collateral damage

Reported after the balled-fist pass: *"New bugs have come up. Now the left hand
gestures are broken up as well."*

Two of the balled-fist changes were global when they needed to be local:

1. **The per-finger 2D/3D curl maximum was in `_closure_curls`**, which is used by
   every gesture. Raising a finger's measured curl can only make a hand look more
   closed, so it also fed `left_fist_closed` and the pinch veto. A partly closed
   left hand then crossed the swipe gate, and the left pinch was vetoed or
   allowed on alternating frames - the desktop switch and the window switcher
   chattered. Reverted to the original rule (3D when all four are measurable,
   otherwise 2D).
2. **`FIST_STRICT_CURL` had been lowered 0.80 -> 0.70** for the relaxed grab.
   That value is only supposed to shape the *strict* shared gate, but lowering it
   let a loose left hand count as a fist. Restored to **0.80**. The right-hand
   grab reads the lenient gate, so it is unaffected.

The balled-fist fix stays: `balled_fist()` (tip-to-wrist reach plus a
thumb-distance band) is only consulted by the right-hand grab path and by the
pointer's click suppression, never by the left-hand gestures.

### Verified

* `pytest services/gestures/tests` — **235 passed**.
* `python services/gestures/tests/test_gesture.py` — **432 passed, 0 failed**.
* The balled-fist tests still pass with the per-finger maximum removed, because
  the reach fallback is what catches the occlusion.

Not verified with a real hand after the change. The next session should show
left-hand `closed`/`open` lines only for deliberate swipes again, with no
chatter in the switcher.

---

## 2026-12-06 (seventy-fifth pass) — A fully balled fist is a fist again

Reported: *"When I fully curl my fist into a ball it doesn't work. When there is a
slight gap and a very loose fist it works. Pure balled fist should work."*

This is the occlusion case. A tight fist puts every fingertip behind the palm,
and either landmark estimator can then place a hidden tip where an extended one
would be. The curl ratio then reads the balled hand as **open**, while a loose
fist keeps its tips visible and measures 0.3-0.7. That is why raising the gate to
0.30 fixed the loose fist and a *tighter* one still failed.

Two changes:

1. **Per-finger maximum of the 2D and 3D curls.** `_closure_curls` used the 3D
   reading only when all four fingers were measurable, otherwise the 2D one. They
   can now disagree finger by finger and the more closed reading wins. Both stay
   low on a genuinely open hand, so this cannot invent a fist.
2. **A reach fallback for the grab path.** New `balled_fist()` measures each tip
   against the wrist in palm lengths: folded tips sit at 0.8-1.0, extended ones at
   1.6-1.9. It is accepted only when every tip is within **1.30**, and the
   thumb-to-index distance is between **0.30 and 1.0**: below 0.30 is a deliberate
   pinch (the click), above 1.0 is an open hand with the thumb out.

Crucially, the fallback is used only by the **grab** gate
(`curl_threshold < FIST_CURL_THRESHOLD`) and by the pointer's click suppression
when it is given the same lenient gate. The shared strict gate that keeps a
resting hand from acting is unchanged, so the existing "the shared gate rejects a
relaxed fist" test still passes.

### Verified

* `pytest services/gestures/tests` — **235 passed**. New tests:
  * a balled fist whose curl readings are forced to 0 is still a grab, and still
    suppresses the click;
  * an open hand is not a balled fist;
  * the two-finger click fixture is not a balled fist.
* `python services/gestures/tests/test_gesture.py` — **432 passed, 0 failed**.
* `serve.py` imports cleanly.

Not verified with a real hand after the change. The next session is the
confirmation: a pure balled fist should now hold the grab, and the log should show
`window.grab` without needing a looser grip.

---

## 2026-12-06 (seventy-fourth pass) — A moving fist was read as a pinch, so the drag kept ending

Reported: *"It doesn't work when I grab it. Only as I release the fist it moves
briefly and when I completely open it stops."*

The log shows the grab firing repeatedly, each time at a new window position,
with `pinch, not scroll` lines in between. Moving a fist brings the thumb next to
the curled index, so `detect_pointer` reports a pinch for some frames.

`detect_fist` short-circuits on `pinching` and answers `curled=False`. The service
passed `pointer.pinch` straight in even while a grab was held, so the machine saw
"the fist opened" on those frames, the 300 ms release grace expired, and
`window.release` ended the drag. The next frame after the release moved the
window once because the pointer resumed - the brief movement the user describes -
and opening the hand fully then ended the carry.

`detect_fist` is now told `pinching=False` (and `scrolling=False`) whenever
`machine.grab_active` is true. A held grab owns the hand; a pose it already
decided cannot cancel it. This is the same rule the pointer path already used for
clicks, applied one layer earlier where the fist is classified.

### Verified

* `pytest services/gestures/tests` - **232 passed**. New
  `test_a_pinch_misread_does_not_end_a_held_grab`: a grab starts on a clean
  frame, then every later frame reports `pinch`, and the machine stays grabbed
  with no `window.release`.
* `python services/gestures/tests/test_gesture.py` - **432 passed, 0 failed**.

Not verified with a real hand after the change. The next drag is the confirmat-
ion: the service log should show one `window.grab` and no repeated grabs while
the fist is held.

---

## 2026-12-06 (seventy-third pass) — Window drag too sensitive, outline lagging

Reported: *"Moving window is way too sensitive. Even the outline around the
window doesn't keep up."*

### Sensitivity

`WINDOW_DRAG_GAIN` had been raised to 2.25 to match the faster pointer. That is
the wrong target: the window is what the user is watching, so a gain equal to the
cursor's makes the window overshoot what the hand appears to do. Lowered
2.25 -> **1.25**. A comfortable 30% hand sweep now moves the window about 38% of
the screen - enough to place it anywhere without a second grab, while small
corrections stay small.

### The outline

The carry ring was repositioned at **20 Hz** (`overlayAt` throttled to 50 ms)
while the window itself is drawn at 60 Hz from the interpolated segment. In a
fast drag that leaves the ring up to 50 ms behind the window it is supposed to
outline, which is exactly what "doesn't keep up" describes.

The throttle is gone: the overlay is placed on every tick whose rounded position
changed, using the same `ix`/`iy` as the window. No extra work is done when the
hand is still, because a still hand sends nothing.

### Verified

* `tsc -p packages/desktop/tsconfig.main.json --noEmit` - clean.
* `node --test packages/desktop/test/*.mjs` - 3 files pass, including
  `drag-segment` and `click-hold`.
* `npm run build:main -w @orbit/desktop` - rebuilt `dist`.

Not verified with a real hand after the change; the next grab is the confirmation.

---

## 2026-12-06 (seventy-second pass) — "cam aint working": the open path returned a dead handle

Reported after restarting to test the grab/peace fixes: *"cam aint working."*

The device was not the problem. A single open read **30/30** frames on the same
machine. The failing session log says the service opened at `measured=16.3fps`
and then got no frames at all:

```
camera open ... measured=16.3fps
no camera frames for 6s (device=0.0fps, read failures=402)
camera stalled; reopened the device
no camera frames for 13s (device=0.0fps, read failures=813)
```

The cause was `_open_best_camera`. It kept each size's candidate handle alive
while opening the next one to compare rates. Windows gives a webcam to one handle
at a time, so the earlier handle went dead - and that was the one returned as
`best`. Reproduced directly: the current function returned `measured=11.2fps` and
that handle then read **0/60** frames, while `_open_camera` once read **30/30**.

The open path now:

1. probes each candidate size and releases it immediately (0.35 s for the driver
   to drop the handle),
2. remembers the best size and rate,
3. opens that size **once**, as the only handle, after every probe is closed,
4. gives the fresh handle 0.2 s and measures it again; if the first read fails it
   retries four times instead of declaring a live device dead.

Verified on the real device: the returned handle read **60/60** frames, and the
full `Tracker` (models + grabber) read **20/20** frames at `device_fps 16.5`. The
camera is currently delivering ~16.5 fps at every size (long exposure in this
light), which is the device, not the open path; gestures still run, just at half
the 30 fps rate.

### Verified

* `pytest services/gestures/tests` — **231 passed**. New
  `test_camera_open.py` uses fake handles to pin the contract: no two handles are
  ever open at once, every probe is released, and the returned handle is the
  final fresh open of the winning size.
* `python services/gestures/tests/test_gesture.py` — **432 passed, 0 failed**.
* Real camera: 60/60 reads on the returned handle; 20/20 through `Tracker`.

### Not verified

* The Electron app has not been relaunched since the fix. The next `npm start`
  should log `camera open ... measured=...` followed by live frames instead of
  `no camera frames`.

---

## 2026-12-06 (seventy-first pass) — Corrections from the next live session: peace sign and grab

Reported immediately after the seventieth pass: *"Peace sign doesn't work,
grabbing windows does not work. Fix both."* The new log answered both questions,
and corrected one of the previous assumptions.

### The peace sign: per-hand sign was right after all

Every frame while the user held the V sign:

```
peace sign refused: back of the hand (palm=-0.89), tilt=1 deg ... hand=Left
```

A palm-forward **left** hand reads negative. The seventieth pass had seen a
`+0.99` reading on the same hand (the back of it) and concluded the label should
not flip the sign; that was the wrong inference. The handedness flip is restored:
Right uses `palm_dot`, Left uses `-palm_dot`. A palm-forward left hand now reads
`+0.89` at the gate and is accepted. The `tests/test_peace_pose.py` sweep is back
to its original per-hand model, with the live value recorded in the docstring.

### Grabbing: the curl gate was above the hand's own range

The session had **eight** grab attempts and logged the curls of every one:

```
[0.54 0.58 0.52 0.29]   [0.38 0.32 0.34 0.13]   [0.40 0.47 0.32 0.08]
[0.49 0.52 0.40 0.20]   [0.53 0.65 0.50 0.44]   [0.51 0.60 0.56 0.29]
[0.69 0.72 0.60 0.46]   [0.68 0.61 0.52 0.38]
```

The entry gate was `GRAB_CURL_THRESHOLD = 0.52`, so half of those were refused
before the 500 ms hold could even start. Worse, the pointer's click test uses the
same gate, so the refused frames fell through to the thumb-index distance and
emitted `pointer.press` instead — the log is full of clicks while the user was
trying to grab.

Changes:

* `GRAB_CURL_THRESHOLD` 0.52 -> **0.30**, `GRAB_HOLD_CURL` 0.45 -> **0.22**.
* `FIST_STRONG_CURL` 0.70 -> **0.30** for the lenient grab gate. The fallback also
  accepts a curled index (`>= 0.20`), which is how the `[0.40 0.47 0.32 0.08]`
  pose passes while a two-finger click (`index 0.00, pinky 0.02`) still does not.
* The shared, strict gate used for a resting hand and the left-hand fist keeps its
  own high bar (`FIST_STRICT_CURL = 0.70`). Without that split, a natural pinch
  (`ring 0.60, pinky 0.45`) became a "fist" and stopped clicking.

The tests now replay all eight live grab poses through `fist_pose`, and the
natural pinch fixture still refuses the grab and still presses.

### Verified

* `python services/gestures/tests/test_gesture.py` — **432 passed, 0 failed**.
* `pytest services/gestures/tests` — **229 passed**. New tests replay all eight
  live grab poses, and one drives the exact log pose through a real
  `MouthGestureMachine` until `window.grab` is emitted.
* Service start: listening, camera open, no traceback.

### Not verified

* The app was not run again with a hand in frame before this entry was written.
  The two paths are now pinned to the exact live poses that failed, but the next
  session is the confirmation: the log should show `peace hold` progressing to
  `gestures OFF/ON` and a `window.grab` line instead of `Pointer press` while a
  fist is held out.

---

## 2026-12-06 (seventieth pass) — "None of the gestures work", and putting the pointer back in its sweet spot

Reported: *"None of the gestures work, the mouse sensitivity is not in its sweet
spot I think I messed it up. All the gestures don't function properly."*

Three separate faults were found, each with live evidence, plus a sensitivity
value that had been tuned past the useful range.

### 1. A relaxed fist was being read as a pinch, so grabs clicked first

The session log has the exact pose:

```
pinch, not scroll: index=0.46 middle=0.20 gap=-0.25 curls=[0.61 0.81 0.75 0.52]
```

That is a fist: middle 0.81, ring 0.75, pinky partly hidden at 0.52. `fist_pose`
requires the ring or pinky to clear `FIST_STRONG_CURL`, which was **0.80**, so
the 0.75 ring failed and the hand was considered "not a fist". `detect_pointer`
then fell through to the thumb-index distance (a fist rests its thumb beside the
curled index) and emitted `pointer.press` while the user was trying to grab.

The bar is now **0.70**, and the tolerant branch asks for more evidence: the
other outer finger must be at least 0.30 curled *or* the index must be curled
too. That accepts the live fist above but still refuses a two-finger click
(`index=0.00 middle=0.67 ring=0.77 pinky=0.02`), which the old "one strong
finger" rule would have called a fist.

### 2. The intent gate was blocking the gestures it was meant to enable

The palm-facing gate (`palm_camera_dot > 0.40`) is a reasonable test for a hand
moving the cursor. It is the wrong test for a closed hand: a fist held out to
grab, and a cupped hand at the mouth, hold the palm edge-on or facing away. The
gate suppressed `in_front` and `at_mouth` along with the pointer, so the grab
and dictation could only fire if the user happened to keep the palm facing the
camera while making a fist.

The pointer is still frozen outside the zone, but a hand `detect_fist` reports
as `curled` now keeps its gesture position. The cursor side of the gate is
unchanged.

### 3. The left-hand peace sign was refused as "back of the hand"

The log is unambiguous:

```
peace sign refused: back of the hand (palm=+0.99), tilt=2 deg ... hand=Left
```

The tracker mirrors every frame before inference, so both hands arrive in the
same chirality and a palm held towards the camera reads **positive** for either
one. `peace_orientation` nevertheless negated the reading for a Left label,
which turned a +0.99 palm into a -0.99 "back of the hand". The label still
identifies the hand, but it no longer changes the sign. The live numbers now
pass the palm gate.

### Sensitivity: 0.60 -> 0.75, and a knob that does not need an edit

`POINTER_GAIN` at 1.0 was too fast to aim; 0.60 was the over-correction, and the
cursor needed a large sweep to cross the screen. **0.75** sits between them (an
effective 2.6x against 2.1x and 3.5x). It can be changed at launch without
touching source:

```
set ORBIT_POINTER_GAIN=0.9
npm start
```

`WINDOW_DRAG_GAIN` moved 1.8 -> 2.25 so a dragged window keeps up with the
faster pointer instead of lagging behind it.

### Verified

* `python services/gestures/tests/test_gesture.py` — **432 passed, 0 failed**.
* `pytest services/gestures/tests` — **226 passed**. New
  `test_fist_pinch_conflict.py` pins the two live log poses: the relaxed fist is
  a fist, the pinch/V are not, and a palm-forward left V is accepted. The peace
  pose tests now mirror the world landmarks first, because that is what the
  tracker feeds the model.
* The calibration assertion now derives its expected cursor position from the
  gain constants instead of hard-coding the old 0.60 value.

### Not verified

* No hardware run after these changes. The grab/dictation path and the peace
  sign need one session with the hand in frame; the service log will say whether
  `fist_pose` and the intent gate agree with the real pose.
* `WINDOW_DRAG_GAIN` is a judgement scaled from the pointer change, not measured
  on a dragged window this pass.

---

## 2026-11-18 (sixty-ninth pass) — One held object, reported as two hands

Reported: *"It doesn't work when I have something on my hand. It gets confused."*

The log from that session says it plainly, thirty times in four minutes:

```
hand pick: chose None of 2 ([0] Left score=1.00 at=0.03,0.62 [1] Left score=1.00 at=0.03,0.64)
hand pick: chose None of 2 ([0] Left score=1.00 at=0.02,0.62 [1] Left score=0.99 at=0.03,0.63)
```

Two detections **two hundredths of a frame apart** — one object, counted twice — and neither
carries the `Right` label, so `choose_hand` returned `None` and the service reported no hand.
Cursor frozen. That is the whole symptom.

The previous pass raised the slot count for exactly this, and it was not enough: the extra
slot does not help when the object is detected twice *and* the label on both halves is wrong.
Three changes, one for each way that hurts.

### 1. Identical detections are merged (`dedupe_hands`)

Anything within `SAME_HAND_DISTANCE` (0.06 of the frame, the same value the two-hand overlap
check already used) is one object, and the higher-scoring detection survives. This happens
before any label is read, so one hand in the frame reads as one hand again - and a held
object's duplicate can no longer occupy a slot the real hand needs at the label stage.

### 2. A label is not a reason to drop the hand that is already driving (`kept`)

`choose_hand` used to answer "no preferred label" with `None`. But what a held object actually
confuses is the *classifier*, and the hand itself has not moved:

* if a hand carries the expected label, it is chosen as before (continuity, then score);
* if **no** hand does, the hand that was already the cursor keeps it, provided it is within
  half a hand's frame travel of where the cursor anchor was last frame;
* with no history at all the rule cannot fire - a lone left hand still never starts moving
  the pointer, which was the original requirement.

The log line says which rule decided (`by kept`, `by continuity`, `by score`), so "the pointer
follows the wrong thing" and "nothing was detected" stay distinguishable.

### 3. Four slots instead of three

A held object can spend two slots on itself, so the count goes up again. Empty slots cost
nothing: the landmarker only does work for hands it actually found. Measured after the change
on the running service: `fps 31.0 camera 27.7` - unchanged, the camera is still the limit.

### Verified

* `tests/test_gesture.py` — **432 checks, 0 failed**. New
  `test_a_held_object_is_not_two_hands`, built from the log values above: the duplicate pair
  merges to one, the more confident of a pair survives, a hand that was the cursor keeps it
  with the `kept` reason, a hand far from the last cursor cannot inherit it, and a lone left
  hand with no history still moves nothing.
* `pytest services/gestures/tests` — **210 passed**; `pyflakes` clean.
* Service restarted and running: `fps 31.0 frames=1821 camera=27.7`.

### Not verified

* The user's hand has not been in frame since the restart, so the fix is proven on the log
  values that failed rather than on the pose that failed.
* If the detector returns the *cursor hand* not at all - rather than returning it with the
  wrong label - no downstream choice can invent it, and the cursor will still stop. The log
  distinguishes the two: `chose None of N by no preferred label` with the anchors listed means
  the hand was never detected, and the answer then is a detection-side change, not this one.

## 2026-11-18 (sixty-eighth pass) — The phone was detected as two hands

Reported: *"I tried holding a phone on my left hand and move my right hand to move the
mouse pointer. But it didn't work. Only when I put down my phone, the mouse pointer moves."*

The user's own log has the answer, twice, within a minute of the phone being picked up:

```
hand pick: chose None of 2 ([0] Left score=0.89 at=0.64,0.61 [1] Left score=0.59 at=0.64,0.61)
hand pick: chose 1 of 2 ([0] Right score=0.63 at=0.65,0.65 [1] Right score=1.00 at=0.45,0.85)
```

Two things were happening at once.

**The phone consumed both detection slots.** The landmarker was asked for two hands. A
phone is a large flat rectangle and the palm detector found it *twice* — the two entries
sit at 0.64,0.61 and 0.65,0.61, the same object — so both slots were spent on the phone and
the real right hand was never landmarked at all. Both phone detections were labelled
`Left`, `pick_hand_index` requires `Right`, so it returned `None` and the service reported
no hand: cursor frozen. Put the phone down, one real hand, labelled `Right`, cursor works.
That is the report exactly.

**And when two detections both claim `Right`, the first one won.** Which hand that was
depended on MediaPipe's ordering, not on which hand the user was moving, so the cursor
could sit on the phone.

### The fixes

1. **`num_hands` 2 -> 3.** A third slot costs one extra landmarker pass and is empty in
   normal use; with the phone taking two, the real hand now still gets one. Measured after
   the change on this machine: `fps 30.0 camera 29.0` - the camera is still the limit, so
   the extra slot is free.
2. **`choose_hand`** now decides between candidates that carry the same label, on evidence
   instead of order: the hand that *continues* the one already being tracked (its anchor is
   within `max_jump` = 0.25 of the frame of the last cursor anchor), else the highest
   handedness score. `pick_hand_index` keeps its old signature and behaviour for anything
   that only has labels.
3. The left hand gets the same rule; two detections labelled `Left` used to make the
   left-hand gestures jump between two objects.
4. **The choice is logged**, once a second, and only when it is ambiguous - more than one
   hand in frame and either a duplicate label or nothing chosen:

```
[orbit-gestures] hand pick: chose 0 of 2 by continuity ([0] Right score=0.66 at=0.73,0.79 ...)
```

Without the `by` and the anchors there is no way to tell "the wrong hand was chosen" from
"no hand was detected", which are two different bugs with two different fixes.

### Verified

* Live, on the running service, with the user's hands in frame: the pick line appears with
  `by continuity`, and the frame rate is unchanged (`fps 30.0 camera 29.0`).
* `tests/test_gesture.py` — **426 checks, 0 failed**. New
  `test_a_phone_does_not_steal_the_cursor_hand`: two hands labelled `Right` with the phone
  static, continuity keeps the tracked hand, a stale anchor falls back to the score, a
  single `Left` still drives nothing, and the reported rule matches the decision.
* `pytest services/gestures/tests` — **209 passed**; `pyflakes` clean.

### Not verified

* Whether three slots are enough for *this* phone. If the detector spends all three on it,
  the cursor will still stop - the log now says `chose None of 3` in that case, which is the
  signal to either raise the slot count again or reject candidates by geometry.
* The user's hand has not been seen since the restart, so "the phone no longer steals the
  cursor" is inferred from the two log frames above plus the unit tests, not observed.

## 2026-11-18 (sixty-seventh pass) — A row the hand can actually reach

Reported: *"When you use Alt+Tab and you have five windows open it splits into rows.
I tried the three-finger gesture with my left hand with two rows and it only moved
across the first row left and right. It did not move up and down."*

The arrows were already being sent, and the shell does honour them — verified again on
this machine before touching anything:

```
PASS  the switcher picks some window  (OSPROBE5)
PASS  the down arrow moves the highlight  (down=Room_OS - File Explorer)
PASS  the up arrow moves the highlight    (up=free-pi - Room_OS)
PASS  the right arrow moves the highlight (right=Room_OS - File Explorer)
4 passed, 0 failed
```

What was wrong was the *hand* side: which axis a frame belongs to.

### The axis was re-chosen every frame, and drift won

```
if abs(travel_y) > abs(travel_x):   vertical
else:                               horizontal
```

A hand moving down the frame rotates the palm slightly as the arm drops, so the
sideways drift is often as large as the downward travel. On those frames the comparison
picked the horizontal branch and a Tab went out — the highlight walked **along** the row
while the hand moved down it. With the drift alternating around the travel, the vertical
movement was never spent on a row at all.

Now the axis is **locked for the gesture**. Once it is stepping, it keeps that axis
until the hand is clearly moving the other way *now*:

* a turn is judged from this frame's movement, not from accumulated travel — travel
  keeps growing on the axis that is not being stepped, so a bounded drift would
  otherwise be read as a turn half a second later;
* the other axis must dominate by `switch_axis_lock = 1.75` before it takes over;
* a frame that moved further than a hand can (`switch_max_jumps`) cannot decide the
  axis at all;
* when the axis does change, the travel banked on the axis being left is dropped, so
  taking a corner does not spend it as one extra Tab.

### A row is a shorter reach than a column

`switch_step_vertical = 0.13` against `switch_step = 0.16`. The grid is short — two or
three rows — so a row is a small movement, and asking for a full sideways step
vertically meant the hand had to travel further down than the gesture felt like it
should.

### The log says which key was asked for

```
[orbit-gestures] window.cycle.step forward vertical
```

A step down a row and a step along one are indistinguishable from the outside, and
"the switcher never sent Up" and "the shell ignored Up" look identical without this.

### Verified

* `python tests/test_gesture.py` — **420 checks, 0 failed**. New:
  `test_a_downward_pinch_with_sideways_drift_still_steps_down` (24 frames of
  0.020 down and 0.012 sideways: every step is `vertical`) and
  `test_the_pinch_can_turn_a_corner_without_losing_a_step` (along the row, then down,
  exactly one step each, and `switch_step_vertical < switch_step`).
* `pytest services/gestures/tests` — **208 passed**.
* `tools/switcher-probe.py` — 4/4 against the real shell switcher.
* `pipeline_smoke` — 9/9; `pyflakes` clean.

### Not verified

* **No hardware run.** No hand in frame and the app is closed. The service side is
  proven by fixtures and the shell side by the probe, but the two have not been
  exercised together with a real hand since the axis lock went in.
* The shell's grid is short in the last column: with five windows (3 above, 2 below)
  there is no window under the third one, so Down there moves nothing. That is the
  shell's layout, not this code — from that corner the highlight has to step left
  first. Untested here; the probe only checks that the arrows work at all.

## 2026-11-18 (sixty-seventh pass) — The second row of the switcher, and a click that lets go

Reported: *"With five windows open Alt+Tab splits into two rows ... the three finger pinch
works for the first row, I can scroll left and right, but it doesn't work on the rows below
it. I should be able to move up and down as well. Also, when I use the pinch to click,
sometimes it just momentarily freezes."*

### 1. The switcher only had one axis

`_update_window_switch` had a single anchor — `_switch_anchor_x` — and every step was
`window.cycle.step` with a forward/backward direction, which the desktop turned into
Tab/Shift+Tab. The shell draws Alt+Tab as a *grid* once five or more windows are open, and
Tab never leaves the row it started on, so the lower rows were unreachable by construction.

Before changing anything, the question was whether the shell can even do it. New
`tools/switcher-probe.py` answers it against the real switcher, not against documentation:
five titled windows, a real Alt hold, then an arrow, and the activated window read back.

```
PASS  the switcher picks some window  (OSPROBE1)
PASS  the down arrow moves the highlight  (down=OSPROBE5 baseline=OSPROBE1)
PASS  the up arrow moves the highlight   (up=OSPROBE4 baseline=OSPROBE1)
PASS  the right arrow moves the highlight (right=OSPROBE5 baseline=OSPROBE1)
```

So the shell honours Up/Down while Alt is held. The gesture now steps whichever axis the
hand travelled **furthest** along, so a diagonal move costs one step instead of two, and the
event carries `axis: "vertical"`. The helper gained `CycleStep(direction, axis)` — `axis 1`
sends `VK_UP`/`VK_DOWN` instead of wrapping a Tab in Shift — and the pipe command is
`J <direction> <axis>`. Frame y grows downwards and so does the grid, so the sign needs no
flipping: hand down is a row down.

Verified through the *real helper*, not just through the machine: `tools/cycle-probe.mjs`
extracts the built C# exactly as the desktop uses it, opens five windows, and compares what
each variant activates.

```
ok  a plain step moves the highlight off the front window  (OSPROBE1)
ok  a row step lands on a different window than the tab step  (Edge vs OSPROBE1)
ok  and the backwards row step is different again  (Hex vs Edge)
ok  a row step with no switcher open does nothing  (OSPROBE5)
ok  the helper is still responsive afterwards
6 passed, 0 failed
```

### 2. The click kept the button down long after the click

Nothing was broken here — the pointer is *supposed* to freeze while the button is down, so
that the click lands on the icon it was aimed at. The problem is how long "while" was: the
button stayed down for as long as the pinch was held, which for a deliberate click is long
after the click itself. From the user's side that is a frozen pointer.

A press whose hand has not moved at all for `HAND_CLICK_COMMIT_MS` (320 ms) is now released:
the click has landed, and keeping the button down only freezes the cursor. A pinch that is
actually a drag moves inside 220 ms and is untouched, and after the commit the cursor simply
follows the hand. The release path also logs `held_ms`, so the next log says exactly how long
the button was down.

Measured with the new `tools/click-probe.mjs` (the click lands inside the probe's own window,
so it cannot press anything of the user's):

```
ok  the helper answers a plain command                     (15.1 ms)
ok  the press itself is answered quickly                   (21.1 ms)
ok  a press on a settled pointer is quicker than after a move (140 vs 171 ms)
ok  neither press costs more than a quarter of a second
7 passed, 0 failed
```

That 30 ms difference is the hover wait in `Down()`. It exists because the Windows 11
taskbar is a XAML surface that only commits a press the shell considers *hovered*, and a
move and a press sent back to back arrive in the same message batch. A hand that has
settled before pinching sends the position it was already at, the hover is long registered,
and the wait buys nothing — so it is now skipped when the pointer has not moved in 200 ms.
The cursor is frozen while the button is down, so every millisecond there was visible.

### Verified

* `tests/test_gesture.py` — **414 checks, 0 failed**. New:
  `test_the_left_pinch_reaches_the_second_row_of_the_switcher` (down/up step vertically with
  the right direction, sideways still horizontal) and
  `test_a_diagonal_pinch_steps_one_axis_not_two`.
* `pytest services/gestures/tests` — **206 passed**.
* `tools/cycle-probe.mjs` **6/6**, `tools/click-probe.mjs` **7/7**,
  `tools/switcher-probe.py` **4/4**, `tools/wheel-probe.mjs` **5/5**,
  `tools/scroll-probe.mjs` **6/6**, `pipeline_smoke` **9/9**, both HUD smokes PASS,
  `typecheck` and the desktop build clean, `pyflakes` clean.
* `tools/grab-probe.mjs` **2/3** — the failing check is the known precondition (one window
  covers all six probe points, so it cannot separate "aimed" from "focused"), not a
  regression.

### Not verified

* **No hand in frame.** The switcher's axes are proven at the machine level and through the
  real keyboard helper, but not by a hand moving in front of the camera. Whether 0.16 of the
  frame per row is the right sensitivity for the user's hand is the thing only their hand can
  say; it is the same constant the horizontal step has used for weeks.
* The click-commit timing (320 ms) is a judgement, not a measurement of this user: it is
  twice the tap timeout of a trackpad. If drags feel like they stop starting, this is the
  number to raise; if the pointer still feels stuck on a click, lower it.
* The press latency of ~140 ms in the probe is measured with the probe's own window under the
  cursor and includes activating it. Only the 30 ms difference is attributed to the hover
  wait.

## 2026-11-18 (sixty-sixth pass) — The right hand's scroll was a click

Reported: *"The right hand 3 pinch gesture does not work. It clicks instead."*

Exactly reproducible on the fixtures once the pose was printed. The two hands make
the same gesture differently, and the scroll gate only knew one of them:

```
folded 3-pinch (thumb+index+middle together)  scroll=False  idx=0.03 mid=0.08 curls=[1.0, 0.95, 0.0, 0.0]
reach scroll   (index extended to the thumb)  scroll=True   idx=0.03 mid=0.08 curls=[0.14, 0.23, 0.0, 0.0]
```

`three_finger_pinch` required `curls[0] < 0.40` - the index had to stay *straight*,
which is how the cursor hand reaches out. A folded pinch has an index curl near 1.0,
so it was refused; `detect_pointer` fell through to the thumb-index pinch below and
**pressed the button**. The user's hand was doing the right thing and the code was
calling it a click.

The folded rule exists because a fist also puts the thumb next to the index tip. But
the index curl was never the discriminator between a fist and this gesture — the ring
and pinky are:

| | ring/pinky curl | ring/pinky |
|---|---|---|
| live fist (pass 64 data) | 0.44-0.52 | tucked |
| folded three-finger pinch | 0.00-0.11 | open |

So the gate is now "clearly open ring and pinky (`FOLDED_PINCH_OUTER = 0.30`) means
the gesture, whatever the index does", with the straight-index rule kept for the
ambiguous band where the outer fingers are only partly open. `middle_margin` went
0.10 -> 0.20: the middle finger is longer, so its tip usually lands a little past the
thumb rather than touching it, and live left-hand readings showed gaps up to +0.19.

### Diagnostics, so the next one is not a guess

When a pinch is reported without a scroll, the service now prints the numbers that
decided it, once a second:

```
[orbit-gestures] pinch, not scroll: index=0.34 middle=0.61 gap=+0.27 curls=[0.72 0.31 0.05 0.03]
```

Both gestures start with the thumb at the index tip, so the outcome alone never says
which gate refused. This does.

### Fixtures corrected

`test_a_fist_with_the_thumb_beside_the_index_is_not_a_scroll` built its "fist" by
folding the index and middle and leaving the ring and pinky **fully extended** — a
pose a fist cannot make, and in fact the folded scroll the user was making. It now
uses the live-numbered relaxed fist (`curls=[1.0, 1.0, 0.47, 0.47]`), which is still
refused because the outer fingers are tucked. The left-hand test that asserted the
scroll gate must *reject* the folded pose now asserts it accepts it, since that is the
same defect from the other side.

### Verified

* `python tests/test_gesture.py` — **408 checks, 0 failed** (new:
  `test_a_folded_three_finger_pinch_scrolls_instead_of_clicking`, which sweeps the
  real detected pose through the machine and asserts `pointer.scroll` appears and
  `pointer.press` never does).
* `pytest services/gestures/tests` — **204 passed**.
* `pipeline_smoke` — 9/9; `pyflakes` clean.

### Not verified

* **No hardware run** — the app is closed and no hand was in frame. The evidence is
  fixture-level: the pose that was refused is now accepted, and every previously
  rejected fist pose is still refused. Whether the user's actual hand reads with ring
  and pinky below 0.30 while folded is the one thing the log will say for certain, and
  the new `pinch, not scroll:` line is what will say it.
* Scrolling itself (the page movement, the sub-detent deltas, the foreground-window
  redirect) is unchanged by this pass and still only probe-verified.

## 2026-11-18 (sixty-fifth pass) — The frame rate, measured properly this time

Reported: *"The frame rate drops instantly when I exit the app and want to control the
actual laptop. Scrolling doesn't work properly."*

Both were real, and the first one had been sitting under a wrong diagnosis: the log
said `waited 94 ms` and the previous pass recorded that as "the camera is slow". It
was not the camera.

### 1. Inference was spiking to 93 ms on a shared thread pool

The frame-time line now splits the wait for a frame from the inference itself:

```
slow frame: work 0 ms, waited 93 ms (fps 27.4, camera 31.2 fps,
            frame-wait 0 ms, infer 93 ms, hands=0, mean=112.9)
```

`frame-wait 0 ms` while `camera 31.2 fps`: the camera was delivering on time and the
loop was still taking 93 ms a frame. The cost was MediaPipe itself - but the isolated
probe (`tools/latency_probe.py`) measured 12.6 ms for the same models on the same
machine.

The difference is which thread runs it. `asyncio.to_thread` uses the loop's
*default* executor, which has up to `cpu + 4` threads and no affinity, so consecutive
frames could land on different ones. TFLite/XNNPACK keep per-thread state - arena
buffers and the worker pool that belongs to the calling thread - and a thread that has
not run inference before pays to rebuild it.

`Tracker` now owns a **single dedicated inference thread** (`_infer_pool`, one worker,
`read_async()`), so every frame is inferred on the same warm thread. Measured on the
same camera, same room, same minute-long run:

| | before | after |
|---|---|---|
| loop rate | `fps 27.5`, with 10 fps stretches | `fps 31.9` |
| slow frames | one every two seconds | **none in 78 s** |
| inference spikes | 93 ms | gone |

### 2. Windows throttles a background process, and the service is one

The reported symptom - smooth while ORBIT is in front, collapsing the moment the user
switches to the app they are actually driving - is Windows *power throttling*
(EcoQoS, shown in Task Manager as "Efficiency mode"). A process with no foreground
window is eligible for it, and a child process inherits its parent's job object, so the
Python service is throttled exactly as hard as Electron is.

`raise_process_priority()` now runs at startup and prints what happened:

```
[orbit-gestures] scheduler: priority=above-normal, power-throttling=off
```

`ABOVE_NORMAL_PRIORITY_CLASS` rather than realtime - a gesture loop that can starve the
compositor would make the whole desktop stutter, which is worse than the problem.
`PROCESS_POWER_THROTTLING_EXECUTION_SPEED` is cleared, which is the documented opt-out
from Efficiency mode. The line is logged so a machine that refuses the call says so
instead of leaving it to be inferred from the frame rate.

### 3. Scrolling: verified on a real Chromium page instead of argued about

`tools/scroll-probe.mjs` (new) builds a 400-row page in an Electron window, drives the
**real pointer helper**, and reads `window.scrollY` back after each wheel message.
Electron and Chrome share Blink's wheel pipeline, so this is what Instagram sees.

```
delta  120: page moved -133.6 px (-1.11 px/unit)
delta  240: page moved -266.4 px (-1.11 px/unit)
delta -120: page moved +133.6 px (-1.11 px/unit)
delta   60: page moved  -67.2 px (-1.12 px/unit)
delta   40: page moved  -44.0 px (-1.10 px/unit)
delta   24: page moved  -27.2 px (-1.13 px/unit)
6 passed, 0 failed
```

Sub-detent deltas scroll **proportionally and in the right direction**, so the
smoothness change from the previous pass holds up. What that probe could *not* have
caught, and this pass fixes: the wheel is aimed at the window under the **pointer**, and
the pointer is deliberately frozen where the hand left it while scrolling - which is
very often over ORBIT's own preview panel. Scrolling there moved nothing. `S` now
carries the desktop process's pid, and the helper redirects the wheel to the foreground
window when the window under the pointer belongs to ORBIT itself.

### Verified

* `fps 31.9 frames=1636` over 78 s standalone, `camera=27.7`, no `slow frame` lines.
* `scheduler: priority=above-normal, power-throttling=off` on this machine.
* `node tools/scroll-probe.mjs` - **6/6 PASS**, proportional in both directions.
* `python tools/latency_probe.py` - hand 12.6 ms, face 2.0 ms, pipeline 0.72 ms.
* `pytest services/gestures/tests` - **203 passed** (1 new: the scheduling request
  must not fail silently).
* `typecheck`, desktop build, `wheel-probe` 5/5, `pyflakes` clean.

### Not verified

* **No hand in frame** for any of the frame-rate runs, and the app was closed - so the
  "when I exit the app" condition itself was never reproduced. What is proven is that
  the loop now keeps up with the camera at 31.9 fps when nothing else runs, where it
  managed 10-27 before, and that the process asks Windows not to throttle it.
* Whether the scroll redirect to the foreground window is what the user wants. It is
  the only interpretation that makes scrolling useful while the pointer sits over
  ORBIT, but it is a guess about intent: if the cursor is over another app, the wheel
  still goes there.
* The camera still measures 27-30 fps and drops to ~10 under heavy load (Chrome,
  Instagram, a cast). Nothing in the service paces those frames; `camera=` in the log
  now says which side is limiting.

## 2026-11-18 (sixty-fourth pass) — Smooth scrolling, and a fist is not a pinch

Reported: *"It is getting better but I tried scrolling on instagram website it wasn't
smooth at all. Also it keeps getting confused between left fist moving left and right
and left 3 pinch left and right."*

Both were answered by the log from the session the user had just run, not by
guesswork. The log is quoted below because in both cases it is the evidence.

### 1. The ring and pinky are the only thing that tells a fist from a pinch

The left hand's accepted "pinches" in that session printed their three smoothed
numbers, and they split into two groups with nothing in between:

```
real three-finger pinch:  outer=0.11, 0.11, 0.00, 0.00, 0.00, 0.00, 0.00
the same hand in a fist:  outer=0.48, 0.51, 0.50, 0.52   <- opened Alt+Tab
```

The two tip-to-thumb distances are no help at all: a relaxed fist rests its thumb
*across* the curled index and middle, so it reads `index=0.44-0.49 middle=0.38-0.50`
while a real pinch reads `0.25-0.48`. Those bands overlap completely. The ring and
pinky separate them because a pinch holds them out straight and a fist curls them -
and the previous gate of 0.55 sat in the middle of the fist's own range
(0.44-0.80), so every fist that was not balled tight went straight through it.

* `PinchLatch.open_curl` **0.55 → 0.30** for entering, with new
  `open_curl_hold = 0.45` for keeping it. Entering has to be unambiguous; holding has
  to survive the hand turning as it travels.
* The **raw median** of the last three frames is checked at the hold value too.
  Smoothing exists for a *bimodal* signal; a fist is not bimodal, it sits steadily
  just outside the gate, and only an average of it can be dragged under the gate by
  the frames either side of it closing.
* **`DESK_SWITCH_PINCH_VETO_MS = 350`**: the pinch latch is handed nothing at all for
  a third of a second after a desktop switch commits. A hand coming out of a swipe
  passes through the pinch shape, and the log showed the two effects landing inside
  the same second (`desktop.switch left`, then `left three-finger pinch on` 200 ms
  later). The travel that just moved a desktop is evidence that this hand is
  swiping. The reverse is already covered - a pinched hand cannot bank swipe travel.

Regression fixture `make_relaxed_fist`, built from those live numbers rather than
from a drawing of a balled fist: thumb on the curled fingertips (both distance gates
pass, deliberately) with the ring and pinky half tucked. It reads index 0.09,
middle 0.28, outer 0.47, and is now refused by the latch over twelve frames and
while sweeping sideways - where a real pinch still latches on the first frame and
survives the outer fingers relaxing.

### 2. The wheel moved in whole detents and blocked the cursor while doing it

Two separate faults on the same path.

**The delta was always 120.** `machine._update_scroll` accumulated hand travel into
whole notches and the helper sent `notches * 120`, so a page could not move by less
than a detent - about 100 px, three lines, in Chrome - however slowly the hand
travelled. A sweep therefore arrived as a stream of 100 px steps, which on
Instagram's feed is exactly "not smooth at all".

Windows defines `WHEEL_DELTA = 120` as one detent, but the message carries a *signed
delta* and applications scale the scroll by `delta / 120`, so 24 is a quarter of a
detent. That is how a trackpad produces smooth scrolling. The service now pays out
the fractional remainder every frame:

* `machine.py` accumulates in detents and emits `delta` in Windows units (plus
  `notches` for anything still reading the old shape), capped per frame at
  `scroll_max_notches_per_frame * 120` with the unsent travel kept.
* `system-pointer.ts` `Wheel(delta)` takes units, `wheel(delta)` sends `S <units>`,
  and `ipc.ts` prefers `detail.delta`.

A slow deliberate sweep now produces `-24, -24, -24, ...` - a delta on every frame
instead of one jump every five.

**The message blocked the helper.** `Wheel` used `SendMessageTimeout`, which waits
for the target window to *process* the wheel. Chrome's handling includes a scroll
animation, so on a heavy page that is tens of milliseconds per notch - and the
pointer helper's loop is serial, so while it waited the cursor stopped. Scrolling
anywhere made the whole pointer stutter. It is now `PostMessage`, which queues the
message and returns; the wheel still arrives, just after the helper has moved on.

`tools/wheel-probe.mjs` (new) starts the real helper and checks the half that can be
checked without a page to scroll: thirty sub-detent deltas are accepted without a
`wheel failed` line, the helper answers the next command immediately, and the burst
costs no measurable time. **5/5 PASS.**

### 3. The camera is now the only pace, and it moves

After the rate cap was removed (previous pass) the camera is genuinely the clock,
which means the frame rate now follows the machine. In the same session the service
logged `waited 93-125 ms` and `fps 10-19` while Chrome and Instagram were busy, against
`waited 45 ms` and `fps 30` when idle - from a device that reports 30, measures 29.5
at open, and is YUY2-only.

The `mean` figure is now printed with it, because the two causes of a slow camera look
identical otherwise: a webcam in a dim room lengthens its exposure and loses frame rate
by design, while a loaded machine starves the capture thread. `mean=118.1` (the dark
threshold is 6.0) rules out the first, so that session was contention, not the code -
the pipeline was idle for 109 ms of every 125 ms frame. Nothing in the service paces
those frames any more.

### Verified

* `pytest services/gestures/tests` - **202 passed**.
* `python tests/test_gesture.py` - **399 checks, 0 failed** (6 new: the relaxed-fist
  regression and the sub-detent wheel stream).
* `tools/pipeline_smoke.py 240` - **9/9 PASS**.
* `node tools/wheel-probe.mjs` - **5/5 PASS** against the real helper.
* `typecheck` clean, desktop build clean, `hud-smoke` PASS, `peace-hud-smoke` PASS,
  `pyflakes` clean.
* The service was restarted against the live app and runs: `camera open ...
  measured=29.5fps`, connected, no error.

### Not verified

* **No hand in frame while the camera was free**, so neither change is proven by
  gesture on the hardware. What the next session's log will say: a fist that no
  longer prints `left three-finger pinch on` with `outer` above 0.3, and
  `pointer.scroll` deltas of 10-40 units arriving almost every frame instead of
  occasional 120s.
* Whether Chrome treats a sub-detent delta as a *fraction* of a line on this machine.
  It does by documented behaviour (`delta / 120`), and the helper accepts the values,
  but nobody has watched Instagram scroll smoothly with a hand yet.
* `tools/grab-probe.mjs` is now **2/3**: the desktop currently has one window covering
  all six probe points, so it cannot distinguish aim from focus. The helper code did
  not change in this pass; the probe reports this as a precondition rather than
  pretending it is a pass.

## 2026-11-18 (sixty-third pass) — A three-finger pinch is not a fist, a click no longer freezes the pipeline, and the frame rate was capped from 30 down to 22

Reported: *"whenever I'm doing the 3 finger pinch thing with my left hand it seems to
confuse it with a fist. Also when it's scrolling between windows [desktops] it also
moves windows. And it's slower and laggier - when I click with a pinch everything
momentarily freezes. Make it the absolute best output quality."*

### 1. A relaxed three-finger pinch reads as a fist

Two detectors were answering "is this hand closed?" and they disagreed about the
same hand.

`PinchLatch` (the left-hand pinch) required the ring and pinky to be **fully
extended** to accept a pinch: `open_curl = 0.85`, i.e. "the outer fingers must curl
less than 0.85". The fixture for a pinch is `(0.03, 0.08, 0.0)`, but a *real* hand
resting in a three-finger pinch curls its ring and pinky to 0.6–0.8 - well under
1.0, because they are only half-tucked. So a real pinch passed the gate by a margin
of 0.05, and any tightening of the hand flopped to "fist".

The fist veto in `serve.py` had the mirror problem: it used `FIST_VETO_CURL = 0.72`
to decide "this is a fist, do not also treat it as a pinch". A relaxed fist sits at
0.55–0.65 curl, so the veto never fired for the case it existed for.

Fixes:

* `PinchLatch.open_curl` default `0.85 → 0.55`. The two readings are now far apart:
  a real three-finger pinch has the outer pair near 0.0, a relaxed fist 0.55–0.65,
  so 0.55 sits in the empty gap rather than at the edge of one of them.
* `serve.py` uses `raw_closed` (the `LEFT_SWIPE_CURL = 0.52` swipe reading) as the
  pinch veto instead of `raw_fist`. Swipe and pinch are now mutually exclusive *by
  construction*: the same measurement that arms the swipe refuses the pinch.
  `FIST_VETO_CURL` and the duplicate `left_fist_closed(...)` computation are gone.
* `machine.py` got a second, independent lock: while the left hand has banked any
  desktop-swipe travel (`_desk_anchor_x is not None or _desk_progress`), the
  switcher will not open. A real pinch resets that travel every frame, so it is
  never blocked - but a sliding closed hand can no longer do both things at once,
  which is exactly the "it also moves windows" half of the report.

### 2. The freeze on a pinch click was a blocked `send`, not slow inference

`broadcast` was `await ws.send(...)` **inside the frame loop**. A click makes the
desktop main process busy (IPC to the helper, a renderer event, a log write). While
it was busy it stopped reading the socket, the socket buffer filled, and `send`
waited - so the Python loop stopped. No frame, no cursor update, no gesture logic,
until the consumer drained. The freeze was downstream of the service and the
service was sitting in an `await` waiting for it. Inference was never the problem;
it measures 0.6 ms/frame.

The send path is now non-blocking and coalescing:

* The loop only drops a message into a structure and returns.
* **Snapshots** (the 45 Hz pointer stream, the 12 Hz status block) are coalesced by
  key: a client that missed a pointer frame wants the newest one, not both. This
  also removes the latency of a backlog that could only ever grow.
* **Events** (press, release, cycle steps) keep their order in a bounded deque and
  are never coalesced; if a client stops reading entirely the *oldest* is dropped
  rather than the pipeline blocking (512 entries; that is minutes of gestures).
* A pump task does the awaiting at its own pace, and reports
  `slow client N ms` when a consumer really does stall - the witness for a freeze
  on the other side, instead of the previous silence.

`POINTER_HZ` went 30 → 45 as an upper bound (the pointer goes out once per
processed frame, so a 30 fps camera still sends 30 Hz; this only stops a faster
device from being throttled).

The service also logs `slow frame N ms` (throttled to one line per two seconds) when
a single frame's work exceeds 60 ms. Combined with the desktop's existing
`loop_lag_ms` heartbeat there are now two independent witnesses, so the next
"it froze" can be attributed instead of guessed at.

### 3. The renderer woke twelve times a second whether anything changed or not

The hand cursor was committed with a fresh `{x, y}` object every status frame, and a
new object identity is a new render of the whole app - including the preview canvas
and the gesture page. It is now guarded by value (1e-3, below a visible pixel): a
still hand leaves the renderer asleep.

### 4. The rate cap was throwing away eight frames a second

This one was measured, not reasoned about, because the app was running on the
machine when the freeze was investigated. The live log said `fps 22.0 frames=1281`
after a minute - 21.3 frames a second from a camera that advertises 30.

The first suspicion was the device. A `waited 344 ms` line at startup showed the
frame-time split working, but sustained frames showed `waited 45 ms` against
`work 12 ms`: the pipeline was idle a third of the time, waiting for a device that
was supposed to be faster. So the open sequence now *measures* the stream instead
of trusting it, and the measurement said **29.5 fps at 640x480**. The device was
fine.

The cap was the problem. `min_interval_ms` was a flat 33.3 ms, and this camera
delivers every 33.9 ms. A cap that is a fraction of a millisecond *shorter* than
the device interval is a beat: half the waits end just before the next frame lands,
so the loop waits a whole extra interval, and the pair alternates 33/66 ms. Mean
50 ms = 20 fps, and 22 was what it measured.

Now the cap is only used when the device is genuinely faster than the loop wants
(measured > 32 fps); at 30 fps or slower every frame is processed, because there is
nothing to drop and the camera is the clock. **Measured after the change:
`fps 31.8 frames=1822`** - frame latency down from ~46 ms to ~31 ms, which every
single gesture inherits.

Along the way, two dead ends, recorded so they are not tried again:

* `CAP_PROP_FOURCC = MJPG` - the standard fix for a 640x480 webcam that cannot push
  30 fps of raw YUY2 down a USB link. This camera refuses it: `fourcc=YUY2` came
  back, and the frame rate did not change. The frame-size ladder (640x480 →
  480x360 → 320x240, measured at each step) is in place for a device that does need
  it, and stays inert here because 640x480 measures 29.5.
* `asyncio.sleep` pacing, tried in an earlier pass and still wrong: 15.6 ms timer
  quantisation.

### Verified on the hardware

* **The frame rate: `fps 21.6` before, `31.8 / 33.0 / 29.7 / 32.6` over the next four
  minutes after**, same camera, same lighting, nobody in frame - ~30.4 frames a
  second sustained where it had been 21.3. This is the number the user's "it is
  laggy" complaint was really about, and it was the service's own cap, not the
  camera and not the gesture code.
* `camera open ... (640x480 fps=30.0 fourcc=YUY2 measured=29.5fps)` - the device's
  real rate and negotiated format now appear in the log at every start, so a
  camera that quietly runs slow can be seen instead of deduced.
* `slow frame: work N ms, waited N ms` splits pipeline cost from device wait. No
  slow-frame line in the four minutes after the fix, where before there was one
  every two seconds.
* `pytest services/gestures/tests` - **200 passed** (6 new).
* New `tests/test_broadcast_pump.py`: 200 pointer frames against a consumer that
  takes 50 ms per message complete in under 0.5 s (the old code took ten seconds),
  events are never dropped or reordered while snapshots collapse to the newest, and
  a full click burst costs the loop under 0.3 s.
* `python tests/test_gesture.py` - **388 checks, 0 failed**.
* `tools/pipeline_smoke.py 240` - **9/9 PASS**, 0.62 ms/frame of Python work,
  29.9 simulated fps.
* `typecheck` clean, desktop build clean (576 ms), `hud-smoke` PASS,
  `peace-hud-smoke` PASS, `pyflakes` clean.

### Not verified

* **No hands in front of the camera**, so the gesture changes themselves are
  unproven on the hardware: whether a relaxed three-finger pinch stays a pinch now
  that the outer-finger gate is 0.55, whether the switcher no longer opens while the
  left hand is sliding a desktop, and whether the click freeze is gone in practice.
  What the log will show for each: `leftThreePinch` against `deskProgress`,
  `slow client N ms` if the desktop is the stall, and `slow frame: work N ms` if the
  service is. The 3 s peace hold, the click-vs-drag slop and the switcher step size
  are all unchanged this pass.
* The camera preview is still 640x480 - the size ladder chose the largest
  candidate - so no visual change was introduced.

## 2026-11-18 (sixty-second pass) — Grabbing picked the wrong window, the switcher double-tapped, and a pinch counted as a peace sign

Reported: *"Window grabbing is very buggy and so is the 3 pinch on the left hand to
switch windows. Especially when multiple windows are open. Also, I noticed that it
confuses a lot of gestures with the peace symbol."*

Three separate faults, all of them structural rather than thresholds.

### 1. The grab ignored where you were pointing

`Grab()` in the helper was:

```
IntPtr h = GetForegroundWindow();
if (!IsCandidate(h, ...)) h = FindForeign(ownPid, allow);   // topmost, Z-order
```

The cursor is bound to the right hand, so pointing *is* the way to choose - and
nothing looked at the pointer at all. With several windows open the fist picked
whatever had focus, and while ORBIT was focused (exactly when testing on the
Gestures page) it picked the topmost foreign window in Z-order, i.e. the same
arbitrary window every time. That is what "very buggy, especially when multiple
windows are open" describes.

Now the point is resolved first, and it is not read from the physical mouse:
ORBIT already knows where the hand is, it is the one driving the cursor, so the
point travels in the command (`G <pid> <allowHwnd> <x> <y>`):

```
WindowFromPoint(p) -> GetAncestor(child, GA_ROOT) -> IsCandidate
    fallback: GetForegroundWindow() -> FindForeign()
```

**Proven**, not reasoned: `tools/grab-probe.mjs` (new) asks the real helper for a
grab at six points across the desktop and requires more than one distinct window
back. It gets **2 distinct windows from 6 points**, plus the fallback when a point
lands on nothing. The old implementation could only ever answer one hwnd for every
point, because the focus does not change while you point.

### 2. The switcher sent tabs faster than the shell takes them

Each `window.cycle.step` is a Tab keystroke into the shell's own Alt+Tab. Three
things were wrong for a hand with many windows to move through:

* **The step was 0.11 of the frame** - about the amount a hand wanders while it
  holds a pinch, so the highlight walked two or three windows on its own. With
  three windows that wraps round and looks fine; with ten it lands somewhere
  random. Now 0.16.
* **Nothing paced the steps.** A hand sliding at 30 fps crossed a whole step in
  two frames and sent two Tabs inside 70 ms; the shell coalesces fast taps, so the
  highlight moved *one* window when the hand had crossed two. `switch_step_ms = 90`
  now holds the step back - the travel is banked, not lost, so the next step lands
  where the hand actually got to.
* **The remainder was kept across frames on purpose**, which meant one
  re-segmented frame that jumped half the frame was paid out as a burst of steps.
  `switch_max_jumps = 2.5` now treats anything past two and a half steps in a
  single frame as a re-segmentation and re-anchors.

The first slide after opening is never throttled, exactly as the first Tab after
Alt is never dropped.

### 3. A pinch *is* the peace sign's shape

The peace test ignored the thumb on purpose. A three-finger pinch - thumb to index
and middle, ring and pinky folded - is then **exactly** a V, and the switcher
holds it for far longer than the three-second peace hold. So holding the switcher
disarmed every other gesture mid-use, which looks like "everything is confused
with the peace symbol".

Three guards, in order of how decisive they are:

* **`PEACE_PINCH_VETO = 0.42`** (thumb-tip to index/middle tip, in hand widths): a
  pinched thumb is not a spread V. A real V leaves the thumb out to the side or
  across the palm, several hand widths clear of those tips.
* **The service refuses to accumulate the peace hold while any other gesture owns
  the hands** - left pinch latched, right-hand click, wheel, switcher open or a
  window carried. So the hold cannot complete from a pose that is already doing
  something else.
* **The curl floor's slack went 0.18 → 0.12** (from 0.22 to 0.28 of curl): at 0.18
  a ring or pinky that was still most of the way open counted as folded.

And the two-handed gestures can no longer collide: the switcher will not open while
a window is carried, and a carry cannot begin while the switcher is open. Two
independent gestures, two independent *results*.

### Verified

* `pytest services/gestures/tests -q` → **194 passed** (5 new checks: the step
  throttle, the wild-frame burst, a pinch is not a peace sign, no grab under an
  open switcher, no switcher under a held window).
* `python tests/test_gesture.py` → **388 checks, 0 failed**.
* `node tools/grab-probe.mjs` → **3/3 PASS** against the real helper and the real
  desktop.
* `node tools/helper-probe.mjs` → helper compiles and answers (`READY`, `W …`,
  `BOUNDS …`); the new `G` arguments parse.
* `python tools/pipeline_smoke.py 240` → **9/9**, 241 frames of 240, one switcher
  start for a held pinch.
* `npm run typecheck` clean, desktop build clean, `hud-smoke` PASS,
  `peace-hud-smoke` PASS, `pyflakes` clean.

### Not verified

No camera, so the *feel* is unproven: whether 0.16 / 90 ms walks through ten
windows at a comfortable rate on a real slide, and whether the 0.42 pinch veto
leaves a real V untouched. Both are one log line away - the switcher logs
`window.cycle.step` with its direction, and the peace sign logs its refusal reason
and its hold percentage.

The grab is the one part of this pass verified against real windows.

---

## 2026-11-18 (sixty-first pass) — "everything is broken": the V sign was being spent as a fist, and half the clicks were becoming drags

Reported: *"Everything is broken now. All the gestures."*

No guessing this time: the user's own log from the session that broke (11:49:36
onwards, 51 s) was parsed line by line. Gestures were *firing* - that is worse
than not firing, because each misfire takes over the machine:

| what | count in 51 s |
| --- | --- |
| pointer presses / releases | 14 / 14 |
| **presses that became a drag** | **7** |
| `desktop.switch` | 3, at 21.882 s, 22.805 s, 23.522 s - left, right, left |
| switcher open / close | 2 / 2 |
| `left hand closed` / `open` flicker | 6 / 6, interleaved with the peace attempts |
| peace holds started | 2, both logged `peace hold 0%` - the pose was seen then lost |

Two of those are regressions from the previous pass. One is older and was hidden
by the noise that pass removed.

### 1. A peace sign was read as a clenched fist

`fist_pose` deliberately ignores the index (a pinch curls it) and decided on
middle/ring/pinky, tolerating one weak finger:

```
outer = sorted(curls[1:], reverse=True)
if all(curl >= threshold for curl in outer): return True
return outer[1] >= FIST_STRONG_CURL      # the second strongest of three
```

A peace sign folds the ring and pinky and raises the **middle**. So of the three
fingers it looks at, two are fully closed and one is straight - `outer[1]` is a
folded finger, ~0.95, and the V *is* a fist. The left-hand fist is the desktop
swipe, so every peace-sign attempt while holding the left hand still dragged the
desktop around. The log has exactly that sequence, and the timestamps line up to
the second.

The middle finger is curled in every real fist and is the one finger a V keeps
straight, so it is now decisive:

```python
if middle < curl_threshold: return False          # index+middle up = V, never a fist
if ring >= curl_threshold and pinky >= curl_threshold: return True
return max(ring, pinky) >= FIST_STRONG_CURL       # one tolerated (the hidden pinky)
```

### 2. Every click was one jitter frame away from being a drag

`SystemPointer` decided press-vs-drag in **screen pixels** (12 px, or 48 px for the
first 150 ms) but the hand moves in **frame units**, and the mapping between them
is steep: `x = 0.5 + Δ·3.5·0.6`, so one frame width is 2.1 screen widths. On a
1920-wide screen 12 px is **0.3% of the frame** - the size of MediaPipe's own
frame-to-frame jitter - and 48 px is 1.2%. The previous pass also raised the frame
rate, which means more chances per second to cross it: **7 of 14 presses became
drags**, and a drag on an icon does not open anything.

The decision now happens where the hand actually is, in `ipc.ts`, in frame units:

```ts
const HAND_DRAG_SLOP = 0.012;        // ≈ 48 px at the default gain
const HAND_CLICK_SLOP = 0.030;       // first 220 ms: pinching shifts the palm
const HAND_CLICK_SETTLE_MS = 220;
```

While a press has not crossed that slop the OS cursor is not moved at all, so the
click lands on the pixel it was aimed at.

### 3. One bad frame was a whole desktop

The left-hand swipe anchors on a real release and there was no plausibility check
on the *travel* (`_desk_anchor_x` is only re-taken from an open hand), so a single
re-segmented frame that moved the reported hand by a third of the frame is a full
`desktop_step` (0.22) in one frame and committed a desktop. The comment in the
code argued against re-anchoring on large jumps, and that argument still holds -
the fix is a **speed** test, not a distance test:

```python
desk_max_speed = 8.0        # frame widths per second - a fast flick is 6.6
desk_max_jump_ms = 150      # a camera hiccup must not license a wild jump
```

A jump faster than a hand can move re-anchors the swipe instead of banking it.

### 4. And a cap on how often frames are analysed

Removing the pacing sleep removed the only limit on the analysis rate: a device
that delivers 60 fps had the landmarkers run 60 times a second, which at 12 ms
each is a pinned core - and a pinned core does not look like a gesture bug, it
looks like the machine stuttering. `FrameGrabber.next_frame` now takes
`min_interval_ms` (`1000/30`) and **waits before taking the frame**, so the wait
overlaps the grabber's read of the next one and costs no latency of its own.

### Verified

* `pytest services/gestures/tests -q` → **189 passed** (3 new: the V-is-not-a-fist
  sweep at ring/pinky curl 0.80-1.0, the wild-landmark-frame desktop test, and the
  grabber rate cap).
* `python tests/test_gesture.py` → **377 checks, 0 failed**.
* `python tools/pipeline_smoke.py 240` → **9 passed, 0 failed**.
* `npm run typecheck` clean, desktop build clean (566 ms).
* `npx electron tools/hud-smoke.mjs` PASS, `npx electron tools/peace-hud-smoke.mjs` PASS.
* `pyflakes` clean on every touched Python file.

### Not verified

Again no camera run - the device is held by another application - so what is
proven is that a V sign no longer satisfies `fist_pose` and that a single wild
frame can no longer commit a desktop; what is *not* proven is how the new
0.012/0.030 hand slop feels on the user's arm, and whether a fast deliberate
swipe still beats the 8.0 widths/s ceiling in practice.

### What to do next

Restart the app (the `ipc.ts` click gate is main-process code) and the service.
In the first minute the log should show far fewer `desktop.switch` lines and no
`Press became a drag` for a click that was meant as a click.

---

## 2026-11-18 (sixtieth pass) — Why everything was slow: the pipeline could not exceed 22 fps, and the pinch chattered 436 times

Requested: *"Now none of the commands are responsive and bug free. All are slow and
unreliable. Take your time and test it out and check what is causing all this lag
and unresponsiveness. Even the peace sign detection is not real time."*

This pass started from the user's own log rather than from theories. It was the
right thing to do: the gesture *logic* was not the problem, and no amount of
threshold tuning would have helped.

### Evidence, from the log and from measurement

The live log (`logs/orbit.log`, one two-minute session) contained:

| what | count |
| --- | --- |
| `left three-finger pinch on` / `off` | **436 / 437** |
| shell switcher opens | **192** |
| `desktop.switch` | **110** |
| pinch-off lines with `hand=None` (one-frame dropouts) | 133 of 437 |

Those 192 switcher opens are 192 Alt+Tab overlays taking the keyboard and pointer
away from the user; the 110 desktop switches are 110 slide animations. That alone
is "nothing is responsive" - but the log also showed *why* the gesture flapped:
the thumb-to-middle distance was **bimodal**, not noisy - 0.32, 0.83, 0.36, 0.83
between frames while the hand did not move - because MediaPipe re-segments the
thumb on some frames. An exponential average of a bimodal signal sits on the
threshold and crosses it every frame, so smoothing could never fix it.

Measured with two new probes:

* `tools/latency_probe.py`: hand landmarker **9.7-14.7 ms**, face landmarker
  1.1-1.8 ms, the whole Python gesture pipeline **0.43-0.54 ms**. Nothing in the
  gesture code was expensive.
* The same probe, on the call the loop used to pace itself with:
  `asyncio.sleep(0.020)` takes **31.15 ms** on this machine (Windows' 15.625 ms
  timer tick). `timeBeginPeriod(1)` was tried and measured: **it changed nothing**
  for `asyncio.sleep` here, so it is not part of the fix.
* `tools/pipeline_smoke.py` (new): the frame loop took **15.5 ms per frame with
  no camera and no inference** - all of it the pacing sleep overshooting.

Put together, the pipeline had a hard ceiling of `33 ms capture + ~12 ms work` =
**22 fps**, and then the pacing sleep added another tick on top. At 22 fps with a
5-10 ms jitter every frame, the cursor lags, a 3 s peace hold cannot be
distinguished from a 4 s one, and every gesture feels unreliable - which is exactly
what was reported.

### The fix: the camera is the clock

`orbit_gestures/tracker.py` gained `FrameGrabber`: a thread that reads the device
continuously and hands out **only the newest frame**, waiting on a condition
variable. Two things fall out of it:

1. **Capture and inference overlap.** The 33 ms wait happens during the landmarker
   pass instead of before it, so the ceiling becomes the work alone (12 ms), not
   the sum.
2. **No pacing sleep at all.** The loop wakes when a frame lands, so there is no
   timer tick to overshoot and no fixed `MAX_FPS` to enforce by sleeping. A slow
   consumer cannot build a backlog - stale frames are simply replaced, which is
   also what keeps latency flat.

`Tracker.read()` now takes the frame from the grabber; `reopen_camera()` stops the
grabber before releasing the device (a thread still inside `read()` would keep the
handle open and the reopen would fail) and restarts it after, and `release()` stops
it first. A camera that raises does not kill the thread - it pauses rather than
spinning.

### The pinch: median of three, sticky release, and "a dropped frame is not a release"

Three guards in `PinchLatch`, each aimed at one line of evidence:

* **Median of the last three raw frames** before the exponential average. A single
  re-segmented frame cannot move a median, and it costs one frame of latency
  instead of the three or four that raising the time constant would cost.
* **Asymmetric release** (`off_ms = 180`): entering is still immediate - the
  switcher opens on the frame the pinch is made - but a pose that blinks off must
  stay off for 180 ms before the latch lets go.
* **A missing hand holds for `hold_missing_ms = 150`** before it counts as a
  release (133 of 437 transitions were this). The machine's own 800 ms dropout
  grace still ends the switcher, so a genuinely absent hand cannot leave Alt down.

`switch_release_ms` came down 250 → 120 ms because the latch now does the
debouncing, keeping a deliberate release at ~300 ms end to end.

Replayed as a test: `test_the_pinch_latch_ignores_a_bimodal_distance_reading` feeds
two pinched frames then one re-segmented spike, over 30 frames, and requires at
most two transitions (it used to be every frame). In the full pipeline smoke the
same trace produces **one** `window.cycle.start` and **one** `window.cycle.end`.

### The peace sign: it now says why it refused

There were no peace-sign lines at all in the session log, which means the pose was
never accepted - and there was no way to tell whether the *shape* or the
*presentation* gate refused it. Now:

* the service logs `peace sign refused: back of the hand (palm=+0.93), tilt=4 deg
  (need 0.55 of vertical) hand=Right` once per changed reason;
* `peace hold 42% (hand=Right reach=1.9 1.9 0.9 1.0)` every 500 ms while a hold is
  running, so "it never triggers" becomes a number;
* `peaceBlocked` / `peaceShapeOk` go out in the status and are shown on the
  Gestures page as **Peace check**;
* the service prints `fps 29.4 frames=1770 hands=2` once a minute, so the frame
  rate that every gesture shares is in the log at all.

### Verified

* `python -m pytest services/gestures/tests -q` → **186 passed** (5 new grabber
  tests, 3 new latch tests, plus the peace-orientation tests from this pass earlier).
* `python tests/test_gesture.py` → **370 checks, 0 failed**.
* `python tools/pipeline_smoke.py 240` → **9/9 PASS**, and the numbers that matter:
  **240 frames in 8.0 s of camera time (30 fps simulated)**, **0.85 ms of Python
  work per frame**, one switcher start for a held pinch, no desktop switches, the
  peace sign recognised and its hold disarming the machine.
* `python tools/latency_probe.py 15` → inference 14.7 ms, gesture pipeline 0.54 ms,
  and the pacing table above.
* `npx electron tools/hud-smoke.mjs` PASS, `npx electron tools/peace-hud-smoke.mjs` PASS.
* `npm run typecheck` and `npm run build --workspace=packages/desktop` clean;
  `pyflakes` clean across the service, package, tests and probes.

### Not verified

Still no camera run (the device is in use by another application), so the grabber's
behaviour against a real DirectShow device and the real frame rate on hardware are
unproven. The evidence that the ceiling was the problem is arithmetic - capture
wait plus work, done in sequence - and the fix removes one of the two terms from
the frame time. The new `fps` line in the log settles it in one session.

---

## 2026-11-18 (fifty-ninth pass) — The peace sign is presented, not just shaped; window switching and grabbing tuned

Requested: *"Switching windows is not as responsive and can be made better. The P
sign should only work when it is displayed in the proper orientation in front of
the user — if I just make a 2 with my fingers and put it anywhere, it works,
sideways, backwards, any orientation. Grabbing windows with my right hand is also
very buggy now."*

### A V sign made from any angle is still a V sign

Correct, and the detector had no defence against it: it only looked at the
*shape* of the hand. The back of a V sign is the same shape as the front of one,
and a V rotated 90 degrees in the image is still two fingers up and two down. So
the shape is now only half the test, and `peace_orientation()` asks whether the
sign is **presented**:

* **Palm towards the camera.** `abs()` alone cannot do it — the back of the hand
  reads the same magnitude with the opposite sign, and which sign means "palm
  forward" flips between the two hands (they wind opposite ways through the same
  landmarks). The service therefore passes `handedness` down from the detector's
  own label, so a right hand must read `> +0.35` and a left hand `< -0.35`.
* **Upright.** The image direction of wrist-to-middle-knuckle must be within 57
  degrees of vertical. Sideways and upside down fail this.

Measured on the modelled hand (`tools/peace_probe.py`):

| presentation | palm | tilt | result |
| --- | --- | --- | --- |
| palm at the camera, upright | -1.00 | 0° | **accepted** |
| tilted 35° off upright | -1.00 | 35° | **accepted** |
| held sideways | -1.00 | 90° | refused |
| upside down | -1.00 | 180° | refused |
| turned away (back of the hand) | +1.00 | 0° | refused |
| edge-on | +0.05 | 0° | refused |

Gates: `PEACE_PALM_FACING_MIN = 0.35` (70° from square-on), `PEACE_UPRIGHT_MIN =
0.55`. A camera that supplies no world landmarks loses only the palm half — the
upright test still refuses sideways and upside-down signs.

The Gestures page gained a **Peace facing** row (`0.92 palm at camera · 12° from
upright`) so a refused sign says which condition it failed: the shape (`Peace
reach`), the presentation (`Peace facing`), or the hold (`Peace hold`).

### Window switching: less waiting, shorter steps

- **Confirmation 3 → 2 frames.** The pinch latch upstream already smooths the raw
  pose over 50 ms and only reports a pinch once it is steady, so the third frame
  was pure latency. Now a config field, `switch_confirm_frames`.
- **`switch_step` 0.14 → 0.11** — a third less sideways travel per window, with
  the same "re-anchor after each step" rule, so a long slide still walks through
  several windows.
- **`switch_release_ms` 350 → 250** — a visible hand that opens is a deliberate
  commit and the highlighted window should activate without a felt pause. The
  800 ms dropout grace is untouched: that one exists because the tracker really
  does lose the left hand for 300-400 ms.

### Grabbing: entry gate, and hysteresis so a drag does not drop the window

`FIST_CURL_THRESHOLD` was raised to 0.65 in the fifty-seventh pass so a hand
folded *at rest* stops grabbing. The cost was the grab itself: a real fist held
out on an extended arm is not squeezed and reads 0.55-0.62, so the grab fired late
or not at all — "very buggy now". Two changes:

* `GRAB_CURL_THRESHOLD = 0.58` is the *entry* gate the service passes to
  `detect_fist`. It is safe to be looser than the shared gate because a grab also
  has to be 1.15-3.5 face widths in front of the mouth and held still.
* `GRAB_HOLD_CURL = 0.45` is what a grab needs once it exists: `detect_fist(held=True)`
  judges an in-progress drag with the lower gate, so one relaxed frame mid-drag no
  longer releases the window and forces the hand to clench again.
* `grab_hold_ms` 650 → 500. The long hold was compensating for the unreliable
  gate; the gate now has hysteresis of its own, so the clock does not have to be
  the guard.

New tests: `test_a_relaxed_fist_still_grabs_with_the_grab_gate` (bisects a fist to
curl 0.60, asserts the shared gate misses it and the grab gate takes it) and
`test_a_held_grab_survives_a_squeeze_that_would_not_start_one` (curl 0.50: refused
as a fresh grab, kept as a held one). Both fail with the constants reverted.

### Verified

- `python -m pytest services/gestures/tests -q` → **179 passed**.
- `python tests/test_gesture.py` → **361 checks, 0 failed**.
- `python tools/peace_probe.py` → all seven pose blocks PASS; orientation table
  above; depth-error case still 45/45.
- `npm run typecheck` and `npm run build --workspace=packages/desktop` clean.
- `pyflakes` clean across the service, the geometry package, both test files and
  the probe.
- Constants read back from a real import: peace `0.35 / 0.55`, grab `0.58 / 0.45`,
  switcher `step 0.11 · release 250 ms · confirm 2 frames`, `grab_hold_ms 500`.

### Not verified

- Still no camera run: the device is in use by another application. The
  orientation gate, the new step size and the 0.58 grab entry are all verified
  against the modelled hand and the existing fixtures, not against this hand. The
  `Peace facing` row exists so a refused sign can be diagnosed from one glance
  rather than another round of guesswork.
- Whether 0.11 per window is the right *feel*; it is a taste number, now easy to
  move because every test derives its distances from `config.switch_step`.

---

## 2026-11-18 (fifty-eighth pass) — The peace sign, redefined as "two fingers up, two fingers down"

Requested: *"The peace sign is fundamentally wrong. It only works when I cross my
fingers. Look up what a peace sign looks like. The 3 pinch on my left hand is not
very responsive."*

### What a peace sign is

Index and middle extended, ring and pinky folded, fingers apart, either hand,
thumb anywhere. That is the entire definition, and the detectors were checking it
in a way that only agreed with a *jammed* hand.

### Why crossing the fingers was the only thing that worked

The pose was decided by one measurement: a curl ratio per finger, tip-to-knuckle
span divided by the knuckle bone. A folded fingertip is **hidden behind the
palm**, so MediaPipe's depth for it is a guess, and the guess commonly lands in
front of the palm instead of behind it. The ratio then measures a long span
through space and reports the folded finger as *extended*, so `outer_avg >= 0.40`
failed and a perfectly normal V sign was rejected. Crossing the fingers changes
what the estimator resolves - the tips overlap and the depth guess becomes
consistent - which is exactly why the unnatural pose was the one that registered.

That is a testable claim, not a story, so it is now a test. `peace_hand_model.py`
builds a hand with real proportions, bends it at the joints, rotates it in 3D and
*then* projects it, and `with_depth_error()` pushes the hidden fingertips towards
the camera the way the estimator does. Against the old rule that reproduced the
report exactly: **10 of 45 hand angles accepted**, so most of the time a V sign
did nothing unless the fingers were crossed. `tools/peace_probe.py` prints it.

### The fix: a second, independent reading

`peace_sign_pose` now accepts the pose if **either** reading says "two up, two
down":

* `finger_curls()` - the old tip-to-knuckle ratio.
* `finger_reach()` - new: each fingertip measured against the **same** wrist and
the **same** palm length, in palm lengths. An extended finger reaches ~1.9, a
folded one ~1.0, so one bad depth guess can only move its own number.

Reach is only trusted from metric world landmarks: in the image projection a hand
tipped towards the camera foreshortens all four fingers and the numbers stop
meaning anything, while the curl reading still copes there. Gates:
`PEACE_EXTENDED_REACH = 1.65`, `PEACE_FOLDED_REACH = 1.52`, plus a 0.25 margin
between the pairs.

Accepting either reading cannot let a non-V in: open hand, fist and three fingers
up are rejected by *both* readings, which the tests check at every angle. Swept
over pitch ±60°, yaw ±40° and roll ±30° the new rule is correct at all 189 angles
for every one of the five poses.

### Diagnostics that answer the next report

The status payload now carries `peaceReach` ("2.0 1.9 0.9 1.0", index → pinky, in
palm lengths), shown as a **Peace reach** row. If a V sign ever fails again, that
row says which finger disagreed, and whether the folded pair is reading near 1.0
(reach) or near 1.9 (a depth error the curl reading cannot see).

### The left three-finger pinch

Three things were eating it, none of them the pose itself:

1. **The palm-facing gate is gone.** `pinch_palm_ok = left_dot <= 0.30` replaced
the whole hand with `None` whenever the wrist rolled past 30°, which a pinch does
constantly as the hand travels. `left_dot` is the least steady number in the set
and it told us nothing the pinch's own metrics do not: thumb-to-index and
thumb-to-middle distances in hand widths, plus the ring/pinky curl. Recorded and
still published (`leftPalmDot`, new **Left palm** row) but it no longer vetoes.
2. **The fist veto fired while the pinch was forming.** The three-finger pinch
bends the index towards the thumb, which the fist detector reads as a half-closed
hand, so on the frames *before* the latch closed the veto silenced the latch and
it started over. The veto now needs `FIST_VETO_CURL = 0.72`, a deliberate balled
fist, rather than the shared 0.65 gate.
3. **The latch itself.** Entry 0.45 → 0.50, hold 0.70 → 0.78, smoothing 80 ms →
50 ms. Measured on the fixtures, a real pinch reads 0.04 / 0.08 against an entry
gate of 0.50, and a fist reads 0.37 / 0.70 with ring and pinky fully curled - so
the distance gates were never what refused the fist, the outer curl was (1.0
against a 0.85 gate), and the hold gate can therefore be generous. New test
`test_the_pinch_latch_survives_a_finger_that_relaxes` walks the middle fingertip
out to 0.73 and asserts the switcher stays open; that pose failed under the old
0.70 hold gate.

### Verified

- `python -m pytest services/gestures/tests -q` → **174 passed** (161 → 173 with
the new pose suite, +1 for the relaxed-pinch latch).
- `python tests/test_gesture.py` → **357 checks, 0 failed**.
- `python tools/peace_probe.py` → every pose PASS; depth error: curl-only 21/45,
reach+curl 45/45.
- `npm run typecheck` clean; `npm run build --workspace=packages/desktop` clean.
- `pyflakes` clean on the service, the geometry package, both test files and the
probe.
- Service constants read back from a real import: `PEACE_HOLD_MS 3000`,
`FIST_VETO_CURL 0.72`, latch gates `0.50 / 0.78 / 0.85 / 50 ms`,
`PEACE_EXTENDED_REACH 1.65`, `PEACE_FOLDED_REACH 1.52`.

### Not verified

- **Nothing was run against a camera this pass.** The camera is in use by another
application, so the service was not started and no live frame was read. The pose
is verified against a projected hand model, which is a model - the numbers on this
user's hand may still differ, and the `Peace reach` row exists precisely so that
the next report can say how.
- Whether the pinch now *feels* responsive; the thresholds moved in the reported
direction, but "responsive" is a hand-on-hour judgement.

---

## 2026-11-18 (fifty-seventh pass) — Natural V sign, 3 s hold, a swipe that stays on one desktop, and both hands at once

Requested: *"The peace sign doesn't register - it only works when I lift the right
hand and cross my fingers. Make the hold 3 seconds instead of 5. Desktop
switching is too sensitive, even a slight movement of my fist changes the
desktop, and sometimes it isn't picked up at all. And both hands must work at
the same time: while the left hand holds the switcher open, the right hand should
be able to point at a preview and click its close button."*

### The peace sign

Two separate reasons it only worked with a rigid, crossed right-hand V.

1. **The shape gate.** `peace_sign_pose` demanded `curl < 0.42` on the raised
   fingers - almost straight. A relaxed V measures about 0.50, which is why the
   fingers had to be jammed together and pushed out. The raised side is now
   `< 0.55`, the folded side `< 0.40`, and - the part that actually identifies a V
   sign - the two halves must *differ* by `min_separation = 0.20`. A flat open
   hand and a fist both fail that difference test without needing tight absolute
   thresholds. Tests: a relaxed un-crossed V (0.50 / 0.52 / 0.85 / 0.88) is
   accepted; a lazy flat hand (0.45 / 0.48 / 0.30 / 0.28) is rejected.
2. **The palm gate.** The service required `palm_camera_dot` to have the correct
   sign *for that hand* before it would even look at the pose. Left and right
   palms wind opposite ways, so a V sign held with the palm not squarely at the
   camera - the natural way people hold it - was discarded before the shape was
   ever measured. The gate is gone: every detected hand is scanned, the first V
   wins, and `peaceHand` reports which one it was.

`PEACE_HOLD_MS` is now 3000 (was 5000) and the flicker grace 400 ms (was 300),
so one dropped MediaPipe frame no longer restarts the count on a 30 fps stream.
The user-facing copy in the Gestures page now says three seconds.

### Desktop switching: too sensitive, then too dull

`desktop_step` was 0.12 of the frame, which is roughly a wrist twitch. It is now
0.22, and `desktop_cooldown_ms` 260 ms so a fast sweep cannot commit two desktops
in one frame.

While reconciling the tests, a real defect fell out of the arithmetic: a sweep of
*exactly* one step divides to `0.9999999999999999`, so `abs(progress) < 1.0` was
true and the commit was skipped. The user had to travel further than the step for
anything to move - which is exactly what "the range is too slow" feels like. Both
the desktop commit and the window-switcher step now compare against
`1.0 - 1e-9` / `step - 1e-9`.

### "Sometimes it isn't picked up at all"

The left hand was being deleted from the frame while it was mid-swipe (the palm
check now only records `left_dot` instead of dropping the hand), and a relaxed
fist was flickering in and out of the strict `FIST_CURL_THRESHOLD`. `LEFT_SWIPE_CURL
= 0.52` is used for the swipe while the strict 0.65 gate still drives the pinch
veto, so a fist reads as a fist for the swipe without letting a resting hand
cancel a pinch. The fist veto itself is now `raw_fist and not pinch_latched`.

### Both hands at once

- `HANDS_OVERLAP_DISTANCE` was 0.18 - about one hand width - so the left hand
  vanished the moment the right hand came near it. It is 0.06, which only catches
  genuinely overlapping hands.
- The switcher's own palm gate went from `left_dot <= 0.05` to `<= 0.30`, so a
  three-finger pinch held comfortably is not rejected for its angle.
- `ipc.ts` dropped **every** pointer press while the switcher was open, on the
  grounds that Alt was held and a click would land on whatever the switcher would
  activate. That is true of the desktop, and it is not true of ORBIT's own
  window - which is where the previews and their close buttons live. A press that
  lands inside ORBIT's own bounds now goes through (`pointInOwnWindow`); one that
  does not is still dropped. The cursor still follows the right hand only
  (`pick_hand_index(..., prefer="Right")`), so the left hand's pinch cannot steal
  it.
- New regression test `test_the_right_hand_keeps_working_while_the_switcher_is_open`:
  the left hand opens and holds the switcher while the right hand moves and
  pinches. It asserts the pointer moved past 0.40, a `pointer.press` fired, and
  the right hand did not step the switcher.

### Cursor feel

`POINTER_GAIN` came down to 0.60 (the cursor was too fast to aim) with an
adaptive smoothing filter: heavy when the hand is still, nearly off when it is
travelling, because "steady for aiming" and "not lagging behind" are opposite
requirements that one alpha cannot satisfy. `FIST_CURL_THRESHOLD` went 0.55 →
0.65 so a hand folded at rest stops grabbing and swiping.

### The test suite was lying

`services/gestures/tests/test_gesture.py` records every assertion through
`check()` instead of raising, so the standalone runner can print one readable
table. Under pytest that meant a failing check was collected, ignored, and the
run reported **green**: 161 passing tests while 22 real checks were failing.
Added `test_every_check_passed`, which reads the result table and fails the run.
The message is the whole list, so a regression cannot hide again.

The 22 failures were then reconciled one by one: the pointer sweep/lift/edge
constants were stale against the new gain (ranges widened, gain-scaled shift
recomputed as 0.71), the switcher now needs three confirmation frames (the test
asserted two), the grab tests stopped before `grab_hold_ms = 650`, the desktop
tests used absolute distances below the new 0.22 step, and the "loose cup" fixture
sat at 0.42 curl, i.e. *below* the new fist gate - the test is about the extended
index, so the fixture was closed to ~0.72 rather than the gate being lowered.
Where the test was about travel, the distances now come from `config.desktop_step`
/ `config.switch_step` instead of magic numbers, so moving the sensitivity knob
cannot silently turn those tests into tests of the knob.

### Also

- `peaceDot` / `peacePalmOk` are gone from the status payload, `gestures.ts`,
  `env.ts` and the Gestures page; the single `Peace pose` row now names the hand
  ("V sign · left hand") or says "no V sign".
- Removed six unused imports from the test file.

### Verified

- `python tests/test_gesture.py` → **354 checks, 0 failed**.
- `python -m pytest services/gestures/tests -q` → **163 passed** (161 + the honesty
  test + the both-hands test).
- `npm run typecheck` clean; `npm run build --workspace=packages/desktop` clean.
- `pyflakes` clean on `serve.py`, `orbit_gestures/*` and the test file.
- `node --check` on every `tools/*.mjs`.
- `npx electron tools/peace-hud-smoke.mjs` → **PASS** (pill at 16 px from the right,
  17 px from the top; 62 % hold state; `GESTURES OFF` flash).
- `npx electron tools/hud-smoke.mjs` → **PASS**.
- Service constants read back from a real import: `PEACE_HOLD_MS 3000`,
  `PEACE_GRACE_MS 400`, `LEFT_SWIPE_CURL 0.52`, `desktop_step 0.22`,
  `desktop_cooldown_ms 260`, `desk_release_grace_ms 150`, `switch_step 0.14`,
  `HANDS_OVERLAP_DISTANCE 0.06`.

### Not verified (needs the camera and a hand)

- That a relaxed, un-crossed V sign actually reads `< 0.55` / `> 0.40` on this
  hand, and that 0.20 separation separates a V from a flat hand *in practice*.
  If the pill still does not appear, the `Peace pose` row is the first thing to
  read: "no V sign" means the shape gate, and no row update at all means the
  hand is not being tracked.
- How the new 0.22 step feels when sweeping a desktop; this is a taste number and
  it may want another pass.
- That a physical click on each Gestures-page checkbox works.
- The switcher-plus-right-hand click against the real Windows switcher, and
  whether a released Alt after an ORBIT click behaves (the shell may close its own
  switcher when the click lands).
- No live camera launch this pass: port 8790 was already held by a running
  instance of the app, so I did not start a second service over the user's
  session.

---

## 2026-11-18 (fifty-sixth pass) — Peace sign is now the real gestures switch, with a top-right counter

Requested: *"If I make a peace sign with either hand, there should be an
indicator that goes on the top right of my screen and once I hold it for 5
seconds it should disable all gestures. It should still track but gestures wont
do anything... In the gestures screen there are 2 checkboxes... Change that to
enable tracking and enable gestures."*

### What the peace sign now does

The hold used to flip a private `_gesture_paused` flag inside the Python service,
which the desktop knew nothing about: nothing on screen changed, and the
checkbox stayed ticked. It now calls `machine.disarm()` / `machine.arm()` — the
same switch the Enable gestures box writes and the same one the desktop already
honours (it drops pointer frames and releases presses, drags, the window
switcher and dictation on `armed: false`). One flag, so the overlay, the
checkbox and the state machine cannot disagree.

`machine.disarm()` is also the right moment to clean up: it emits the pointer
release, the window release and the dictation stop itself.

### The counter

New overlay `packages/desktop/src/main/peace-hud.ts`: top right of the primary
display, click-through, never focused, same construction as the left-hand pill.
It shows the percent of the five seconds while the pose is held (so "the timer
is broken" can be told apart from "the pose is not recognised" — no pill at all
means the hand is not being read as a peace sign), and announces GESTURES OFF /
GESTURES ON when the hold completes.

The desktop cannot tell a real toggle from the arm-on-start it performs itself
just by watching `armed`, and it has to persist the choice so a camera restart
does not hand control back. The service therefore stamps `peaceToggle` (its own
monotonic clock) once per completed hold, and the main process acts on each
stamp exactly once: persist `gestureArmedByDefault`, flash the overlay.

### The two checkboxes

| Was | Now |
|---|---|
| Enable hand control (arm/disarm) | **Enable gestures** — same arm switch, and what the peace sign flips |
| Control the real Windows pointer | **Enable tracking** — starts/stops the service, so the webcam is released when off |

`gestureTrackingEnabled` is a new preference, so an unticked box survives a
restart; `App.tsx` waits for the stored value before starting the camera (it
used to start unconditionally and stop a moment later, opening and releasing the
webcam on every launch with tracking off).

Settings version 3 migrates two things: a stored `systemPointer: false` becomes
true (its checkbox is gone, and leaving every gesture silently dead with no
switch to undo it is the exact trap v2 had to fix), and tracking defaults on.

### Verified

- `npm run typecheck` clean, `npm run build` clean, `pytest services/gestures/tests` → 161 passed, pyflakes clean, `node --check` on every `tools/*.mjs`.
- New `tools/peace-hud-smoke.mjs` builds the real overlay and asserts its window
  sits at the top right: bounds `{x:1197,y:17,w:323,h:99}` against a work area of
  `1536x816`, i.e. 16 px from the right edge and 17 px from the top. The 62 %
  hold state, the 62 %\u2011wide bar and the GESTURES OFF announcement were read
  back out of the page, and the rendered pill was checked visually.
- Arm/disarm over the service socket: `machine.armed` true then false, with
  `paused` following it, which is the exact call the peace toggle now makes.
- Live 45-second launch with `gestureArmedByDefault` pre-set to false: the
  service connected and tracked at 28 fps while reporting `armed: false`,
  i.e. "still tracking, gestures do nothing". Settings were restored afterwards.
- `Settings` migration exercised directly: a v2 file with `systemPointer:false`
  loads as version 3 with pointer control on, and a written
  `gestureTrackingEnabled:false` survives a reload.
- `tools/hud-smoke.mjs` still passes, so the left-hand pill and the new one
  coexist.

**Not verified:** a real hand making the peace sign (no camera in this session),
and one physical click on each new checkbox. The pose maths, the either-hand
scan and the 5 s hold are unchanged from the fifty-fourth pass, which is also
still unproven on hardware.

---

## 2026-11-18 (fifty-fifth pass) — Full sweep: six defects found by running the app, its log and its dev tools

**Symptoms reported:** "everything is acting up".

Evidence used instead of guessing: the existing `orbit.log` (5817 lines of real
sessions), a fresh 45-second launch of `npm run start:fast`, the preflight
(`npm run check`), the PowerShell helper probe, the HUD and carry harnesses, and
a new headless smoke run of the gesture service.

| Where | Defect | Fix |
|---|---|---|
| `ipc.ts` | `ownCaptionButton()` was written to let Minimize/Maximize through and refuse only Close, but **nothing called it** - both click paths still used the old band-wide `isOwnCaptionButton()`. The log has 20 `Ignored a hand click on ORBIT's own window buttons` lines, which is the reported "even minimizing doesn't work". | Replaced with `blocksOwnCaptionClick()`, which refuses Close (and says so via the HUD) and lets the other two through. Removed the dead guard. |
| `machine.py` | Releasing the three-finger pinch closed the hand into what the tracker calls a fist, and the sideways travel from the switcher was still banked as desktop-swipe travel. Real log: `desktop.switch right` 56 ms after `left three-finger pinch off`, underneath the switcher that was still committing. | `_reset_desk_travel()` while the pinch is held and for `switch_settle_ms` (400 ms) after it commits. |
| `serve.py` | Every frame the fist detector fired on a held pinch, the service fed `None` to the pinch latch, which switched the switcher off and on again - the log shows `window.cycle.start` four times in five seconds, so the shell's Alt+Tab flashed. | A fist only vetoes the pinch when the pinch is not already latched on; once on, the fingertips have to move away to release it. |
| `gestures.ts` / `env.ts` / `GesturesPage.tsx` | `leftThreePinch`, `leftInFront` and `leftDistance` were sent by the service and dropped by the main process, so the page could not show whether a left-hand pose was even seen. | Parsed, typed and shown: a badge and two diagnostic rows. |
| `tools/hud-smoke.mjs` | The tool hung forever and wrote no report: it awaited `app.whenReady()` at the top level of an ESM entry point, and Electron defers `ready` until that module finishes evaluating. | Everything runs inside `app.whenReady().then(...)`; the run now prints and asserts `PASS`. |
| `env.ts` | `peaceDot`/`peacePalmOk`/`peacePoseOk` were rendered but missing from the renderer's `GestureStatus` (`tsc` error). | Added. |

Also removed three unused imports in `serve.py`.

**Verified this pass:**

- `npm run typecheck` clean (shared, server, desktop main, desktop renderer, receiver).
- `npm run build` clean; `npm run check` preflight clean.
- `python -m pytest services/gestures/tests -q` → **161 passed** (new regression test for the switcher/slide leak; confirmed it fails with the fix disabled).
- Gesture service boots and runs the camera loop with no traceback (`timeout 20 python services/gestures/serve.py`).
- `node tools/helper-probe.mjs` → helper compiles, `READY`, grabs a window, returns bounds.
- `npx electron tools/hud-smoke.mjs` → `PASS`; `solo-layout-check.mjs` → panel fills 1024x768 exactly; `carry-preview.mjs` → overlay aligned with the dragged window.
- 45-second live launch of the full stack: server, receiver port, desktop and gesture service all came up, connected, and shut down cleanly with no errors in `orbit.log`. Two harmless `ECONNREFUSED` retries happen while Python imports MediaPipe (≈4 s).

**Not verified:** the iPad-facing paths (WebRTC cast, pose/gaze from the tablet) still need a real iPad, and the caption-button fix needs one hand click on Minimize to confirm the zone maths against the real window frame.

---

## 2026-11-17 (fifty-fourth pass) — Peace sign: implemented on either hand, with UI progress and a flicker grace window

**Scope:** `services/gestures/orbit_gestures/geometry.py`, `services/gestures/serve.py`, `services/gestures/tests/test_gesture.py`, `packages/desktop/src/main/gestures.ts`, `packages/desktop/src/renderer/env.ts`, `packages/desktop/src/renderer/pages/GesturesPage.tsx`

Implements the fifty-third pass spec. Corrections to that diagnosis, from reading the code:

- The working-tree peace block referenced `left_hand`, `left_dot`, `peace_palm_ok` and
  `peace_pose_ok` **before** any of them were defined. That is a `NameError` on the
  first frame the loop reaches the block, and the frame loop has no `try` around it,
  so the whole tracking task dies. This, not "dynamic imports in the loop", is the
  likely cause of the slowdown/dead preview: there are no imports inside the loop
  (`pyflakes` clean, only three pre-existing unused geometry imports at module level).
- The predicate was also tuned for a perfect pose: extended < 0.30 / folded ≥ 0.60.
  A real V sign leaves the ring finger half-following the middle one, so detection
  rarely fired even on the right hand.

**Changes:**

| File | Change | Reason |
|---|---|---|
| `geometry.py` | `peace_sign_pose` defaults 0.30/0.60 → 0.42/0.45; requires one outer finger genuinely folded, both at least near-folded, and the outer pair averaged | A natural V sign was rejected. Still rejects an open hand, a fist and a three-finger pose |
| `serve.py` | Peace check scans **every** hand in `result.hands` instead of only the right-hand `hand`/`world_hand` | A lone left hand could never see the pose; the cursor is right-hand-only by design |
| `serve.py` | Per-hand palm sign: right hand palm-facing is `dot > 0.10`, left hand is `dot < -0.10` | `palm_camera_dot` is a raw cross product, so the two hands wind opposite ways |
| `serve.py` | `PEACE_GRACE_MS = 300` dropout grace + `_peace_last_seen_ms` | One dropped MediaPipe frame used to reset the whole 5 s countdown |
| `serve.py` | `_peace_latched`: after a toggle the hold must be released (300 ms unseen) before counting again | Holding the sign for 10 s used to pause then immediately resume |
| `serve.py` | Status payload reports `peaceDot`, `peacePalmOk`, `peacePoseOk` from the scan | These were undefined names in the status dict |
| `main/gestures.ts` | `GestureStatus` + `normaliseStatus` carry `paused`, `peaceProgress`, `peaceDot`, `peacePalmOk`, `peacePoseOk` | The service was already sending them; the main process dropped them, so the renderer could not show anything |
| `renderer/env.ts` | Same fields, optional | Renderer has its own copy of the type; optional keeps an older main process parseable |
| `GesturesPage.tsx` | "PAUSED — actions off…" badge, "Peace sign hold N% — pausing/resuming" badge, and a banner with a progress bar above the grid | There was no feedback at all for a gesture whose whole job is to change state |
| `test_gesture.py` | New `make_peace_hand` fixture + `test_a_peace_sign_is_recognised_with_a_relaxed_ring_finger` | The predicate had no tests: relaxed V, tight V, lopsided V, open hand, fist, three-up, no hand |

**Verified:** `python -m pytest services/gestures/tests -q` → **160 passed**; `npm run build --workspace=packages/desktop` → main `tsc` plus Vite renderer build clean; `pyflakes` on `serve.py` and `geometry.py` shows no undefined names.

**Not verified:** no camera run, so the two live assumptions are unproven — that a real left-hand V sign reads `dot < -0.10` on this build, and that 0.42/0.45 is loose enough for the user's own hand. Watch the Gestures page's `peaceDot`/`peacePalmOk`/`peacePoseOk` rows on the first real attempt; if `peacePoseOk` stays false the curl thresholds need another pass, and if `peaceDot` stays positive on the left hand the sign convention is inverted on this camera.

---

## 2026-11-17 (fifty-third pass) — Root-cause diagnosis & spec: Peace sign on either hand, HUD indicator & gesture latency

**Scope:** `services/gestures/serve.py`, `orbit_gestures/geometry.py`, `packages/desktop/src/main/gestures.ts`, `packages/desktop/src/renderer/pages/GesturesPage.tsx`

**User feedback:** Everything is slow, gestures are unreliably identified, peace sign fails completely on left hand, and no indicator exists in the UI preview.

**Root cause analysis:**
1. **Left-hand peace sign was structurally impossible:** `pick_hand_index` defaults strictly to `"Right"`. If only the left hand was in view, `hand` was `None`. At line 830, `left_hand` was referenced before its definition at line 940. Furthermore, even if defined, the orientation check used right-hand positive dot product (`dot > -0.20`), whereas left-hand camera-facing produces negative dot product.
2. **Missing UI indicator:** Neither `packages/desktop/src/main/gestures.ts` (`GestureStatus` interface & `parseStatus`) nor `GesturesPage.tsx` parsed or rendered `peaceProgress` or `paused`. The WebSocket payload had the fields, but Electron desktop main discarded them.
3. **Flicker dropout without grace window:** Any single dropped frame reset `self._peace_start_ms` to `None`, canceling the 5-second countdown instantly.
4. **Latency / Framerate drops:** In-loop dynamic imports and unbuffered stderr debug logging inside the high-frequency MediaPipe tracking loop choked the event loop.

---

## 2026-11-17 (fifty-second pass) — Fix glitchy desktop/window switching

**Scope:** `services/gestures/orbit_gestures/machine.py`, `services/gestures/serve.py`

**Symptoms:** Desktop switching fires too fast/multiple times; window switcher opens accidentally; fist flickers reset travel mid-swipe.

**Root causes & fixes:**

| File | Change | Reason |
|---|---|---|
| `machine.py` | `desktop_cooldown_ms` 120 → 220 ms | Cooldown was too short; rapid fist movement fired multiple desktop switches |
| `machine.py` | `switch_step` 0.09 → 0.14 | Window switcher triggered on tiny hand trembles; now needs 14% screen-width movement |
| `machine.py` | `switch_release_ms` 200 → 350 ms | Switcher closed too fast on a brief dropout while still pinching |
| `machine.py` | Switch confirmation 2 → 3 frames | Single stray frame was opening the Alt+Tab switcher |
| `serve.py` | `LEFT_CLOSED_HOLD_MS` 200 → 350 ms | Fist flickered open every few frames during sweep; hold window too short, travel kept resetting |
| `serve.py` | Left-hand orientation gate 0.20 → 0.30 | Slightly more tolerant for outstretched fist swipe, but saves `left_dot` for pinch check |
| `serve.py` | Pinch-specific palm gate: `left_dot ≤ 0.05` | Window-switcher pinch now requires palm to face camera; fist swipe is unaffected |

**Verified:** `py -3 -c "import ast; ..."` → OK for both files. Restart gesture service to apply.

---

## 2026-11-17 (fifty-first pass) — Peace sign pause toggle

**Scope:** `services/gestures/orbit_gestures/geometry.py`, `services/gestures/serve.py`

**Requested:** Hold a peace sign (index + middle extended, ring + pinky curled) for 5 seconds
in front of the camera — with palm facing the camera — to toggle gesture pause mode. While
paused, tracking continues but no computer actions fire (no cursor, no clicks, no grabs, no
left-hand desktop switching). The same gesture re-enables. Progress indicator broadcast
so the UI can display 0–100%.

**Changes:**

| File | Change |
|---|---|
| `geometry.py` | Added `peace_sign_pose()` function after `fist_centre()`: index+middle curl < 0.30 extended, ring+pinky curl ≥ 0.60 curled. Thumb state ignored. |
| `serve.py` | Added `PEACE_HOLD_MS = 5000` constant after `INTENT_HOLD_FACE_DISTANCE`. |
| `serve.py` | Added `self._gesture_paused = False` and `self._peace_start_ms: int | None = None` to `__init__`. |
| `serve.py` | Imported `peace_sign_pose` from `orbit_gestures.geometry`. |
| `serve.py` | Inserted peace-sign hold timer block between intent-gate and `pointer.hand_visible` branch. Only active when intent gate is on (palm facing camera) so casual V-signs don't toggle. |
| `serve.py` | Added pause suppression: when `_gesture_paused`, pointer and fist are zeroed, left-hand pinch latch reset, `left_index = None` skips all left-hand processing. |
| `serve.py` | Added `"peaceProgress"` and `"paused"` fields to both pointer (high-rate) and status (12 Hz) broadcasts. |

**Verified:** `py -3 -c "import ast; ast.parse(...)"` → OK for both files.

**Restart required:** Gesture service only (`services/gestures/serve.py`). No Electron rebuild needed.

---

## 2026-11-17 (forty-second pass) — Alt+Tab from three fingers

**Scope:** `packages/desktop`, `services/gestures`

Requested: "If I pinch with 3 fingers on my LEFT HAND it should be like pressing
alt + tab, or basically using 3 fingers and scrolling on the trackpad where you
can easily switch between different windows."

### The shell does the switching, not an imitation of it

The gesture could have drawn its own list of windows and moved a window itself.
That would have been wrong in a way that is obvious the first time it is used:
the shell's switcher is ordered by recency, and it is the list the user already
knows. So the desktop holds the real **Alt** key down (`keybd_event`) and taps
**Tab**: opening the pinch sends `A`, every sideways step sends `J ±1`, and
letting go sends `N`, which releases Alt and activates the highlighted window.
Windows has drawn and highlighted the switcher for thirty years; there was
nothing to gain by reimplementing it.

The service reports three events — `window.cycle.start`, `.step` and `.end` —
and the left hand is recognised with the *same* three-finger pose the right hand
already uses for scrolling (`geometry.three_finger_pinch`). The pinch must hold
for two frames before the switcher opens, so one misread frame cannot flash the
whole desktop switcher on screen.

A sideways slide of `switch_step` (0.09 of the frame) moves one window, and the
anchor re-bases by exactly one step each time — so a long continuous slide
walks several windows instead of stopping after one, and reversing direction
walks back. The hold is the point: the switcher stays open until the hand lets
go, exactly like holding Alt with a keyboard.

### The dead path that would have made it do nothing

The first wiring computed the pinch in `serve.py` but only sampled the left
hand's position when it looked like a **fist**. The switcher needs that position
to measure sideways travel — and a pinched hand is deliberately *not* reported as
a fist, or it would switch desktops underneath itself. So `left_pointer` stayed
`None`, the machine never got a frame to open on, and the feature would have
been invisible on hardware. A pinched hand now takes its own anchor.

The machine also suppresses the desktop swipe directly while pinched, rather
than relying only on `serve.py` having zeroed the fist flag: a frame that reads
as both poses can still only drive the switcher.

### Alt is a global modifier, so every exit has to release it

`windowCycleOpen` in `ipc.ts` is the desktop's own record of a held Alt. It is
released by the `end` event, but also by a service stop, a bridge error, a
`gesture.reset`, a disarmed pointer frame, restart/stop/disarm from the UI, and
the helper's own `dispose()` (which writes `N` before quitting). A missed
release would leave Alt jammed in the OS input queue and turn the user's next
keystroke into a menu shortcut.

While the switcher is open, pointer presses, the wheel, desktop slides and
dictation are ignored: Alt belongs to the switcher, and a click underneath it is
never what the user meant.

### Verified

- `py -3.13 services\gestures\tests\test_gesture.py` — **302 passed**. New tests
  cover the two-frame open, a sub-step nudge doing nothing, a backward step, a
  long slide stepping repeatedly, a single close on release, a hand read as
  both fist and pinch never switching desktops, and both sides of the new
  left-hand pinch gate (folded pinch accepted; fist and open hand refused).
- `npm run typecheck` — clean.
- `npm run build:main -w @orbit/desktop` — clean.
- The helper's `A`/`J`/`N` commands were driven directly: the switcher opened,
  stepped twice, and Alt was measurably released afterwards.

### The first hardware attempt did nothing, for two reasons

**The pinch was never recognised.** The service reused the right hand's scroll
detector. That detector requires the index to stay nearly straight
(`curl < 0.40`) because on the right hand a folded index is the *fist* that
grabs a window. A real pinch bends the index to bring its tip to the thumb; the
fixture for that pose measures curl ~1.0 and was rejected on every frame. The
left hand has no cursor, so there was nothing on screen to say the pose was
being discarded — it simply did nothing. `geometry.left_three_finger_pinch` now
allows the folded index, keeps the ring/pinky-open rule (the left hand's
competing gesture is the balled fist, where all four fingers curl), and still
requires the middle tip to meet the thumb, which is what keeps a fist out.

**The first helper build did not compile at all.** The new `VK_TAB` and
`VK_SHIFT` constants duplicated two that already existed further down
`OrbitMouse`. `Add-Type` rejected the whole class, so the helper never started
and *every* pointer gesture was dead, not just the switcher. The duplicates are
removed and the helper is now probed for `READY` after every change.

The switcher also gained a watchdog: if the hand stops moving for 20 seconds it
commits, and if the helper exits while Alt is held it re-spawns one just to
release the key. A global modifier left down would make every click and
keystroke misbehave long after ORBIT is closed.

Not yet verified on hardware: whether the pinch is comfortable to hold, and
whether 0.09 per window is the right sensitivity for this camera. Those are
tuning questions for the first real session, not correctness ones.

### The second hardware attempt: recognised, but never two frames in a row

With the detector fixed, the live log showed the pinch turning **on and off
every 40–80 ms**: `on ... index=0.34 middle=0.34`, then `off ... index=0.59`, then
`on` again. The service had logged 82 of those transitions in two minutes and
the switcher still never appeared, because it deliberately waits for two
consecutive pinched frames and the raw gate never produced two.

The measurement is just too noisy to threshold. MediaPipe moves the thumb tip by
most of a hand width between frames when the hand rolls, so a real pinch crosses
a fixed distance gate in both directions. The decision now goes through
`geometry.PinchLatch`: exponential smoothing with a 120 ms time constant (so it
does not change with the camera's 8–27 fps) plus hysteresis (0.55 to start,
0.80 to keep). A missing hand still reports off immediately; it keeps the
smoothed history for 400 ms so a one-frame detector dropout does not restart
from a raw spike. A simulation of the service pipeline with the same jitter
produced one start, five steps and one end where the raw gate flipped on 29 of
30 frames.

Three further bugs came out of the same log:

- **The middle-finger margin was too strict.** The first version rejected any
  pinch whose middle tip sat more than 0.12 hand widths further from the thumb
  than the index tip. The middle finger is longer, so a comfortable pinch does
  exactly that; the margin is gone and both tips only have to meet the thumb.
- **One dropped frame ended the switcher.** Releasing Alt on the first frame the
  detector lost the left hand released the shell switcher and re-opened it on the
  next frame, strobing it. There are now two waits, because the two losses mean
  different things: a hand that is *visible* but no longer pinched is a
  deliberate release and commits in 200 ms, while a hand that has vanished from
  the frame is usually the tracker (300-400 ms at a time here) and keeps the
  switcher open for 800 ms. The same tolerance protects the two-frame open
  confirmation, which used to be reset by the first missing frame. A missing hand
  is also the reason the *fist* state flickered: the held-closed window now runs
  outside the "hand visible" branch, so a dropped frame no longer resets the
  desktop swipe mid-motion.
- **The diagnostic log printed the wrong numbers.** It printed raw 2D curls while
  the gate judged smoothed, 3D-preferred values, so a logged reject could look
  like it should have passed. It now prints the latch's values and says
  "hand lost" when that is the reason.
- **The pinch's HUD never drew on the first gesture.** The overlay window is
  created lazily, so the first draw landed before the page had loaded and was
  dropped; the pinch pill is static, so no later frame redrew it. The HUD now
  keeps the newest pending draw and runs it on `did-finish-load`.

`py -3.13 services\gestures\tests\test_gesture.py` — **337 passed**, including a
jitter stream that must latch on without chattering, a fist that must never latch,
the two different release waits, the widened middle-finger rule, two pinched
frames straddling a dropped one, and a fist on the chin that must do nothing.

On hardware the shell switcher now opens from the pinch and steps through windows:
the first successful attempt logged `window.cycle.start`, three
`window.cycle.step` events while the hand slid, and one `window.cycle.end`.

### A fist on the chin is not a gesture

Requested: "ensure that it can differentiate between me keeping a fist in front of
me and me say rest my fist on my chin. I need it to only switch desktops or
windows if I keep my fist in front of me."

The desktop swipe had deliberately dropped the mouth-distance band because its
*upper* edge (3.5 face widths) rejected a fist held out to the side, where a swipe
starts. That threw away the useful half of the band with it. There is now a lower
bound and no upper one: `geometry.left_hand_in_front` measures the middle of the
closed hand against the mouth and refuses anything closer than 1.10 face widths.
A fist resting on the chin sits at 0.6-0.9; a fist held in front, at the chest, or
out to the side is 1.2 or more. The same rule gates the three-finger pinch, so a
pinched hand at the mouth cannot open the Alt+Tab switcher either. With no face -
or a face too far away to measure - the hand counts as *in front*, because
refusing would cancel a swipe every time the face tracker dropped a frame.

The status stream now carries `leftInFront` and `leftDistance`, and the pinch
transition line prints `dist=`, so "why did nothing happen?" can be answered from
the log. (A fist at the chin is supposed to do nothing; the number says whether
that is what occurred.)

### A dropout must not be shortened by one visible frame

The switcher's two release graces were recomputed from the *current* frame, so a
single "hand visible but not pinched" frame during a long dropout changed the wait
from the 800 ms missing-hand grace to the 200 ms release grace and measured it
from the start of the dropout - closing a switcher the user was still holding. The
grace is now chosen when the loss happens; a visible release starts its own short
countdown, and a resuming pinch cancels both.

One thing that is *not* a code fault but looked like one: ORBIT came back
**disarmed** after a restart (`gestureArmedByDefault` is false), so every gesture
was measured and then discarded. The service reports `armed: false, phase:
inactive` in its status stream. Arming it made the same pinch work immediately.

---

## 2026-11-17 (forty-first pass) — the iPad was answering for the laptop

**Scope:** `packages/desktop`, `packages/receiver`, `services/gestures`

Reported, in one message: laptop cursor movement is "way worse", window dragging
is "VERY glitchy", desktop switching "still doesn't work", and the left hand needs
a visual indicator again. Only the iPad was supposed to change.

### Both regressions had one cause

The iPad's gaze opinion was being checked *before* the laptop's own. That ordering
was introduced to make the transfer reliable, and it is wrong for everything else:
the iPad sits on a stand in front of the user, so its camera sees a face for the
whole session. Once it said "looking at the tablet", every pointer frame was
routed to the tablet - `releaseOsPointer()` and `endWindowDrag()` ran on it, and
the cursor stopped following the hand for as long as the state lasted. That is
the cursor feeling worse and the drag breaking up, in one line of precedence.

The laptop's own router measures the head from the laptop camera on every frame,
so it now decides whenever it has an opinion. The iPad is a witness that speaks
only when the laptop camera has no face at all - which is exactly the moment the
transfer depends on. The same ordering was applied to `currentOwner()`, which had
been silently dropping dictation.

The gaze settle (`GAZE_SETTLE_MS`) also only applies while a window is carried
now. It exists so a glance at the iPad cannot drop a window mid-drag; applying it
to the cursor made the pointer ignore the hand for a third of a second at a time.

### Desktop switching: the service saw the hand and threw the swipe away

The new log line answered it in one gesture:

```
left hand closed
left hand open            (108 ms later)
```

No `desktop.switch`, ever. The fist detector is not stable frame to frame, and
the swipe anchor was cleared on the first open frame - so a 108 ms flicker reset
the travel before it could add up to the one step (0.12) a switch needs. The
gesture was being recognised and discarded on the same arm movement.

An open hand now has a 260 ms grace before the swipe is considered released, and
a hand that comes back *somewhere else* (more than 0.06 away) is treated as a new
sweep rather than a flicker. Both cases are tested.

Also: a left-fist slide is ignored entirely while a window is held. A resting left
hand switching desktops mid-drag teleports the window to another desktop and
strands ORBIT there - the "very glitchy" complaint would have looked exactly like
that if it ever fired.

### The indicator, and why it never appeared

`gesture-hud.ts` is a new click-through, never-focused overlay at the bottom of the
primary display: it says "LEFT HAND CLOSED" while the hand is closed, fills a bar
as the slide progresses, and flashes "DESKTOP LEFT" / "NEXT WINDOW" when something
actually happens. It shows the slide, not just the result, because the gesture is
continuous.

It was invisible for a plain reason: `normaliseStatus` in `gestures.ts` whitelists
every field it forwards, and `leftFist` and `deskProgress` were not on the list.
The service was sending them; the desktop was dropping them. Both are now passed
through, along with their types, so the renderer can use them too.

### Verified

- gesture tests 282 passed, 0 failed (new: a flickering fist still completes its
  sweep).
- `npm run typecheck`, `npm run build` clean; ORBIT restarted on the new build.
- Real log evidence for the diagnosis: `left hand closed` / `left hand open`, and
  no `desktop.switch` line at all before this pass.
- The overlay page's inline script parses (extracted from source and compiled).

**Not verified:** the overlay on screen. `tools/hud-smoke.mjs` launches Electron
to create it and report what it displays, but Electron here writes nothing to the
console and the run timed out, so the page has been syntax-checked and not looked
at. The desktop switch itself also needs a real left hand to confirm end to end.

---

## 2026-11-16 (fortieth pass) — the window on the iPad is a window, not a picture of one

**Scope:** `packages/shared`, `packages/server`, `packages/desktop`,
`packages/receiver`

Reported: "on the iPad, the cursor should be controlled by right hand only...
left should only be for window switching", and "when I transfer a window, all
controls to that window must be available on the iPad - the onscreen keyboard
must type into it, and my hand must control a working cursor, not a dummy one".

### The cursor was real; it just had nothing to operate

The iPad already drew a cursor and turned a pinch into DOM events at that point
on the page. On ORBIT's own UI that is correct - it presses ORBIT's buttons. On a
transferred window it was theatre: the window is running on the laptop, and no
DOM event on a `<video>` reaches it. So the pinch clicked a picture.

Remote input is now a typed message, exactly like the eye tracking: a position as
a *fraction of the panel*, a `move`/`down`/`up`, and a keystroke. The desktop
maps the fraction onto the real window's bounds - read fresh from the helper for
every event, because the window can be moved by the laptop user at any moment -
and drives the Windows cursor there with the same `SetCursorPos`/`mouse_event`
the hand already used. `receiver.remote.pointer`, `receiver.remote.key` in;
`server.remote.pointer`, `server.remote.key` out to the desktop.

The drawn cursor stays. It is not a substitute any more, it is the low-latency
copy: a captured window does not contain the Windows pointer, and the video is a
round trip behind the hand, so without the dot the user would aim blind for about
a tenth of a second.

### The window it controls is named, not guessed

The renderer reports `panelId -> hwnd` when it hands a window over, using the
handle the fist actually grabbed (`orbit:ev-grab-target`). Without that mapping
the only options were "the frontmost window", which is wrong the moment the user
touches the laptop, or "whatever the cursor was over", which is wrong the moment
the iPad moves it.

The hand-off event also carries that handle now, so the renderer sends the window
that left the laptop rather than "the held panel, or the selected one" - a stale
selection could previously send a different window than the one in the hand.

### Typing

A soft keyboard has no field to type into when the thing on screen is a laptop
window, so the iPad's keyboard is pointed at it: a hidden-but-focusable textarea
(iOS will not raise the keyboard for a `display: none` field) behind a small
"Keyboard" button, one message per keystroke. Named keys go as keys; everything
else goes as text. The helper types with unicode `SendInput` in a single call per
message - not per character, because the helper reads commands on the same thread
that would be sleeping between characters and every pointer move queued behind
it.

Two details worth keeping:

- The native `INPUT` struct is 40 bytes on x64 with the union at offset 8. It is
  declared `Explicit` with `Size = 40`, and the helper measures it at startup and
  complains on stderr if it is wrong, because a wrong `cbSize` makes `SendInput`
  reject every keystroke in silence.
- Before typing, the window is brought to the foreground. A keystroke has no
  position, so unlike a click there is nothing telling the shell which window it
  was meant for, and typing into the wrong application is worse than not typing.

### One hand each

The receiver asked MediaPipe for one hand and used it for everything, so a paging
sweep also dragged the cursor and a pinch could be read as the start of a page
turn. It asks for two now, and uses the handedness label: the right hand is the
pointer, the left hand only pages. The label drops for a frame or two when a hand
is half out of shot, so the chosen index is sticky rather than re-decided every
frame. If no label is reported at all (an older build), the first unclaimed hand
is the pointer, as before.

### Routing the rest by gaze

- A left-fist swipe already chose desktops or cast windows by gaze; when the iPad
  is not reporting at all it now falls back to the service's live router instead
  of assuming the laptop.
- Scrolling used to be dropped entirely while looking at the iPad. It is not
  dropped any more if the iPad is actually steering a window on the laptop: the
  wheel goes to whatever is under the cursor, and the cursor is on that window.

### A window can no longer leave without a gesture

Completing a transfer needed a fist to open while the head was on the iPad. But
an iPad that has just started tracking reports an *open* hand on its first frame,
which is a camera warming up, not a release - so looking over at the iPad while
carrying could send the window on its own. The tablet's fist must now be seen
closed at least once during the carry before an open hand counts.

### Verified

- `services/gestures/tests/test_gesture.py` - 281 passed, 0 failed.
- `packages/server/test/pairing.test.mjs` - 18 passed, 0 failed, including two
  new cases: the remote pointer/key envelopes cross the relay intact, and a
  position outside the panel is clamped rather than dropped.
- `tools/helper-probe.mjs` (new) extracts the PowerShell/C# helper from the built
  output and drives it over stdin: `READY`, `G 0` returns a window with bounds,
  `B` answers `BOUNDS <hwnd> 0 0 1536 864`, `F` and `Y` do not throw. The INPUT
  size check reports nothing, so the struct is 40 bytes.
- `npm run typecheck`, `npm run build` clean.

**Not verified:** the whole loop on real hardware - an iPad pinch moving the
laptop cursor on a transferred window, and the on-screen keyboard typing into it.
The messages, the mapping, the cursor placement and the typing are each exercised
separately; nobody has yet put a hand in front of an iPad and watched a remote
window respond.

---

## 2026-11-16 (thirty-ninth pass) — a swipe that means two things, a drag that keeps going

Five requests in one go: more pointer sensitivity on the iPad, windows that fill
it, a left-fist swipe to page between cast windows, desktop switching on the
laptop, and a window drag that does not stop half way.

**1. iPad pointer sensitivity.** The laptop moves its cursor at
`POINTER_POSITION_GAIN_X/Y = 3.5/3.8` screen fractions per face width; the iPad's
own tracker was at `GAIN_X/Y = 1.4/1.5`, so it needed better than twice the hand
travel for the same distance. Matched to the laptop's pair (3.1/3.4 - slightly
lower on X because the iPad is held closer, so the same sweep covers more of its
frame). `SMOOTHING` dropped 0.6 -> 0.45 and `DEAD_ZONE` 0.014 -> 0.009 in step:
amplification multiplies a dead zone into a sticky patch in the middle of the
screen, and smooths a fast movement into lag. `MAX_JUMP` raised to 0.95, because
at 3.1x an ordinary deliberate sweep looks like a tracker glitch to a governor
tuned for 1.4x.

**2. Windows fill the iPad.** The workspace bar and footer were spending ~95 px
of a 768 px tall screen on chrome, so a "full screen" window was not one. In the
solo layout both are hidden, the canvas is black, and the two things that have to
stay reachable - which window this is, and how to send it back - float in a faded
strip over the top edge that brightens on touch. Measured: panel 1024x768 in a
1024x768 viewport, fill ratio 1.0 on both axes, no card border or radius.

**3. Two functions, one gesture.** A four-finger trackpad swipe means "slide to
the next screen in that direction". Which screens those are depends on where the
head is pointing, and now both are wired to the same left-fist motion:

- Looking at the laptop -> `systemPointer.switchDesktop()`, as before.
- Looking at the iPad  -> `EV.cyclePanel`, and the desktop renderer selects the
  next window that has an owner device. It wraps, so the gesture never
  dead-ends.

The witness is the iPad's own gaze (`tabletGazeFresh()`), never
`lastPointer.gaze`: once the head turns to the tablet the laptop's webcam loses
the face, so only the tablet can still say where the user is looking.

Two more paths page windows, because a gesture that only works when one camera
happens to see the hand is a gesture that does not work:

- The iPad's own tracker: a closed hand swept sideways (`onSwipe`, 0.12 of the
  frame, 400 ms cooldown, vertical drift rejected) pages the windows it holds.
- A finger swipe on the glass: 60 px, mostly horizontal.

**4. The desktop swipe never fired at all.** Asked to fix "changing between
desktops when I am looking at the laptop does not work"; there was no
`Desktop switch` line in the log, so the gesture was never reaching the app. The
left hand was being classified by the *right* hand's grab detector, which only
calls a hand "in front" between 1.15 and 3.5 face widths from the mouth - and a
hand held out to the side, which is where a swipe begins, is outside that band.
`left_fist_closed()` asks the only question the left hand needs to answer: is it
closed. The band arithmetic is not information for a hand that never points,
pinches or grabs.

**5. A drag that stops half way.** Reported as "moving windows with the right
fist works but it is not continuous". Two causes, both fixed:

- The fist had to stay inside the *pickup* band to keep the grab. Dragging sweeps
  the hand across the body, so the distance from the mouth grows; past 3.5 face
  widths the fist stopped reading as "in front", the grab was released after its
  grace window, and the window stopped following - once per half screen.
  `detect_fist(held=True)` lifts the far edge while a grab exists: the only
  release worth making is the hand opening or returning to the mouth.
- Any single pointer frame decided as 'tablet' ended the physical drag. One frame
  of head movement, or the iPad's tracker saying "looking" while the user glanced
  at it, stopped the window dead. The gaze now has to stay on the tablet for
  `GAZE_SETTLE_MS` = 320 ms before it can take the window away: deliberate
  hand-offs still work, glances no longer do.

**Tested:** `281 passed` gesture tests (three new: a held grab survives a wide
sweep, a left hand out wide is recognised as a swipe, and a left fist held out
wide walks desktops), `16 passed` pairing tests, `npm run typecheck` and
`npm run build` clean, receiver layout screenshot measured and looked at.

**Not verified:** all of it on real hardware - a hand sweeping for real, a real
iPad decode, and the sensitivity numbers, which are a judgement call from the
laptop's tuned pair rather than from this session's hand.

---

## 2026-11-16 (thirty-eighth pass) — the window that was never the window, and a cast that fills the screen

Reported: "when I put a window on my iPad it wasn't the window. It was just a
small black rectangle with the title 'Status', and nothing I cast ever showed
up."

Two separate faults, and the second one was making the first look like a
rendering bug.

**1. The window that was grabbed was not the window that was captured.**

`window.grab` came out of the gesture service with no idea *which* window it
meant, so the renderer picked one itself: `sources[0]`, on the theory that
`desktopCapturer` lists windows in z-order, frontmost first. That theory is
right, and it is exactly the problem - a hidden helper window belonging to
another app (`Wispr Flow`, titled "Status") sits at the front of that list with
a real, non-zero thumbnail and **no pixels at all**. It therefore passed the
existing filter, won the race, captured as pure black, and was handed to the
iPad under its own name. Hence a small black window called "Status".

Probed it directly rather than guessing: a standalone Electron script printed
every source with a mean thumbnail brightness.

    "Status"           id=window:66504:0     thumb 158x200   b=0
    "Google Gemini …"  id=window:1575834:0   thumb 320x171   b=29

`Get-Process` confirmed the process and the title. So:

- `requestSources` now rejects a source whose thumbnail is uniformly black
  (`thumbnailBrightness() <= 2`). A window with no surface is not offered as
  something to grab or cast.
- More importantly, the *decision* moved to the only place that knows the
  answer. The PowerShell helper already returns the HWND it grabbed, and a
  capture source id is `window:<decimal HWND>:<n>` - verified by comparing
  `GetForegroundWindow()` (1575834) with the source id above. `resolveGrabSource()`
  matches on that handle and emits `orbit:ev-grab-target`, so the renderer is
  told which window to capture instead of guessing. The black-thumbnail filter
  is deliberately not applied to an exact handle match: a window that is
  momentarily black is still the window the user grabbed.

The panel is now created from that reply, not from `window.grab`, so the source
is resolved before anything is streamed. Grabbing with the system pointer off
also resolves now - it skips only the physical drag (`windowDrag.pinned`), not
the capture.

**2. It really was small, too.**

A single panel was still drawn at workspace-canvas scale: a 1024x768 logical
space, with new panels at 55% x 50% of it. With one window on an iPad there is
nothing to arrange, so the receiver now draws a lone panel **full-bleed** at
viewport size (`Workspace`'s `solo` branch, `.canvas-solo`), with the card
border, radius and shadow removed. A second panel brings the arrange canvas
back.

**Verified, not assumed:**

- `tools/cast-preview.mjs` runs the real pipeline end to end - enumerate, capture
  with the same constraints `useSenders` uses, negotiate sender and receiver peer
  connections in one process, decode, then measure the decoded frame's mean
  brightness. Result: `video 1920x1020`, both connections `connected`,
  `brightness 30` (matching the source thumbnail), `framesDecoded 2` - real
  pixels over real WebRTC. Casting works when the source is right.
- `tools/hwnd-probe.mjs` plus `GetForegroundWindow()` confirmed the
  HWND -> source-id mapping the fix depends on.
- `npm run typecheck` and `npm run build` clean; `272 passed` gesture tests;
  `16 passed` pairing tests.

**Also changed:** the receiver no longer calls a stream live merely because a
track was negotiated. `awaitFirstFrame()` waits for `framesDecoded > 0` (with a
6 s give-up for older Safari), so a sender that never produces pixels shows the
status overlay instead of an unexplained black rectangle.

**Not verified:** a real iPad receiving the window. The pieces on both ends are
tested and the wire path is unchanged, but the last metre needs the hardware.

---

## 2026-11-16 (thirty-seventh pass) — a pairing code you can actually renew

Reported: "when a code expires there is no way to get a new one."

Correct, and it was structural. A pairing code is six digits, single use and
good for `PAIRING_TTL_MS` = **5 minutes**. The server only ever *pushed* a code -
on `desktop.hello`, on `desktop.session.start`, and when a receiver was rejected -
and there was no client message that asked for one. So the Setup page's countdown
ran down to `0:00` and stopped there: dead code, dead QR, no button, and the only
way to pair afterwards was to restart ORBIT so `desktop.hello` ran again.

Three pieces, smallest first:

1. `desktop.pairing.request` (client -> server) rotates the code and answers with
   `server.pairing`, which every existing listener already handles.
2. `IPC.newPairingCode` gives the renderer a way to ask: client -> `requestPairing()`
   -> hub -> `server.pairing` -> the normal status push.
3. The Setup page now has a **New code** button next to Copy/Open, and re-fetches
   on its own the moment the countdown reaches zero. The meta line says
   "This code has expired. A new one is being issued — or press "New code"."
   instead of silently counting to zero, and a failed request says so.

Two things the first attempt got wrong, both caught by the new test:

- **The hub has an explicit `KNOWN_TYPES` allowlist** in front of `route()`. My
  first handler was unreachable: the server answered "Unknown message type." and
  the test timed out. Adding the type to the set is the actual gate.
- **A one-second "debounce" that returned the *existing* code.** It looked
  defensive and made the button appear broken: press "New code" within a second
  of a rotation and you get the same code back. Since the page only asks once per
  expiry, there is no loop to protect against, so a request now always rotates.

Verified with a new case in `packages/server/test/pairing.test.mjs` (real server,
real sockets):

```
ok   the desktop can ask for a replacement code when one expires
```

which asserts the replacement is six digits, differs from the dead one, has a
live `expiresAt`, carries the new code in its QR payload - and that the *old* code
is genuinely rejected, so a stale QR fails loudly instead of pairing the wrong
session. `16 passed, 0 failed`; `npm run typecheck` and `npm run build` clean. Not
verified in the running app: it needs a restart, and a five minute wait for a real
countdown to hit zero.

---

## 2026-11-16 (thirty-sixth pass) — a ring around the window you are holding

A grab was invisible. The window moved, so *something* was happening, but the app
never showed that a carry was live, which window it had, or that opening the hand
was the confirmation. Request: "an indicator on the laptop when it detects that I
grabbed a window. Something cool that is visible when I am on the grabbed
window."

So the indicator is not in ORBIT's panel. While a window is being carried the eyes
are on that window, and ORBIT is usually behind it, so a banner in the app would be
seen only by someone who did not need it. Instead there is a second window:
transparent, frameless, click-through, always-on-top, sized to the grabbed window
plus 22 px of padding so the glow has somewhere to spill. Everything is drawn in
that padding or as a rim - the overlay sits on another application's pixels, and
filling the middle would hide the thing being carried.

`packages/desktop/src/main/carry-indicator.ts`, driven from `ipc.ts`:

| moment | what is on screen |
| --- | --- |
| `window.grab`, helper replies with the window rect | cyan → violet ring, pulsing corner brackets, badge **WINDOW GRABBED** / "drag to move · look at the iPad, then open your hand" |
| the head turns to the iPad (`tabletGaze` looking, carry still held) | ring and badge turn violet, **READY TO SEND** / "open your hand to hand it to the iPad", glow breathes faster |
| the carry completes (`handOffToTablet`) | flash of mint green, **SENT TO IPAD**, one expanding burst, gone in 0.95 s |
| released with nowhere to go, reset, disarm, 30 s timeout | grey **LET GO**, fades in 0.38 s |

Geometry is carried by the overlay window itself: `move()` calls `setBounds` with
the same coordinates `systemPointer.moveWindow` just sent, so the ring cannot drift
from the window while it is being dragged. State changes are the only thing pushed
into the page (`executeJavaScript`, a few per carry, never per frame).

Details that are not incidental:

- **`focusable: false` + `showInactive()`.** The window being carried must keep the
  foreground: the PowerShell helper picks its grab target from the foreground
  window, and a focus-stealing overlay would re-target the very grab it is drawing.
- **Singleton + destroy on close.** `window-all-closed` quits the app, and it only
  fires when *every* window is gone. A surviving overlay would either keep a
  headless process alive after "close ORBIT" or leave a ghost ring on the desktop.
  `mainWindow.on('closed')` disposes it first; `before-quit` does too.
- **No green flash on a plain release.** `window.release` runs after
  `handOffToTablet` has already flashed "sent"; `finish('dropped')` is skipped when
  the hand-off fired, or the grey would paint over the green.

Verified with a harness, `tools/carry-preview.mjs` (dev only, in `tools/`), which
opens a mock app-like window, puts the real overlay on it, runs all four states and
captures each one:

- hold: ring hugs the window edge, badge readable, window content untouched.
- aim: violet, obviously different at a glance, all four corners accented.
- sent: mint green ring/glow, badge "SENT TO IPAD".
- dragged +130/+60: `overlay bounds {328,188,924,584}` against expected
  `{328,188,924,584}` - **ALIGNED**, exactly.

The harness also turned up something worth writing down: on this machine *every*
new `BrowserWindow` opens **maximised** - a bare frameless window reports
`{-8,-8,1552,832}, isMaximized: true` at creation, before any code touches it. That
is very likely why the close-button crash was reproducible here: a window created
for the user is maximised, so the top-right of the screen is its Close button. The
overlay is created with `show: false` and `focusable: false`, which kept it out of
that behaviour, and `place()` is now re-asserted on `did-finish-load` in case it
ever is not.

`npm run typecheck` clean, `npm run build` clean, `272 passed, 0 failed`. The
overlay was not seen during a real fist grab - that still needs the user's hand.

---

## 2026-11-16 (thirty-fifth pass) — "it crashes immediately after it boots" was a hand click on our own close button

It never crashed. It quit, cleanly, because a gesture click landed on ORBIT's own
Close button. The log says so twice:

```
15:53:23.796  ipc: Pointer press. {"x":1536,"y":0,"gaze":"laptop"}
15:53:24.274  window: Window closed.
15:53:24.289  app: All windows closed.
15:53:24.314  app: Quitting.
```

No segmentation fault, no uncaught exception, no renderer death - `window closed`
is Electron reporting a normal `close` event, so *something asked the window to
close*. `(1536, 0)` is the top-right pixel of the primary display (1920x1080 at
125% scaling). The top-right of a maximised window is its Close button, and
Windows' caption hit-test reaches into the corner. A hand cursor parked there plus
one pinch equals a quit that looks exactly like a crash.

Why was the cursor in the corner at all? Two separate reasons:

**1. The service emitted cursor positions before it had a neutral point.**
`_effective_calibration` returns `None` while it is still sampling the palm, and
`detect_pointer` reads `None` as "the middle of the camera frame is the middle of
the screen". With `POINTER_POSITION_GAIN_X/Y` of 3.5/3.8, a hand 14% of a frame
width off-centre already maps to the screen edge, so the first frames of every
session could park the OS cursor in a corner before the user had done anything.
The service now reports no hand at all until a neutral point exists, and the
desktop's pointer handler holds the cursor where it is. No coordinates, no corner.

**2. The saved calibration is from 12 November.** `services/gestures/
calibration.json` still holds a neutral point of (0.547, 0.615) - a hand resting
low in the frame. Held higher, the same mapping pins `y` to the top edge: the palm
only has to anchor above 0.483. That is why the press was at `y: 0` exactly, and
why the presses that followed - at x 1536, 1166, 941 - rode the top edge while the
hand moved sideways. A deliberate calibration wins over auto-centring by design,
so a stale one is fixed by the Calibrate button, not by code. Worth remembering:
if the cursor feels stuck against an edge, re-calibrate.

Three changes, in order of how much they matter:

- **A hand click can no longer press ORBIT's own window buttons.** `isOwnCaptionButton`
  refuses a gesture click inside the caption cluster (top 40 px, right 180 px) of
  ORBIT's window while it has focus, and logs
  `Ignored a hand click on ORBIT's own window buttons.` No gesture can minimise,
  maximise or quit the app it is driving. Other apps' title bars are unaffected.
- **No cursor before a neutral point** (above).
- **`SCREEN_EDGE_INSET` (1.5%)** keeps the outermost pixels of the screen
  unreachable by hand, so the cursor cannot sit on a resize border. The taskbar is
  48 px tall at the bottom and stays reachable. The close-button corner is handled
  by the caption guard instead of by geometry, because an inset small enough to
  keep the screen usable is too small to miss a 46 px button.

Verified: `npm run typecheck` clean, `npm run build` clean, `272 passed, 0 failed`
in the gesture suite, `serve.py` compiles, the built main bundle contains the guard,
and a replay of the logged coordinate through the new mapping gives `(1513, 13)` -
still inside the caption cluster, which is why the guard is the fix that matters.
Stack launched with the camera open and no new errors. **Not verified:** a real
hand click on a real maximised window; that needs the user at the machine.

---

## 2026-11-16 (thirty-fourth pass) — iPad tracking that survives a dropped frame, and a carry the tablet can finish

Three reports, one cause between the first two.

### "The tracking is very bad on the iPad, very glitchy, and gaze detection is not as good"

The iPad ran *both* landmarkers on every decoded camera frame, synchronously on
the main thread, and believed every single frame's result absolutely. That is
the whole report:

1. A hand model plus a full face mesh (with the transformation matrix) per
   frame, 24 times a second, on the same thread that draws the cursor and runs
   React. The cursor trailed the hand no matter how good detection was, which is
   the "not as good as the laptop" half - the laptop runs its models in a
   separate Python process.
2. No smoothing, no hysteresis, no dwell on gaze. Each 120 ms reading went
   straight out over the socket, so a single noisy angle flipped which screen
   owned control. The chip flickered; worse, the laptop's idea of where the user
   was looking flickered with it.
3. One dropped hand frame hid the cursor and released a held pinch outright.
   At 24 fps with a model that misses frames, that is a cursor that blinks and
   clicks that do not register.

What changed, all in `packages/receiver/src/lib/tablet-tracking.ts`:

* **The face is read on its own slow clock** (150 ms, six a second - head pose is
  a quarter-second signal) and the result is filtered through an exponential
  smoother with a 100 ms time constant.
* **Gaze now needs hysteresis and a dwell.** Claiming the screen needs the head
  within 22 degrees; giving it up needs 32. Between those the current answer
  stands, so a head resting on the threshold cannot oscillate. A change must
  also survive 120 ms. The first opinion of a session is taken immediately, so
  nothing waits on a dwell that has nothing to compare against.
* **A missing face is doubt, not a decision.** 600 ms of no face keeps the last
  opinion; only past that does it become `null`. Short enough that turning back
  to the laptop hands control over promptly (longer and the laptop's cursor
  looks stuck, which has been reported twice before), long enough to ride out a
  blink or a hand across the face.
* **The hand model only runs when it can matter**: while the user is facing this
  iPad (the cursor does not exist otherwise), or while a hand is believed to be
  a fist, because that is half of the carry gesture below. That roughly halves
  the per-frame main-thread cost in the common case of someone working at the
  laptop.
* **A hand missing for 260 ms no longer hides the cursor or releases a pinch**;
  the pinch gets 220 ms of grace of its own. Pending pinches are still released
  when ownership really moves, so no button is left held down by an absent hand.
* **The cursor is no longer React state.** It used to be a value set from state
  every frame, rendered through `left`/`top` with a 70 ms CSS transition - a
  re-render of the workspace 24 times a second *and* a fixed lag on top. It is
  now one DOM node positioned with `translate3d`, which the compositor handles
  off the main thread. The `.hand-cursor` CSS lost its transition accordingly.

### The window carried over to the iPad and then just stayed on the laptop

The gesture is: hold a fist while looking at the laptop, turn to the iPad, open
the hand. The transfer was wired to `window.release`, and `window.release` comes
from the **laptop's** camera. By the time the user is looking at the iPad, that
camera is pointed at the side of their head: there is no face in view, so the
service's `tracking_ok` gate never lets a gesture through at all, and the release
was never emitted. The one event the whole transfer depended on was the one the
laptop structurally could not see.

So the tablet reports it. It already computed finger curl (to keep a fist from
being read as a pinch); that answer now travels:

```
receiver.fist { fist, at }  ->  server  ->  server.fist.tablet  ->  desktop
```

and the main process treats "a fist opened while the iPad is the screen being
looked at" as the confirmation. Details that matter:

* The tablet's first report after it becomes the looked-at screen is always sent,
  even when the hand is already open. Without that, a user who opens their hand
  within a couple of frames of turning produced no event at all, because the
  tablet had never seen a fist to transition from.
* `grabHeld` is now separate from `windowDrag`. The physical Win32 move must stop
  when the head turns (the window is not on the iPad), but the *carry* has to
  survive - it is the thing being confirmed. `tabletGaze` looking at the iPad
  used to call `endWindowDrag` on the same object that recorded the carry.
* `handOffToTablet()` is the single implementation of "send it". It is now
  reachable three ways - the laptop's release, the tablet's release, and the
  old drag-past-the-edge path - and it clears the carry itself, so exactly one
  of them can fire. Previously the edge path had its own copy of the emit.
* A `gesture.reset` caused by turning to the iPad no longer cancels the carry;
  any other reset still does. A carry nobody finishes times out after 30 s.
* The renderer's carried-window preview was built from the **laptop's** gaze
  router, which reports no target the moment the face is lost - so the card
  appeared for the fraction of a second between the turn and the loss, then
  vanished exactly when the user was looking at it. It now uses the tablet's
  opinion (relayed to the renderer in the gesture status) and falls back to the
  laptop's reading only when the tablet has said nothing.
* A `window.release` for a carry the renderer never saw a grab for no longer
  falls back to "whichever panel is selected". That fallback could yank a window
  that had already been sent back off the iPad.

### Verified

- `npm run typecheck` clean; `npm run build` clean (shared, server, receiver,
  desktop); the served receiver bundle contains `receiver.fist`, the
  `translate3d` cursor and `requestVideoFrameCallback`.
- Python: **272 passed, 0 failed**.
- The new gaze filter was run as a standalone simulation of its own arithmetic:
  one 40-degree noise spike while facing the laptop causes **no** flip; a real
  turn (35 -> 3 degrees over ~450 ms) commits after **600 ms**; a head jittering
  +/-5 degrees around the threshold for 4.5 s causes **zero** extra flips; 600 ms
  of lost face keeps the opinion, and a long loss does clear it.
- Launched the full stack twice. The log shows the service connecting with no
  errors from this pass (the only `ERROR` lines in it are from 2026-11-12), and
  the server serves the new receiver bundle to the iPad.
- Ports released cleanly after the kill.

### Not verified

Nothing here has been tried with a hand on the actual iPad. Whether 600 ms of
face-loss grace is the right balance between "the cursor came back at once" and
"it flickered" needs the device. And the transfer now has two possible witnesses
(the laptop's camera and the tablet's); I have confirmed they cannot both send,
but I have not confirmed that on a real grab the preview card appears *before*
the user opens their hand. If the transfer still misses, the line to look at is
`iPad reports the hand open` in the log, which records whether a carry was held
at that moment.

---

## 2026-11-12 (thirty-third pass) — freezes that left no evidence, and taskbar clicks that never landed

### "Sometimes it just freezes and there is no logging"

Two separate problems hid behind that report: the app could stall, and when it
did there was nothing on disk to look at.

**No evidence.** Every diagnostic went to `console`, which means the terminal
`start.cmd` opened. Close that window, launch from a shortcut, or freeze an hour
into a session, and the only record was gone. There is now a persistent log:
`packages/desktop/src/main/log.ts` writes to

```
%APPDATA%\@orbit\desktop\orbit\logs\orbit.log
```

rotating at 4 MB with two backups, mirrors to the terminal, and is written with
`appendFileSync` rather than a stream on purpose — a stream buffers, and the
process about to freeze is the one that never flushes. The Gestures page grew an
**Open logs** button.

Three things now report into it that never did:

- a **freeze watchdog**: a 500 ms timer that logs how late it actually fired, so
  a stall the event loop survives becomes a timestamped line with its duration;
- a **one-line-a-minute heartbeat** with uptime, RSS and loop lag. A stall that
  never returns writes nothing at all, so the heartbeat is what bounds the time of
  death: the last one says the process was alive then, and the silence is the
  evidence;
- **crash and child-death logging**: `uncaughtException`, `unhandledRejection`,
  `child-process-gone`, renderer `render-process-gone` / `unresponsive` /
  `did-fail-load`. A dead renderer used to leave a window that looked alive and
  ignored every click; it is now logged and reloaded (at most twice) so the app
  recovers instead of requiring a restart.

The second-instance path also explains itself now. Losing the single-instance
lock is why a relaunch used to die with "the desktop app exited with code 1" and
no message anywhere.

**The actual stalls.** Looking for what could block the main thread turned up
three real ones, none of which logged anything at the time:

1. `spawnSync` in `killStaleService` and `findPython`. Cleaning up an orphan runs
   a PowerShell CIM query (up to 8 s) and probing interpreters runs up to four
   10-second processes — all synchronously, on the thread that also serves the
   pointer stream, the window drag and every IPC call. Pressing Retry camera (or a
   busy-port retry) therefore froze the whole UI, and a blocked thread cannot log.
   Both are now asynchronous (`runProcess`), the probe is shared through one
   in-flight promise, and `start`/`restart`/`launch` became async to match.
2. **An undrained child pipe.** The Python service's stdout was piped and never
   read. MediaPipe and its native libraries do print there, and once ~64 KB had
   accumulated the service blocked forever inside `write`: no frames, frozen
   cursor, frozen preview, and no error anywhere, because a blocked pipe is not an
   error. stdout is drained and logged now, and every stderr line is persisted
   (`gestures-py` scope) instead of only the ones matching an error pattern.
3. **Unbounded writes to the pointer helper.** A helper stuck in a user32 call
   cannot read its pipe, so Node buffered every cursor frame in memory. Movement
   is disposable: past 32 KB of backlog it is dropped and logged (throttled), while
   button transitions are never dropped.

Everything between the service and the renderer is also guarded per message now:
one malformed frame used to throw out of the WebSocket handler and take the whole
frame with it.

One cause of "it just vanished" turned out not to be a freeze at all. The
launcher reports `The desktop app exited with code 3221225786`, which is
`0xC000013A`, `STATUS_CONTROL_C_EXIT`: the console ORBIT was started from was
closed, or received Ctrl+C, and Electron died with it. Closing the black window
`start.cmd` leaves behind stops the app. That is now named in the launcher's
message instead of leaving the user with a hex number and the instruction to
scroll up for an error that is not there.

### Taskbar icons lit up but the app never opened

The press itself was fine. The problem was what happened between the press and
the release: a pinch held to click also keeps emitting pointer frames, and those
frames moved the cursor. A taskbar icon is around 40 px wide, so a few pixels of
landmark jitter slid the cursor off the icon, or far enough for Explorer to read
the press as the start of a drag. The icon highlighted, and nothing launched.

The OS cursor is now frozen at the press point until the movement is deliberate:

- **12 px** of travel to start a drag, measured from where the press happened;
- **48 px** during the first **150 ms**, because closing a pinch shifts the palm
  and the smoother catches up over a couple of frames. Normal clicks are
  unaffected, real drags start a few frames later, and a pinch on an icon stays a
  pinch on that icon.

The legacy one-shot click path also stopped sending `D` and `U` back to back. The
helper's `C` command holds the button for 40 ms after a 25 ms hover pause; a
zero-length press reaches the XAML taskbar in the same message-pump turn as the
release, and it is discarded as a stray event.

### Verified

- `npm run typecheck` clean; `npm run build:main -w @orbit/desktop` clean.
- `python services/gestures/tests/test_gesture.py` — **272 passed, 0 failed**.
- Launched the real stack. The log exists and contains, in order: the startup
  header (version, Electron, pid), `State: stopped -> starting`,
  `Gesture service process started`, the service's own
  `listening on ws://127.0.0.1:8790` and `camera open, models in ...`,
  `Connected to the gesture service`, `State: starting -> running`.
- Service status read from the running app: `phase: armed`, `armed: true`,
  **26.7 fps**, `cameraMean 108.3`. First heartbeat one minute in:
  `loop_lag_ms 14`, `rss_mb 105` — a healthy loop, not a marginal one.
- One relaunch right after a hard kill still lost the single-instance race and
  exited with code 1; the next attempt started normally and the log recorded it.
  That failure mode is unchanged in behaviour, but it is no longer silent.
- The generated PowerShell helper was run on its own: `READY`, answered `T` with
  `TEXTFIELD False`, exited 0 on `Q`. So the new `C` command is in the script the
  app actually writes and the block compiles.

### Not verified

Nothing in this pass was tested with a real hand: the taskbar deadzone, the
click-vs-drag boundary, fist grab, scroll rate and left-hand desktop switching all
still need the hardware pass. The deadzone numbers are reasoned from the icon size
and the observed jitter, not measured on this machine's camera. If a click now
feels like it is sticking, 12 px is the number to lower.

---

## 2026-11-11 (thirty-second pass) — cursor gain, a window that was never a window

### The iPad cursor only covered half the screen, and was glitchy

Reported: "the cursor on the iPad has only a range of the right half of the
screen. Pretty glitchy."

Worked out the actual numbers rather than guessing. The mapping was

    x = 0.5 + (palm.x - centre.x) * 2.5

so pinning the cursor to an edge needed a hand travel of only `0.5 / 2.5 = 0.2`
in normalised camera space - about a fifth of the frame. A comfortable hand sweep
is nearer 0.35. The cursor therefore saturated almost immediately: small
movements slammed it to an edge, and it spent its life against whichever edge the
hand drifted toward, which reads exactly as "it only covers half the screen".

Three changes:

- `GAIN_X` 2.5 -> **1.4** and `GAIN_Y` 2.7 -> **1.5**, so a full sweep needs ~0.36
  of travel and the edges are reachable deliberately.
- `SMOOTHING` 0.45 -> **0.55** (lighter). Heavy smoothing layered on an
  over-amplified signal is what made it feel twitchy and laggy at once.
- `MAX_JUMP` 0.55 -> **0.85**. At 0.55 a genuinely fast movement was discarded
  outright, so the cursor froze mid-sweep.

Added a dead zone of 0.012 around the learned centre, since landmark noise alone
kept a still hand in constant sub-pixel motion.

The neutral-point calibration also had to be fixed: it took whichever eight frames
arrived first, including ones caught mid-swing. A centre learned off to one side
shifts the entire usable range with it. It now requires the samples to be
clustered within 0.08 and otherwise discards the older half and keeps sampling.

### The dropped window was a small black rectangle titled 'status'

The title was the giveaway. That was a hidden helper window being offered as a
capturable source. Sources were enumerated with `thumbnailSize: {0,0}`, which
makes a real window and an invisible 0x0 shell window indistinguishable - both
enumerate with a name, and the invisible one then captures as pure black.

The thumbnail is now always requested, even when the caller does not want it, and
a source with no thumbnail is filtered out. That window would never have been
offered.

Two further fixes in the same area:

- The grab picked `activeSourceId`, which is the window last chosen on the Setup
  page and has nothing to do with what is in front of the user now. Closing a hand
  over one window could pick up a different one. It now takes the first source,
  which `desktopCapturer` returns in Z-order, frontmost first.
- The panel's status overlay now stays until frames actually flow, and the video
  element is transparent until then. Previously a negotiated track with no decoded
  frames showed as the black rectangle with no explanation; the panel now says
  "Negotiating stream..." instead.

### Verified

- Gain arithmetic checked numerically: 0.200 of travel to pin an edge before,
  0.357 after.
- Desktop typecheck and build clean; receiver rebuilt into `packages/receiver/dist`
  which the server serves.
- Python: **272 passed, 0 failed**.
- App launches and listens on 8790 with a clean log.
- Foreground-window title readable via Win32 on this machine, confirming the
  enumeration path works here.

Not verified: the new cursor feel needs the actual iPad, and I have not confirmed
that a re-grab now produces a visible window - the source filter is reasoned from
the thumbnail being empty, not observed against the specific 'status' window.

---

---

## 2026-11-11 (thirty-first pass) — carrying a window by looking at it, and a cursor that never came back

### The handoff required shoving the window off-screen

Reported: "I should look over at the laptop, cup my fist in front to select the
window, and when i look over at my iPad with something in my hand, it should show
a preview of the window I have and if I look away it should disappear. But if i
look at my iPad and release my fist, the window transfer should take place."

The implementation did something else entirely. Transfer happened only through
`window.handoff`, which the main process emitted **only when the window had been
physically dragged past the laptop screen edge**. Releasing while looking at the
iPad deliberately did nothing - an earlier pass had removed the transfer on
release because looking at the tablet used to whisk a window away mid-drag.

Both behaviours were defensible in isolation and wrong together: the gesture had
no way to express "carry this over" except by flinging the window at a border.

Now a release while looking at the iPad *is* the send. It is safe to make it so
because the preview shows first: the user has already seen the window they are
about to send, so the release is a confirmation rather than an accident. The
release path is gated on `receiverConnected()`, so on a laptop-only session
opening the hand is still a plain drop.

### The handoff silently did nothing

Even once emitted it could not work. `window.release` clears `heldPanel.current`
before the handoff arrives in the same tick, so the handoff had no window to move.
The released id is now remembered in `lastReleasedPanel` and consumed by the
handoff.

### The preview

Added `preview?: { title }` to `WorkspaceState`, which already travels desktop ->
server -> receiver. The desktop sets it only while a grab is held **and** gaze is
on the tablet, and clears it on every other frame - so looking away dismisses it
with no timer and no chance of a stale card implying a transfer is still pending.

### The cursor never came back

Reported: "when I look over at my iPad to control the blue cursor and look back,
the laptop also uses the dummy blue cursor on the app. The real mouse pointer is
not controlled any more. I have to manually toggle it back on."

`lastPointer.gaze` was written on every pointer frame and never reset. Once the
head turned to the iPad it held `'tablet'` indefinitely. On looking back, the iPad
lost the user's face and reported `looking: null`, which makes `tabletGazeFresh()`
false - so routing fell through to `lastPointer.gaze`, which still said `'tablet'`.
The OS cursor stayed frozen and the app kept drawing its own overlay, with no way
out except toggling the system pointer off and on.

Two changes. A gaze report of `null` now means "not looking at this device" and
updates the remembered value, rather than being ignored. And pointer frames prefer
the freshly measured `frame.gaze` over the remembered one, since the live reading
is better evidence than a value from an earlier frame.

### Verified

- Receiver build clean and rebuilt into `packages/receiver/dist`, which the server
  serves.
- Desktop typecheck and build clean; app launches with a clean log.
- Python: **272 passed, 0 failed**.
- Traced the preview field through desktop `client.ts` -> `hub.ts` -> receiver to
  confirm the whole object is relayed rather than a reconstructed subset.

Not verified: the preview card's placement on a real iPad, and whether the carried
title stays readable for long window names. Not verified that releasing sends on
the first try with a real hand - the gaze reading on release is the component I
would watch next if it does not.

---

---

## 2026-11-11 (thirtieth pass) — the tracking button no longer exists

### "Why is there still a separate enable hand tracking button"

Reported twice, with the second report naming the exact location: "in the homepage
with the time and everything on the right hand side there is again a button on the
UI".

There was only ever one button, but it followed the user around. The chip is
`position: fixed; right: 14px; top: 64px`, so it floats over *every* screen — the
pairing view and the standby screen with the clock — not just the workspace. On
first entry it showed because the tracker was `off`; on the standby screen it
showed again because the automatic start had been refused by Safari and the state
had fallen back to `off` or `failed`.

So the auto-start was running and being rejected, and the button was the visible
symptom of that rejection.

### The button is gone, not hidden

The chip is now purely informational. It reports what the tracker is doing and, if
Safari refused the camera, says to tap anywhere — but there is no control to aim
at. Starting is handled entirely by the global capture-phase listener, which makes
the tap the user was already going to make the permission gesture.

The unused `.tracking-action` CSS was removed rather than left to rot, and `App.tsx`
now contains no `<button>` element at all.

### A failed start is now recoverable

The first version of the auto-start detached its touch listener after a single tap.
That made a refused attempt unrecoverable: if Safari said no, or the camera was
busy, the chip invited the user to "tap anywhere to try again" while nothing was
listening any more — the worst kind of dead end, because it looks like it should
work.

The listener now stays armed through failures and detaches only once tracking is
actually `running`, via a ref resolved at the point the state flips. A tap during an
in-flight start is ignored rather than queued.

### Verified

- Only one button existed; located by reading the fixed positioning rather than
  guessing which screen it belonged to.
- `App.tsx` contains zero `<button>` elements.
- `grep` for `tracking-action` in the receiver source returns nothing.
- Receiver `npm run build` clean, desktop typecheck and build clean.
- The server serves `packages/receiver/dist`, which was rebuilt, so the iPad gets
  the new bundle on reload.

Not verified: whether Safari grants permission on the auto-start for a returning
user, or only on the tap. That depends on iOS's per-site camera policy and needs
the device.

---

---

## 2026-11-11 (twenty-ninth pass) — grab blocked by a stale gaze latch, and the iPad ran at half rate

### Grabbing on the laptop did nothing

Reported: "When I look at the laptop and try to grab a window, nothing happens, i
cant drag the window around."

The machine was verified to emit `window.grab` correctly (a held fist in front
produces `grab.hold` then `window.grab`), and the geometry was verified to report
`in_front=True`. The event was being discarded in the main process:

```
grabOwner = currentOwner();
if (grabOwner === 'tablet') return;
```

`currentOwner()` derives from `lastPointer.gaze`, which latches to `'tablet'` as
soon as the head turns to the iPad and **never resets on its own**. So after any
session on the tablet, every later laptop grab was dropped before it could start.

This is the third time this exact latch has caused a report - it also silently
disabled desktop switching. A grab is emitted by the machine only when the right
hand is physically held in front, so it is never a tablet action by definition.
Routing is decided on release, where a fresh gaze reading exists, not inherited
from a stale pointer frame. The check is gone.

### The iPad ran the model about six times per camera frame

Reported: "in the iPad, the hand tracking isn't as good and sensitive and the FPS
is very low as well it doesn't respond correctly to my hand movements."

The tracking loop called the hand model on every `requestAnimationFrame`, which
fires ~60 times a second on an iPad, while the camera only produces ~24. Roughly
six of every ten inferences ran on the **same decoded frame** - no new
information, but a full GPU inference each time, synchronously on the main thread.
That thread also has to draw the cursor, which is why the pointer trailed the hand
regardless of detection quality.

Now driven by `requestVideoFrameCallback`, which fires once per decoded camera
frame - exactly the cadence MediaPipe's VIDEO mode expects. A `currentTime` guard
inside `detect()` makes it impossible to infer twice on one frame even via the
fallback display loop.

### Hand tracking starts by itself

Reported: "The handtracking should automatically start on iPad when I connect it.
No button needed."

Safari refuses `getUserMedia` outside a user gesture, so a page-load start cannot
work in principle. Two things now happen instead: tracking is attempted
automatically about 400 ms after mount (which succeeds when camera permission is
already granted for the session), and a one-shot capture-phase listener starts it
on the **first touch anywhere on the screen** if that is refused. The user no
longer has to find and aim at a small button on the screen they are about to
control by hand.

### Gaze routing

Reported: "When I look at the laptop the mouse pointer should move but when I
look at the iPad, the iPad's mousepointer should move."

Traced the whole path rather than changing it: iPad `reportGaze` →
`receiver.gaze` → server `hub.ts` → `server.gaze.tablet` → desktop
`client.on('tabletGaze')` → `tabletGaze` freshness → pointer frame routing. It is
wired end to end and the logic is correct (laptop gaze moves the OS cursor, iPad
gaze freezes it and lets the receiver draw its own).

The most likely reason it looked broken is that the grab was dead and the iPad
tracker was running at a sixth of its needed rate, both fixed above. No change
made to the routing itself.

### Verified

- Machine emits `grab.hold` then `window.grab` for a held fist; geometry reports
  `in_front=True` - so the loss was definitely in the IPC gate.
- Gaze pipeline traced from the iPad through the server to the desktop.
- Python: **272 passed, 0 failed**. Typecheck and build clean.

Not verified: iPad frame rate and tracking latency need the actual device. I have
not measured whether the new callback cadence improves it in practice - that
requires you to try it.

---

---

## 2026-11-11 (twenty-eighth pass) — the taskbar is a XAML surface, and a freed window handle

### Minimise crashed the app

Reproduced the mechanism by reading rather than guessing at logs.

`Grab()` captures the target window handle once and stores it in a static
`Target`; every frame of the drag then calls `SetWindowPos(Target, ...)` with no
liveness check. Minimising or closing that window frees its handle, and
`SetWindowPos` against a freed handle is undefined behaviour inside the shell —
it takes the **helper process** down, which then kills the pipe the main process
is writing to.

`MoveTarget` now calls `IsWindow(Target)` first and simply ends the grab when the
window is gone. Verified by grabbing a real window and driving 40 moves through
the helper: it survives and stderr stays empty.

### The taskbar click was being discarded by XAML, not sent wrong

"Still when i try to click something on taskbar, it only worked once with google
chrome. Other times it doesn't work."

Checked the assumption that our coordinates were wrong. They are not: the helper
moves to (700, 840) and the real cursor is measured at exactly (700, 840)
afterwards. The click lands on the taskbar.

The taskbar was enumerated to find out what we are clicking:

```
Shell_TrayWnd=65826
  Windows.UI.Composition.DesktopWindowContentBridge 0,816,1536,864
  Start 435,816,480,864
  ReBarWindow32 435,816,924,864
```

It is not a Win32 control. It is a **XAML surface** hosted in a composition
bridge. That input stack routes a press to whatever element it considers
*hovered*, and hover is established from the pointer move. Move and press were
sent back to back in the same batch, so the shell received the press before it had
registered the hover and dropped it — which is exactly why clicking worked only by
luck, and why the one success was Chrome.

`Down()` now pauses 25 ms after the move before pressing. Measured cost: 10 clicks
in 933 ms (~93 ms each), still responsive.

### Verified

- Helper moved to the taskbar band and the cursor was measured there, proving the
  coordinates were never the problem.
- Taskbar child windows enumerated to identify the composition bridge.
- Grab plus 40 drag moves: helper survives, no stderr.
- 10 clicks after the fix: no stderr, timing acceptable.
- Deployed helper contains both fixes; an app-level taskbar-band click leaves
  Electron running with a clean log.
- Python: **272 passed, 0 failed**. Typecheck and build clean.

Not verified with a real hand: whether the 25 ms settle is enough for every
taskbar button, and whether the `IsWindow` guard catches every way a window can
die mid-drag.

---

## 2026-11-11 (twenty-seventh pass) — relaxed fist read as a scroll, taskbar clicks lost, repin crash

### A relaxed fist scrolled the page

Reported: "It detects fist in front as a pinch or scroll sometimes."

Measured against the fixtures. A *balled* fist (index curl 0.94) was rejected
correctly, which is why this survived every earlier test. A **relaxed** fist — the
shape a hand actually holds while waiting to grab — measures about
`[0.46, 0.32, 0.40, 0.40]`, and that slipped through every gate:

* `curls[0] >= 0.50` (max_index_curl) did not fire at 0.46
* `outer >= 0.75` did not fire at 0.40
* the cup gate needs `outer >= 0.5625` and did not fire either

So it was accepted as a three-finger scroll: held still it turned the wheel,
moving it swept the page.

Two changes. The primary index gate drops from 0.50 to **0.40**, which is still
far above what a real scroll produces (measured: 0.14), and the folded-index
rejection is now unconditional instead of only applying when the outer fingers
are partly open. Verified directly against the same hand:

```
curls            : [0.46, 0.32, 0.40, 0.40]
OLD code result  : True   (read as a scroll)
NEW code result  : False
```

A genuine scroll still passes.

### Taskbar clicks did nothing

Reported: "whenever i try clicking on the taskbar to open an app it doesn't work.
I can see it clicking but it doesn't open."

`toScreenPoint` mapped the hand onto `screen.getDisplayMatching(ORBIT's bounds)` —
the display the ORBIT window happened to be on. The taskbar lives at the edge of
the *primary* display, so with ORBIT on another monitor (or restored there), a
hand at the bottom of the frame resolved to the bottom of a screen with no
taskbar. The click was real; it landed on empty desktop.

Now mapped to the primary display, using `bounds` rather than `workArea`: the work
area stops above the taskbar, so clamping to it made the taskbar unreachable even
on a single monitor.

`Click()` also held the button for **zero** milliseconds — down and up in the same
message-pump turn, which the shell treats as a stray event and does not commit.
It now holds for 40 ms, below the threshold of noticing and above what the taskbar
needs. Measured: 10 clicks in 540 ms, 60 moves plus a click in 109 ms, so the hold
does not stall the helper.

### Crashes

Found a concrete multiplicative bug. Every `desktop.switch` started its own
6-timer `scheduleRepin` chain, and each tick asked the helper for a COM
`VirtualDesktopManager` to answer which desktop is current. A sweep switching
several desktops in a row ran dozens of overlapping chains, each creating COM
objects against a desktop the shell was still animating. Only one chain now exists
at a time; starting a new one cancels the previous.

This is in addition to the crash containment from the previous pass, which is what
turns any remaining throw into a logged dropped frame instead of a freeze.

### Verified

- Old vs new geometry compared on the same hand: `True` then `False`.
- A real scroll still scrolls; a balled fist still does not.
- Helper: READY, clicks, field probe, and timing all measured alive.
- Python: **272 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.
- App launches with no errors.

Not verified with a real hand: whether the 0.40 gate now rejects any legitimate
scroll you perform, and whether taskbar clicking works from your actual cursor
positions.

Note on the test I added for the fist: my first three attempts at a fixture passed
with the fix reverted, because the fixtures were not reproducing the real hand.
The discriminating values are index 0.46 and outer 0.40 — a genuinely relaxed
fist — and only then does the test fail on the old code.

---


## 2026-11-11 (twenty-sixth pass) — desktop switching, WisprFlow-style dictation, reliable grab

### Desktop switching was silently discarded

Reported: "The desktop switching is not working."

The machine was emitting `desktop.switch` correctly (verified: 6 events across a
sweep), and the helper switched desktops correctly when called directly
(verified by reading the current desktop GUID before and after: changed on right,
restored on left). The break was in between.

`desktop.switch` carries no `gaze` field, so `resolveGaze` fell through to
`lastPointer.gaze` — the *right* hand's routing decision. Once the right hand had
been pointed at the iPad that value stuck, and the handler returned early on
`gaze === 'tablet'` for every subsequent left-fist sweep.

The left hand's gesture must not depend on where the right hand last went, and
virtual desktops have no iPad counterpart to route to in the first place. The
gaze check is gone; only the master `systemPointer` switch still applies.

### Dictation now behaves like WisprFlow

Reported: "I need dictation to work properly as well. Similar to wisprflow. I
should be able to dictate and it will paste that text into the selected text
field or if no text field is selected, there should be a copy option."

It was a bare Win+H toggle with nothing behind it. Now:

* On `dictation.start` the helper is asked whether a text field has focus, via UI
  Automation (`HasFocusedTextField`, new `T` command). That is decided **before**
  speaking begins, because gesturing can move focus.
* With a field focused, Windows voice typing inserts into it directly.
* With no field, the cup ending emits `dictation.copied` so the renderer can
  offer the text, instead of worrying it was typed into a random window.
* Failing to answer defaults to `false` — the clipboard — never "paste somewhere
  unexpected".

The helper now compiles with `-ReferencedAssemblies 'UIAutomationClient',
'UIAutomationTypes', 'WindowsBase'`. Without that, `Add-Type` does not find
`System.Windows.Automation` and the *whole helper* fails to reach READY, taking
every pointer command with it.

### The grab was dropped mid-drag

Reported: "Grabbing a window and moving it around doesn't function reliably
either."

A fist in front and a cupped fist at the mouth overlap in projection, so single
frames of a moving drag land inside the mouth band. `_update_dictation` cleared
`_front_since`, which ended the grab: the window stopped following the hand and
the next frame had to start a fresh hold. An active grab now owns the hand until
the user actually opens it.

### Verified

- Desktop switching proven by GUID before/after: right changes it, left restores.
- Helper compiles and reaches READY with the UIAutomation reference; the field
  probe answers `TEXTFIELD False` with no field focused.
- Drag survives mouth-band flicker: no `dictation.start` during a grab, grab
  still held afterwards.
- Python: **269 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.
- App launches with no errors; the deployed helper contains the new `TEXTFIELD`
  command.

Not verified with a real hand: the left-fist sweep actually moving desktops end
to end, dictation pasting into a real focused field, and drag smoothness.

---


## 2026-11-11 (twenty-fifth pass) — the freeze after disable/re-enable/pinch

### Reported

"Sometimes when I disable control of mouse pointer with hand to recenter cursor
and then enable it back, and then pinch, the app just crashes. Everything just
freezes and I have to close and reopen it."

### What I found

Two missing safety nets, and one of them had to be the cause.

**The main process had no `uncaughtException` or `unhandledRejection` handler at
all.** One throw inside a gesture handler therefore took down the whole process
with no message and no recovery. Gesture events arrive ~30 times a second from a
separate Python process, so they are by far the most likely thing to throw.

**The renderer had no error boundary and no `window.onerror` either.** A throw
while handling one of those events unmounted the entire React tree — the window
stayed open but painted nothing. That is precisely "everything freezes and I have
to close and reopen it": the process is alive, the UI is dead.

The trigger being *disable → re-enable → pinch* fits this exactly. Toggling the
pointer restarts the flow the pinch depends on, and a pinch that lands in the
gap between the old state and the new one is the frame that throws.

### What changed

* `process.on('uncaughtException')` and `process.on('unhandledRejection')` in the
  main process. Gesture input is best-effort: log the frame, drop it, keep
  running. The next frame arrives 33 ms later carrying the current truth.
* `window.addEventListener('error')` and `('unhandledrejection')` in the renderer.
* The `on()` helper in `env.ts` — the single funnel every renderer event passes
  through — now wraps each listener in a try/catch. A malformed frame is dropped
  and the list keeps working.
* `stdin`/`stdout` `'error'` handlers on the pointer helper, plus a `destroyed` /
  `writableEnded` check before every write, so a pinch that lands on a helper
  being replaced cannot leave a stream error unhandled.

### Verified

- The guarded listener was replicated and tested directly: a deliberately
  poisoned frame is logged and dropped, and the following two frames paint
  normally — "RECOVERED", not "STILL FROZEN".
- The process-level nets were tested against both a synchronous throw and an
  async rejection: both are caught and the process stays alive.
- Python: **266 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.
- The app launches with no uncaught errors in stdout or stderr.

I could not reproduce the original freeze on demand — it needs a real pinch in
the gap after a re-arm — so the specific throwing line is still unknown. What is
now guaranteed is that whatever it is, it can no longer freeze the app: it gets
logged and the next frame is processed normally.

---


## 2026-11-11 (twenty-fourth pass) — a grabbed window stays on the laptop until you drag it off

### What was wrong

Reported: "When I said grab the window I think you didn't understand properly. If
I grab it, it should move within the laptop first. Only if I then look at the
iPad and drag the window out of bounds of the computer screen, should it hide it
from the computer and transfer it to the iPad."

The old model read the grab as a *routing* gesture. On `window.release` it looked
at which screen you were facing and moved the window there. Two consequences,
both wrong:

* Looking at the iPad while letting go of a window sent it to the iPad even when
  it had never left the laptop.
* The drag itself was unbounded, so pushing the hand right walked the window off
  the edge of the screen and it disappeared while still being dragged.

A grab is *direct manipulation of a window on the laptop*. It only becomes a
transfer at the moment the window is physically pushed off the screen.

### What it does now

* The drag is **clamped to the laptop screen**. Grab a window and move it and it
  travels freely, but stops at the border instead of sliding out of view.
* Gaze alone never moves a window. `window.release` no longer transfers anything;
  releasing simply leaves the window where it was dragged.
* `window.handoff` is a new event, emitted only when the window is at the screen
  edge **and** the user is looking at the iPad. That is the transfer, and it is
  the only path that puts a window on the tablet.
* Once handed off, the drag ends so the window does not fight the capture.

### Two bugs found while testing this

* **The handoff was unreachable.** The first version required the window to be
  15% of a screen width *past* the edge. Hand coordinates are normalised 0..1, so
  a window grabbed mid-screen can travel at most one screen width — it never gets
  15% beyond the right edge. Measured: the furthest reach was x=1735 against a
  threshold of 2208, so the transfer could never fire. Now the test is *at* the
  edge, which the clamp already makes deliberate.
* **The edge test used a stale position.** It ran before the easing update, so it
  compared last frame's coordinates against this frame's hand. Easing now happens
  first and the decision second.

### Verified

- Simulated the drag maths directly. Looking at the laptop: the window stops at
  the border (x=1920) and **never** hands off. Reaching the edge and then looking
  at the tablet: `HANDOFF` fires.
- Python: **266 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.

Not verified with a real hand and a real window — the clamp, the edge reach and
the capture handoff need a physical grab to confirm.

### The four-finger desktop slide

Asked again whether the smooth trackpad desktop slide can be replicated
universally. Checked rather than assumed this time:

| Approach | Result |
|---|---|
| `IVirtualDesktopManager` (public, already in our helper) | Has only `IsWindowOnCurrentVirtualDesktop`, `GetWindowDesktopId`, `MoveWindowToDesktop`. **No switch method.** |
| `ImmersiveShell` via `CoCreateInstance` | `hr=0x80004002` E_NOINTERFACE — refuses external callers |
| Taskbar HWND to shell object | Hard segfault in `GetObjectForIUnknown` |
| CLSID registration | Registered, but no `InProcServer32` DLL — activated internally |

So a universal, smooth, OS-level desktop slide is not available. `Win+Ctrl+Arrow`
is the only switch path that works without version-pinned vtable offsets, and it
snaps. Left as is per "if it is not possible leave it".

---


## 2026-11-11 (twenty-third pass) — everything but the pinch was dead, and the desktop slide is continuous

### Only the pinch worked

Reported: "none of the gestures except the pinch works."

A one-word regression, mine, from the pass before. `serve.py` passed
`scrolling=pointer.scrolling and self.machine.scroll_armed` into `detect_fist`,
and `detect_fist` short-circuits to `in_front=False` when `scrolling` is true.

A fist satisfies the three-finger scroll pose too — ring and pinky curl to nearly
the same values — so the moment the wheel armed, the hand was reported as
"scrolling" on every frame and the grab branch could never run again. The arm
stayed set once you had scrolled at any point, so grab and dictation stayed dead
for the rest of the session while the pinch (which runs on its own path) kept
working.

Now gated on `machine.scrolling` — the wheel's *live* state, which ends with the
wheel — instead of the armed flag. Verified: a held fist grabs, a sustained cup
at the mouth dictates, and a real vertical sweep still scrolls without grabbing.

### The desktop slide is a proportion, not a step counter

Reported: "one step should not equal to one desktop... as I move from right to
left or vice versa with my left fist, it should slowly move the thing in that
direction until it eventually reaches the next desktop similar to a trackpad 4
finger gesture. Not a sudden jerk."

Correct, and the previous code was exactly the thing being complained about: it
counted whole `desktop_step` chunks of travel and fired a switch per chunk, so
any movement past the threshold was an instant jump.

It is now a **continuous proportion**. `_desk_progress` accumulates sideways
travel as a fraction of one step in the range -1..1, and a desktop is committed
only when the hand covers a *whole* step. Measured:

* A nudge of 0.07 (well under the 0.12 step) switches **nothing**, and leaves
  progress at 0.58 — the travel is remembered but not acted on.
* Continuing to slide commits **one** desktop when progress reaches 1.0.
* A long steady sweep across the frame produces an evenly spaced series of
  switches rather than one jump.
* Reversing mid-slide discards the banked progress and restarts from the
  turn-around point, so a hand that had built 90% of a step and turned around
  cannot still commit the desktop it just left.

Windows cannot animate the slide itself — Win+Ctrl+Arrow is the only public entry
point and it snaps — so the *decision* is progressive even though the shell's
final move is instant. That is a platform limit, not a tuning choice.

### Verified

- Python: **266 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.
- New tests: a short nudge switches nothing but banks progress; sliding past a
  full step commits exactly one desktop; reversing cancels the progress.
- Grab and dictation re-verified directly after the regression fix.
- App launched end to end with no errors in stdout or stderr.

Not verified with a real hand: the 0.12 step size (whether a comfortable arm
sweep reaches one desktop), and whether the missing animation still feels abrupt
enough to matter.

---


## 2026-11-11 (twenty-second pass) — unsticking the wheel, actually drawing the left hand, and a trackpad-style desktop swipe

### Scrolling never stopped

Reported: "Once I start scrolling and unpinch my fingers, it gets stuck in
scrolling mode."

A self-refreshing latch, introduced by me two passes ago. `detect_pointer` was
given `was_scrolling` and returned `scrolling=True` whenever it was set — and
`serve.py` then refreshed its "last seen scrolling" timestamp from that same
returned value. The latch therefore re-armed itself on every frame and could
never expire, so opening the hand left the wheel running forever.

`was_scrolling` still suppresses the click, which was its entire purpose, but it
no longer reports the pose. The caller owns the timing. Verified: scrolling ends
1.6 s after the pose stops.

### The left hand still was not drawn

The service was sending `landmarks.hands` (added last pass), and the renderer was
reading it. The field was being dropped in between: `normaliseStatus` in
`packages/desktop/src/main/gestures.ts` rebuilds every status field by hand, and
`hands` was not in that whitelist. The renderer therefore always took its
single-hand fallback.

Added to `normaliseStatus` and to the main-process `GestureStatus` type. Verified
against the live service: `landmarks` now carries `face`, `hand` **and** `hands`,
with a real hand in it.

### The desktop swipe is now the trackpad gesture

Reported: "I shouldn't have to unclench my fist. It should move the desktops as I
move my fist just like how it would be if I would just use 4 fingers on my
trackpad."

The previous rule switched once per cup and required an unclench between
switches — not the trackpad at all. It is now continuous:

* Hold the fist and move. Every `desktop_step` of horizontal travel switches one
  desktop, in the direction of the movement, for as long as the fist keeps going.
* **No unclenching between switches.** Releasing only re-anchors, so the next
  fist is measured from where it forms instead of from where the last one ended.
* The anchor advances by exactly the travel consumed, so slow movement accumulates
  instead of being discarded each frame. Without that, slow sweeps never fired.
* Direction comes from the movement, never from alternating, so it is predictable.
* `desktop_step` 0.20 → **0.12** and `desktop_cooldown_ms` 800 → **120**, because
  the old values made one swipe cover most of the frame before anything happened
  and then paused a long time before the next. `desktop_max_steps_per_frame = 2`
  stops a fast sweep trying to cross twenty desktops in one frame.

### Verified

- Python: **260 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.
- New/rewritten tests: a held fist walks desktops as it moves and reverses with
  the hand, a *still* fist switches nothing, partial travel carries between
  frames, releasing re-anchors, and an unbroken sweep keeps switching without
  release.
- Scroll unstick verified directly: `scrolling` True during the pose, False after.
- The compiled main process was checked to contain the `hands` pass-through, and
  the live service was confirmed to send a populated `hands` array.

Not verified with a real hand: the 0.12 step and 120 ms cooldown cadence (whether
it switches too eagerly or too sluggishly), and whether both skeletons appear —
that needs two hands in frame on your machine.

---


## 2026-11-11 (twenty-first pass) — a centred cursor, both hands drawn, and a desktop switch that just works

Four reports, four distinct causes.

### The cursor starts offset to the right

`pointer_position` scales the palm around a neutral point, and with no
calibration that point was `POINTER_CENTER` — the middle of the **camera frame**.
Nobody holds their hand in the middle of the frame, so the cursor started offset
by exactly how far off-centre the hand rested, and it had to be re-centred by
hand every launch.

Measured with a hand resting at x=0.62: the cursor landed at **0.92**, hard
against the right edge. That is the report, numerically.

The neutral point is now learned from the first few steady sightings of the palm
(`AUTO_CENTER_SAMPLES = 8`, median so one moving frame cannot bake in an offset).
Same hand now maps to **0.50**, dead centre. Sampling stops as soon as a point is
established — if it kept following the hand, moving the cursor would move its own
origin and the cursor would drift forever. A deliberate calibration still wins,
is never overwritten by the learned value, and cancels it.

### Only one skeleton was drawn

The tracker was already following two hands (`num_hands=2`); the preview payload
sent only `landmarks.hand`, the right hand that drives the cursor. So a detected,
working left hand was invisible, which read as "not tracked at all".

`landmarks.hands` now carries every detected hand with its label, and the preview
draws all of them — the left one dimmer, behind the cursor hand. The field is
optional in the renderer type so an older service build still draws the single
hand instead of nothing.

### "Left hand only — use your right"

The left hand drives the desktop swipe perfectly well on its own, so the label
was scolding the user about a frame that was working. It now reads "Left hand —
desktop swipe; raise right to point".

### The desktop switch needed the right hand, and worked half the time

Three separate faults:

1. **A cup needed 20% of the frame of sideways travel.** A cupped hand re-formed
   in place produces almost none, so it only fired when the arm happened to
   drift. Forming the cup is the gesture; the travel was never the point. A fresh
   cup now switches immediately, and successive cups **alternate** direction, so
   cupping repeatedly walks the desktops back and forth — which is what was
   asked for: "responsive to the point where I should be able to continuously cup
   my left fist and switch back and forth".
2. **The gesture never re-armed when the hand left the frame.** The reset only ran
   when a left pointer was present, so lowering the hand — the release half of
   the gesture — left it un-armed. The reset now runs unconditionally.
3. **The cooldown was 800 ms**, which made repeated cups feel unresponsive.
   350 ms is enough that one cup cannot register twice as the fist wobbles.

A deliberate sideways sweep still moves several desktops, one per `desktop_step`,
so the old behaviour is a subset of the new one rather than gone.

### Cupped fist vs scroll, while the hand is moving

The remaining overlap is real physics: a cup and a scroll reach nearly the same
ring/pinky curl, and a fist *in motion* looks exactly like a sweep. Tightening the
`open_curl` band alone lets fists through.

`three_finger_pinch` now also rejects the combination that identifies a cup — an
only-partly-open ring/pinky *together with* a folded index — while leaving a real
reach (straighter index) alone. Measured on a moving cup: one stray notch then a
clean grab, against four notches and no grab before.

### Verified

- Python: **257 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.
- Two new tests: `test_repeated_cups_walk_desktops_back_and_forth` (six cups →
  six alternating switches) and `test_the_desktop_swipe_rearms_when_the_hand_leaves_the_frame`.
- Auto-centring proven numerically: 0.92 → 0.50 for a hand resting off-centre.
- Live service queried over its websocket: `landmarks` carries `face`, `hand` and
  **`hands`**, cameraMean 113, face visible, 28.4 fps.

Not verified with a real hand: whether one stray notch still appears when you cup
while moving, and how the 350 ms cooldown feels when cupping fast. Both need you
in front of the camera.

---


## 2026-11-11 (twentieth pass) — a fist is a grab, and dictation actually dictates

*"Whenever I try to grab a window, it detects it as scrolling and scrolls
instead. It even says scrolling on the stat bar instead of window grab. Also
enable dictation when I cup my fist next to my mouth."*

### The fist that stayed a wheel

Arming was decided by travel alone: 5% of the frame inside 400 ms turned the pose
into a wheel. Bringing the fist *into* position covers far more than that, so the
wheel armed on the way up — and once `_scroll_armed` was set it stayed set for as
long as the pose held. Measured with a realistic 500 ms raise: **three notches
fired and `window.grab` never fired at all.** That is exactly the report.

Arming is now revocable. An armed wheel that stops travelling for `scroll_arm_ms`
hands the pose back to the grab path and drops its accumulator. A real sweep keeps
moving; a fist settles and holds. After the fix the same 500 ms raise grabs, and
stops scrolling as soon as the hand is still.

This pass also records what was **tried and rejected**, because each looked
plausible:

- Starting the accumulator clean at arming. Killed ordinary slow sweeps — six
  tests, because at 5-10 fps the arming travel is most of a notch.
- Requiring a second frame of travel before arming. Same six failures.
- A one-frame confirmation gate on the first notch. Eight failures.
- Vetoing the wheel whenever the hand is in the grab band. Broke every scroll
  test: scrolling is done with the hand out in front too, so the band cannot
  separate them.

None of those survived the suite, so none shipped. The revocable-arming change
does, and the four new/updated tests prove it.

Some notches during the *raise* are unavoidable and are not a bug: the hand
genuinely travels up into position and the machine cannot know the intent yet.
The test asserts the property that matters — the grab fires, and nothing scrolls
once the fist is held.

### Dictation was a gesture with nothing behind it

The machine already emitted `dictation.start` correctly (verified directly: a
sustained cup at the mouth produces `dictation.start`). The desktop received it,
forwarded it to the renderer, and **the renderer ignored it** — nothing anywhere
listened. So the gesture was real and the action did not exist.

`dictation.start`/`.stop` now tap **Win+H**, Windows' own voice typing, via a new
`H` helper command. Using the engine Windows already has beats inventing a second
one: it brings its own microphone, language and privacy settings. Win+H is a
toggle, so ending the cup turns it back off rather than leaving the microphone
live after the hand comes down. Gated on `systemPointer` and skipped while the
iPad owns control, like the other system actions.

### Verified

- Python: **255 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.
- `test_a_fist_raised_then_held_grabs_instead_of_scrolling` was run against the
  unfixed code and fails there with `['grab.hold', 'pointer.scroll',
  'pointer.scroll']` — no `window.grab` — which is the reported symptom.
- The extended helper C# compiles under PowerShell, exposes `Dictation`, and a
  live helper process accepted `H` and exited with empty stderr.

Not verified with a real hand: whether your raise is slow enough for the
`scroll_arm_ms` revoke to land before you expect the grab, and whether Win+H
behaves with the target app focused. Both need the camera and the desktop.

---


## 2026-11-11 (nineteenth pass) — the left hand on its own, a drag that survives, and a window that stays put

Three reports in one go:

1. *"the left hand does not work unless my right hand is visible"*, and the window
   movement was *"abrupt"*.
2. *"when I change the desktop, the app is running on this desktop so it doesn't
   work anymore"*.
3. *"the scrolling is not smooth. Sometimes instead of scrolling it selects... and
   moving windows does not work at all."*

Each was a real bug, and each is now covered by a test that fails without the fix.

### The left hand depended on the right hand

`_update_desktop_switch` sat *after* the tracking gate. That gate is
`hand_visible and face_visible and ...`, and `hand_visible` is the **right** hand
— the pointer is right-hand-only by design. So with the right hand out of frame
the machine took the `not tracking_ok` path, called `_clear_holds()`, and returned
before the swipe could accumulate any travel. The anchor was reset every frame,
so a left-hand swipe only ever worked while the right hand happened to be up.

The left-hand block now runs **before** the gate. The two hands are independent
gestures; neither may gate the other.

The test drives it with `hand=False, face=False` — genuinely no right hand in
frame. Put back in the old position, the test reports no switch at all.

### Scrolling selected instead of scrolling

`detect_pointer` accepted `was_scrolling` and **never read it**. The scroll pose
is checked before the pinch, but on any frame where the third finger drifted off
the thumb the pose stopped matching and the hand fell straight through to the
pinch test — pressing the button in the middle of a scroll. That is the "it
selects" report: the wheel stuttered and a selection started underneath it.

A running scroll now keeps `scrolling=True` and suppresses `pinch`. The latch is
bounded by `SCROLL_STICKY_MS = 250` in `serve.py`, matching the wheel's own grace
window, so a dropped frame cannot click mid-scroll but opening the hand still
ends the scroll immediately.

### Moving a window stopped as soon as the pose read as a scroll

The pointer handler did `if (frame.scrolling) return;` **before** the drag. A fist
and the scroll pose are the same shape on a real hand, so a few drift frames
flipped the classification and the desktop dropped every drag frame while it
"scrolled the page" instead. Once a window is physically held, the drag owns the
frame: the guard is now `if (frame.scrolling && !windowDrag) return;`.

### The abrupt movement

Window positions were sent raw every frame and rounded to whole pixels, so at
30 Hz with landmark jitter the window juddered and could jump several pixels on
one bad frame. `windowDrag` now keeps `smoothX`/`smoothY` and steps 35% of the
way to the target each frame (`WINDOW_DRAG_EASING = 0.35`). That smears the
jitter into motion the eye reads as smooth at the cost of one frame of latency.

### Switching desktop stranded ORBIT

The Win+Ctrl+Arrow that the swipe sends moves the **entire** desktop, ORBIT
included. So after one switch the app was on the desktop the user had just left
and looked dead.

Electron cannot help here — `setVisibleOnAllWorkspaces` is documented as
"does nothing on Windows". The helper now pins instead: `IVirtualDesktopManager`
(`IsWindowOnCurrentVirtualDesktop` / `GetWindowDesktopId` /
`MoveWindowToDesktop`) behind a new `Z <hwnd>` command, re-sent six times over
720 ms after each switch because the shell animates it and the new desktop is not
current the instant `switchDesktop` returns.

### Verified

- Python: **251 passed, 0 failed**. `npm run typecheck` and `npm run build` clean.
- The three new tests were each run against the *unfixed* code and fail there:
  left-hand switch `[]`, scroll-click `scrolling=False`.
- The helper C# compiles under PowerShell, and `PinToCurrentDesktop` returned
  `True` on a live foreground window and on the shell window, and correctly
  refused `IntPtr.Zero`, run directly against the extracted helper source.

Not verified with a real hand: whether `WINDOW_DRAG_EASING = 0.35` feels right,
and whether the pin genuinely keeps ORBIT on screen through a real desktop
switch (that needs a live switch with the app running).

---

## 2026-11-11 (eighteenth pass) — a gentler wheel, and a fist that can still grab

Reported: *"Decrease the scrolling sensitivity, when I try to grab a window by
putting my fist in front, it detects it as a scroll motion not a grab window
motion. Also if I grab in front with my left hand, make it scroll between
desktops."*

The left-hand desktop switch was already built in the seventeenth pass and is
wired end to end (`desktop.switch` → `systemPointer.switchDesktop` → the helper's
`K +/-1` → Win+Ctrl+Left/Right). It needed no change; the hand just has to be
read as a left fist held in front.

### Sensitivity: one notch now costs more travel

`scroll_step` 0.06 → **0.10** screen heights per notch. A 0.08 sweep that used to
produce a notch now produces none; 0.12 gives exactly one. This is the requested
"decrease the sensitivity".

That change exposed a second bug in the same path. `scroll_max_speed` was 3.5
screen heights per second, a guard against landmark jumps. Making the wheel less
sensitive means reaching a notch takes *more* travel, so an ordinary deliberate
sweep crosses the guard and gets discarded as a glitch — scrolling went dead
outright. Raised to **6.0**, which still rejects a real landmark jump (a 40% jump
in one 33 ms frame is ~12/s).

### The fist that turned into a wheel

The pose gates already separated fist from scroll (`max_index_curl` 0.50, against
live readings of 0.12 for a scroll and 0.57-0.74 for a fist), so the remaining
hole was the *arming* rule. A closed hand only becomes a wheel after travelling
`scroll_arm_distance` inside `scroll_arm_ms`. Reaching forward and closing the
hand produces a little travel on its own; when that crossed the arming distance
the wheel started and the grab branch was skipped for the rest of the gesture.

Arming now requires the travel to be *held*: if the hand comes back under the
arming distance the motion is forgotten, and the pose only re-bases after
`scroll_arm_ms` of staying still. A fist that settles into position therefore
stays a fist and grabs.

### Verified

- Python: **244 passed, 0 failed**.
- New `test_a_fist_that_drifts_while_forming_still_grabs` reproduces the report
  and fails if `scroll_arm_distance` is loosened back to 0.02 — checked by
  running it with the old value, where the wheel arms on the drift.
- Direction tests (`up` pushes content up, `down` pushes it down) still pass.

Not verified with a real hand: whether 0.10 per notch feels right, and whether
the left fist lands in the `in_front` band where the arm naturally goes. Both
need the camera.

---

## 2026-11-11 (seventeenth pass) — a fist is not a wheel, and the left hand drives desktops

Live report after the wheel was actually fixed: *"When I try to grab the window,
it is scrolling smoothly (very smoothly) but inverted. When I actually try to
scroll, it doesn't scroll properly at all. It is at like 1 FPS."* Then: *"Decrease
the scrolling sensitivity… when I try to grab a window by putting my fist in
front, it detects it as a scroll motion not a grab window motion. Also if I grab
in front with my left hand, make it scroll between desktops."*

### The scroll rate: the guard threw away real sweeps

The wheel was fine; the frames were not. The jump guard compared one frame's
travel against a fixed 10 % of the screen height. At the 5–10 fps this laptop
drops to under load, one frame of an ordinary sweep moves more than that, so
almost every frame was discarded — the "1 FPS" report was literal. It now tests
**speed** (3.5 screen heights per second) and keeps any travel the 3-notch
per-frame cap holds back instead of dropping it, so a fast sweep lands in one go.

Direction was also backwards: the page now follows the hand. Hand up sends a
negative wheel delta, so the content moves up with it.

Sensitivity is reduced from 0.035 to **0.06 screen heights per notch** — real use
showed a held hand drifting into wheel notches.

### The real bug: a fist and a scroll pose are the same shape

The live probe (status stream, 3D reach metrics) settled it. Fist frames and
scroll-pose frames, recorded minutes apart on the same hand:

```
fist    ispan 0.45-0.58  mspan 0.47-0.66  index curl 0.57-0.74  ring 0.52-0.66  pinky 0.25-0.53
scroll  ispan 0.96-1.10  mspan 1.21-1.38  index curl 0.00-0.12  ring/pinky open
```

The **outer fingers do not separate the poses** — the fist's ring/pinky curls
(0.52–0.66) sit inside the open-finger gate, and an earlier fist attempt reported
0.6–0.8 on the ring/pinky just like a scroll frame. That is why every gate that
accepted the scroll accepted the fist. The **index does** separate them by a mile:
a scroll *reaches* with the index (tip-to-knuckle span ~1.0 hand-widths, curl
~0.1), while a fist folds it (span ~0.5, curl ~0.7).

`three_finger_pinch` now requires `index curl < 0.50`, and the test fixture was
rebuilt to model a reaching hand instead of folding the index back into the palm
(the old fixture scored 0.89 and had been validating the bug).

Movement is a second backstop: the wheel stays off until the closed hand has
travelled **0.05 screen heights within 400 ms**, and a pose held still re-bases
instead of drifting into a scroll. At 0.06 per notch that travel is less than a
notch, so arming costs nothing. Once armed, the wheel keeps the pose until the
hand opens, so slowing mid-scroll does not turn the drag into a grab.

`detect_fist` is now told only about an *armed* wheel, not the raw pose, so a
held fist is measured for the front band and can grab.

### Left-hand fist: virtual desktop switching

MediaPipe already runs two hands. The left hem is read separately (own
`detect_fist` call), and a left fist in front becomes a horizontal switcher:
0.20 screen widths of travel fires `desktop.switch`, once per sweep with an
800 ms cooldown. The desktop helper sends Win+Ctrl+Left/Right, which is exactly
what the four-finger trackpad swipe triggers on Windows; there is no public API
for the gesture itself. The left hand still never touches the cursor.

### Verified

- Python: **241 passed, 0 failed**.
- `npm run typecheck` clean; desktop main rebuilt.
- The new C# `Desktop()` compiles in the shipped helper source, and a real
  `Desktop(1)` → `Desktop(-1)` round trip was sent successfully.
- ORBIT relaunched: `phase: armed`, `cameraMean 135.7`, 17.4 fps.

Not yet verified with a real hand: whether the front band sits where the left arm
naturally goes, and whether one sweep feels like the right amount of desktop
travel. The index-curl margin is wide (0.12 versus 0.57 on the recorded frames),
so the grab should now win without a dwell.

---

## 2026-11-11 (sixteenth pass) — the wheel helper had never turned the wheel

Live report: zooming the hand into the scroll pose froze the cursor in place but
the page did not move, and dragging a window worked once, then jumped and
refused to behave. Two unrelated defects, both reproducible without guessing.

### Bug 1: `[OrbitMouse]::Wheel()` threw on every call, and a `catch { }` hid it

The pointer helper is a C# class compiled from a PowerShell here-string. It had
both

```csharp
public const uint WHEEL = 0x0800;
public static void Wheel(int notches) { ... }
```

PowerShell resolves members **case-insensitively**, so `::Wheel` matched the
`WHEEL` constant first and the call failed with "does not contain a method named
'Wheel'". That call sat inside `catch { }`, so the helper carried on, answered
every other command, and silently ignored every `S` (scroll) command. The gesture
machine *did* recognise the pose — which is why the cursor froze — but no wheel
message ever left the process.

Renamed the constant to `MOUSEEVENTF_WHEEL`, Windows' own spelling, so the
method name is unambiguous.

Proof, using the exact helper the app ships, against a real Chrome page and read
back through UI Automation's scroll percentage:

```
start 0%   S -3 -> 3%   S -3 -> 6%   S 3 -> 3%
```

Three notches per command, both directions. Also verified `WM_MOUSEWHEEL`
reaches a window via `SendMessageTimeout` (`sendOk=1`), and that the wheel now
goes to the window **under the cursor** rather than the focused window (which is
ORBIT itself while the user watches the Gestures page).

### Bug 2: a misread pinch silently cancelled a held grab

A balled fist rests its thumb beside the index, so single frames are recognised
as a thumb-index pinch. The pinch branch called `_clear_holds()`, which nulled
`_grab_phase` **without emitting `window.release`**. The desktop therefore kept
dragging a window the service had already forgotten; when the fist was read
cleanly again the hold completed *again* and `window.grab` re-based the window at
the rectangle fetched from `GetForegroundWindow` — the jump, and the reason a
second drag looked like a restart of the first.

Now a held grab owns the hand: while `_grab_phase` is set, pinch and scroll are
suppressed before the pointer path, so a misread pinch cannot click, scroll or
release it. The existing 300 ms release grace still covers `in_front` dropouts,
and only a real release or `gesture.reset` ends the drag.

Two smaller corrections in the same area:

- `pointer.scroll` now carries its gaze target like a click, so looking at the
  iPad does not turn the laptop's page.
- The cooldown after releasing a grabbed window is 400 ms, not 1.5 s. The 450 ms
  fist hold already prevents accidental re-grabs; making the user wait two
  seconds to pick up a second window was just friction.

### Verified

- `python services/gestures/tests/test_gesture.py` — **212 passed, 0 failed**.
  New coverage: a misread pinch cannot cancel a held grab, a misread three-finger
  scroll cannot turn the wheel mid-drag, and a fresh fist grabs a second window
  after a release.
- Typecheck and full build clean.
- Shipped helper, real Chrome page: three notches per `S` command in both
  directions (numbers above).
- ORBIT relaunched: `phase: armed`, `cameraMean: 133.5`, `cameraDark: false`,
  hand detected, 16–30 fps.

**Still not verified:** the feel of a real scroll sweep (how many notches a
comfortable hand movement produces) and a full drag with a live fist. Both need
the user in front of the camera; the mechanics are now proven, the tuning is not.

---


The tenth-minute live sample settled the "my fist is not recognised" question in
an unexpected way: **18,518 frames at ~30 fps, zero hands and zero faces**. No
amount of curl tuning can help if MediaPipe is handed nothing to measure.

Diagnosis, in order:

1. The gesture service was healthy: `phase: armed`, no camera error, 30 fps.
2. Opening the same camera from a second process *while the service held it*
   returned `ok=True` with **mean brightness 0.0** — a black stream, not a busy
   error. Windows will do that: the device is handed over, but no frames arrive.
3. With the service stopped, the same camera produced a normal frame (mean 107).
   The frame showed an empty room with a drying rack. Nobody was in front of the
   webcam during the sample.

So the real-hand reports could not be reproduced from this shell; the gesture
code was never given a hand. The honest conclusion is that the fist threshold
remains unvalidated on a real hand, and the sampler is what will validate it.

### Fix: measure the frame, not just the landmarks

A black stream is indistinguishable from an empty room in the old status: both
produce `handDetected=False, reason: no hand`. `Tracker.read()` now reports
`frame_mean`, the service exposes `cameraMean` / `cameraDark`, and the Gestures
page shows the brightness plus a warning banner. If the stream stays below 6/255
for two seconds, `Tracker.reopen_camera()` releases and reopens the device
(rate-limited to once per eight seconds, skipped for the first 90 frames so a
camera's normal start-up fade cannot trigger it). This is exactly the failure
mode found in step 2: a second open reads black for as long as it lives, and a
reopen once the other app lets go recovers it.

The preview draws landmarks, never video, so a black camera used to look like a
merely idle page. It no longer can.

### Fix: one hidden finger no longer loses the fist

The grab rule required middle, ring *and* pinky above the curl gate. In a fully
balled fist the pinky frequently hides behind the palm and reads partly open,
which rejected the whole pose. The rule now still passes when all three are
closed, or when the two strongest are at least 0.80. That keeps a natural pinch
out: it closes the middle but leaves the ring and pinky open, so its second
strongest finger stays well below 0.80. A regression test covers both the
weak-pinky fist and the single-curled-finger non-fist.

### Verified

- `python services/gestures/tests/test_gesture.py` — **190 passed, 0 failed**.
- Typecheck and build clean.
- Live tracker probe (service stopped): `success=True`, brightness ~106,
  640×480, `reopen_camera()` returns True and frames keep flowing.
- Live service after relaunch: `phase: armed`, `cameraMean: 109.5`,
  `cameraDark: false`, 31 fps.
- The `cameraMean` field appears on the wire and is normalised by the desktop
  main process.

**Still not verified:** fist/scroll/window-drag with a real hand in frame. The
camera is working; the user has to be in front of it. The Gestures page now says
whether it is an empty room or a dead stream.

---

## 2026-11-11 (fourteenth pass) — a real fist, a real window, and a three-finger scroll

Reported as: "When I ball my fist fully it doesn't work. And it also doesn't grab
the active window and allow me to move it around. Also, when I pinch with my
index, middle and thumb, I want it to scroll."

### Fist accuracy: measure the hand in 3D, not its shadow

The grab gate used only the normalised 2D landmarks. That projection is the
problem: when the hand is edge-on, or a balled fist hides its fingertips behind
the palm, the MCP-to-PIP bone collapses and the tip-to-MCP span no longer tells
you whether the finger is extended. A genuinely closed fist could score below
the 0.55 gate and never grab.

`finger_curls_3d()` now measures the same anatomical ratio on MediaPipe's metric
**world landmarks**, which are rotation-invariant, and `fist_pose` prefers them
whenever all four fingers are measurable. The 2D path remains the fallback. The
front band's outer edge was widened from 2.6 to 3.5 face widths; the 0.75–1.15
dead zone is unchanged.

The Gestures readout now shows both `fingerCurls` (2D) and `fingerCurls3d`, so a
real fist can be diagnosed rather than guessed at.

### Scrolling: thumb + index + middle, ring and pinky open

`three_finger_pinch()` requires the middle tip to be near the thumb as well as
the index, and requires ring and pinky to stay open. That last part is what keeps
it distinct from a fist. `detect_pointer` checks it **before** the click path and
returns `scrolling` with `pinch=False`, so the left button is released on the
same frame the third finger arrives.

The machine accumulates vertical hand travel at 0.035 screen heights per notch
and emits `pointer.scroll` with a signed notch count. The Windows helper turns
that into `MOUSEEVENTF_WHEEL` (120 units per detent); a throw is not emitted when
a scroll ends the pinch.

### Grabbing the real window

The PowerShell helper now exposes `GetForegroundWindow`, `GetWindowRect`,
`SetWindowPos`, `IsZoomed` and `EnumWindows`. A `window.grab` asks it for a target:
the foreground window, or the topmost other visible titled window when ORBIT
itself is focused (ORBIT's PID is skipped). A maximised target is restored first.
The main process records the grab origin and moves the window from pointer-frame
deltas, so it follows the hand 1:1 instead of jumping. Opening the fist,
`gesture.reset`, lost tracking, disarm, stop and error all end the move.

The helper's C# compiles and prints `READY` (verified standalone). The virtual
desktop available to this shell has no interactive window, so a throwaway window
could not be created to exercise `SetWindowPos` end to end; that needs the user's
desktop.

### Verified

- `python services/gestures/tests/test_gesture.py` — **187 passed, 0 failed**
  (new tests cover 3D fist recovery, scroll detection, scroll direction, and
  click suppression).
- `node packages/server/test/pairing.test.mjs` — **15 passed, 0 failed**.
- `npm run typecheck` clean.
- Helper script standalone: compiles and prints `READY`.

**Not verified:** a real fist's 3D curl values, the exact scroll step, and moving
a real window with the hand. The Gestures readout's two curl rows exist for the
first; the scroll step and window drag are the first two things to try live.

---

## 2026-11-11 (thirteenth pass) — the mirror swapped left and right, so the wrong hand was tracked

Reported as: "It detects my left hand as right and right as left", plus
"grabbing windows with my fist doesn't work yet".

### Root cause: MediaPipe's handedness was taken from the mirrored frame

`tracker.py` mirrors the camera frame with `cv2.flip` before inference so the
preview and the pointer's x-axis match the user. The code then assumed
MediaPipe's *legacy Solutions* convention ("handedness assumes a mirrored
input"), so it did **not** swap the labels. The Task API is the opposite: its
docs state handedness describes the subject's hands and that "passing a
horizontally mirrored image will invert these outputs".

So the user's right hand arrived labelled `Left`. `pick_hand_index` correctly
refused it, the pointer followed the left hand, and every right-hand fist was
treated as "no hand" — which is why grabbing never fired. The pointer moving at
all made this look like a gesture bug rather than a labelling one.

`swap_handedness()` now exchanges the labels immediately after extraction, with a
regression test that also exercises the end-to-end selection. `handLabel` in the
status stream is the corrected, physical label.

### Grabbing from the Gestures page

The renderer's source list was only populated by the Workspace page. After a
fresh launch, opening Gestures first meant `sources` was empty and a grab failed
with "No window to grab yet" — even for a perfect fist. The grab handler now
enumerates windows on demand when the list is empty, so the gesture works from
any page. The page also says **"Fist — hold it in front of your chest"** when the
hand is closed but outside both distance bands, instead of just "Fist".

### Verified

`python services/gestures/tests/test_gesture.py` — **168 passed, 0 failed**;
`node packages/server/test/pairing.test.mjs` — **15 passed, 0 failed**;
`npm run typecheck` and `npm run build` clean. After relaunch the live service
still reports `phase: armed`, `armed: True`, and the settings remain
`version: 2` / `true`.

**Not verified:** the corrected handedness and the real distance band still need
a person in front of the webcam. The Gestures readout now shows `handLabel`
(the physical hand), `distance`, `curl` and `reason` for exactly that check.

---

## 2026-11-11 (twelfth pass) — the pointer moved, but every click was silently disarmed

Reported as: "Only the movement of the pointer takes place but left clicking by
pinching or grabbing active windows don't work." The user also asked whether
mouse control depended on an iPad, and whether there was an arm switch.

### Root cause: a persisted `false` that nothing could show or change

The gesture machine returns an empty event list while `armed` is false, but
`serve.py` broadcasts pointer frames *before* that gate. So the cursor moved at
30 Hz while every `pointer.press`, `window.grab` and dictation event was thrown
away — exactly the reported split. The live service confirmed it: `armed: False,
phase: inactive`.

The value came from `gestureArmedByDefault` in the user's `settings.json`. The
code default had since become `true`, but settings merge the stored value over
the defaults, and there had never been any UI to change it. So an old default
disabled the feature permanently.

### Arming is now explicit and visible

- A settings v2 migration adopts the armed default once, because a stored
  `false` from before the toggle existed cannot have been a user choice. A
  deliberate disarm after v2 is still respected across restarts.
- The Gestures page has an **Enable hand control** checkbox. It calls the same
  arm/disarm commands and persists the choice alongside them in the main
  process, so a camera restart does not quietly re-arm after the user turned it
  off. Pointer frames now carry `armed`; while disarmed the main process stops
  moving the real cursor too, so the switch is a true master control rather than
  a filter that only disabled clicks.
- The renderer no longer re-arms from a startup value on every `running` state;
  the main process owns that decision and reads the live preference.

### Right hand only

`pick_hand_index` used to fall back to index 0 when the right hand was absent,
so a lone left hand could drive the cursor. It now returns `None` unless the
requested hand is present, and `serve.py` always requests `Right` rather than
following a label captured by an older calibration. Status carries
`handDetected`/`rightHand`, and the page says "Left hand only — use your right"
instead of looking broken.

### One fist rule for grabs and pinches

`detect_fist` classified "curled" with the average of all four fingers while the
pinch gate used middle/ring/pinky only. A loose cup with a partly extended index
could therefore look open to the grab path while looking like a fist to the
pinch path. Both now use `fist_pose()`, and a regression test pins the loose-cup
case.

### No iPad required

With no receiver connected, a gaze that points at where the iPad would be now
falls back to the laptop for the pointer stream, pinch presses and window
grabs/releases. Previously the OS cursor stopped, a pinch press returned before
pressing the real button, and a grab could be attributed to a tablet that was
not there. Mouse control never depends on pairing.

### Verified

`python services/gestures/tests/test_gesture.py` — **161 passed, 0 failed**;
`node packages/server/test/pairing.test.mjs` — **15 passed, 0 failed**;
`npm run typecheck` and `npm run build` clean. The settings migration was exercised
against a temp copy of the old file: it repairs `false` to `true` once, writes
`version: 2`, and a later deliberate `false` survives a reload. The live service
was queried read-only before the fix and reported `armed: False`, confirming the
diagnosis. After a full relaunch the same query reports `phase: armed`,
`armed: True`, and the real settings file has migrated to `version: 2` with the
preference `true` — so the running service is armed, not just the source.

**Not verified:** real-hand pinch/fist thresholds and the left-hand-only case
still need the webcam and a person; no iPad was available for the receiver
fallback.

---

## 2026-11-11 (eleventh pass) — the camera was blocked by a hidden leftover, and a pinch was vetoed by the fist gate

Reported as: "No app is currently using my camera but the app doesn't start it
saying some other app could be using the camera."

### Root cause: an orphaned gesture service

The Python service is a child process, and a force-quit or crashed ORBIT can
leave it running. It is invisible — no window, no tray icon — but it still owns
port 8790. The next launch saw the port busy and retried forever; the only text
the Gestures page had for *any* failure was "Check that no other app is using
it", which pointed at Zoom or Teams instead of the leftover.

`GestureBridge` now reaps a stale service before waiting on the port. On Windows
it asks `Get-NetTCPConnection` who owns 8790, verifies via `Get-CimInstance` that
the command line is our `serve.py`, and only then `taskkill`s it. A program that
merely happens to use 8790 is never touched. During the camera-busy backoff it
also scans for a Python process running `serve.py` that no longer owns the port,
because that process may still hold the webcam handle.

### Interpreter selection

`findPython()` returned the first name on PATH without checking it. A machine
with 3.10 (packages installed) and 3.13 (no packages) could therefore spawn a
service that dies on import, which looked like a camera failure. It now runs
`import mediapipe, cv2, websockets` against each candidate and uses the first
that succeeds. `ORBIT_PYTHON`, which the launcher has already probed, is still
trusted.

### Honest error text

The 30-second connect timeout used to claim "The camera may be in use by another
app" whenever nothing else was known. That was a guess presented as a diagnosis.
It now says the service did not start and quotes the service's own last error.
The renderer subscribes to `orbit:ev-gesture-state`'s `error` field, so a failure
that happens after launch reaches the banner and the Gestures preview instead of
being reduced to a generic sentence. The tracker itself tries DirectShow, Media
Foundation and the default backend, twice each, before reporting that Windows
returned no usable stream.

### A natural pinch no longer looks like a fist

`detect_pointer` vetoed a pinch when the *average* curl of all four fingers
crossed 0.55. Pinching curls the index by definition, and many people curl the
middle finger with it, so a genuine pinch could average above the gate and never
press. The gate now ignores the index and requires middle, ring and pinky to be
closed — `fist_pose()`. A real fist still curls all three, so it still releases
the button and still grabs; the new regression test pins both halves.

While there, two duplicated constant assignments were removed: the intended
raised gains (3.5/3.8) and smoothing (0.30) were being shadowed by the old
values above them, which is why the calibration test expected 2.5. The test now
matches the gain that actually runs.

### QR join reaches standby

The real browser flow was exercised end to end against an isolated server and a
desktop stub, over both `127.0.0.1` and the LAN address the QR actually uses:
scanning `#c=<code>` reached `.standby` with the clock on the first sample, no
console errors.

The LAN run first produced a blank page. The cause was real, not the harness:
`crypto.randomUUID` is only defined in a secure context, so the receiver threw
during its first render on plain HTTP (`ORBIT_NO_TLS=1`, a desktop-only debug
path) and never mounted. `loadDevice` now builds the same UUID from
`getRandomValues`, which works in an insecure context, so that path renders too.
The iPad's own QR uses HTTPS and was unaffected, but the debug route should not
look like a dead app.

**Files changed:** `packages/desktop/src/main/gestures.ts`,
`packages/desktop/src/renderer/App.tsx`,
`packages/desktop/src/renderer/pages/GesturesPage.tsx`,
`services/gestures/orbit_gestures/tracker.py`,
`services/gestures/orbit_gestures/geometry.py`,
`services/gestures/tests/test_gesture.py`,
`packages/receiver/src/lib/link.ts`.

### Verified

- An orphaned `serve.py` was started on 8790; a fresh bridge logged "Stopped a
  stale gesture service", reaped it, and reached `running` in 4.9 s with the
  camera open.
- `python services/gestures/tests/test_gesture.py`: **157 passed, 0 failed**.
- `node packages/server/test/pairing.test.mjs`: **15 passed, 0 failed**.
- `npm run typecheck` and `npm run build`: clean.
- Headless desktop harness: overlay/system-pointer/toggle/DOM-click/tablet-relay
  checks all pass.
- Headless failure injection: the banner, Gestures preview and sidebar all show
  the real "Could not open camera 0…" reason, and the old "another app" sentence
  is gone.
- Real browser against an isolated server: the QR join reached `.standby` on
  both loopback and the LAN address, with the clock and no console errors.

### Not verified

- A physical iPad (camera permission over self-signed HTTPS, MediaPipe load,
  gaze handoff, hold-drag) — still hardware-blocked.
- A genuine second application holding the webcam. This machine's driver lets
  two OpenCV processes open the same device, so the reaper's port path was the
  one exercised; the camera-holder path is reasoned, not reproduced.

---

## 2026-11-10 — Pinch-click fix + pointer sensitivity

### Root cause: gesture machine never armed
`gestureArmedByDefault: true` existed in settings but nothing called `gestures.arm()` when the service came up. The machine stayed in `INACTIVE` phase forever — pointer moved (that path runs before the armed check) but every gesture event was silently dropped. Pinching looked detected in the UI because the status frame still showed `pinch: true`, but `pointer.press` was never emitted.

**Fix** (`packages/desktop/src/main/ipc.ts`):
```ts
if (state === 'running' && settings.prefs.gestureArmedByDefault) gestures.arm();
```
Added to the `'state'` handler so the arm command is sent the moment the WebSocket confirms the Python service is live.

### Pointer sensitivity
Raised `POINTER_POSITION_GAIN_X` 2.5→3.5, `POINTER_POSITION_GAIN_Y` 2.7→3.8, reduced `POINTER_SMOOTHING` 0.45→0.30 in `geometry.py`. A comfortable hand sweep now covers the full screen; cursor feels less laggy.

**Files changed:** `packages/desktop/src/main/ipc.ts`, `services/gestures/orbit_gestures/geometry.py`
**Build:** ✓ clean

---

## 2026-11-10 (tenth pass) — the pinch is a held button, and the iPad runs its own camera

Reported as: "A pinch should click and keep holding, so I can drag or select.
The iPad should track my hand and eyes itself. When I look at it, the laptop
should stop controlling the pointer and the iPad should take over. The same hand
cursor must work there."

### A pinch was a single click, so nothing could be dragged

The ninth pass turned a settled pinch into one `pointer.click`. That is enough
to press a button, but it is the wrong shape for a mouse: a selection collapsed
the instant it opened, a window could not be dragged, and a slider could not be
moved. A real mouse is a down, a hold, and an up.

The gesture machine now emits `pointer.press` after `pinch_settle_ms` and holds
the button down until the fingers open, which emits `pointer.release`. The
settle delay is still there so a finger passing the thumb does not click.

The safety paths matter more than the happy path. A held OS button outlives the
gesture that opened it unless something deliberately closes it, and a desktop
stuck in a drag looks like a broken machine. So the button is released on hand
loss, disarm, service stop or error, a gaze change to the iPad, and turning the
`systemPointer` preference off. The release uses the last known pointer position,
so the up lands where the down was rather than at 0,0. Disarming also releases a
grabbed window as a **cancel**: it stays where it is instead of being routed by
whatever the head happened to be pointing at when gestures were switched off.

The main process keeps its own `osPressed` flag, separate from Python's. Either
side can end the drag — the Python machine on a dropped hand, Electron on a
service crash or a tablet takeover — and both must be able to send an unmatched
up harmlessly. The PowerShell helper gained `D`/`U`; `dispose()` writes `U\nQ`
so quitting mid-drag cannot leave the whole desktop with the left button down.
Its startup queue still coalesces movement but preserves button transitions in
order, because dropping a press or its release is what creates a phantom drag.
Movement is only sent when the target pixel actually changes. An earlier version
re-asserted the same position every 250 ms so the hand could reclaim the pointer
after the physical mouse moved it; that pulled the cursor back while the user was
reaching for the mouse, so the hand now reclaims on its next movement instead. A
physical mouse remains usable throughout and can even drag while a pinch is held.

With `systemPointer` off, the renderer fallback now synthesises
`pointerdown`/`mousedown` on the element under the cursor and only activates it
if the up lands on the same target. That keeps the in-app path behaving like a
mouse instead of clicking whatever happens to be under the release point.

Window grabs and dictation are gated by the effective owner. A grab that starts
while the iPad owns control is dropped, so a hand the iPad is tracking cannot
create a phantom laptop panel that then has to be cleaned up.

### The iPad could not see, so it could never take over

Until now the iPad only mirrored the laptop's hand cursor. That fails in exactly
the situation the feature exists for: once the user turns to the iPad, the
laptop's webcam loses their face or hand, so the cursor they are looking at
stops moving. The iPad needs its own camera.

`packages/receiver/src/lib/tablet-tracking.ts` now runs MediaPipe Tasks Vision
on the iPad itself. Camera frames are decoded in Safari and never cross the
network. Only a pointer position, a press/release, and a boolean "the user is
looking at me" are sent. The WASM runtime and the hand/face models are copied
into `packages/receiver/public/mediapipe` by `scripts/prepare-mediapipe.mjs` at
`predev`/`prebuild` and served by the ORBIT server at `/mediapipe/`, so the iPad
does not need an internet connection or a second copy of the models.

The camera can only start from a real tap; Safari refuses `getUserMedia`
otherwise, and the model load is far too slow to hide behind a startup effect.
A small tracking chip in the top-right is both the start button and the status
light: off, starting, tracking, turned away, or an error with Retry. It stops
automatically if the iPad is no longer paired, so a camera never stays on for a
session that has gone away. The `<video>` that feeds MediaPipe is attached to
the document at 2×2 px because iOS only decodes frames for an attached video
that is not `display: none`; it is detached on stop, and every failure path
releases the camera and any half-built landmarkers before the Retry appears.

The local mapping mirrors the camera image, learns its neutral point from the
first eight palm samples, and uses the same gain, smoothing and jump guard as
the laptop. Pinch uses the same hysteresis and fist gate, and press-hold-release
matches the laptop exactly. Head yaw within 25° means "looking at the iPad";
turning further away, or a face too small or absent, produces `null` rather than
a guess. An iPad that never starts local tracking still falls back to the
existing relayed laptop pointer.

### Who owns the pointer

A new `receiver.gaze` message carries the iPad's opinion to the laptop, which
relays it as `server.gaze.tablet`. The desktop keeps it for 2.5 seconds. The
resolver prefers that live opinion, then the gaze the Python service attached to
the event, then the last pointer frame; an explicit `null` means "no decision"
and stays on the laptop. When the iPad takes over, the laptop releases the OS
button immediately and stops moving its cursor. A release always lifts the
laptop button for safety, but is only relayed to the iPad if the matching down
went there, even if the head moved mid-drag.

New protocol envelopes: `receiver.gaze`, `server.gaze.tablet`,
`server.pointer.down`/`up`, and `desktop.pointer.down`/`up`, with matching hub
allowlist and relay entries. `pointer.click` is still accepted as a legacy
one-shot so a stale service build clicks rather than doing nothing.

### Verified

- `npm run typecheck`, `npm run build`, and `python
  services/gestures/tests/test_gesture.py`: **146 passed**. New tests cover
  press-on-settle, release-on-open, a release carrying the pointer position,
  two pinches pressing twice, hand loss releasing, and disarm releasing the
  pointer and cancelling a held window.
- `node packages/server/test/pairing.test.mjs`: **15 passed**.
- Real Windows helper, not a simulation: `press(420,320)` held the physical left
  button down through a 900 ms wait; a held move to `(520,380)` kept it down; a
  duplicate press did not produce a second down; `release()` lifted it and a
  duplicate release was a no-op. `dispose()` while pressed left the button up.
  A DPI-aware `GetCursorPos` probe confirmed the exact physical coordinates at
  125% scaling.
- iPad gaze relay driven by two protocol stubs: `true`, `false`, and `null`
  arrived as `server.gaze.tablet` unchanged, and a malformed `"yes"` became
  `null` instead of being trusted as "looking at the tablet".
- The server on an isolated port served the MediaPipe WASM as
  `application/wasm`, the model as `application/octet-stream`, both with a
  one-day cache; `/r` returned the app; a traversal attempt returned 404. The
  receiver build contains `dist/mediapipe/wasm` and `dist/mediapipe/models`.
- The tracking chip was run in the real built receiver: it rendered without
  touching the camera, the "Enable hand tracking" tap produced the permission
  error, the full message wrapped instead of truncating, and Retry was present.
  Screenshot checked at 1280×720.

**Not verified:** a physical iPad and a real hand. The iPad-side MediaPipe path
has never loaded a model on Safari, so WASM SIMD support, the GPU→CPU fallback,
self-signed-HTTPS camera permission, model download time, real pinch/fist
accuracy, the 25° yaw threshold, and the feel of a 30 Hz hold-drag are all
reasoned from the code, not measured. Headless Chromium in this environment
blocks loopback WebSockets (`ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS`), so
the browser run could not pair or relay gaze; the relay was verified with
protocol stubs and the UI with a screenshot instead. That block is a harness
limitation, not something seen in Safari.

---



Reported as: "Enable pinch to click. And currently the cursor only works within
the app. I want it to work across the entire system."

### Why it could not leave the window

The cursor was a `<div>` positioned inside the ORBIT renderer. It could select
panels and click controls because the renderer synthesised DOM events under it,
but every other application on the machine was invisible to it: a browser that
was not ORBIT, Explorer, a game, or any window behind ORBIT could never be
clicked. Drawing a second cursor on top of the real one was the limit of that
design.

### A real OS pointer, owned by the main process

The renderer cannot move the system pointer, and Electron has no API for it, so
the main process now owns a small persistent PowerShell helper
(`main/system-pointer.ts`). It P/Invokes `SetCursorPos` and `mouse_event` from
`user32.dll`; one helper is spawned lazily for the life of the app with a
`READY` handshake. Spawning PowerShell per frame would cost about a second, so
the helper stays alive and reads a line per movement/click from stdin. It also
switches its thread to per-monitor-v2 DPI awareness: Windows otherwise
virtualises cursor coordinates for a DPI-unaware process, and at 125% scaling
asking for physical `(420, 320)` actually placed the pointer at `(525, 400)`.

The Python service emits a separate `type: "pointer"` stream at 30 Hz, distinct
from the 12 Hz status snapshot. It carries the smoothed hand position, whether
the hand is visible, pinch state, and the gaze target. The main process maps the
normalised position onto the display containing the ORBIT window with
`screen.getDisplayMatching` + `screen.dipToScreenPoint`, so a scaled or offset
second monitor still gets physical pixels. React never re-renders for these
frames.

A pinch is now a real left click in whatever app is under the cursor. The
service annotates `pointer.click` with the gaze target: looking at the laptop
clicks the OS pointer; looking at the iPad relays the click to the receiver
instead, so the shared window is not clicked twice. Clicks performed while the
head is between screens fall back to the laptop, matching where the cursor was
last shown.

`systemPointer` is a new preference, default on, with a Gestures-page toggle and
a diagnostics row. With it off, the old in-app overlay and DOM click path are
still used, so the feature can be disabled without losing gesture control inside
ORBIT. Turning it on hides the overlay to avoid two cursors. The physical mouse
is untouched: the helper only moves the pointer while a hand is visible and the
head is not on the iPad, and pauses when no hand is in view.

The eighth pass's fist/pinch separation is unchanged: a fist still releases an
existing pinch rather than clicking on the way into a grab, and a pinch is still
not classified as a front fist.

### Verified

- `npm run typecheck` and `npm run build`.
- `python services/gestures/tests/test_gesture.py`: 137 passed.
- `node packages/server/test/pairing.test.mjs`: 15 passed.
- Real Windows test, not a simulation: the helper moved the actual cursor to
  `(420, 320)` and `(500, 360)`, and a per-monitor-v2 DPI-aware `GetCursorPos`
  confirmed both at 125% display scaling. It then clicked a maximised WinForms
  window at `(500, 400)`; the window's click handler fired and wrote its result
  file. The original cursor position was restored afterwards.
- Python annotation check: a `pointer.click` while the router is on the iPad
  is annotated `gaze: tablet`; on the laptop it is annotated `gaze: laptop`.
- Electron runtime check at the same 125% scaling: the primary display reports
  1536×864 DIP, and `screen.dipToScreenPoint` maps its centre to physical
  (960, 540) on the 1920×1080 panel, which is where the helper now moves the
  cursor.
- Headless browser against the built desktop bundle, both modes: with
  `systemPointer` on, no in-app cursor was drawn and a pinch did not click the
  DOM (the main process owns that click); with it off, the overlay appeared,
  moved, hid on the iPad, returned on the laptop, a pinch clicked the DOM
  control under it, and a tablet pinch was relayed with `click: true`. An
  explicit null gaze still clicked locally instead of inheriting a stale tablet
  target. The Gestures toggle wrote `{"systemPointer":true}`. Zero application
  console errors (the only 404 was `favicon.ico`).

**Not verified:** real-hand tracking over the webcam, the feel of a 30 Hz OS
cursor under MediaPipe jitter, pinch-click reliability on a physical hand, the
iPad relay with a real receiver, and display mapping on a second physical
monitor. Those need the hardware; the Windows helper itself was exercised on
the real desktop.

---

## 2026-11-10 (eighth pass) — every hand was a fist; gaze without calibration; a second cursor

Reported as: "The gestures always read fist in front. Even when I am pinching or
just putting my hand in front. And how will you detect whether I am looking at
my laptop or iPad? Enable the same tracking on iPad. Also make the cursor
actually work on the laptop — keep the existing mouse pointer but add this as a
second pointer controlled by the fingers."

### Why every hand was a fist

`finger_curl` compared each fingertip's distance from the wrist with the distance
from the wrist to the finger's **PIP** joint, then mapped a 1.9..1.1 ratio onto
0..1. That band was correct for an MCP, not a PIP: a normal open hand measured
around 0.75, above the 0.55 gate, so the grab detector fired for anyone who
merely raised a hand. A pinch made it worse, because the folded index pulled the
average toward "closed" and the same hand was reported as a front fist.

The measurement is now taken entirely inside one finger: tip-to-MCP over
MCP-to-PIP, averaged across index, middle, ring and pinky. An extended finger is
roughly twice its proximal phalanx (ratio ~1.9); a closed one folds the tip back
under 0.65. Because both points are in the same finger, distance from the camera
and edge-on hands cancel out instead of corrupting the ratio. The index can fold
for a pinch while the other three stay open, so a pinch is no longer a fist.
`detect_fist` and `detect_pointer` still share the one 0.55 gate.

### Which screen the head is on

The webcam lives in the laptop, so facing the laptop is yaw ~0 and the iPad is a
large turn to either side. Without any setup the router now treats
`|yaw| <= 12°` as the laptop and `|yaw| >= 22°` as the iPad; the 12-22° dead zone
holds the last decision. Recording "Look at laptop" and "Look at iPad" still
works and refines the split for a laptop that sits off-axis or an iPad close to
straight ahead, but it is no longer required before a release can route. The
Gestures page shows the live target, the current mode, and the yaw.

### A second pointer

The hand cursor is now drawn inside the desktop renderer as well as the receiver.
It appears whenever a hand is visible and the head is not turned to the iPad,
and it works alongside the normal OS mouse rather than replacing it. A pinch
activates whatever is under it: panels are selected through the workspace, and
buttons, links and inputs receive a real DOM click, so the app can be driven
without touching the mouse. On the iPad the same cursor is relayed only while
the head is turned that way, with the same click behaviour.

### Verified

- `npm run typecheck` and `npm run build`.
- `python services/gestures/tests/test_gesture.py`: 137 passed, including
  realistic anatomical hand fixtures for open hand, fist, and pinch-not-fist.
- `node packages/server/test/pairing.test.mjs`: 15 passed.
- Headless browser against an isolated server on 8887/8888: a relayed pointer
  drew the iPad cursor at the expected position, a relayed pinch selected the
  panel under it and clicked the real Interact tab, and hiding the pointer
  removed the cursor. Zero console errors.
- Headless browser against the built desktop bundle (with a preload stub): the
  laptop cursor appeared at the reported hand position, moved with it, hid when
  the gaze target became the iPad, and returned on the laptop without any
  calibration. Zero application console errors.

**Not verified:** real-hand accuracy of the new curl ratios and gaze thresholds,
and the feel of a second cursor on the physical laptop/iPad. Those need the
webcam and hardware, not a simulation.

---

## 2026-11-10 (seventh pass) — a fist stops clicking; pairing has one button

Reported as: "Whenever I try to grab a window by making a fist in front of me it
detects it as a pinch. And when I connect my iPad there are two buttons, Connect
and Reconnect. The Connect button doesn't work; only Reconnect works."

### Why the grab clicked

A fist rests the thumb beside the curled index tip, so thumb-to-index distance is
small and the pointer's pinch test said "click" at the exact moment the user was
trying to grab. The two detectors were using different definitions of a closed
hand: `detect_fist` had a 0.55 curl threshold, while `detect_pointer` had none.

`geometry.py` now has one shared `FIST_CURL_THRESHOLD = 0.55`. `detect_pointer`
measures `finger_curl` first and returns `pinch: false` with `reason: "fist"` for
any hand at or above the gate, before the pinch hysteresis runs. A hand that
closes into a fist therefore releases an existing pinch instead of clicking on
the way in. The curl fixture also got a realistic index PIP, so the test exercises
the same joints MediaPipe reports.

### Why Connect did nothing

The screen had two buttons: `Connect` submitted the six digits, and `Reconnect
now` called the socket reconnect path. When the prefilled code was stale, Connect
sent a code the server had already burned and came straight back rejected, while
Reconnect appeared to "work" only because it reopened the socket with no code.

Now there is one primary button. A complete code shows **Connect**; an empty or
partial form shows **Reconnect**, which skips the retry backoff. `join()` always
opens a fresh socket after storing the code, so pressing Connect cannot reuse a
half-open or already-burned connection. Rejection copy tells the user to scan the
QR again for a fresh code.

A deeper reason the old Connect looked dead: a scanned QR code can already be
burned (it was used by the initial auto-join, or it belongs to an earlier
session). Reconnect "worked" because it skipped the code and resumed with the
device id, while Connect resubmitted the dead code. The receiver now does that
fallback itself: if a paired device has a code rejected as `bad-code` or
`code-expired`, it retries once with an empty code, resuming by device id. If the
laptop no longer knows that id (`no-session`), it stops and shows the code entry
form, so there is no reject/retry loop.

### Verified

- `npm run typecheck` and `npm run build`.
- `node packages/server/test/pairing.test.mjs`: 15 passed.
- `python services/gestures/tests/test_gesture.py`: 128 passed, including
  `test_fist_is_not_a_pinch`.
- Headless browser: an invalid prefilled code shows exactly one **Connect**
  button; clearing the cells turns it into **Reconnect**; entering the live code
  and pressing Connect reaches the standby clock; a reload resumes as
  **Connected** with no console errors.
- Headless browser, stale-code path: pair with the live code, then reload the page
  with that now-burned code and again with `000000`. Both land on the standby
  clock as **Connected**, never showing the pairing form, and log no errors.

### Not verified

Real-hand behaviour on the webcam and the physical iPad. The curl gate is
unit-tested against a synthetic fist, and the button flow is simulated against
the real server, but neither replaces holding a fist in front of the camera.

---

## 2026-11-10 (sixth pass) — the iPad can trust the socket; the QR code fills the form

Reported as: "It keeps saying that it can't get access to the laptop on my iPad,
and when I scan the QR code it should automatically input the code."

### The page loaded, the socket did not

I reproduced everything on the laptop: `GET /r` over `https://192.168.8.201:8787`
returned the receiver, and a `wss://` client using the same address, origin and
LAN IP paired successfully. The firewall allowed both 8787 and 8788 on every
profile, the certificate's SAN matched the current DHCP address, and the hub's
origin check accepted the iPad's origin. In other words, none of the server-side
theories explained it.

The remaining failure shape is specific to iOS. Safari lets a page load through
the per-site certificate exception and then refuses the `wss://` upgrade to the
same host, so the UI is visible and the receiver reports that it cannot reach the
laptop. A self-signed **leaf** certificate makes that worse: iOS only offers
"full trust" for a certificate that is marked as a CA, so installing the old
`receiver.cert.pem` could not fix the socket either.

### A local CA, and a leaf that follows DHCP

`packages/server/src/tls.ts` now generates two things:

- a long-lived local CA (`ca.key.pem`, `ca.cert.pem`, `basicConstraints cA:true`,
  `keyCertSign`), stored beside the existing files in `%USERPROFILE%\.orbit`;
- a server leaf signed by that CA (`receiver.key.pem`, `receiver.cert.pem`) with
  `serverAuth`, the current LAN IP, `127.0.0.1` and `localhost` in its SAN.

The HTTPS listener serves leaf + CA. When the laptop's address changes, only the
leaf is re-signed; the CA remains, so an iPad that trusted it once stays trusted.
A leaf signed by an older CA, expired, or missing the current IP is regenerated
on startup, with a console line saying so.

`GET /cert` now returns the **CA** on both listeners. The plain-HTTP port is
deliberate: the download must work before the HTTPS side is trusted. The pairing
screen shows an **Install certificate** button when the socket is offline, and
the Setup page prints the same URL with the iOS trust steps (Settings → General →
About → Certificate Trust Settings → ORBIT Local CA).

### The QR digits are visible now

Scanning already auto-joined; when that join could not reach the laptop the
fallback pairing screen was blank, which looked like the scan had done nothing.
`link.ts` now exposes the boot code it read, `PairingScreen` prefills the six
cells from it, and a single **Connect/Reconnect** button retries without waiting
for the retry backoff. (A seventh pass replaced the temporary second button.) The
code is cleared on welcome, so a later session end does not show a burned code.

The launcher already freed 8787; it now frees 8788 as well, and the server warns
loudly if the plain-HTTP listener cannot bind. An orphan holding 8788 put the
desktop on a different hub while the iPad joined the new one, which also presents
as a pairing code that never matches.

### Verified

- `npm run typecheck` and `npm run build`.
- `node packages/server/test/pairing.test.mjs`: 15 passed.
- `python services/gestures/tests/test_gesture.py`: 127 passed.
- From the laptop, over the real LAN address: HTTPS `/health` and `/cert` return
  200 when the served CA is trusted, the leaf verifies against the CA, and a
  `wss://` client with that CA reaches the hub (`no-session`, as expected with no
  desktop running).
- The old cached leaf was refused and re-signed on startup; the regenerated leaf
  has the current IP and the CA has `cA:true`.

### Not verified

Installing the profile and enabling trust on a physical iPad. The server side is
now correct and the app tells the user exactly what to install; whether iOS shows
the trust toggle for a given profile still needs a real device.

---

## 2026-11-10 (fifth pass) — QR pairing stops hanging; grab, look and release moves a window

Reported as: "When I tried connecting to my iPad, I scanned the QR and it was
stuck on the loading page. Make it load properly and default to a standby clock.
When I grab a window, if I look at the laptop and let go nothing should happen,
but if I look at the iPad and let go the window should transfer. My hands should
work on whichever screen I am looking at."

### Why the QR scan hung

Two faults pointed at each other.

`PairingScreen` auto-joined from `location.hash` in an effect. That effect ran
while the *first* WebSocket was still opening, so `join()` saw no open socket
and called `connect()` again. The join attached to whichever socket won, and the
other socket's `onopen` then wrote `unpaired` over the top. On a fast laptop this
raced invisibly; on an iPad it looked like an infinite loading page.

The other half: `connect()` blindly wrote `connecting` on every retry and had no
guard against opening a second socket, so a retry mid-join reset the state the
spinner depended on.

Fixes in `packages/receiver/src/lib/link.ts`:

- The hash code is read **once, at module scope, before the first socket
  exists**, and sent by that socket's own `onopen`. A QR scan therefore joins on
  the first connection. The pairing screen no longer auto-joins.
- `connect()` returns if a socket is already connecting or open, every socket
  handler checks that it is still the current socket, and a detached close
  cannot schedule a retry or overwrite newer state.
- The code is kept until a welcome or an explicit rejection. Clearing it as soon
  as the hello was written lost the join when the reply was delayed or the
  component remounted (StrictMode also exercises that path).

### Reconnect no longer needs a burned code

A paired iPad that loses Wi-Fi has no pairing code: the code is single-use and
was rotated the moment it joined. `ManagedSession.joinReceiver` now accepts an
empty code from a **known device id** and resumes that receiver's identity. The
hub keeps a disconnected receiver record for 30s (`markReceiverOffline`), but
`SessionInfo` only lists receivers with a socket, so the desktop is not told an
absent iPad is live. The existing 90s sweep remains a backstop.

The desktop side got the same treatment: `startDesktop` reuses a session when
the same desktop device id reconnects, `attachDesktop` moves it to the new
socket without dropping receivers, and a 10s grace prevents a one-second blip
from orphaning the iPad. A reconnect also reuses a still-live pairing code
instead of rotating the QR out from under the user.

A **reload** is a cold start, not a socket drop, so the receiver now persists a
`orbit.receiver.paired` flag beside the device id. With it set and no code in the
URL, the page opens in `reconnecting` and offers the device id; the clock (with
"Reconnecting") is shown instead of the six-digit screen, which the user could
not complete because the iPad never held a code. A rejected resume clears the
flag and returns to pairing with the server's explanation.

### Standby by default, panels per device

`Panel.ownerDeviceId` is now the routing rule. `undefined`/`null` means the
panel lives on the laptop. The receiver filters the workspace to panels owned by
its own stable device id; with none left it shows the clock instead of an empty
canvas. A freshly grabbed window is laptop-owned, so it cannot appear on the
iPad until a release actually sends it there.

### Grab, look, release

The Python service already had head-pose yaw and a `GazeRouter`; nothing was
consuming it. Now:

- `GazeRouter.release_target()` returns a destination only when the two anchors
  are calibrated and the head is currently on one side. Calibration is two
  explicit looks ("Look at laptop", "Look at iPad") saved to
  `gaze_calibration.json`; anchors closer than 6° are rejected rather than
  saved half-working. Smoothing, a dead zone and a 320ms dwell stop a glance
  from committing; 700ms of no face forgets the decision.
- `window.release` carries `detail.gaze` (`laptop`, `tablet` or `null`).
- On `window.grab` the desktop creates or selects a panel for the active source
  (laptop-owned) and sends no video.
- On release: `tablet` assigns the panel to the first connected receiver and
  starts its sender; `laptop` stops the sender and clears the owner; `null`
  leaves everything untouched and explains why. Looking at the laptop when the
  panel is already there is a genuine no-op.
- Automatic share-on-connect is gone. Connecting an iPad no longer pushes a
  window on its own.
- A fast pinch release still produces `window.throw` in the gesture service, but
  the desktop no longer routes it: a throw used to pick a destination by
  direction, and now the gaze decides. Treating it as a move would transfer a
  panel as a side effect of clicking on the iPad.

### Hands follow the gaze

The gesture service's status already included a normalised hand pointer. The
desktop now relays it as `desktop.pointer` while the head is on the iPad, and a
pinch becomes `desktop.pointer.click`. The hub broadcasts both; the receiver
draws a cursor at those viewport coordinates and, on a pinch, selects the panel
under `document.elementFromPoint` (panels expose `data-panel-id`). Looking at
the laptop hides the cursor. This is still not OS-level mouse control.

### Also fixed

`serve.py` had a syntax error where `broadcast()` and its first `if` had been
merged onto one line, so the gesture service could not start at all.
`gaze.py`'s `_as_rows` rejected a flat 16-element matrix before reshaping it,
which is a form MediaPipe hands back; a new test caught it.

### Verified

- `python services/gestures/tests/test_gesture.py` — **127 passed**. New tests
  cover yaw/pitch extraction, flat matrices, unusable anchors, calibration
  round-trip and bad files, dwell, dead zone, lost-face grace and
  `release_target`.
- `node packages/server/test/pairing.test.mjs` — **15 passed**. New coverage for
  pointer relay, receiver resume with no code and desktop reconnect without
  losing the session or rotating the live code. The harness now sets
  `ORBIT_NO_TLS=1`, which it always needed for its plain HTTP/WS client.
- `npm run typecheck` and `npm run build` pass.
- **Not verified on the physical iPad or with a real hand in this pass.** The
  protocol and state machines are covered; the threshold and camera behaviour
  are not.

---

## 2026-11-10 (fourth pass) — Orientation aiming abandoned; the cursor follows the hand again

Reported as: "Even now after calibration it isn't able to point toward the right
side or top right of the screen. Maybe we should adopt a different approach? The
way it was originally I had to move my hand around to move the cursor. If this
hand tilting detection is not possible revert it back to the previous method."

### Why orientation aiming could never work

The screenshot gave `palm facing -0.25, 0.03, -0.97` and `pointer 0.49, 0.31`.
Backing the calibration out of those numbers puts the neutral aim at
`(-0.251, +0.143)`, so the palm had moved **0.007** in tan-x across the entire
session. To reach the right edge it would have had to move 0.333 — about 18°.

That is not a tuning problem, it is anatomy. A palm held facing the camera
**cannot be yawed by the wrist**:

* pronation/supination spins the palm about the camera axis, which does not
  change where it points at all;
* radial and ulnar deviation spins it about its own normal, which also does not;
* the only way to yaw a palm is to swing the whole forearm from the elbow or
  shoulder.

So the vertical axis worked (wrist flexion is easy and does change pitch) while
the horizontal axis was simply unavailable — which is exactly the reported
symptom: stuck left, right side unreachable. The three earlier passes were all
fighting this one fact, and the calibration only made the stuck position
symmetrical.

### Reverted to a position pointer

The cursor now follows the palm centre's position in the frame, scaled up around
a calibrated centre. This is a trackpad, not a laser pointer, and it uses the
axis the hand is actually good at.

| Constant | Value | Why |
|---|---|---|
| `POINTER_POSITION_GAIN_X` | `2.5` | ±0.2 of the frame — a comfortable sweep — covers the whole screen width. |
| `POINTER_POSITION_GAIN_Y` | `2.7` | Vertical travel is shorter than horizontal, so it needs a little more. |
| `POINTER_SMOOTHING` | `0.45` | Landmark position is far steadier than a derived normal, so the filter can stay light. |

The anchor is unchanged: the midpoint of the index and pinky knuckles, which is
rigid under finger flexion (so a pinch does not drag the cursor) and invariant
under roll (so rolling the hand is not a move).

### What was removed

`ray_to_screen()`, `aim_of()` and the `AimCalibration` aim maths are gone. The
palm normal is still computed and still shown as "Palm facing", but only as a
diagnostic — it drives nothing.

`pointer_anchor()` lost its knuckle-line roll term and its vertical gain. Those
were workarounds for making the fallback behave like an aim, and with position
as the mapping they were double-counting.

### Calibration now means "where is the middle"

`PointerCalibration` stores the palm centre in normalised image coordinates,
which is what the cursor is actually derived from. The button is now **Centre
cursor**: hold your hand where you want the middle of the screen, press it, done.

A `calibration.json` written by the aim-based version is rejected rather than
reinterpreted — those numbers are tangents of palm angles, and treating them as
image coordinates would put the cursor in a corner. `from_dict` checks the range
as well as the keys for that reason.

### Verified

106 tests pass, rewritten around the position contract: the cursor follows the
hand on both axes, ±0.2 of the frame reaches the edges, a 4% hand move is a 10%
screen move, rolling the hand does not move the cursor, a wobbly middle knuckle
does not move it either, world landmarks cannot leak into it (they are
hand-centred and carry no absolute position), an edge-on palm still works, and
calibrating off-centre keeps both edges reachable.

Not verified on hardware — no camera or MediaPipe in this environment.

---

## 2026-11-10 (third pass) — Cursor parked in the bottom-left; no way to calibrate

> **Superseded:** the calibration below works, but it was calibrating the wrong
> thing. Orientation aiming was abandoned in the entry above because the wrist
> cannot yaw a palm that faces the camera, so no amount of centring makes the
> sides of the screen reachable.

Screenshot showed `pointer 0.19, 0.70`, `palm facing -0.20, 0.12, -0.97`, and
`tracking hand: left`.

### The maths was right; the input was biased

Recomputing by hand: `aim = (-0.206, +0.124)`, i.e. the palm reads as aimed
**11.7° left and 7.1° down**, and `0.5 + aim × gain` gives exactly `0.19, 0.71`.
So the projection was doing what it was told — the *palm normal itself* was
offset.

That offset is systematic, not noise. MediaPipe's world landmarks put the wrist
behind the palm plate and bias the depth estimate, so a hand held squarely at
the screen still reads as aimed several degrees off. At a screen-sized gain,
twelve degrees is most of the screen. And no gain value can fix a constant
offset: turning the gain down makes the cursor sit near the middle but makes it
insensitive again, which is precisely the loop the last two passes were stuck
in.

### Fix: real calibration, not more gain tuning

`gesture.calibrate` had been a placeholder since the gesture service was built.
It now works:

* `AimCalibration` (geometry) stores the neutral aim as `tan yaw`, `tan pitch`,
  plus the handedness label that was visible.
* `aim_of()` factors the raw aim out of `ray_to_screen()`, so the same
  measurement is used for both reading and calibrating.
* `ray_to_screen(..., calibration=)` subtracts the neutral aim before scaling.
  The user's neutral pose now maps to dead centre; everything else is measured
  relative to it.
* The service captures the pose from the **latest frame** when the request
  arrives (`gesture.calibrate` → `_calibrate()`), saves it to
  `services/gestures/calibration.json`, and resets the smoother so the cursor
  lands on centre instead of sliding there.
* A "Calibrate aim" button on the Gestures page, plus an "Aim calibration" row
  that says whether it has been done.

Verified against the exact pose in the screenshot: before calibration
`(0.191, 0.711)`, after `(0.500, 0.500)`, and ±15° from that pose reaches
`0.098` / `0.902` — symmetric and still responsive.

### The handedness label disagrees with its documentation

The panel read `left (right preferred)` for what the user calls their right
hand. MediaPipe documents that handedness assumes a mirrored input, which
`cv2.flip` provides, so the label should have been `Right`. It was not.

Rather than guess a convention and be wrong for half the users, calibration now
also records *which* label was being tracked, and the service prefers that label
afterwards. The label stops being something the code has to be right about.

### Note on holding a fist while pointing

The screenshot showed `curl 0.68` — the hand was closed. The palm plane is built
from the wrist and the two outer knuckles specifically because those are rigid
under finger flexion, so a fist and an open palm give the same normal. That part
is fine, but calibration should still be taken with the hand in the pose it will
actually point in.

### Verified

129 tests pass. New coverage: calibration centres the captured pose, preserves
relative movement (an offset, not a rescale), round-trips through JSON,
rejects a corrupt file, and refuses to calibrate from an edge-on palm.

---

## 2026-11-10 (later) — Pointer aimed backwards and would not move

Reported as: "It is supposed to look for my RIGHT PALM and trace a line
perpendicular from the palm's centre and project it on the screen. It is not at
all pointing at the intended direction. If anything it is pointing in the
opposite direction and that also is not sensitive enough."

Four independent faults, all in the pointer path.

### 1. The palm plane was built from three nearly-collinear points

`palm_frame()` took the index, middle and pinky MCP knuckles. Those three sit
almost on one straight line across the palm, so the triangle they form has an
area of ~2 mm² and its normal's *direction* was decided by a 2 mm difference in
y — the same magnitude as MediaPipe's own landmark noise. The normal therefore
pointed somewhere different every frame, and often backwards.

The plane now uses the wrist plus the two outer knuckles (index and pinky MCP):
a real triangle ~9 cm by 6 cm, roughly 25x the area, so the normal's direction is
set by the pose instead of by noise. A `PALM_PLANE_MIN_AREA` guard rejects frames
where the landmarks collapse onto a line.

This was the biggest single cause: even with the sign conventions right, a
normal derived from a degenerate triangle cannot aim anywhere consistent.

### 2. x was negated on a false premise

The previous entry in this log concluded that world landmarks are in the
camera's *unmirrored* frame and negated `pos_x`/`aim_x` to compensate. That is
wrong: `cv2.flip` runs **before** the frame is handed to MediaPipe, so the model
sees a mirrored image and its world landmarks are mirrored with it. Negating x
turned a correct mapping into an inverted one — the "opposite direction" symptom.
The negation is gone and both axes now map straight through.

### 3. The position term was measured in a frame that has no position

`hand_world_landmarks` are metric 3D coordinates with **the origin at the hand's
own centre**. So `origin.x` was always within a couple of centimetres of zero,
`POINTER_NEUTRAL_ORIGIN` was meaningless, and the position contribution was
effectively a constant. The cursor was being driven by the orientation term
alone, at an effective gain of about 0.44.

The position term is gone entirely. The pointer is now a pure orientation device,
which is what was asked for: a ray out of the palm along its normal.

### 4. The right hand was never selected

`num_hands=1` meant MediaPipe returned whichever hand scored highest — often the
resting left one. Now two hands are requested, handedness is carried through
`FrameResult.hand_labels`, and `pick_hand_index()` chooses the **Right** hand
whenever it is in frame. The status message reports `handLabel`, and the preview
shows a "Tracking hand" row, so a wrong-hand situation is visible rather than
mysterious.

### Sensitivity

The projection is now the physically correct one: projecting onto a plane at
distance D divides by D *and* by the plane's width, so D cancels and what remains
is `tan θ` of the palm's tilt. The gains are therefore plain screen-fractions per
unit of tan, with no arbitrary "virtual screen distance".

| Constant | Before | After | Why |
|---|---|---|---|
| `POINTER_GAIN_X` | `0.5 × 2.5` (≈0.44 effective) | `1.5` | 18° of tilt now reaches the edge instead of 49°. |
| `POINTER_GAIN_Y` | same | `1.7` | A 16:9 screen is shorter than it is wide, so vertical needs a little more. |
| `POINTER_POSITION_GAIN` | `1.2` | removed | It multiplied a number that was always ~0. |
| `POINTER_SMOOTHING` | `0.35` | `0.45` | The higher gain also amplifies noise; slightly more filtering keeps it usable. |

`POINTER_GAIN` remains the single master multiplier to turn if this now feels too
twitchy or too sluggish.

### Also fixed

An edge-on palm used to fall through to the 2D `pointer_anchor` fallback, which
is a *position* mapping in different units — the cursor teleported to wherever
the hand was in the frame for a frame or two. With world landmarks present the
ray is now the only mapping, and a refused frame reports nothing so the smoother
holds. The fallback is only for when the metric landmarks are missing entirely.

### Verified

- 116 deterministic tests pass (up from 92 passing / 8 failing on arrival).
- The 8 failures on arrival were all the *old* position-based pointer tests,
  which correctly failed once the pointer stopped following hand position. They
  were replaced with the orientation-only spec: sliding must not move the cursor,
  a flat palm holds dead centre from anywhere in the frame, and ±20° of yaw or
  pitch reaches the edges.
- New regressions: a 3 mm wobble on the middle knuckle must not move the cursor
  at all (it used to swing the normal by tens of degrees); a left palm and a
  right palm facing the same way must aim the same way; a 5° turn must move the
  cursor at least 8% of the screen.
- Simulated a realistic right-hand pose: yaw −20° → x = 1.00, +20° → x = 0.00,
  neutral → 0.50, and rolling the palm about the camera axis does not move the
  cursor at all (correct — roll does not change where the palm points).
- Not verified on hardware: no camera or MediaPipe install in this environment,
  so the handedness label assumption rests on MediaPipe's documented convention
  (labels assume a mirrored selfie image, which `cv2.flip` provides).

---

## 2026-11-10 (earlier) — Pointer always drifted left; cursor sluggish / unresponsive

> **Correction:** the diagnosis below is wrong, and acting on it is what caused
> the "points in the opposite direction" bug fixed in the entry above. MediaPipe
> sees the *already mirrored* frame, so its world landmarks are mirrored too and
> must not be negated. The tuning table is superseded as well; the position term
> it strengthens was measuring a coordinate that is always ~0.

### Root cause: world landmark x-axis is unmirrored

`cv2.flip(frame, 1)` mirrors the *image* before it reaches the UI preview, but
MediaPipe's `hand_world_landmarks` are computed in the camera's native (unmirrored)
coordinate frame before that flip. The old comment in `ray_to_screen()` said x
"already matches the user's left/right" because the frame was mirrored — this was
wrong. In world space, moving the hand to the **user's right** produces a **negative**
x (the camera sees it on the left). The result was that every rightward move pushed
the cursor left, and the bias landed the cursor near the left edge of the screen.

**Fix**: negate both `pos_x` and `aim_x` in the final formula inside `ray_to_screen()`.

### Secondary fixes: responsiveness and tuning

| Constant | Before | After | Why |
|---|---|---|---|
| `POINTER_MAX_JUMP` | `0.33` | `0.55` | Old value blocked real fast sweeps (a hand can easily cross 1/3 of the screen in one frame). |
| `POINTER_SMOOTHING` | `0.45` | `0.35` | Lighter filter = less lag, more responsive feel. |
| `POINTER_POSITION_GAIN` | `1.0` | `1.2` | More lateral travel maps to more cursor travel. |
| `POINTER_RAY_SCALE` | `2.2` | `2.5` | Wider virtual screen = less wrist tilt needed to reach edges. |
| `POINTER_MIN_FACING` | `0.18` | `0.15` | Slightly more permissive angle before the edge-on hold kicks in. |
| `POINTER_NEUTRAL_HIT/ORIGIN` | `(0.008, -0.074)` | `(0.0, -0.07)` | Recentred after the x-negation; previous offset was measuring the wrong-sign frame. |

Verified with deterministic unit tests (no hardware): all four movement directions
(user right/left, up/down) now produce the expected cursor direction.

---

## The cursor is aimed by hand orientation, not hand position

Requested as: "doesn't move the pointer according to the movement of the hand but
according to its orientation... even if I tilt my hand it should move the
cursor".

So the cursor now behaves like a laser pointer or TV remote. The hand is held
roughly in view and **tilted** to aim; sliding the whole hand sideways leaves
the cursor where it is.

New `hand_orientation()` derives two angles from rigid palm landmarks, so finger
flexion cannot disturb them:

* **roll** — slope of the index-knuckle-to-pinky-knuckle line. Level knuckles are
  neutral; rolling the hand aims left or right.
* **pitch** — wrist position relative to the knuckles. An upright hand reads
  about -1.67, and tipping toward the floor lowers it further.

Both are divided by the palm's own width, so the reading does not change when the
user sits closer to or further from the laptop.

Two calibration points found by measuring the geometry rather than guessing:

* The upright-hand pitch is **-1.67**, not the +2.0 first assumed — the wrist sits
  roughly 1.7 palm-widths below the knuckles.
* Pitch needed its own gain (0.9 vs roll's 1.4). A comfortable wrist bend spans
  about 2.5 pitch units but only about 0.3 roll units, so sharing one gain made a
  small tilt slam the cursor into the top or bottom edge.

Pitch is negated when applied: tipping down drives the pitch reading down, but
"down" on screen is a larger y.

Verified against synthetic poses: neutral aims at the centre; +-15 degrees of
roll aims 0.14 / 0.86; tipping gives 0.20 / 0.80; and moving the hand to x=0.35,
0.50 or 0.65 leaves the cursor at exactly 0.50. 82 tests pass, including new ones
for position independence and size independence. The eight position-based
pointer tests were replaced — they correctly failed once position stopped
driving the cursor.

Trade-off: holding a hand at a constant angle needs some wrist discipline, and
there is no way to "park" the cursor without relaxing the hand. If it proves
tiring, the usual fix is a small dead zone at the neutral pose.

---

## The cursor drifted while pinching

Symptom: "when I pinch the cursor moves because it follows my index finger".

Correct diagnosis, and the suggested fix (track the middle finger instead) is
close but not quite it — the middle fingertip also shifts when the thumb presses
across the hand. The real problem is that *every* fingertip moves during a pinch,
because closing a thumb-to-index pinch physically drags the index tip inward.
The cursor was anchored to `HAND_INDEX_TIP` and `POINTER_GAIN` (2.5) multiplied
that movement into a visible lurch on every click.

New `pointer_anchor()` returns the midpoint of the index and pinky knuckles — the
palm centre. That is rigid under finger flexion, so it stays put while the pinch
opens and closes, and it is anchored on two joints rather than one so a noisy
landmark cannot swing it. The wrist was rejected as an anchor: it swings a lot on
forearm rotation.

Trade-off worth knowing: the cursor now follows the whole hand rather than the
pointed finger, so it feels more like moving a hand than aiming a finger. That is
the intended reading, since the pinch is the click.

Tests: added "pinching does not move the cursor" and "curling the fingers does
not move the anchor", which fail on the old fingertip anchor. Measured zero drift
while the pinch registers. 74 passed. Direction, screen reach and throw/flick
detection tests all still pass.

---

## Pointer was inverted, and could not reach the screen edges

Two separate bugs in the pointer path, both reported from actually using it.

**Inverted.** `tracker.py` already mirrors the frame (`cv2.flip`) *before*
MediaPipe runs, so landmark x is in the user's left/right frame. `GesturesPage`
then flipped it a second time in the preview mapping
(`px = ox + (1 - x) * rw * scale`) while the pointer dot used `x` unflipped. The
skeleton and the dot therefore disagreed, and dragging left moved the dot right.
Both now use the same unflipped mapping. The docstrings claiming "already
mirrored" were themselves the trap, so they now say who does the mirroring and
that nothing else may.

**Too small a reachable area.** `pointer_position` mapped the raw fingertip
`[0, 1]` straight to the screen. A hand cannot comfortably cover the whole
camera frame, so in practice only the middle of the screen was reachable. Added
`POINTER_GAIN` (2.5) and `POINTER_CENTER` (0.5), which amplify movement around
the frame centre: at 2.5 a comfortable 0.30-0.70 hand sweep spans the full range,
so the corners are reachable. Still clamped to `[0, 1]`.

Tests: the two assertions that encoded the old 1:1 mapping were replaced, and
new tests pin the things that actually broke — direction is not inverted, a 40%
hand sweep spans the screen, and gain really does amplify. 70 passed.

---

## The renderer port is now a preference, not a requirement

Symptom: the launcher printed "freeing port 5173" and then "it just stopped".
The app refused to start because 5173 was busy.

Three separate causes, all fixed:

1. `RENDERER_PORT` was hardcoded and treated as mandatory. If `freePort()` could
   not reclaim it the launcher called `fail()` and `process.exit(1)`. There is
   now a preferred port (`ORBIT_RENDERER_PORT`, default 5173) and
   `pickRendererPort()` walks up to 20 ports past it, using whichever is free.
2. The port was baked into three places that could disagree: the launcher, the
   `dev` npm script (`vite --port 5173` / `wait-on tcp:5173`), and
   `vite.config.ts`. The launcher now chooses one port and passes it to
   everything as `ORBIT_RENDERER_PORT` / `ORBIT_RENDERER_URL`; the `dev` script
   forks `packages/desktop/tools/dev.mjs`, which reads that single value for
   Vite, wait-on and Electron alike.
3. A cross-family bind made "port taken" unobservable. A foreign server on
   `0.0.0.0:5173` does not stop Vite binding `[::1]:5173`, so both servers
   served "port 5173" and Vite cheerfully reported ready. The dev tool now runs
   the same both-families bind probe the launcher uses before starting Vite, and
   steps to the next port if either family is taken.

`freePort()` still kills leftovers on 8787/8788, but the launcher deliberately
no longer reclaims 5173: that port is a dev-server convention, so the likely
holder is someone else's Vite and killing it would be rude. It moves aside
instead.

Also hardened: `tools/dev.mjs` retries the next port (up to 10) if Vite still
cannot bind, where previously a clash became "the desktop app exited with code
1" and took the whole app down.

Verified by holding 5173 with an unrelated HTTP server and running
`npm run start:fast`: output read `5173 is in use by something else; using 5174
instead.`, then `ORBIT is running.`, with the Electron window titled ORBIT.
`http://localhost:5173` still answered the foreign server and
`http://localhost:5174` answered ORBIT. `npm run typecheck` clean.

---

## Self-healing when the port or camera is held

**Date:** 2026-11-10
**Scope:** `packages/desktop/src/main/gestures.ts`, `services/gestures/serve.py`

### What was wrong

If the gesture service could not bind 8790 — a predecessor still dying, a leftover
`serve.py`, another ORBIT — the bridge retried twice on a 2.5 s budget and then
settled on `failed` permanently. The only recovery was reopening the app. The
user's exact complaint: make it fix itself instead of making me load the app
again.

### What it does now

- **`portIsFree()`** probes 8790 with a throwaway `net.createServer` before every
  spawn, so a spawn into a known-busy port is no longer attempted.
- **`spawnWhenPortFree()`** polls for the port to free instead of assuming it
  has. Previously this timed out into `fail()`; it now routes into the busy
  cycle.
- **`scheduleBusyRetry()`** backs off 1.5 s × n, capped at 4 s, and keeps going
  rather than running out of budget. After 8 tries it tells the user once what
  it is waiting for, and *keeps retrying in the background*.
- `serve.py` now prints a single recognisable line (`cannot bind port` /
  `port already in use`) and exits non-zero, rather than a bare traceback.
- A camera-open failure now also exits non-zero instead of staying alive with the
  port bound. That zombie was worse than a crash: the desktop connected
  successfully and reported a dead service as `running`.

### Three bugs found while testing it

1. **`BUSY_RE` did not match the message `serve.py` actually prints.** The regex
   looked for `address already in use`, but the script emits `cannot bind port`,
   so port conflicts were classified as generic crashes and went straight to
   `fail()`. This is the one that would have made the whole feature look broken.
2. **The 30 s connect timeout fired during a healthy wait.** Nothing was spawned
   while the port was blocked, so `connect()` had nothing to attach to and
   declared failure. It now stands down while a busy cycle is active.
3. **Two paths scheduled retries for the same failure** and cancelled each other,
   producing a `failed` → `starting` flicker. `retryQueued` plus `busyCycle` make
   only one retry exist at a time.

### Verified

`npm run typecheck` clean. Real app over CDP, no app reload, no button press:

- port held for **40 s**: state stayed `starting` for the whole block, with no
  `failed` flicker at any sample;
- on release: `running` within **5 s**;
- an earlier 60 s hold behaved the same (blocked 60 s, then recovered).

Not verified: a real Zoom-style webcam conflict, which needs another process to
own the camera while ORBIT tries to open it. The port path and the camera path
share `scheduleBusyRetry`, but only the port path was exercised.

---

## Restart camera

**Date:** 2026-11-10
**Scope:** `packages/desktop/src/main/gestures.ts`, `main/ipc.ts`, `shared/ipc.ts`,
`preload/index.cjs`, `renderer/pages/GesturesPage.tsx`, `services/gestures/orbit_gestures/tracker.py`

### Why

Windows gives a webcam to one process at a time, so after Zoom/Teams held the
device the only fix was restarting ORBIT. The Gestures page now has a **Restart
camera** button.

### The bug the first attempt had

`restart()` initially just called `stop()` and then spawned. That is wrong here:
`stop()` leaves `stopping` set, so the *outgoing* child's `exit` handler runs
after the replacement is already up and (a) calls `setState('stopped')` and (b)
`closeSocket()`, killing the new service's socket. Symptom was a restart stuck on
"Starting the camera…" forever — and it was masked, because a `python serve.py`
process *was* alive and bound to 8790 while the UI showed "Camera off".

Fixed with a private `killChild()` that closes the socket, **detaches the old
child's `exit`/`error` listeners** so its exit is inert, then forces the tree down
on Windows. `restart()` no longer goes through `stop()` at all, and a
`stopToken` counter lets a genuine `stop()` (app quitting) cancel a pending
restart so the app does not spawn a service on its way out.

### Also improved

The camera error text named only the Windows privacy settings, which is the wrong
first guess when the real cause is another app holding the device. `tracker.py`
now says so explicitly and points at the new button.

### Verified

`npm run typecheck` / `npm run build` clean. Real app over CDP:

- button present, labelled `Restart camera`;
- one press: `Camera on` → `Camera starting…` → `Camera on` with live
  `640×480 · 1 fps` about 7.5 s later;
- three presses back to back all recovered at ~7.5 s, no drift;
- `serve.py` process count stayed at exactly **1** after the three restarts, so
  the teardown does not leak orphans.

Not verified: a genuine "another app holds the webcam" conflict. That needs
something to actually own the device during the test.

---

## Camera starts with the app, not with the iPad

**Date:** 2026-11-10
**Scope:** `packages/desktop/src/renderer`, `services/gestures/serve.py`

### What changed

The camera used to start only when a receiver connected, and stopped the moment
it went away. That made the Gestures preview dead exactly when someone would
open it to check the detector. Now the service starts once on launch and runs
for the whole life of the app; `window-all-closed` / `before-quit` still stop it,
so the camera is never left running.

**Detection never needed arming.** `MouthGestureMachine.update()` returns early
when `armed` is false, but the frameloop computes landmarks, pointer and phase
regardless — so the preview and the gesture readout work whether or not anything
is armed. Arming only decides whether a recognised gesture *acts*. The renderer
now honours `gestureArmedByDefault` (default flipped to `true`) instead of
unconditionally arming on connect, and the pref is read before the service
starts so the decision cannot race it reaching `running`.

The page no longer infers camera state from the receiver count. `camera` is
passed through `SharedProps` as the real service state and gained a `failed`
case, so the empty preview says "camera starting" / "camera failed" instead of
claiming the iPad needs to connect.

### The bug this surfaced

With the camera always on, the preview footer read **1000000 fps**. `fps` was
`1 / (now - frame_start)`, where `now` is sampled microseconds before the status
block, so the divisor rounded to ~1e-6 and the clamp turned into the reported
number. Replaced with a smoothed frame-to-frame interval (85/15 EMA) capped just
above `MAX_FPS`.

`Reason=no face` while a hand is visible is **not** a bug: `detect_fist` needs a
face to measure the mouth-distance bands, so with a hand and no face the honest
reason is that the fist gestures cannot be evaluated. `Hand / face = yes / no`
reports it correctly at the same time.

### Verified

`npm run typecheck` and `npm run build` clean. Then the real app over CDP with
**no iPad paired or connected at all**:

- sidebar chip read `Camera on` while the link chip read `Reconnecting`;
- the Gestures tab showed `640×480 · 29.9 fps`, phase `armed`, frame counter
  climbing — live MediaPipe output with nothing paired;
- holding a hand up produced `Pinch (0.27) | Open hand` → `Open hand` →
  `Pinch (0.37) | Open hand`, painting 1538–1664 canvas pixels, then dropping to
  `Face only` with 885 pixels of face mesh when the hand left frame;
- fps stayed 27–31 across the run after the fix.

---

## Restored the camera preview with joint mapping

**Date:** 2026-11-10
**Scope:** `packages/desktop/src/renderer`

### What was restored

The Gestures page came back as a third tab, after it was dropped during the UI
simplification. It is `pages/GesturesPage.tsx`, wired through `Sidebar.tsx`
(`PageId` gained `'gestures'`) and `App.tsx`.

### Why it was recoverable

Nothing upstream had been deleted, only the page that consumed it: the Python
service still emits `landmarks` for hand and face at 12 Hz, `gestures.ts` still
normalises them into `GestureStatus`, and `main/ipc.ts` still re-emits
`orbit:ev-gesture-status`. So no protocol or backend change was needed — the
renderer just subscribed to an event nobody was listening to any more.

### Decisions worth recording

**The preview draws landmarks, it is not a video feed.** The service never sends
frames; the canvas plots the 21 hand points and face mesh from coordinate data,
so the hours spent keeping video off this socket stay spent. The preview is
letterboxed to the camera aspect ratio and mirrored on X, matching how
`detect_pointer` already normalises the pointer.

**Hand bright, face dim.** The face is drawn thin and low-contrast because it is
context for the mouth/fist distance bands, not the subject. The hand is accent
coloured, fingertips are enlarged, and the palm centre — the anchor the curl
measurement uses — gets a ring that turns amber when the hand curls.

**Gesture names are ordered, not listed.** `curl`, `pinch`, `atMouth` and
`inFront` overlap on purpose, so `identify()` ranks the most deliberate one
first rather than showing contradictory badges at once.

### Verified

`npm run typecheck` clean, desktop build clean. Then the real app over the
Chrome DevTools protocol with the actual Python service running:

- nav reads `Setup | Workspace | Gestures`, the page mounted with both cards;
- live status arrived from MediaPipe — `640×480`, fps, phase `armed`, reason
  `no hand`, frame counter climbing, and a `tracking lost` event surfaced;
- the canvas was 528×395 device pixels and *empty* while no hand was in view,
  which is the correct result and proves it is not painting a fake skeleton;
- driving the component's exact draw code with a fabricated 21-point hand
  painted 2704 pixels (1.3% coverage) in the bone/tip/pointer positions.

Not verified: a real hand in front of the camera. The room was empty, so the
skeleton was exercised with synthetic points rather than a live hand.

---

## Gestures: pointer, pinch, throw — and a devlog

**Date:** 2026-08-11
**Scope:** `services/gestures`, `packages/shared`, `packages/desktop`

### What was added

| Gesture | Trigger | Emits |
|---|---|---|
| Cup at mouth | closed fist within 0.75 face widths, held 600 ms | `dictation.start` |
| Fist in front | closed fist 1.15–2.6 face widths, held 450 ms | `window.grab` |
| Pointer | open hand, index fingertip position | status only |
| Pinch to click | thumb–index closed for 60 ms | `pointer.click` |
| Throw | release a pinch while moving fast | `window.throw` |

### Decisions worth recording

**Curl before position.** The original detector fired on proximity alone, so any
hand near your mouth activated dictation. Now every gesture starts with a
*closed* hand check: each fingertip's distance from the wrist is compared with
that finger's middle joint. An open hand reads ~0.45, a fist ~1.0, and the
threshold is 0.55. Reaching, pointing or scratching your face does nothing.

**Non-touching distance bands.** A cup is ≤ 0.75 face widths, a front fist is
≥ 1.15. The gap is deliberate: moving between them is silent, so one continuous
motion cannot flicker between dictating and grabbing.

**Hysteresis on the pinch.** Pressing requires the thumb and index to come
within 0.45 hand-widths; releasing requires separating past 0.60. A single
threshold would chatter on the boundary and emit a stream of clicks.

**One pinch = one click.** The click fires when the pinch has been held
`pinch_settle_ms`, and does not repeat until the fingers open. Holding a pinch
is not a held mouse button.

**Throws are judged at release, not during movement.** Requiring a pinch
beforehand is what separates a throw from a hand that simply moves quickly
during normal gesturing. Direction must beat the other axis by 1.6× so a
diagonal wobble cannot claim a direction it did not travel in.

**A throw never silently drops a panel.** If there is no connected device, or
the only device already owns the panel, the app surfaces a message rather than
moving it somewhere the user did not choose.

### Bugs found while building this

1. **Falsy zero timestamp killed pinch-to-click.** The settle check was
   `now_ms - (self._pinch_since or now_ms)`. When pinching began at `t=0`,
   `_pinch_since` is `0`, which `or` treats as falsy, so the expression compared
   `now_ms` with itself and the elapsed time was always zero — the click never
   fired. In the real app pinching at any time near startup would have done
   nothing at all. Fixed to an explicit `is not None` check.

2. **Renderer duplicated `GestureStatus`.** The renderer had its own copy of the
   status type, separate from the main process, and silently drifted when new
   fields were added. Typecheck caught it; both copies now carry the same fields.

3. **`disarm()` read state after clearing it.** The grab-release branch checked
   `_grab_phase` after `_clear_holds()` had already nulled it, so disarming never
   reported the release. Now captured before clearing.

### Verified

- **66/66 unit tests pass** (up from 44). New coverage: pointer mapping and
  clamping, pinch hysteresis in both directions, size-independent pinch
  distance, throw direction/speed/diagonal-rejection/staleness, click-once
  semantics, click-again-after-release, and pointer tracking without a face.
- **Live camera run:** the service streamed real `pinch`, `pinchDistance`,
  `pointer` and `pointerReason` values from an actual camera (pinching at 0.45,
  open at 1.03), with no tracebacks.
- Typecheck clean across shared, server, desktop main, desktop renderer.

### Not verified

- **No testing with a real hand.** The curl threshold (0.55), the distance bands
  (0.75 / 1.15), the pinch thresholds (0.45 / 0.60) and the throw speed
  (0.9 screen-widths/second) are reasoned from geometry, not measured against a
  real user, room lighting or camera. All are single constants and will likely
  need tuning.
- **The throw → device mapping is not exercised against two physical devices.**
  `pickThrowTarget` is unit-testable but was not driven end to end with two
  paired iPads.
- **The pointer does not move the real Windows cursor.** It is an in-app cursor
  only, so it cannot click anything outside ORBIT.

---

## Gesture service: camera stuck on "Starting…"

**Date:** 2026-08-11
**Scope:** `packages/desktop/src/main/gestures.ts`

### Symptom

Pressing **Start camera** showed "Starting…" forever, while the laptop camera
indicator was lit — the camera had in fact opened.

### Root cause

The bridge made a single connection attempt immediately after spawning Python,
which needs ~2 s to load the MediaPipe models. The attempt lost the race, and
the retry was conditional on the state being `running`:

```js
if (this.state === 'running') this.scheduleConnectRetry();
```

Since the state was `starting`, a failed first connect was never retried. The
service was healthy and holding the camera; the UI just never learned about it.

### Fixes

- Retry whenever the service is meant to be coming up (`running` **or**
  `starting`).
- 30 s timeout that reports the last Python error instead of hanging silently.
- A **Cancel** button while starting — previously "Stop camera" was hidden, so a
  stuck user had nothing to click.
- `stop()` now kills the process *tree* on Windows: a Python process holding a
  camera handle often survives a plain `kill()`, leaving orphans bound to port
  8790 that a later launch could connect to.
- Stopping during a pending connect no longer throws an unhandled WebSocket
  error, which would have crashed Electron's main process.

### Verified

Real `GestureBridge` driven from a cold start reaches `running`; two full
start/stop cycles both succeed; `stop()` leaves zero orphaned Python processes;
rapid start/stop does not crash.

---

## One-command launcher

**Date:** 2026-08-11
**Scope:** `tools/launch.mjs`, `start.cmd`, `package.json`

Running ORBIT needed three terminals, the right working directory, and manual
recovery from stuck ports. Now `npm start` (or double-clicking `start.cmd`)
checks dependencies, picks the Python that actually has MediaPipe, rebuilds only
when sources change, frees stale ports, starts both processes, and stops
everything on Ctrl+C.

### Bugs found

- **`npm run dev:desktop` pointed at a file that did not exist.** `package.json`
  said `dist/src/main/main.js`; the build emitted `dist/main/main.js`. My earlier
  "build succeeded" had been reading a stale artifact — a passing build is not a
  launchable app.
- **Port detection was blind.** `netstat` sometimes shows no row for a process
  that still owns a port, so the launcher reported "did not become available"
  with no recovery path. Switched to `Get-NetTCPConnection`.
- **Free-port probe gave false "ok"s.** Binding without a host defaults to IPv6
  on Windows, so it reported a port free while IPv4 was held; the server then
  died with `EADDRINUSE`. Now probes `0.0.0.0` explicitly.
- **A second launch killed a running session** by stealing its ports. Added a
  lock; it now says "ORBIT is already running."
- **`npm run typecheck` was broken**, pointing at a non-existent
  `tsconfig.json`. Now checks desktop main and renderer separately.

**Not verified:** a genuine Ctrl+C in a real console window — programmatic
signals are not delivered on Windows, so the handler was tested by invoking it,
not by pressing the key.

---

## First gesture: hand near mouth

**Date:** 2026-08-09
**Scope:** `services/gestures`

MediaPipe hand and face landmarks run locally; when a fingertip came within
0.55 face widths of the mouth for 600 ms, it emitted a simulated dictation
start. 22 deterministic tests, no hardware required — geometry and the state
machine are pure and injectable.

Established the patterns still used now: normalise by face width so distance
from the camera does not matter, require a hold so a passing hand does nothing,
cancel rather than fire when tracking is lost, and keep every dismissal
available without a gesture.
## 2026-11-17 (forty-third pass) — Cursor smoothness & gesture reliability tuning

**Scope:** `services/gestures/orbit_gestures/geometry.py`, `services/gestures/serve.py`, `services/gestures/orbit_gestures/machine.py`

**Goal:** Silky smooth cursor, reliable gestures, eliminate left/right confusion glitches.

### Changes

**`geometry.py` — cursor adaptive smoothing:**
- `POINTER_SMOOTHING_SLOW`: 0.20 → 0.38
  - At 0.20 (80% rejection per frame), cursor took 5–7 frames to settle when aiming — felt spongy/laggy. At 0.38 (62% rejection), it settles in 2–3 frames while still hiding landmark jitter.
- `POINTER_SMOOTHING_FAST`: 0.90 → 0.95
  - Faster sweeps now track the hand nearly directly.
- `POINTER_SLOW_SPEED`: 0.004 → 0.003 — "slow" regime now only triggers when genuinely still.
- `POINTER_FAST_SPEED`: 0.045 → 0.040 — slightly widens the zone where smooth→fast transition begins.

**`serve.py` — scroll-to-click sticky timeout:**
- `SCROLL_STICKY_MS`: 250 → 150 ms
  - 250ms after any scroll, clicks were blocked. At 30fps a click takes ~33ms to execute; 250ms was too conservative and frustrated users trying to click after a scroll.

**`machine.py` — scroll grace:**
- `scroll_grace_ms`: 250 → 150 ms (kept in sync with SCROLL_STICKY_MS as required by the design — both must match).

**`serve.py` — left hand closed hold:**
- `LEFT_CLOSED_HOLD_MS`: 320 → 200 ms
  - Reduces the window in which a momentary right-hand misclassification as left persists and triggers desktop switching. Still above the 150ms minimum to tolerate real tracker dropouts.

### Not changed
- `FIST_STRONG_CURL` already at 0.80 (not 0.68 as an older note said) — correct.
- `three_finger_pinch` gates (`curls[0] >= 0.40`) — already tightened in a prior pass, correct.
- `POINTER_POSITION_GAIN_X/Y` — 3.5/3.8, already tuned.
- Electron rebuild not required (Python-only changes — restart gesture service only).

### Restart required
Gesture service (`services/gestures/serve.py`) must be killed and relaunched for all changes to take effect. No Electron rebuild needed.

---

## 2026-11-17 (forty-fourth pass) — False-positive suppression for natural hand positions

**Scope:** `services/gestures/orbit_gestures/geometry.py`, `services/gestures/serve.py`, `services/gestures/orbit_gestures/machine.py`

**Problem reported:** "If I fold my hands it does a lot of things like shift windows." Natural resting postures (folded, crossed, hands in lap) were triggering desktop switch, window cycle (Alt+Tab), and window grab.

### Root causes

1. **`FIST_CURL_THRESHOLD = 0.55` too permissive.** A hand folded at rest has fingers lightly curled at ~0.45–0.57. The gap to a deliberate fist (≥0.68) was too thin; the left-fist gate fired on a resting posture.

2. **`LEFT_HAND_MIN_MOUTH_DISTANCE = 1.10` too permissive.** Folded hands in the chest/lap area typically read 1.10–1.25 face widths from the mouth in normalised camera coords. The gate let them through as "held in front".

3. **`PinchLatch.smooth_ms = 120` too long, `pinch_on = 0.55` too loose.** The 120ms history window accumulated drifting values from a folded hand near the threshold, eventually smoothing them past 0.55 and triggering the window switcher.

4. **No hand-overlap guard.** When hands are folded/crossed, both are detected at nearly the same frame position. There was no check for this — left-hand gestures fired regardless.

5. **`grab_hold_ms = 450` too short.** A brief fold of the right hand (shifting posture) lasted 400–450ms and was at risk of triggering a window grab.

### Fixes

**`geometry.py`:**
- `FIST_CURL_THRESHOLD`: 0.55 → **0.65** — deliberate fists are ≥0.68; resting folds are ≤0.57.
- `LEFT_HAND_MIN_MOUTH_DISTANCE`: 1.10 → **1.35** — folded hands read up to 1.25; a genuinely extended swipe hand reads 1.5+.
- `LEFT_HAND_HOLD_MOUTH_DISTANCE`: 0.85 → **1.00** — once a gesture is active, still require the hand to stay clearly away from the resting zone.
- `PinchLatch` defaults: `pinch_on` 0.55 → **0.45** (fingertips must be closer to trigger), `pinch_off` 0.80 → **0.70**, `smooth_ms` 120 → **80** (less history accumulation from drifting near-threshold values).

**`serve.py`:**
- Added `HANDS_OVERLAP_DISTANCE = 0.18` constant.
- Added **hand overlap guard** after left-hand detection: when both hands are visible and their centroids are within 0.18 frame-fractions (~one hand width), `left_hand` is set to `None` — all left-hand gestures (desktop swipe, window switcher) are suppressed. This catches the folded/crossed posture directly.

**`machine.py`:**
- `grab_hold_ms`: 450 → **650** ms — right-hand fist must be sustained for 650ms before grabbing. A posture shift typically resolves in <500ms; a deliberate grab is held.

### Not changed
- Right-hand pinch (`pinch_on=0.50`, `pinch_off=0.68`) — intentionally separate from left-hand latch.
- `scroll_arm_distance / scroll_arm_ms` — scroll requires deliberate travel, already protected.
- Electron rebuild not required — Python only; restart gesture service.

---

## 2026-11-17 (forty-fifth pass) — Intent gate: palm-facing-camera required to enter gesture mode

**Scope:** `services/gestures/serve.py`, `services/gestures/orbit_gestures/geometry.py`

**Problem reported:** "Every small movement registers as a gesture. It should detect when my hands are clearly in front and making a gesture vs normal movements."

### Root cause

`detect_pointer` activates `hand_visible=True` the instant any right hand appears in frame — no check for whether the hand is deliberately raised into gesture position. Resting, typing, shifting, folding all moved the cursor and triggered gestures.

### Solution: palm-facing-camera intent gate (`serve.py`)

Added a stateful intent gate around all pointer and gesture output. The gate uses the **palm normal's z-component** from metric world landmarks (`palm_normal(world_hand).z`):
- When the palm faces the camera (gesture-ready): `z < 0` (significantly negative, toward camera)
- When the hand is resting/sideways/down: `z ≈ 0` or positive

**New constants in `serve.py`:**
- `INTENT_NORMAL_ON = -0.30` — must be this camera-facing to enter gesture mode
- `INTENT_NORMAL_OFF = -0.15` — hysteresis: stays active until normal rises above this
- `INTENT_ENTER_FRAMES = 4` — consecutive frames in zone required to activate (≈130ms at 30fps)
- `INTENT_EXIT_FRAMES = 6` — consecutive frames out of zone required to deactivate (≈200ms)
- `INTENT_MIN_FACE_DISTANCE = 1.20` — when face is visible, hand must be this far from mouth (resting hands read 0.8–1.1 face-widths)

**New state in `GestureService.__init__`:**
- `_intent_active`, `_intent_enter_count`, `_intent_exit_count`

**Gate logic (per frame, after `detect_fist`):**
1. Compute `palm_z` from `palm_normal(world_hand)` — 0.0 if world data missing
2. Check face-distance guard: if face visible and hand < `INTENT_MIN_FACE_DISTANCE`, block
3. Apply hysteresis: entering needs 4 frames at `z < -0.30`; exiting needs 6 frames at `z > -0.15`
4. When gate is closed: zero out `pointer` (x=0, y=0, hand_visible=False, pinch=False) and suppress `fist.in_front/at_mouth`
5. Exception: **if a grab is already active** (`machine.grab_active`), the gate stays open so the user doesn't drop a window by rolling their wrist mid-drag

**`palm_normal` added to imports** in `serve.py` (was missing; `palm_frame` was imported but the helper wasn't).

### No change to geometry.py or machine.py in this pass

The intent gate is entirely in `serve.py`. All geometry/machine logic is unchanged — the gate sits upstream of the state machine, so it cannot interfere with internal machine state (ongoing grabs, scroll accumulators).

### Restart required

Python only. No Electron rebuild. Restart gesture service to apply.

---

## 2026-11-17 (forty-sixth pass) — Intent gate: fix broken palm-direction check and restore pinch

**Scope:** `services/gestures/orbit_gestures/geometry.py`, `services/gestures/serve.py`

### Bugs fixed

**Bug 1 — Intent gate was using a forced-negative normal (effectively disabled)**

`palm_normal()` calls `palm_frame()`, which always flips the z-component to be ≤ 0:
```python
if normal.z > 0:
    normal = _scale(normal, -1.0)
```
So `palm_normal().z` is ALWAYS ≤ 0 regardless of whether the palm faces the camera or faces the user's own face. Our threshold of `z < -0.30` passed every hand that had world data — the gate was doing nothing except the face-distance check.

**Fix:** New function `palm_camera_dot(world_hand)` in `geometry.py`. Computes the raw cross-product normal of the wrist/index-MCP/pinky-MCP triangle WITHOUT the sign-flip:
- `dot < 0`: palm faces the camera ✓ (mouse grip, hand raised toward screen)
- `dot ≈ 0`: palm is edge-on (sideways, hand at rest)
- `dot > 0`: back of hand faces camera (palm facing user's own face, inward) ✗

New thresholds:
- `INTENT_DOT_ON = -0.40` — palm must be 40%+ toward camera to enter gesture mode
- `INTENT_DOT_OFF = -0.20` — hysteresis: stays active until palm rotates past this

**Bug 2 — `INTENT_MIN_FACE_DISTANCE = 1.20` was blocking pinch**

The face-distance check blocked hands closer than 1.20 face-widths from the mouth. A natural pinch at chest height often reads 0.95–1.15 face-widths, so the cursor was suppressed and the click never fired.

**Fix:** Split into separate enter and hold thresholds:
- `INTENT_MIN_FACE_DISTANCE = 0.90` — enter threshold (blocks chin-resting at 0.6–0.8)
- `INTENT_HOLD_FACE_DISTANCE = 0.70` — hold threshold (more relaxed once active)

Mouse grip position reads 1.3–2.5 face-widths, well above 0.90. Pinch reads 0.95–1.5, also above 0.90.

**Bug 3 — INTENT_EXIT_FRAMES too low for pinch**

6 frames (≈200ms) was short enough that a wrist roll during a pinch could drop the cursor before the click registered. Raised to 12 frames (≈400ms).

### Changes summary

| File | Change |
|---|---|
| `geometry.py` | Added `palm_camera_dot()` — returns raw palm-normal z without sign-flip |
| `serve.py` | Replaced `INTENT_NORMAL_ON/OFF` with `INTENT_DOT_ON/OFF`; replaced `palm_normal` call with `palm_camera_dot` |
| `serve.py` | Split face-distance into `INTENT_MIN_FACE_DISTANCE=0.90` (enter) + `INTENT_HOLD_FACE_DISTANCE=0.70` (hold) |
| `serve.py` | `INTENT_EXIT_FRAMES`: 6 → 12 |
| `serve.py` | Added `palm_camera_dot` to imports |

### Restart required

Python only. No Electron rebuild. Restart gesture service.

---
## 2026-11-17 (forty-seventh pass) — Intent gate: fix inverted palm direction

**Bug:** Cursor only activated when the **back** of the hand faced the camera, not the palm.

**Cause:** The docstring for `palm_camera_dot` said "negative z = palm toward camera" but the empirical cross-product winding on a mirrored right hand is the opposite: **positive z = palm toward camera**. The constants and comparisons were therefore inverted.

**Fix (3 lines changed):**

| File | Change |
|---|---|
| `geometry.py` | Updated comment in `palm_camera_dot`: positive z = palm toward camera |
| `serve.py` | `INTENT_DOT_ON`: −0.40 → **+0.40**; `INTENT_DOT_OFF`: −0.20 → **+0.20** |
| `serve.py` | Comparisons: `dot < threshold` → **`dot > threshold`** (both `palm_in_zone` and `palm_staying_zone`) |

No logic change — only the sign convention was wrong. Restart gesture service only.

---
## 2026-11-17 (forty-eighth pass) — Speed, left-hand orientation gate, desktop-switch fix

**Scope:** `services/gestures/orbit_gestures/geometry.py`, `services/gestures/serve.py`

### Issues fixed

**1. Mouse cursor too fast**
- `POINTER_GAIN`: 1.0 → **0.60** in `geometry.py`
- This is the master multiplier; cutting it 40% halves the perceived speed while keeping the X/Y ratio intact.

**2. Left-hand pinch/fist fires when back of hand faces camera**
- The right-hand intent gate checks `palm_camera_dot > 0.40` (positive = palm toward camera for right hand).
- The left hand had NO orientation check — it only had an overlap guard and face-distance check.
- **Left hand has OPPOSITE cross-product winding** (different chirality): `palm_camera_dot` returns NEGATIVE when the left palm faces the camera.
- Added orientation gate in `serve.py` after left-hand extraction: if `left_dot > 0.20` (back of left hand toward camera), `left_hand` and `left_world` are set to `None`, suppressing all left-hand gestures (desktop switch + window cycle).

**3. Desktop switching blocked by over-strict distance threshold**
- `LEFT_HAND_MIN_MOUTH_DISTANCE` was raised to 1.35 in pass 44 to block folded hands (which read 1.10–1.25). But a hand held out to the side for a swipe also reads ~1.20–1.40 face widths, so it was being blocked too.
- Lowered back to **1.15** — enough to block chin-resting (0.6–0.9) while allowing a genuine extended swipe.
- `LEFT_HAND_HOLD_MOUTH_DISTANCE`: 1.00 → **0.90** — more relaxed once swipe is in progress.

### Restart required

Python only. No Electron rebuild. Restart gesture service.

---
## 2026-11-17 (forty-ninth pass) — Fix fist/pinch conflict on left hand

**Bug:** Left fist for desktop-switch was simultaneously triggering the left 3-finger pinch (window switcher / Alt+Tab).

**Root cause:** The pinch latch (`_left_pinch.update`) was called with the raw hand data **before** the fist was evaluated. In a balled fist, the thumb naturally rests beside the curled fingertips — thumb-to-index and thumb-to-middle distances are small — so the pinch latch fired on every frame the user made a fist for the desktop swipe.

The old code already suppressed fist-while-pinch (line `raw_closed = False` when `left_three_pinch`), but NOT the reverse (pinch-while-fist).

**Fix (`serve.py`):**
- Moved the entire fist computation (`left_fist_closed`, `_left_closed_ms`, `held_closed`) to **before** the pinch latch call.
- Added `pinch_hand = None if (raw_closed or held_closed) else left_hand` — when the hand is a fist (or held in fist state), the pinch latch receives `None`, which immediately sets `on = False`.
- Removed the now-duplicate fist computation that previously followed the pinch latch.
- Both exclusions are now explicit: fist → pinch suppressed (new), pinch → fist suppressed (preserved).

Restart gesture service only. No Electron rebuild.

---
## 2026-11-17 (fiftieth pass) — Stricter palm-facing threshold for intent gate

**Bug:** Side-on hand (edge facing camera) activated the cursor. `dot ≈ 0.2–0.4` for a sideways hand was passing `INTENT_DOT_ON = 0.40`.

**Fix (`serve.py`):**
- `INTENT_DOT_ON`: 0.40 → **0.65** — palm must be clearly facing the camera (not angled)
- `INTENT_DOT_OFF`: 0.20 → **0.45** — hysteresis exit raised to match

At 0.65: sideways hand (dot ≈ 0.1–0.4) → blocked. Palm directly forward (dot ≈ 0.7–1.0) → active.

Restart gesture service only.

---

---
## 2026-11-22 (fifty-first pass) — Make every frame count: 21 → 30 fps, and stop gating gestures out

**Reported:** gestures had stopped being reliable and felt slow; asking for all
gestures to work, maximum frame rate, and no lag between doing a gesture and it
running.

### The frame-rate problem was real and measurable

The live log (`orbit.log`) was full of lines like:

```
slow frame: waited 94 ms (fps 17.2, camera 30.6 fps, hand 78 ms, face 16 ms, infer 94 ms)
slow frame: waited 140 ms (fps 13.5, camera 29.5 fps, hand 94 ms, face 31 ms, infer 125 ms)
```

The camera was delivering 30 fps and the pipeline was consuming 13-21. The face
landmarker was being run **after** the hand landmarker on the same thread, so
their costs added. A fresh measurement of the two in isolation: hand 31 ms, face
16 ms, total 47 ms — a 21 fps ceiling before any load. In the app, with a face in
frame, the same pair ran at 78-140 ms.

### Fixes

- **Hand and face inference now run in parallel.** The face landmarker has its
  own single thread; the two models are submitted together and the frame waits
  for the slower one, not their sum.
- **Face runs every third frame** (`FACE_INTERVAL_FRAMES = 3`) and the last
  reading is reused in between. Gaze routing dwells for hundreds of ms and the
  mouth-distance guard already has hysteresis, so nothing consumes 30 Hz face
  data. On the two skipped frames `last_face_ms` is 0 and the cached landmarks
  are used, which also stops the preview protocol from changing.
- **Camera negotiation is bounded in time.** `_measure_rate` used to read 12
  frames with no deadline. A driver that was still releasing the device answered
  ~1 fps, so each candidate took 12 s and three candidates took most of a minute
  — longer than the desktop's 30 s connect timeout. That is the "gesture service
  failed, then connected a minute later" report. Measurement is now capped at
  1.2 s / 10 frames, a device that will not open stops the size search, and a
  dead-stream retry is limited to once per size. If every size is bad the first
  stream that opened is still returned, so the app gets a camera rather than an
  error.
- **Intent gate relaxed.** `INTENT_DOT_ON` 0.65 → **0.40**, `INTENT_DOT_OFF`
  0.45 → **0.20**, entry frames 4 → **2**, exit 12 → **8**. Pass 50 raised the
  gate to 0.65 to reject an edge-on hand, but a hand held out to use as a mouse
  is naturally tilted and rolls as it moves; at 0.65 the cursor kept dropping
  out of the zone and every gesture spent its first 130-260 ms waiting for
  permission. 0.40 still rejects a genuinely side-on hand (dot 0.0-0.2).
- **Grab opened up.** `GRAB_CURL_THRESHOLD` 0.58 → **0.52**; a natural
  grab-shaped hand sits at 0.52-0.56 and the 0.58 gate only accepted a fully
  balled fist.
- **Pointer leaves with the hand.** `POINTER_SMOOTHING_SLOW` 0.38 → **0.55** and
  `POINTER_SLOW_SPEED` 0.003 → **0.0015**: the first frames of a movement from
  rest used to move the cursor about a third of the way, which reads as lag.
- **Click freeze shortened.** `HAND_CLICK_SETTLE_MS` 220 → **160**,
  `HAND_CLICK_COMMIT_MS` 320 → **250**, and `WINDOW_DRAG_EASING` 0.35 → **0.45**.

### Measured after

- Isolated tracker loop (real camera, face in view): **31.2 fps**, median read
  32 ms, p90 47 ms, camera measured 30.4 fps.
- Live app run, 45 s, one hand in view: **one** slow-frame line (the first frame
  after the camera opened), previously one every couple of seconds. Camera open
  to running service: ~4 s.
- `python -m pytest tests -x -q`: **210 passed**.
- `python tools/pipeline_smoke.py`: **9 passed, 0 failed**, 0.46 ms/frame of
  Python work at 29.8 simulated fps.
- `npx electron tools/peace-hud-smoke.mjs` and `tools/hud-smoke.mjs`: **PASS**.
- `node tools/click-probe.mjs`: **7 passed** (bare-reply threshold raised from
  20 to 60 ms — the PowerShell helper's idle round trip is ~30-40 ms, which the
  app never waits on).

Restart the gesture service (and rebuild main for the click/drag constants).

---
## 2026-11-22 (fifty-second pass) — Startup: 11 s → 7 s to a live camera, window shown ~2 s sooner

Measured from the log on a cold launch before this pass:

```
03.283  app starting
03.673  app Ready
07.277  Renderer ready; showing the window      (+3.6 s, waiting for Vite)
07.418  Starting the gesture service            (only now, from the renderer)
09.895  service listening                       (+2.4 s Python imports)
14.206  camera open                             (+4.3 s models + camera)
```

Three serial costs, none of which needed to wait for the one before it.

### Fixes

- **The window is shown on `dom-ready`, not first paint.** `ready-to-show`
  waits for Vite to transform the whole module graph; the window's own
  background is already ORBIT dark, so showing earlier costs no flash. A 1.5 s
  timer is the fallback for a renderer that never gets there. The log now
  records *why* it was shown (`dom ready` / `first paint` / `startup fallback`).
- **The gesture service starts with the window, not after it.** The renderer
  was the only caller of `gestureStart()`, so Python did not even begin its
  imports until React had mounted and read preferences. `main.ts` now starts it
  as soon as `whenReady` has settings, still honouring a stored
  `gestureTrackingEnabled: false` so the camera never opens for someone who
  turned tracking off. `start()` shares an in-flight launch (`launchInFlight`),
  because the early window let main and the renderer both pass the state check
  and spawn two services 30 ms apart.
- **The interpreter probe is cached.** Proving Python ran
  `import mediapipe, cv2, websockets`, measured at **3.8 s** on every cold start.
  A successful path is now written to the app's data directory and, on later
  launches, checked with `import sys; print(...)` (**~0.4 s**). If MediaPipe is
  later removed the service itself reports the install hint the app already
  surfaces.
- **The camera is opened while the models are built.** They are independent and
  cost ~3.3 s and ~1 s; Tracker now submits the camera open to its own thread
  before the two `create_from_options` calls, removing ~0.9 s from the critical
  path.
- **Camera negotiation has a hard 5 s ceiling** covering open, warm-up,
  measurement and retry. In a dark room this camera answers about one frame per
  second, and the old warm-up reads sat *outside* the measurement budget - a
  single cold launch took **38 s** before reporting a camera, past the desktop's
  30 s connect timeout again. The service now comes up and lets the frame
  grabber's recovery handle a bad device.

### Measured after (same machine, warm disk cache)

```
19.732  app starting
19.989  Starting the gesture service alongside the window   (+0.3 s)
20.399  cached interpreter                                   (+0.7 s)
20.520  service process started
21.479  Showing the window (startup fallback)                (+1.7 s, dev)
23.097  service listening                                    (+2.6 s imports)
26.795  camera open, 640x480 measured 30.5 fps               (+7.1 s total)
```

- Window: **3.6 s → 1.7 s** in dev (packaged builds do not pay Vite's compile,
  so `dom-ready` should land in a few hundred ms).
- Live camera: **11.0 s → 7.1 s**.
- `pytest`: **210 passed**; `pipeline_smoke`: **9/9**, 0.38 ms/frame.

The remaining time is Python importing MediaPipe (~2.6 s, unavoidable in the
service process) and the DirectShow handshake plus format negotiation (~3.3 s).

---
## 2026-11-22 (fifty-third pass) — A hand crossing the face no longer kills the cursor

**Reported:** "as my finger passes in front of my face, the cursor stops working
until it exits the vicinity."

The intent gate's face-distance guard measures the hand's centre against the
mouth **in the 2D image** (`hand_mouth_distance`). A raised hand crossing between
the camera and the face projects onto the face, so it was indistinguishable from
a hand resting on the chin. `_intent_active` dropped on that frame, the pointer
was zeroed with `reason="not in gesture zone"`, and entry requires the hand back
out at 0.90 face widths — so the cursor stayed dead for the entire crossing.

The two poses differ in *duration*, not in position. A rest is held for seconds;
a crossing lasts a moment.

**Fix (`serve.py`):**
- The gate moved into `_update_intent(now_ms, dot, fd)`, which is now directly
  testable.
- A hand closer than `INTENT_HOLD_FACE_DISTANCE` while the cursor is **already
  active** starts a clock (`_face_close_since`) instead of counting an exit
  frame. For `INTENT_PROXIMITY_GRACE_MS = 1200` the cursor keeps following
  through the pass; after that the guard applies and the usual
  `INTENT_EXIT_FRAMES` (8) turns it off.
- Entry is unchanged: the grace helps holding only. A hand sitting on the chin
  at launch still cannot wake the cursor, because entry still needs
  `fd >= 0.90`.
- Moving away clears the clock, so a second crossing gets the same grace.

New `tests/test_intent_gate.py` (4 cases) covers the crossing, the genuine chin
rest, chin-at-start, and the side-on palm. `pytest`: **214 passed**.
`tools/pipeline_smoke.py`: **9/9**, 0.50 ms/frame.

Restart the gesture service. No Electron rebuild (unless the previous startup
pass has not been built yet).

---
## 2026-11-22 (fifty-fourth pass) — Window dragging: no pickup jump, no double smoothing, no dropouts

Reported: "Dragging windows around not working good enough."

Five separate things were making a drag worse than it needed to be.

1. **The window jumped on pickup.** The drag origin was the hand position from
   the `window.grab` event, but the helper's reply (and therefore the first drag
   frame) arrives a few frames later. The first frame applied all the hand
   travel in between at once. The origin is now taken from the **first drag
   frame**, so the window starts exactly under the hand that is there.
2. **The motion was double-smoothed.** `frame.x/y` already come from the
   service's `PointerSmoother` (alpha 0.55-0.95 per frame), and the drag applied
   its own 0.45 on top. The window visibly trailed the hand by several frames.
   `WINDOW_DRAG_EASING` 0.45 → **0.8**.
3. **The hand ran out of frame before the window ran out of screen.** The drag
   was 1:1 with screen width, so moving a window across the screen needed a full
   frame-width sweep while pointing uses only the middle ~40%. Added
   `WINDOW_DRAG_GAIN = 1.8` (the pointer's own effective gain is 3.5 × 0.6 =
   2.1), so the window keeps up with the hand.
4. **A window could be dragged completely off-screen.** The clamp limited the
   window's top-left corner to the screen rectangle, so an 800 px window could
   sit at x = 1536 on a 1536 px screen: invisible, recoverable only with
   Win+arrow. The clamp now keeps at least 72 px of the window visible in every
   direction. The unclamped `smoothX/Y` is still used for the iPad edge test.
5. **Face loss ended the drag.** Sweeping a window across the screen passes the
   hand in front of the face, and the face landmarker can lose the face for
   longer than the 400 ms tracking grace. That emitted `gesture.reset`, which
   the desktop obeys by ending the physical drag. A grab is a hand-only
   gesture, so:
   - `machine.update` treats `tracking_ok` as hand-only **while a grab is
     held** (`face_visible or self._grab_phase is not None`);
   - `detect_fist(..., held=True)` now reports `in_front` from the fist pose
     when the face is missing or too small, instead of "not in front". Without
     a grab, "no face" still means "do not start one".

### Verification

- New `tools/drag-probe.mjs` opens its own Tk window, grabs it by pointing, and
  sends three `P` moves against the real PowerShell helper. Each move lands the
  window **exactly** at the requested pixel, and the helper survives the target
  window closing mid-drag: **5 passed**.
- New `tests/test_grab_continuity.py` (3 cases): a held grab stays held through
  1.2 s of face loss with no `gesture.reset`, and still ends when the hand
  itself leaves.
- `pytest`: **217 passed**. `tools/pipeline_smoke.py`: 9/9.

Rebuild the desktop main process (drag constants) and restart the gesture
service (face-loss handling).

---
## 2026-11-22 (fifty-fifth pass) — "It is trying to react but something is slowing it down"

Reported after the drag pass: dragging still felt haphazard, as if something were
throttling it. The service log from that session had the answer.

### What the numbers said

    slow frame: ... fps 22.2 ... hand 94 ms, face 0 ms ... hands=1
    slow frame: ... fps 27.3 ... hand 78 ms, face 0 ms ... hands=1
    slow frame: ... fps 16.3 ... hand 93 ms ... hands=1

The frame loop was running at **10-21 fps** while the camera delivered 27-32. A
hand inference on live frames measures **28 ms** on this machine, so 78-94 ms was
not the model. `last_infer_ms` was measured around `face_future.result()`: every
`FACE_INTERVAL_FRAMES` (third) frame **blocked on the face landmarker**, so that
frame cost the hand's 28-46 ms *plus* the face's ~50 ms, and the pointer stream
emitted one frame late. Two normal samples, one stutter, forever. That is exactly
"it is trying to react but it is getting slowed down by something".

### Fixes

1. **The face landmarker is off the critical path** (`tracker.py`). Its result is
   submitted on every third frame as before, but collected by the new
   `harvest_face()` only when it has already finished; otherwise the cached read
   is used and the task is picked up a frame or two later. A face reading 60 ms
   old is invisible to its consumers: the gaze router dwells for hundreds of ms
   and the mouth guard has a 1200 ms grace.
   Measured after: **fps 31.3 with camera 31.7** (was 16-29 with hitches).
2. **The dragged window is drawn at 60 Hz between hand samples** (`ipc.ts` +
   new `drag-segment.ts`). The pointer stream is the inference rate - 10-20 Hz
   once a hand is in view - so moving the window only on samples made it step,
   and the step grew with how late the sample was. Each sample now starts a
   straight segment to its target, sized to the interval until the next sample
   is expected, and a 16 ms timer draws it. Linear, not eased, so there is no
   easing tail added on top of the inference latency.
   `packages/desktop/test/drag-segment.test.mjs` pins the maths: exact end point,
   no overshoot, no backwards step, and a retarget that starts from the drawn
   position rather than the previous target.
3. **The carry overlay follows at 20 Hz**, not 60. It is a transparent
   always-on-top window painted over another app; every move is a compositor
   job and the eye cannot tell 20 Hz from 60 on a ring around a moving window.

### Also in the log (not changed)

The same session shows the **left hand** opening and closing and firing
`desktop.switch right/left` four times in three seconds, plus four window-switcher
open/close cycles. If those were not deliberate, they are the other half of
"haphazardly doing things": the left-hand gestures are still triggered by ordinary
open/close movement. Worth tightening if it is unwanted.

### Verification

- `pytest`: **222 passed**, including the new
  `tests/test_face_off_critical_path.py` (a running face task is never awaited;
  a finished one is taken; a failed one keeps the cache).
- Live service with no app attached: `fps 31.3 frames=1796 camera=31.7`.
- `tools/live_infer_probe.py` (new): hand inference on live frames, median
  **27.8 ms**, p90 30.5, at most 2 detections.
- `tools/drag-probe.mjs`: 5/5, window lands exactly on every requested pixel.
- `drag-segment.test.mjs`, `gaze-owner.test.mjs`: pass. Main tsc clean, `dist` rebuilt.

---
## 2026-11-22 (fifty-sixth pass) — "Every click freezes for a moment"

Reported next: desktop switching is not confident, and **every click makes
everything freeze for a moment**, especially inside ORBIT itself.

### The click freeze was our own design

The pointer was *deliberately* frozen from the button-down until the click
committed. `SystemPointer.move()` dropped any movement within 48 px of the press
point for the first 150 ms, and within 12 px after that, and `ipc.ts` separately
returned early (without moving at all) until `HAND_CLICK_COMMIT_MS` had passed.
The intent was right - a click must not slide off its target - but the effect was
a dead cursor for up to ~250 ms after **every** click, then a jump as it caught
up with the hand. Inside ORBIT it is most obvious because the preview cursor is
drawn from the same pointer stream, so the whole panel looks frozen.

A click stays a click as long as the button-up lands on the control the
button-down hit, so the cursor does not have to freeze at all:

1. New `click-hold.ts` with `clampToPress()` and `holdWhilePressed()`. Below the
   press limit, the point is *clamped* into a **6 px** radius around the press
   point instead of being dropped - the cursor follows the hand (a tremor) and
   the button-up still lands on the target. At the limit the press becomes a drag
   and the point passes through untouched, exactly as before.
2. `SystemPointer.move()` uses it, and `ipc.ts` keeps sending pointer frames
   during the press instead of returning early.
3. `HAND_CLICK_SETTLE_MS` 160 → 120 and `HAND_CLICK_COMMIT_MS` 250 → 170, so the
   click is decided and released sooner. A still hand still commits the click
   while the pinch is held; only the held-button time shrinks.

`packages/desktop/test/click-hold.test.mjs` pins the behaviour: successive small
moves each produce a *different* position (the cursor is alive), every clamped
point stays inside the radius, the direction is preserved, and a point at or
beyond the limit is a drag passed through untouched.

### Desktop switching: the step was out of reach

The left-fist slide needed `desktop_step` of sideways travel per desktop. It went
0.12 → 0.22 after "even a slight movement changes the desktop", which overshot: a
comfortable fist held in front of the body travels about **0.15** of the frame
sideways, so the HUD's fill bar almost never reached the end and the gesture felt
like it worked only sometimes. Now **0.17** - reachable in one deliberate sweep,
still far above the drift that 0.12 admitted.

The service also logs how far an aborted swipe got
(`left hand open (swipe reached 0.13 of 0.17)`) instead of only `left hand open`.
Without that, "fell short" and "was never seen" look identical in the log.

### Also observed

In the same session the camera itself dropped to **16.7 fps** for stretches
(`fps 17.0 frames=3010 camera=16.7`) while the room stayed bright (mean 114-124).
A webcam halves its frame rate when its exposure gets long, and at 16 fps every
gesture - drag included - is visibly half-speed and hitchy. That part is the
device, not the pipeline: a busy USB hub, another app holding the camera, or a
long exposure will do it. Worth checking if the hitching returns.

### Verification

- `pytest`: **222 passed**. `tools/pipeline_smoke.py`: 9/9.
- `click-hold.test.mjs`, `drag-segment.test.mjs`, `gaze-owner.test.mjs`: pass.
- `tools/click-probe.mjs`: 6/7 (the one miss is a 63.8 ms bare round trip against
  a 60 ms threshold, measured while the test suite was running - not a press).
- Main tsc clean, `dist` rebuilt. Restart the app and the gesture service.

### Full sweep of every check in the repo

Run on a clean build with the app restarted:

| check | result |
| --- | --- |
| `npm run typecheck` (shared, server, desktop main+renderer, receiver) | clean |
| `npm run build` (all four packages) | ok |
| `pytest services/gestures/tests` | 222 passed |
| `test/click-hold`, `test/drag-segment`, `test/gaze-owner` | pass |
| `tools/pipeline_smoke.py` | 9/9 |
| `tools/helper-probe.mjs` | starts, `W`/`BOUNDS` answered |
| `tools/click-probe.mjs` | 7/7 |
| `tools/grab-probe.mjs` | 3/3 (needs two windows on screen) |
| `tools/drag-probe.mjs` | 5/5 |
| `tools/cycle-probe.mjs` | 6/6 |
| `tools/wheel-probe.mjs` | 5/5 |
| `tools/scroll-probe.mjs` | 6/6 |
| `tools/hud-smoke.mjs`, `tools/peace-hud-smoke.mjs` | PASS |
| `tools/carry-preview.mjs` | overlay aligned to the mock window |
| `tools/cast-preview.mjs` | capture → track → WebRTC connected, frames decoded |
| `tools/solo-layout-check.mjs` | 1024x768 fills the panel |
| `tools/hwnd-probe.mjs` | inconclusive: Electron does not list its own window |
| `tools/latency_probe.py` | gesture pipeline 0.52 ms/frame |
| `tools/infer_concurrency_probe.py` | hand 18 ms, overlapped with face |
| `tools/peace_probe.py`, `tools/switcher-probe.py` | as documented |

Two probe bugs were found by running them:

- `click-probe` measured the **cold** first round trip of the helper (~64 ms) against a
  60 ms threshold and failed every run. It now spends one command as a warm-up and
  measures the warm round trip: **15 ms**, which is what the app actually sees.
- `live_infer_probe` fed the camera's native frame to the model while `tracker.py`
  resizes to 640x480 first, so it measured a different workload. It now resizes and
  prints the source size.

### Closing ORBIT now quits ORBIT

Reported after the sweep: an error on boot. The cause was two dead ends that only
show up after a normal close.

1. **The process outlived its window.** The gesture HUD, the peace HUD and the
   carry ring are all `BrowserWindow`s. They are hidden between gestures but
   alive, and `window-all-closed` waits for *every* window - so closing ORBIT left
   a process running with no visible window at all. The next launch then said
   "ORBIT is already running. Use the existing window" with no window to use.
   `mainWindow.on('closed')` now destroys all three overlays, so the close is a
   single action again: logged `Window closed` → `All windows closed` → `Quitting`,
   and zero electron processes afterwards.
2. **A second launch rebuilds the window.** If the process is alive but
   `mainWindow` is gone, `second-instance` used to fall through and do nothing.
   It now calls `createWindow()` (unless the app is not ready yet), so the launch
   that just happened produces the UI instead of a message telling the user to
   use a window that does not exist.

Also found while checking the boot: `gestureTrackingEnabled` was stored `false`,
so the camera never opened on start-up - the service is not supposed to run for
someone who switched it off, so the app behaved correctly, but it looks exactly
like "the app is broken on boot". Toggled back on for this session.

### A wedged camera now hands off to a fresh process

Reported right after the sweep: "it doesn't even detect my hand any more", with the
service logged as `running`. The log said otherwise:

    camera open ... measured=16.4fps
    no camera frames for 6s (device=0.0fps, read failures=395); another app may be holding the camera
    camera stalled; reopened the device
    no camera frames for 13s (device=0.0fps, read failures=807)
    ... 1210 failed reads and still nothing

while a brand-new process opened the same camera and read **15/15 frames**. The
sweep had opened the webcam a dozen times from separate processes (`live_infer_probe`
six times, the concurrency probe, two inline size measurements); one of those exits
left the DirectShow device wedged *for the service process only*. `read()` failed
forever, the in-process `reopen_camera()` could not clear it, and the service went on
reporting `running` - so the app looked alive and simply never saw a hand.

Restarting the app restored it at once (`measured=30.5fps`, `fps 31.8`), which is the
one thing an in-process retry cannot do. So the service now does it itself: after
`stall_reopens >= 2` unproductive reopens (or a reopen that cannot open the device at
all) it writes a `camera busy: ...` line and returns, which makes the desktop treat it
as a busy camera and retry with the longer backoff instead of leaving a port bound to
a process that will never see anything again.

### The remaining cost is palm detection, not us

With the app live (`fps 20-27`, `camera 30-32 fps`) every slow frame shows
`hand 62-94 ms`. Those numbers are exact multiples of the 15.6 ms Windows timer
(4-6 ticks), and the probe on the *same* live frames at the *service's* size measures
**38-42 ms** of `detect_for_video` with **no hand in view at all**. So the palm
detector, not the landmark stage, is the floor, and it alone is over the 33 ms frame
budget. Next lever if more fps is wanted: run the detector on a 480x360 copy of the
frame (landmarks are normalised, so nothing downstream changes) - measured cost at
that size is the thing to confirm before adopting it.


---

## 2026-12-11 — A double-click you can actually make, and dictation that works

Reported together: "to double click you need to pinch then widen a lot and THEN
pinch again", "there is a brief freeze on the cursor when I try to double click",
and "when I bring my right fist next to my mouth it should turn on dictation".

### The second pinch needed the fingers opened wide

`detect_pointer` released a pinch at 0.68 hand-widths and pressed again at 0.50.
An open hand measures ~1.03 and a pinched one ~0.45, so 0.68 is a third of the way
to open: a rapid re-pinch never crossed it, no `pointer.release` was emitted, and
the second pinch was the same press. Widening properly was the only way to make
the pair.

The release is now **0.60**, close enough to the 0.50 press gate to be made with a
quick squeeze. To keep that from turning a noisy pinch into a stream of clicks, a
release must now *persist* for **40 ms** (`pinch_release_ms`): one re-segmented
thumb frame is not a release, a deliberate opening is. The desktop still injects
the pair itself (`DD`), so the 4 px Windows rectangle is not the issue and its
`SNAP_DRIFT_PX` accuracy is untouched.

### The freeze on the cursor

It was `OrbitMouse.DoubleClickAt`, which runs synchronously in the helper's stdin
loop: 25 ms hover wait + 30 + 55 + 30 + 30 ms, about 200 ms during which no `M`
line was read and the cursor was pinned on the pair point. The samples the app had
already sent were then applied all at once.

The pair is written in **85 ms** now (25 ms per press, 35 ms between); the hover
wait is skipped because the point is where the first, physical click just landed -
hover is not something the shell still has to learn. Moves sent during the pair are
*dropped* by a `moveHoldUntil` window (85 ms + 30 ms to drain the pipe) rather than
queued, so the freeze no longer ends in a burst of stale positions. The cursor is
pinned for about 115 ms, a little over half of what it was.

### Dictation

Three separate reasons it never fired, or never stopped:

- **0.75 face widths was too tight.** That is the distance to a fist pressed
  against the mouth; one held *next to* it measures ~0.9 and fell into the dead
  zone before the grab band at 1.15. The cup band is **0.95** now, and the hold is
  **450 ms** instead of 600.
- **One missed frame reset the hold.** The fist is against the face, so MediaPipe
  loses one or the other for a frame or two exactly then; every dropout emitted
  `gesture.cancel` and restarted the hold, so `dictation.start` never arrived. A
  cup now survives **150 ms** of missing `at_mouth` frames (`mouth_gap_ms`).
- **The microphone was never switched off when tracking was lost.** The reset path
  emitted `gesture.reset` - which the desktop handles for drags and carries, not
  for dictation - and cleared the hold without a `dictation.stop`, so lowering the
  hand quickly left Windows voice typing recording with nothing holding it on. The
  reset now ends dictation explicitly.

And on the desktop side, Win+H was toggled off unconditionally when the cup
ended, whether or not this process had toggled it on. A cup refused at the start
(the window switcher was open, the tablet owned the pointer) therefore switched
Windows voice typing **on** as the hand came down, and nothing was left to switch
it off. `dictationActive` now tracks what we started: a stop only toggles when we
started one, and it is honoured regardless of gaze ownership or the hand-control
preference, because a stuck microphone is the failure that cannot be taken back.
A `gesture.reset` ends it too.

Writing the gap grace exposed a fourth: `update` moved the phase to ARMED on the
first missed frame even though the hold was still inside its grace, so the eventual
release no longer believed it had been listening and emitted nothing. The phase is
only cleared once no hold is active.

### Verification

- `pytest services/gestures/tests`: **248 passed** (up from 242). New checks cover
  the quick second pinch pressing twice inside the double-click window, one open
  frame not releasing, the 0.60 release gap, a fist next to the mouth, a dropout
  during the hold, and tracking loss ending dictation.
- `npm run typecheck`: clean.
- `tools/check-helper.ps1`: parse OK, the embedded C# compiles, `DQ` and `U`
  answer.
- Not run: `test/double-click-press.test.mjs` cannot import the built main bundle
  here (`log.js` imports Electron), which is unchanged by this pass.

## 2026-12-11 — Sensible cursor speed, double-clicks that land, dictation that answers and stops

Three things reported after the last pass, and the pill for each was in a
different layer.

**The cursor was too fast.** `POINTER_GAIN` 0.65 → 0.60, the master multiplier
over both position gains. It stops there because the existing reachability test
is right: a ±0.25-of-frame hand sweep has to span the screen, and 0.50 put the
corners beyond a comfortable sweep. Reachability is the contract, so the cut is
only as deep as that allows.

**Double-clicking a file in Explorer did nothing.** The injected pair is written
at one pixel, so the only way it can miss is the *time* window. It was 430 ms
(`GetDoubleClickTime()` 500 minus a 70 ms latency reserve), and at the 10-27 fps
the landmarker actually runs, a real double pinch spends its pinch settle, hold,
40 ms release debounce and second settle — about 400 ms — before the second press
is even reported. Genuine pairs kept falling outside. The reserve is now 15 ms:
the injection skips the hover wait and the first real down is stamped ~25-50 ms
after its press call, so almost the whole Windows window is usable and the pair
still arrives in time.

**Dictation was slow to start, slow to stop, and only sometimes accurate.** Two
bugs, one of them embarrassing:

- `serve.py` built the machine with `hold_ms=600`, overriding `GestureConfig`.
  Every shortening of the cup hold in the machine was dead on arrival. The
  override is gone (only the runtime values that genuinely differ remain), and
  the hold is now **350 ms**.
- A hand lowered from the mouth sweeps through the grab band (1.15-3.5 face
  widths). That branch called `_update_grab`, which nulled `_mouth_since` without
  releasing it — so no `dictation.stop` was emitted and Windows voice typing kept
  recording until tracking was lost outright. The same silent clear happened in
  the pinch branch, which is the shape the fingers make on the frame the hand
  actually leaves the mouth. Both now release the cup properly.
- Dictation used the shared 1.5 s cooldown, so the next cup within a second and a
  half was ignored. It gets its own **400 ms** cooldown; the 350 ms hold is what
  keeps a passing hand from firing it.

### Verification

- `pytest services/gestures/tests`: **251 passed** (up from 248). New checks cover
  a hand lowered through the grab band ending dictation without grabbing, a
  pinched release frame ending it, and a second cup firing inside the grab
  cooldown.
- `npm run build:main -w @orbit/desktop` + `node --test test/double-click.test.mjs`:
  build clean, **9 passed**.
- Not verified: the *feel* of 0.60 or the new dictation timings on a live camera.

## 2026-12-11 — Double-clicks that a hand can actually make

"Double clicks still don't work. Only if I spam [the pinch] it clicks after ten
times of spamming." The app's own log said the same thing, and it said where:

    18:03:56.224 Pointer press  18:03:56.767 press  18:03:57.486 press
    18:03:58.144 press  18:03:58.863 press  18:03:59.231 press -> pair

The injected pair had worked since the last pass (`tools/probe-doubleclick.ps1`:
`DD` produces a real `WM_LBUTTONDBLCLK`; two physical clicks 7 px apart do not).
What was rejecting the user's pinches was the *gate* in front of it. A pair was
only formed inside `GetDoubleClickTime()` - 485 ms measured from the first
button-down - but a hand-click is not a mouse-click: each pinch settles (30 ms),
is held long enough to be a click (~200 ms) and is released (40 ms debounce)
before the next one can begin. Measured on this laptop, real double pinches land
**543, 658 and 719 ms** apart. The only way to get inside 485 ms was to pinch
faster than a hand can, which is exactly what "spamming it" was.

Two changes:

1. **Intent window.** `PAIR_INTENT_MS` (1.2 s) is now what decides whether two
   pinches are one double-click attempt. The radius still decides whether they
   were aimed at the same thing - that was always the real question, and the
   time limit only had to separate one attempt from a later, deliberate click.
2. **Match the injection to the clock.** Inside Windows' own window the first
   real down still counts, so only the second click needs writing: the new
   `DC` command presses at the first click's exact pixel and Windows pairs it
   itself, giving two clicks. A whole pair there (`DD`) is a *third* down - a
   triple-click, which is what the probe shows (`DOWN UP DBLCLK UP DOWN UP`).
   Beyond the window that down no longer counts, so `DD` is used and the pair is
   self-contained. Both verified against a real window:

       click, then DC inside 500 ms   DOUBLE-CLICK  [DOWN UP DBLCLK UP]
       click, then DC after 500 ms    NOT           [DOWN UP DOWN UP]
       click, then DD after 500 ms    DOUBLE-CLICK  [DOWN UP DOWN UP DBLCLK UP]

A completed pair also forgets its point now, so a third pinch starts a fresh
click instead of injecting another pair a moment later.

Verification: `tools/probe-doubleclick.ps1` (output above, real Windows window),
`node --test packages/desktop/test/` **23 passed**, `npm run typecheck` clean.
`test/double-click-press.test.mjs` had never actually run (it imported
`electron`), so its harness is fixed too (the `supported` getter cannot be
assigned, and two assertions compared against a point 45 px away that the radius
correctly rejects); it now runs with a stubbed `electron` and 8/8 pass.
Not verified: the live feel on a camera.

## 2026-12-11 — Reachable edges, and dictation through the app the user actually runs

**The cursor could not reach the bottom or the right of the screen.** The mapping
was linear, so a screen edge always sat the same distance from the frame centre
(~0.24 frame widths at `POINTER_GAIN` 0.60) regardless of how the camera was
aimed. Near the bottom-right of a webcam frame the hand runs out of room before
the cursor runs out of screen, which is exactly where the user's arm already is.

Raising the gain again would fix the reach and undo the "too twitchy" fix from
the previous pass. Instead `pointer_position` now adds a cubic edge term
(`POINTER_EDGE_GAIN`, 110 screen-fractions per frame-fraction cubed) on top of
the linear one. A 5% hand move near the centre is unchanged within a couple of
percent of screen, while a ±0.13 sweep - down from ±0.24 - reaches every edge.
The term is independent of the master gain, so trimming sensitivity can no
longer make a corner unreachable.

**Dictation now drives Hex, not Windows voice typing.** The gesture used to tap
Win+H, a toggle: on to start, on again to stop. The user's dictation app (Hex,
`dictation_hotkey` = Ctrl+Space, `shortcut_mode: "hold"`) records while the
chord is *held*, so the desktop now presses Ctrl+Space on `dictation.start` and
releases Space then Ctrl on `dictation.stop`. There is no toggle to wait for,
which is why release is immediate.

The keys are held, so every path that can lose the service has to release them:
the helper now sends the key-up pair when its input closes, and the desktop ends
an active dictation when the gesture service stops or resets. A stuck Ctrl with
the microphone still live is the failure mode that replacing a tap with a hold
introduces, and it is handled at both ends.

### Verification

- `pytest services/gestures/tests`: **252 passed** (new: a ±0.13 sweep reaches
  both horizontal edges, the wider sweep still does, and a 5% centre move stays
  in its old 9-14% band).
- `tools/check-helper.ps1`: parse OK, C# compiles, `DQ`/`U` answer, clean stderr.
- Ran the extracted helper against the real system: `DS` leaves Ctrl down, `DE`
  releases it, helper exits clean with empty stderr.
- End to end against Hex itself: `DS`, 1.6 s, `DE` produced
  `audio_ms=2093` in `%LOCALAPPDATA%/hex/logs/process.log` - the app opened the
  microphone on the chord and stopped recording on release.
- `npm run typecheck` clean; `node --test packages/desktop/test/` **23 passed**
  (with the stubbed `electron`).
- Not verified live: the feel of the new edge curve on a real camera, and the
  dictation gesture end to end through ORBIT (the keys were verified, not the
  cup).

## 2026-12-11 — One cursor speed everywhere, and dictation that needs the mouth

**The cursor was at different sensitivities in different places.** That was the
cubic edge term added in the previous pass: it was there to make the corners
reachable at 0.60, and it did, by steepening the response as the hand moved away
from the centre. A position device cannot work that way - aiming never becomes
muscle memory if the same hand movement means 10% of the screen in the middle and
20% at the edge.

The term is gone. `pointer_position` is linear again, with one master gain, and
`POINTER_GAIN` is **0.68** - "keep a medium sensitivity", between 0.60 (too slow
to reach the edges) and 0.75 (too twitchy to land on a target). A 5% hand move
is 11.9% of the screen from corner to corner, the edge is at a +-0.21 sweep, and
`test_the_cursor_moves_the_same_amount_everywhere` asserts that equal hand steps
at the centre, to the left and to the right produce equal cursor steps.

**Dictation started with the fist on the cheek.** The cup test was a radial
distance from the mouth (0.95 face widths) with no sideways limit at all. A fist
resting on the cheek is the same distance from the mouth (measured 0.93 against
0.80 at the mouth) and the same closed shape - only its sideways offset differs,
at half a face width against 0.3 or less in front of the mouth. That is why the
two were indistinguishable.

`detect_fist` now also requires the fist to be within **0.42 face widths to the
side** of the mouth (`mouth_max_lateral`). A fist slightly beside the mouth still
dictates; one parked on the cheek does nothing at all, and does not grab the
focused window either (it lands in the dead zone before the grab band).

### Verification

- `pytest services/gestures/tests`: **254 passed**. New checks: equal hand steps
  move the cursor equally at three points across the screen (and vertically,
  allowing for the 3.8/3.5 axis ratio), the medium-gain aiming band is 10-15% of
  the screen per 5% hand move, a fist slightly beside the mouth still starts a
  cup, and a fist on the cheek neither dictates nor grabs.
- Not verified live: the feel of 0.68 on a camera, and where the user's own cheek
  and mouth holds measure. The lateral limit is the one number to tune if the
  cup still fires on the cheek or stops firing beside the mouth.

## 2026-12-11 — A fist at the mouth dictates again, and a click stops pushing the cursor

Reported: "the dictation completely does not work ... when I put it next to my
mouth it doesn't work, when I put it next to my cheek it does not work." The
previous entry had just added a 0.42 face-width sideways cap to stop the cheek
hold, so the cheek going quiet was the fix; the mouth going quiet was a
regression. `fist_centre` is the middle of the knuckle line, and a fist brought
to the mouth is held with the knuckles *beside* the lips, not on them, so the
real gesture sat past 0.42 and was refused. The cap is now **0.55**, which still
leaves a cheek rest (measured at ~0.75 in the fixtures) well outside.

The number is no longer a guess. While a closed fist is near the face the
service prints, once a second, `fist near face: distance=… lateral=…
at_mouth=…` (`MOUTH_DIAG_FACE_WIDTHS`, `mouth_offsets`). One log line from a
mouth hold and one from a cheek hold is all it takes to set the cap from real
numbers. `detect_fist` decides on exactly those two values, so what is printed is
what was judged. The desktop now also logs `Dictation started` / `Dictation
stopped` when it holds the push-to-talk chord, so "nothing happened" can be told
apart from "the cup was never recognised".

Reported, the same session: "whenever I double click the cursor moves slightly to
the right ... it's tracking my hand, right?" It is the knuckle midpoint, not a
fingertip. But closing the fingers shifts where the palm reads by 10-15 px, the
click clamp holds the cursor on the press point while the button is down, and the
release then handed the cursor back to the hand - a small step sideways on every
click, and the same step again after an injected double-click, which pins the
cursor on the pair point for the whole pair.

`SystemPointer` now absorbs that difference (`ClickDrift`, `absorbClickDrift`,
`applyClickDrift`): the click point wins, the cursor stays on it, and the offset
is faded out over the next 32 px of hand movement (after an 8 px dead band) or
dropped at the next press - so it can never accumulate into a permanent
sideways bias.

### Verification

- `pytest services/gestures/tests`: **254 passed**. The mouth test now also
  asserts that a fist whose knuckles sit half a face width to the side - the
  natural hold that 0.42 rejected - still starts a cup, while the cheek case
  still dictates nothing and grabs nothing.
- `node test/click-hold.test.mjs`: all assertions passed, including the new
  click-drift cases (11 px absorbed, jitter passed through, offset released after
  a real sweep, NaN and no-point inputs ignored).
- Desktop suite with the electron stub: **23 passed**. `tsc` build: clean.
- Not verified live: the user's own mouth and cheek measurements. The
  `fist near face:` line is what will settle the cap if 0.55 is still wrong, and
  the feel of the click fix needs a camera.

## 2026-12-11 — Dictation without touching, and a carry ring that fits the window

Reported: "for the dictation to work, my hand should literally be touching my
lips ... it can be slightly away, one centimeter away, that's fine."

The new `fist near face:` line answered it in one session. Every hold they tried
came back with distance ≈ lateral, so the sideways cap was the only gate doing
any work:

    0.02 - 0.39   touching the lips            dictation
    0.55 - 0.70   "a centimetre away"          refused by the 0.55 cap
    0.78 - 0.92   resting on the cheek         must stay silent

So `mouth_max_lateral` goes 0.55 -> **0.72**: every hold the user calls "next to
the mouth" now starts a cup, and every hold they call "on the cheek" still does
nothing. Both previous numbers (0.42, 0.55) were guesses; this one is the middle
of a measured gap. Pulling the fist back from the lips swings the knuckle
midpoint sideways, which is why a radial limit never expressed "one centimetre
away" - the distance barely changed, the offset did.

Also reported: "when I drag windows using my right fist, the box does not drop
properly around the window. It's way off."

The ring is placed and sized from the rectangle the helper measures *at the
moment of the grab*, and the grab is also the moment a maximised window is
restored. On this machine every window opens maximised, and a restored window
lays itself out a frame later than `ShowWindow` returns - so the rectangle could
still describe the maximised window while the one on screen was already restored.
The ring was then a box around a size the window no longer had, and the drag
clamp used the same stale width and height.

Two fixes: the helper now waits one frame (`RESTORE_SETTLE_MS`, 45 ms) after
restoring before it measures, and the drag re-measures the window 220 ms after
the grab and re-fits the ring (and the drag geometry) if it settled to a
different rectangle, logging both rectangles when it did. The re-measure is
skipped when the rect already matches, so the ordinary case costs one bounds
query and changes nothing.

### Verification

- `pytest services/gestures/tests`: **254 passed**, including a new fixture for
  the 0.70 hold the log measured, while the cheek fixture (0.75 to the side) is
  still refused.
- `tools/carry-preview.mjs`: overlay `ALIGNED` on the mock window, hold / aim /
  sent states correct.
- Helper re-extracted: `parse: OK`, `READY`, `DQ` and `U` answered, stderr clean.
- Desktop suite with the electron stub: **23 passed**. Main `tsc`: clean.
- Not verified live: the ring on a real maximised window (the mock is a plain
  window), and the new dictation cap against the user's actual holds.

## 2026-12-27 — Phantom hands on the face, pinch clicks read as drags

### Changed

| Fault | Before | After |
|---|---|---|
| A tiny "hand" on the face competed with the real one | every detection used | `hand_plausibility` (geometry.py) drops it right after capture (serve.py), before anything reads the frame |
| `balled_fist` accepted a collapsed detection | curls 0.00 could read as a fist | gated on plausibility |
| Pinch read as a drag | 12 px (48 px for the first 150 ms) | hand presses: 56 px of hand travel, held 70 ms (`judgeHandDrag`) |
| Drift absorbed from the previous click counted towards the next drag | yes | travel measured from the hand's own position at press |
| Hand press on the taskbar could drag | yes, despite the documented intent | never |
| Peace sign refused as edge-on | palm >= 0.35 | palm >= 0.20; per-hand sign unchanged |
| `hands=0` while dictating | ended after 400 ms | ended after 800 ms |
| Missing dictation package | `pip install ...` | names the running interpreter; launcher prefers a Python that has it |
| Swipe log | "reached 0.04 of 0.17" mixed a fraction with a distance | both in frame widths |

iPad/touch presses keep the 12 px threshold.

### Plausibility limits

Core-landmark span (y scaled by frame height/width) over face width: at least
0.35 anywhere, 0.52 when centred within 1.0 face widths of the mouth; 0.045 of
the frame with no face. The phantom traced from the screenshot is about 0.46.
These are estimates from one screenshot, not from recorded landmarks. If a real
hand is ignored, the `ignored implausible hand` line gives the ratio.

### Verification (Linux, synthetic hands, no camera)

| Check | Before | After |
|---|---|---|
| `pytest services/gestures/tests` | 281 passed | 291 passed |
| `python tests/test_gesture.py` | | 530 passed |
| Desktop tests (electron stub) | 42 passed | 48 passed |
| `npm run typecheck` | clean | clean |
| `probe_all_latency.py` | PASS | PASS, identical figures |

One check changed: "losing tracking stops dictation" now simulates 1 s of loss
instead of 600 ms, because of the longer dropout allowance.

### Not done / open

- Nothing was run on Windows or on a real camera.
- Peace readings below +0.20, and positive readings on a *Left* hand (that is
  towards the back of the hand by the calibrated sign), are still refused.
- Left swipe logic is unchanged; a regression test covers a one-frame dropout.
- onnxruntime (needed by faster-whisper) listed no Python 3.15 wheel on PyPI.
- Camera frame rate and stalls were not touched.

## 2026-12-30 — 17 FPS stall, dictation needing touch, large preview

### Changed

| Fault | Cause | Change |
|---|---|---|
| Camera falls from 30 to 16.5 fps after the first minute; dragging turns sluggish | The device itself slows down (`camera=16.5`, inference is not the limit). Most likely auto exposure stretching the shutter | `exposure.py`: below 24 fps for 3 s, set manual exposure -5 (then -6); undone if the rate does not recover or the picture gets too dark. Every open starts on auto. `ORBIT_CAMERA_EXPOSURE=auto` disables it |
| Dictation only worked with the fist touching the face | The depth gate compared hand z (wrist-relative) with face z (head-relative) | Depth gate removed. Image-plane zone: 0.86 face widths to the side, 0.65 above, 1.45 below the mouth |
| Preview larger than needed | Half the page width | Column capped at 340 px; canvas redraws only on a new status |

### Behaviour changes to know

* A fist resting on the chin, or close beside the mouth, now dictates. One camera
  cannot separate it from a fist held in front.
* A right-fist grab has to start outside the dictation zone (chest height is fine).
* A pinch inside the zone still clicks; only a tight fist or a hand at the lips overrides it.
* If the service is force-killed while exposure is manual, the camera may stay
  that way for other apps until it is replugged or the PC restarts.

### Not verified

* Nothing was run on Windows or with a real camera. The exposure cause is
  inferred from the log. Look for `camera exposure ->` lines in `orbit.log`.

## 2026-12-30 — Pinch latency, stray dictation, shorter peace hold

### Changed

| Fault | Cause | Change |
|---|---|---|
| A pinch had to be held for ~half a second before it clicked | The press settle was cleared by a *single* frame above the 0.50 gate, and the live distance hovers right there. At the 17 fps this camera delivers (59 ms a frame), a hand flickering across the gate took 531 ms to press | `machine.py`: `pinch_blink_ms = 100`. A pinch that has not pressed yet rides out an opening shorter than that, the same way a held press already rides out `pinch_release_ms`. Measured: 531 ms -> 118 ms (`tests/pinch_latency_probe.py`) |
| Dictation started while clicking near the face | `at_lips` let the mouth band claim a *pinching* hand. A pinch holds the thumb to a straight index (curl 0.00-0.30 live), a cup folds the index into the palm (0.71-0.94); that difference was ignored | `geometry.py`: `CUP_INDEX_CURL = 0.40`, a pinching hand whose index is straight is no longer `at_mouth`. A closed fist at the lips still dictates |
| The peace-sign toggle was too slow to reach | 3 s hold on a pose that must be held unnaturally still | `serve.py`: `PEACE_HOLD_MS` 3000 -> 1200. `PEACE_GRACE_MS` still rides out a dropped frame and the pose test still refuses an open hand or fist |

### Tests

* 217 pass (`node_modules` was missing here; `npm install-scripts approve` plus a manual unzip of the cached Electron zip into `node_modules/electron/dist` was needed on Node 26).
* New: `test_a_blinking_pinch_still_presses_promptly`, `test_a_pointing_pinch_at_the_lips_is_a_click_not_dictation`, and the probe `tests/pinch_latency_probe.py`.
* `tests/probe_all_latency.py` has a pre-existing FAIL: `window switcher, hand opens 264 ms` (budget 250 ms).

### Not verified

* The dictation fix was checked against the live log's shapes and the test suite, not against a real hand in front of the camera.

## 2027-01-01 — Dictation redesign, one second device, celestial handoff, Guide tab

### Dictation gesture

| Fault | Cause | Change |
|---|---|---|
| Needed the head square to the camera, hand, mouth and lens in one line | A flat 2D box around the mouth | `orbit_gestures/dictation_zone.py`: the face's 3D axes give "in front of the lips"; the fist is a camera ray that must cross an 18 cm corridor running forward from the mouth, at a distance that agrees with the hand's solved depth |
| A fist on either cheek triggered it | 0.86 face widths to the side, no depth test | Entry limit 6 cm sideways, 5 above, 7 below (10/9/11 to hold) |
| No notion of attention | | Head yaw plus iris position must be on the camera (±20°, 500 ms blink memory). Head may be turned up to 55°. Needed to start, not to continue |
| Restarted again and again after one gesture | Nothing latched a finished session | `DictationLatch`: re-arms only after the hand is gone, open or clearly away for 500 ms; a hidden face does not count |

`ORBIT_DICTATION_EYE_CONTACT=0` turns the eye test off. The second device runs the
same maths (`receiver/src/lib/mouth-zone.ts`), checked against Python on 240 scenes.
Found on the way: the new path needed `Phase` imported into `serve.py`.

### Dictation animation

"Eclipse" (`receiver/src/lib/eclipse.ts`) replaces the ribbons and the orb: dark
moon, voice-driven corona, starlight spiralling in, a turning ring while
transcribing, a diamond-ring flash into a line of light when text lands. The
laptop's `eclipse.js` is generated: `npm run build:eclipse`.

### Second device

- `MAX_RECEIVERS` 2 → 1. A live device refuses newcomers (`session-full`); a
  dropped one's reserved slot gives way to a freshly paired device.
- A second laptop is now given the HTTPS address. On plain HTTP the browser blocks
  the camera, so gaze handoff and window drop could not work there.
- Arbitration compares head yaw from both cameras (8° advantage, ties keep the
  owner). Needs no saved gaze anchors; with anchors the laptop router leads as before.
- Dwell: laptop 320 → 200 ms, second device 120 → 90 ms; face read every 90 ms
  (was 150); gaze repeated every 300 ms (was 800).

### Window transfer

- An open hand now completes the transfer even if the second camera never saw the
  closed fist, provided the laptop has let go and you are looking at that screen.
- If the laptop itself sees the hand open while both cameras agree, it sends at once.
- Departure: liquid pool, stardust vortex, comet (`carry-indicator.ts`).
  Arrival: liquid nebula filling the window's shape (`receiver/components/Arrival.tsx`).

### Guide tab

New **Features & Gestures** page with an illustration for all 12 gestures.

### Verification (Linux sandbox; synthetic hands and faces)

| Check | Before | After |
|---|---|---|
| `pytest services/gestures/tests` | 307 | 357 |
| `tests/test_gesture.py` | 535 | 535 |
| Desktop tests | 61 | 70 |
| Server tests | pass | 30/30 |
| `npm run test:receiver` | none | 2 (240 scenes) |
| `npm run typecheck`, `npm run build` | clean | clean |

### Not done / open

- **Not tried on a real camera, Windows, or two physical devices.** The zone
  limits, eye-contact angle and assumed 64° webcam field of view come from
  geometry, not from recordings.
- The log line `fist near face:` still prints the old 2D numbers plus the new reason.
- The Electron overlays (Eclipse, departure) have not been seen on a desktop.

### Handoff package

Checked the Eclipse overlay in a headless browser: corona flares were clipped at
the window's top and bottom, now shortened vertically. Guide corrected: the peace
sign works with either hand. Gaze yaw comparison is inactive when saved gaze
anchors exist (`gaze_calibration.json` in the ORBIT state folder); delete that file
to use it.
