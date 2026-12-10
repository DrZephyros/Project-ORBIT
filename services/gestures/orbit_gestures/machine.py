"""Gesture state machine.

The outline is explicit that a gesture must not fire on a single lucky frame:
each recognition needs a hold duration, smoothing, a cooldown, and defined
behaviour when tracking is lost. This module owns that policy and knows nothing
about cameras or MediaPipe, so it can be tested deterministically.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum

# How long a freshly armed wheel must wait before its first notch.
#
# Arming is decided by travel, and the travel that arms the wheel is usually the
# hand being raised into position. One frame is enough to tell a sweep still in
# progress from a hand that has arrived and stopped, and it is short enough that
# no real sweep loses a notch.
SCROLL_CONFIRM_MS = 40


class Phase(str, Enum):
    """Mirrors the diagram in section 5 of the plan, reduced to what we use."""

    INACTIVE = "inactive"
    ARMED = "armed"
    APPROACHING = "approaching"
    LISTENING = "listening"
    COOLDOWN = "cooldown"


# Windows' WHEEL_DELTA: one mouse-wheel detent, three lines in most applications.
# The message carries a signed multiple of it, and modern applications scroll
# proportionally for values below it - which is how a trackpad produces smooth
# scrolling, and what this service now does too.
WHEEL_UNITS = 120


@dataclass
class GestureConfig:
    # How long a hand must be cupped near the mouth before dictation starts.
    hold_ms: int = 600
    # How long a fist must be held in front before the window is grabbed.
    #
    # 650 → 500 ms. The 650 was set when the fist gate itself was unreliable, and
    # the two together made a grab feel like it "sometimes" worked. The gate now
    # has hysteresis of its own (`GRAB_HOLD_CURL`), so the hold can be shorter
    # without a resting hand grabbing: that hand is refused by the curl gate, not
    # by the clock.
    grab_hold_ms: int = 500
    # How long after releasing before the gesture can fire again.
    cooldown_ms: int = 1500
    # Dropping a grabbed window and raising the fist again is one continuous
    # kind of interaction, not a fresh command, so it does not deserve the full
    # 1.5 s silence. The 450 ms hold is what stops an accidental re-grab.
    grab_cooldown_ms: int = 400
    # If tracking is lost mid-hold, how long we wait before resetting.
    lost_tracking_grace_ms: int = 400
    # How long a fist may drop out of the front band before the grab is let go.
    #
    # MediaPipe flickers `in_front` by a frame or two at the edge of the band.
    # Releasing on the first miss meant `window.grab` and `window.release` went
    # out in the same millisecond, so the window never moved at all. A held fist
    # survives this long; a lowered hand is still released promptly.
    grab_release_grace_ms: int = 300
    # Frames below this are treated as "no hand" even if a point was returned.
    min_confidence: float = 0.5
    # A pinch must persist this long before it counts as a click, so a finger
    # passing over the thumb does not click. Kept to a single frame: any longer
    # and a deliberate press feels like it is waiting for permission.
    pinch_settle_ms: int = 30
    # Speed (screen widths per second) a hand must reach for a release to be
    # treated as a throw rather than simply opening.
    throw_min_speed: float = 0.9
    # Vertical hand travel (screen fractions) per wheel notch while the
    # three-finger scroll is held. Raised from 0.06 to 0.10 on request: the page
    # moved too far for the amount of hand travel, so a small drift sent several
    # notches. Bigger number = less sensitive = more hand travel per notch.
    scroll_step: float = 0.10
    # A closed hand is a wheel only once it has *moved*. The three-finger scroll
    # and a real fist are nearly identical shapes on a live hand (both curl the
    # ring and pinky to about 0.6), so pose alone sent every grab into the wheel.
    # A fist held up to grab stays still, while a scroll is a deliberate sweep:
    # this much travel, inside `scroll_arm_ms`, turns the pose into a wheel.
    # Kept at 0.05: real sweep tests travel as little as 0.04 per gesture, and
    # raising it simply refused to recognise an ordinary scroll at all.
    scroll_arm_distance: float = 0.05
    scroll_arm_ms: int = 400
    # Cap one frame's burst. A tracking jump should not spin the page.
    scroll_max_notches_per_frame: int = 3
    # The wheel is sent in Windows units, not whole notches.
    #
    # Reported: "I tried scrolling on instagram website it wasn't smooth at all."
    # The wheel was accumulated to a whole 120-unit detent and sent as one event,
    # so the page moved in steps of about 100 px - Chrome's default three lines -
    # and at 30 fps a sweep arrived as a stream of those steps. Nothing between two
    # detents was ever sent, so the page could not move by less than a detent
    # however slowly the hand travelled.
    #
    # Windows itself only defines WHEEL_DELTA = 120 as one detent, but the message
    # carries a signed delta and every modern application - Chrome and therefore
    # every website including Instagram - scales the scroll by `delta / 120`.
    # Sending the fractional remainder instead of rounding it up to a detent turns
    # the wheel into what a trackpad sends: many small deltas, one per frame.
    scroll_send_units: bool = True
    # A single frame of phantom travel. Measured as speed, not distance: at the
    # 5-10 fps this laptop drops to under load, a normal hand sweep moves far
    # more than a fixed per-frame distance, and a per-frame cap silently threw
    # those sweeps away. That is why scrolling arrived about once a second.
    # Raised from 3.5 to 6.0 when the wheel was made less sensitive: reaching a
    # notch now takes more travel, so an ordinary deliberate sweep is faster, and
    # a 3.5 limit was discarding exactly the sweeps the user meant.
    scroll_max_speed: float = 6.0
    # A single frame where the pose flickers must not throw away the scroll
    # progress: the accumulator only reaches a notch after several frames of
    # travel, and resetting on every dropout meant a real sweep scrolled nothing.
    scroll_grace_ms: int = 150
    # Left-hand fist held out: horizontal travel (screen widths) per virtual
    # desktop, and a cooldown so one sweep cannot fly through the whole row.
    #
    # Sideways travel per desktop switch, while the fist is held and moving. This
    # is the trackpad's slide: keep moving and you keep switching.
    #
    # Reported: "the range is too slow, so even a slight movement of my fist
    # changes the desktop, so I'm not able to keep it on the desktop I want."
    # 0.12 of the frame was small enough that ordinary hand drift while holding a
    # fist committed a desktop on its own - and because every commit also moves
    # the anchor, the drift kept landing on the next one.
    #
    # Raised to 0.22, which overshot the other way: a comfortable fist held out
    # in front of the body only travels about 0.15 of the frame sideways, so the
    # HUD's fill bar almost never reached the end and the gesture felt like it
    # sometimes worked. 0.17 is reachable in one deliberate sweep and still far
    # above the drift that 0.12 admitted - reported again as "desktop switching is
    # not confident".
    desktop_step: float = 0.17
    # Long enough that the tail of one commit cannot be read as the start of the
    # next by landmark jitter, short enough that a continuous sweep flows from one
    # desktop to the next.
    desktop_cooldown_ms: int = 260
    # Ceiling on how fast the left hand can physically travel, in frame widths
    # per second. A deliberate sweep covers one to three; a landmark glitch moves
    # a third of the frame inside one 33 ms frame, which is ten. Set well above a
    # fast flick (0.22 of a frame in a frame is 6.6) so only the impossible is
    # rejected - the fist gate in `fist_pose` is the real defence.
    desk_max_speed: float = 8.0
    # Longest gap between closed-hand frames that the check above will trust. A
    # camera hiccup must not turn into permission for an arbitrarily large jump.
    desk_max_jump_ms: int = 150
    # How long an *open* left hand must stay open before the swipe is considered
    # released. A fist flickers - the service saw one for 108 ms and then not -
    # and throwing the anchor away on the first open frame meant the travel never
    # reached a whole step, so the desktop never moved.
    #
    # Deliberately shorter than the service's `LEFT_CLOSED_HOLD_MS` (320 ms). The
    # service absorbs a flickering pose by keeping the fist reported; by the time
    # the machine sees an open hand at all, the raw hand has been open for at
    # least that hold, so a short grace here cannot mistake a flicker for a
    # release. It must stay short, though: a genuinely new fist formed elsewhere
    # has to re-anchor, or the distance from the old fist is banked as travel and
    # one raised hand jumps three desktops.
    #
    # Kept short on purpose. The service already bridges a flickering *pose* for
    # `LEFT_CLOSED_HOLD_MS` (350 ms) before it reports an open hand at all, so an
    # open frame reaching this machine means the hand really has been open for a
    # while. A long grace here would instead blur "released, then formed a new
    # fist elsewhere" into one gesture and fire a switch from the jump between
    # them.
    desk_release_grace_ms: int = 150
    # Left hand, three-finger pinch: hold to open the window switcher and slide
    # sideways to move through it, exactly like Alt+Tab held down.
    #
    # 0.11 → 0.16 after "switching windows is very buggy, especially when multiple
    # windows are open". At 0.11 a step was a tenth of the frame - about the
    # amount a hand wanders while it holds a pinch - so the highlight walked two
    # or three windows on its own. With three windows that wraps round and looks
    # fine; with ten it lands somewhere random, which is exactly how it was
    # reported. 0.16 still walks several windows in one deliberate slide.
    switch_step: float = 0.16
    # The step between *rows*, which is deliberately smaller than the sideways
    # one. From the user, with five windows open and the shell drawing them as two
    # rows: "it only moved across the first row left and right, it did not move up
    # and down". The grid is short - two rows, three columns - so a row is a small
    # reach of the hand, and asking for a full sideways step vertically meant the
    # hand had to travel further down than the whole gesture felt like it should.
    switch_step_vertical: float = 0.13
    # How much further the hand has to travel on the *other* axis before the
    # switcher changes which way it is stepping.
    #
    # Both axes are live now, and a hand moving down almost always drifts a little
    # sideways - the palm rotates as the arm drops. Choosing the axis per frame by
    # "whichever travel is larger" meant a downward move with a bit of drift was
    # read as sideways, so the highlight walked along the row instead of down it,
    # which is exactly the report above. Once an axis is stepping it keeps the
    # frame until the other one clearly dominates; the travel on the unused axis
    # is banked, so nothing is lost by waiting.
    switch_axis_lock: float = 1.75
    # Minimum gap between steps. Every step is a Tab keystroke for the shell's
    # own Alt+Tab, and the shell coalesces taps that arrive faster than this -
    # so a fast slide sent six Tabs and moved two windows. Holding the step back
    # keeps the highlight exactly where the hand put it; the travel is not lost,
    # it is only delayed.
    switch_step_ms: int = 90
    # Travel in a single frame, as a multiple of `switch_step`, beyond which the
    # frame is a re-segmentation rather than the hand. Four steps' worth of
    # travel inside 33 ms is not a hand movement, and banking it stepped through
    # half the switcher in one bad frame.
    switch_max_jumps: float = 2.5
    # How long the switcher survives losing the pinched hand. A hand that is
    # *visible* but no longer pinched is a deliberate release, so it commits
    # quickly. A hand that has dropped out of the frame is usually the detector,
    # not the user, so that is given much longer: the left hand vanishes for
    # 300-400 ms at a time on real hardware, and closing on that released Alt
    # while the user was still holding the pinch.
    # 350 → 250 ms: a visible hand that opens is a deliberate commit, and the
    # highlighted window should activate without a perceptible lag.
    #
    # Reported again: the switcher still closed after two windows. The live log
    # showed the pinch latch dropping for a single missing frame mid-slide, so a
    # 120 ms visible grace was shorter than the noise. The latch now holds a
    # missing hand for 450 ms and this adds another 260 ms before committing:
    # enough to survive the slide, still well under half a second on a real open.
    switch_release_ms: int = 260
    # How many consecutive pinched frames open the switcher. The pinch latch has
    # already smoothed the pose by this point, so two is enough evidence.
    #
    # Kept as a frame count deliberately: at the 10 Hz this service runs at, a
    # 33 ms threshold would still need two frames, so expressing it in ms only
    # made the gate slower at 60 Hz without helping at 10 Hz.
    switch_confirm_frames: int = 2
    switch_missing_ms: int = 800
    # After the window switcher commits, ignore the desktop swipe for this long.
    #
    # Letting go of a three-finger pinch closes the hand, and the tracker reports
    # that closing hand as a *fist* for a few frames. Without this settle the
    # release of the switcher also looked like the start of a desktop swipe - the
    # hand had been deliberately slid sideways to move through windows, so the
    # travel was already most of a step and a desktop moved underneath the
    # switcher. The desktop pause during the pinch resets that travel; this keeps
    # it reset across the release.
    switch_settle_ms: int = 400



@dataclass
class GestureEvent:
    """One state transition worth reporting to the UI."""

    kind: str
    phase: Phase
    message: str
    at_ms: int
    detail: dict[str, object] = field(default_factory=dict)


class MouthGestureMachine:
    """Detects "hand held near mouth" and emits start/stop style events.

    Safe behaviour on lost tracking: if the hand or face disappears while the
    user is holding, we do not fire. We reset after a short grace period so a
    single dropped frame does not cancel a deliberate hold.
    """

    def __init__(self, config: GestureConfig | None = None) -> None:
        self.config = config or GestureConfig()
        self.phase = Phase.INACTIVE
        self.armed = False
        self._mouth_since: int | None = None
        self._front_since: int | None = None
        self._grab_phase: int | None = None
        self._lost_since: int | None = None
        # When the hand first stopped making the gesture while a hold was open.
        # The release waits `grab_release_grace_ms` so a flickered frame cannot
        # cancel a deliberate fist.
        self._release_since: int | None = None
        self._cooldown_until = 0
        self._last_active = False
        self.fired_count = 0
        self.grab_count = 0
        # Pointer / pinch state. Kept here so hysteresis survives between frames.
        self.pinching = False
        self._pinch_since: int | None = None
        # True while the left mouse button we opened for this pinch is still
        # down. The click is press-on-settle / release-on-open, not a one-shot
        # click: a held pinch must drag and select exactly like a held mouse.
        self._pressed = False
        self._pressed_at: tuple[float, float] | None = None
        self._last_pointer: tuple[float, float] | None = None
        self.click_count = 0
        self.throw_count = 0
        self.pointer: tuple[float, float] | None = None
        # Three-finger scroll. Kept across frames so one continuous hand sweep
        # is a smooth stream of notches, not one notch per pinch.
        self.scrolling = False
        self._scroll_last_y: float | None = None
        self._scroll_last_ms: int | None = None
        self._scroll_accum = 0.0
        self._scroll_grace_until = 0
        self.scroll_count = 0
        # A closed hand is only a wheel once it has moved deliberately; see
        # `_arm_scroll`. Until then it stays a fist, so it can grab the window.
        self._scroll_armed = False
        self._scroll_pose_since: int | None = None
        self._scroll_anchor_y: float | None = None
        # When travel first exceeded the arming distance. Used to require the
        # movement to be sustained, so a fist settling into place does not arm
        # the wheel.
        self._scroll_move_ms: int | None = None
        # Since when an *armed* wheel has been sitting still. A fist settles into
        # position and then holds; a wheel keeps sweeping. This is what hands the
        # pose back to the grab path.
        self._scroll_still_since: int | None = None
        # When the wheel last armed. A wheel that has only just armed has not
        # been confirmed as a sweep yet, so it must not turn the page.
        self._scroll_armed_ms: int | None = None
        # Left-hand fist: horizontal travel switches virtual desktops.
        self.desktop_count = 0
        self._desk_anchor_x: float | None = None
        self._desk_cooldown_until = 0
        # Partial travel toward the next desktop, as a fraction of one step
        # (-1..1). Negative is left, positive right. Published so the UI can show
        # the slide in progress rather than a bare switch.
        self._desk_progress = 0.0
        # When the left hand was last seen *open*. A fist is not perfectly stable
        # frame to frame; see `desk_release_grace_ms`.
        self._desk_open_since: int | None = None
        # Where the left hand was on the previous frame, so a hand that flickered
        # open and came back *somewhere else* can be told apart from one that
        # never left.
        self._desk_last_x: float | None = None
        # When that last position was sampled, so a jump can be checked against
        # how long the hand had to make it.
        self._desk_last_ms: int | None = None
        # Left-hand three-finger pinch: the window switcher (Alt+Tab) is open and
        # following the hand's sideways travel.
        self._switch_open = False
        self._switch_anchor_x: float | None = None
        # Vertical anchor as well: with five or more windows the shell draws the
        # switcher as a grid, and a sideways-only gesture cannot reach the second
        # row. See `_update_window_switch`.
        self._switch_anchor_y: float | None = None
        # Which way the switcher is stepping. Locked for the gesture: see
        # `switch_axis_lock`.
        self._switch_axis: str | None = None
        # Previous pinched pointer position, so a *turn* can be judged from how
        # the hand is moving now rather than from travel banked over the gesture.
        self._switch_last: tuple[float, float] | None = None
        self._switch_frames = 0
        # How many windows the shell's Alt+Tab grid is showing. Supplied by the
        # desktop when the switcher opens; 0 means "unknown, use base steps".
        self._window_count = 0
        # When the last `window.cycle.step` was emitted; see `switch_step_ms`.
        self._switch_step_at = 0
        # When the pinched hand was last missing from a frame; see
        # `switch_release_ms`.
        self._switch_lost_ms: int | None = None
        # The grace in force for the current loss. Chosen when the loss began and
        # only shortened by a *visible* release, so a dropout that ends in a
        # visible-but-unpinched frame starts its short countdown from that frame
        # instead of inheriting the long missing-hand one.
        self._switch_lost_grace: int | None = None
        # Set when the switcher closes, so the closing hand cannot also slide the
        # desktop. See `switch_settle_ms`.
        self._switch_settle_until = 0
        # No "one switch per cup" state: the fist switches for as long as it keeps
        # moving, and the direction comes from the movement itself.

    @property
    def scroll_armed(self) -> bool:
        """Whether the current closed hand is a wheel rather than a fist."""
        return self._scroll_armed

    # -- per-frame update --------------------------------------------------
    def update(
        self,
        now_ms: int,
        at_mouth: bool,
        in_front: bool,
        hand_visible: bool,
        face_visible: bool,
        distance: float,
        confidence: float = 1.0,
        curl: float = 0.0,
        pointer: tuple[float, float] | None = None,
        pinching: bool = False,
        scrolling: bool = False,
        scroll_pointer: tuple[float, float] | None = None,
        left_fist: bool = False,
        left_pointer: tuple[float, float] | None = None,
        left_three_pinch: bool = False,
        left_visible: bool = False,
    ) -> list[GestureEvent]:
        """Feed one frame. Returns any events produced by this frame.

        Two gestures share this machine because they cannot be active at the
        same time: a hand is either cupped at the mouth or held out in front.
        `at_mouth` and `in_front` are mutually exclusive by construction in
        geometry.detect_fist, which leaves a deliberate dead zone between them.
        """

        if not self.armed:
            # Not armed: the machine stays inert, but we still report the phase
            # so the UI can show why nothing happens.
            self.phase = Phase.INACTIVE
            self._last_active = False
            self._end_scroll()
            return []

        events: list[GestureEvent] = []

        # While a window is physically grabbed, the fist owns the hand: a balled
        # hand's thumb rests beside the index and every so often reads as a
        # pinch. Feeding that to the pointer path clicked and cleared the grab
        # mid-drag, and the next fist re-based the window, which is exactly why
        # dragging was glitchy and only worked once.
        grab_held = self._grab_phase is not None

        # Decide whether the closed hand is a wheel or a fist before the pointer
        # and grab paths look at it. Set still, it is a fist: the grab must win.
        #
        # `in_front` is passed in because *where the hand is* is the one thing
        # that reliably tells a grab from a wheel. A cupped fist held out in the
        # front band is the grab gesture; scrolling is done with the hand near
        # the chest, sweeping. Without this the travel of raising the fist into
        # the band armed the wheel, the grab branch was skipped, and the status
        # bar read "Scroll" while the user was trying to pick up a window.
        scroll_pose = bool(scrolling) and not grab_held
        self._arm_scroll(scroll_pose, scroll_pointer or pointer, now_ms)

        # Pointer and pinch run regardless of face visibility: aiming at the
        # screen does not require the face to be fully in frame.
        events.extend(
            self._update_pointer(
                now_ms,
                pointer,
                pinching and not grab_held,
                scrolling and not grab_held,
                hand_visible,
                confidence,
                scroll_pointer=scroll_pointer,
            )
        )

        # A left-hand fist held out switches virtual desktops, the way a
        # four-finger trackpad swipe does. It runs *before* the tracking gate and
        # independently of it on purpose: `tracking_ok` requires the right hand,
        # so folding this in behind that gate meant a right hand out of frame
        # reset the swipe anchor every frame. The desktop swipe then only worked
        # while the right hand happened to be visible, which is exactly the
        # reported failure. The two hands are independent gestures.
        # The reset must run even when the left hand has left the frame. Lowering
        # the hand *is* the release half of the gesture, and skipping the call
        # when `left_pointer` is None meant the cup never re-armed — which is why
        # the switch only worked about half the time.
        # The window switcher borrows the same hand but a different pose (three
        # fingers pinched, not a fist), and it wins when both are somehow true.
        if left_pointer is not None:
            events.extend(
                self._update_window_switch(
                    left_three_pinch, left_pointer, now_ms, visible=True
                )
            )
        elif self._switch_open or self._switch_frames:
            # Also run when the two-frame open confirmation is pending, not just
            # when the switcher is already open: otherwise a hand that vanishes
            # between those two frames is never reported as a loss, the count is
            # kept forever, and a single pinched frame much later opens the
            # switcher on its own.
            events.extend(
                self._update_window_switch(
                    False, (0.0, 0.0), now_ms, visible=left_visible
                )
            )

        if left_pointer is not None:
            # The three-finger pinch owns the hand while it is pinched. The
            # service already reports the fist pose as false in that state, but
            # suppressing it here as well means a hand that is *both* read as a
            # fist and as a pinch can never slide desktops underneath the
            # switcher - whatever the camera saw that frame.
            #
            # The travel is reset while the pinch holds (and for a moment after
            # it), because the sideways slide that moves through windows is the
            # same movement the desktop swipe measures. Resetting only on the
            # pinch *frame* still let the frame after the release - a closing hand
            # that reads as a fist - inherit that travel and move a desktop as
            # the switcher committed.
            if left_three_pinch or now_ms < self._switch_settle_until:
                self._reset_desk_travel()
            events.extend(
                self._update_desktop_switch(
                    left_fist
                    and not left_three_pinch
                    and now_ms >= self._switch_settle_until,
                    left_pointer,
                    now_ms,
                )
            )
        elif self._desk_anchor_x is not None:
            if now_ms < self._switch_settle_until:
                self._reset_desk_travel()
            events.extend(self._update_desktop_switch(False, (0.0, 0.0), now_ms))

        # A held window needs the hand, not the face.
        #
        # Sweeping a window across the screen passes the hand in front of the
        # face, and the face landmarker can lose it for longer than the 400 ms
        # tracking grace. That emitted `gesture.reset`, which the desktop obeys
        # by ending the physical drag - so the window stopped following and had
        # to be picked up again. The grab is a hand-only gesture: the face only
        # told us where the mouth was, and nothing about it changes once the
        # window is already being carried.
        # The left-hand gestures are independent of the right-hand pointer. When
        # only the left hand is doing something, the laptop camera commonly has
        # no right hand in frame; treating that as lost tracking emitted
        # `gesture.reset`, and ipc closed the shell's Alt+Tab underneath a
        # switcher the user was still holding. Live log:
        #
        #   left three-finger pinch on ... window.cycle.start
        #   left three-finger pinch off (hand=None hand lost)
        #   ipc: Window switcher closed. {"reason":"gesture reset"}
        #
        # A left gesture in progress therefore keeps tracking alive by itself,
        # and a reset is not allowed to cancel it; its own release/missing-hand
        # grace closes it.
        left_owned = self._switch_open or self._desk_anchor_x is not None
        tracking_ok = (
            (hand_visible or left_owned)
            and (face_visible or self._grab_phase is not None or left_owned)
            and (confidence >= self.config.min_confidence or left_owned)
        )

        if not tracking_ok:
            # Lost tracking. Hold the previous decision briefly, then reset.
            if self._lost_since is None:
                self._lost_since = now_ms
                events.append(
                    GestureEvent(
                        "tracking.lost",
                        self.phase,
                        "Lost tracking — holding." if self._active_hold() else "No hand in view.",
                        now_ms,
                    )
                )
            elif now_ms - self._lost_since > self.config.lost_tracking_grace_ms:
                if left_owned:
                    # The switcher or desktop slide owns the frame; its own
                    # missing-hand timer decides when to finish.
                    return events
                if self._active_hold() or self.phase is Phase.APPROACHING:
                    events.append(
                        GestureEvent("gesture.reset", self.phase, "Tracking lost — gesture cancelled.", now_ms)
                    )
                self._clear_holds()
                self._end_scroll()
                self.phase = Phase.ARMED if self.armed else Phase.INACTIVE
                self._last_active = False
            return events

        self._lost_since = None

        if now_ms < self._cooldown_until:
            self.phase = Phase.COOLDOWN
            return events

        if self._grab_phase is not None:
            # The grab is already held. Keep it until the fist is genuinely gone
            # for the grace window, and let a flicker through without turning it
            # into a click or a scroll. `in_front` goes false on frames where the
            # fist is momentarily read as a pinch, so the grace is what makes the
            # drag continuous.
            if in_front:
                self._release_since = None
                events.extend(self._update_grab(now_ms, distance, curl))
            else:
                events.extend(self._release_after_grace(now_ms))
            return events

        if pinching or self._scroll_armed:
            # A pinch or an armed wheel outranks a grab.
            #
            # Touching thumb to index curls the fingers, so a pinching hand reads
            # as a *fist* to finger_curl — a relaxed open hand already scores
            # about 0.72 against a 0.55 threshold. Dispatching on `in_front`
            # first therefore sent every pinch into `_update_grab` and returned,
            # so `pointer.press` was never emitted and a pinch could never click.
            #
            # While a pointer gesture owns the frame the click/scroll path owns
            # it: the pointer is tracked and the button goes down (or the wheel
            # turns). The grab cannot start, because the user is pointing or
            # scrolling, not picking anything up.
            #
            # The *armed* flag, not the raw pose, is what counts here. Pose alone
            # cannot tell a scroll from a fist on a real hand, and using it sent
            # every deliberate grab into the wheel; a hand held still is a fist.
            self._clear_holds()
            self._release_since = None
            if self.phase is not Phase.COOLDOWN:
                self.phase = Phase.ARMED
            return events

        if in_front:
            # Grabbing takes priority over the mouth band: an outstretched fist is
            # unambiguous, and the mouth band is far away, so the two never both
            # apply.
            self._release_since = None
            events.extend(self._update_grab(now_ms, distance, curl))
            return events

        if at_mouth:
            # An active grab owns the hand.
            #
            # Reported: "Grabbing a window and moving it around doesn't function
            # reliably either." A fist held in front sits close to the mouth band
            # in projected space, so as the hand moved while dragging, single
            # frames landed inside the band. `_update_dictation` clears
            # `_front_since`, which ended the grab mid-drag - the window stopped
            # following the hand and the next frame had to start a fresh hold.
            #
            # Once a window is physically held, the grab keeps the hand until the
            # user actually opens it. Dictation cannot start from a hand that is
            # already dragging something.
            if self._grab_phase is not None:
                self._release_since = None
                return events
            self._release_since = None
            events.extend(self._update_dictation(now_ms, distance, curl))
            return events

        # Neither gesture this frame. Keep the hold through a short flicker, then
        # release it for real.
        events.extend(self._release_after_grace(now_ms))
        if self.phase not in (Phase.ARMED, Phase.COOLDOWN):
            self.phase = Phase.ARMED
        return events

    def _release_after_grace(self, now_ms: int) -> list[GestureEvent]:
        """Release a fist grab only after the gesture has been missing briefly.

        A single frame of MediaPipe noise used to end a grab instantly, and
        restart a 450 ms fist hold from zero. The mouth cup keeps its immediate
        release: dictation is a different interaction and never grabbed anything.
        """
        if self._mouth_since is not None:
            self._release_since = None
            return self._release(now_ms)
        if self._front_since is None:
            self._release_since = None
            return []
        if self._release_since is None:
            self._release_since = now_ms
            return []
        if now_ms - self._release_since < self.config.grab_release_grace_ms:
            return []
        self._release_since = None
        return self._release(now_ms)

    # -- pointer and pinch -------------------------------------------------
    def _update_pointer(
        self,
        now_ms: int,
        pointer: tuple[float, float] | None,
        pinching: bool,
        scrolling: bool,
        hand_visible: bool,
        confidence: float,
        scroll_pointer: tuple[float, float] | None = None,
    ) -> list[GestureEvent]:
        """Track the cursor and press/hold/release the mouse with the pinch.

        A press fires once the pinch has been held `pinch_settle_ms`, and the
        button stays down until the fingers open. That is what makes a pinch a
        real drag: holding it selects text and moves windows, and the release is
        the mouse-up the user expects. The settling delay stops a finger passing
        over the thumb from clicking.

        The three-finger pinch turns the wheel instead. It is handled before the
        click path so the left button is released on the very frame the middle
        finger joins, and the vertical travel of the hand is accumulated into
        notches.

        Any loss of the hand, or a disarm, releases the button. Leaving it down
        would leave the whole desktop stuck in a drag, so safety wins over
        trying to smooth over a dropped frame.
        """
        events: list[GestureEvent] = []

        self.pointer = pointer if hand_visible else None
        if pointer is not None:
            self._last_pointer = pointer

        if not hand_visible or pointer is None:
            events.extend(self._release_pointer(now_ms, "Hand left the frame."))
            self.pinching = False
            self._pinch_since = None
            self._end_scroll()
            return events

        if scrolling:
            # The third finger arrived: any click in progress is cancelled before
            # the wheel starts, so a scroll can never leave the button down.
            events.extend(self._release_pointer(now_ms, "Scroll started."))
            self.pinching = False
            self._pinch_since = None
            # The pose keeps the click path suppressed through its grace window
            # even before the wheel arms: the end of a scroll must never click.
            self.scrolling = True
            self._scroll_grace_until = now_ms + self.config.scroll_grace_ms
            # Only an *armed* wheel turns. A closed hand held still is a fist,
            # and the grab path below needs that frame.
            if self._scroll_armed:
                events.extend(self._update_scroll(scroll_pointer or pointer, now_ms))
            return events

        self._maybe_end_scroll(now_ms)
        if self.scrolling:
            # The scroll pose flickered out but is still inside its grace window.
            # Stay in the wheel stream: the index is still against the thumb, so
            # pressing here would click at the end of every scroll.
            return events

        if pinching:
            if not self.pinching:
                self.pinching = True
                self._pinch_since = now_ms
            elif (
                not self._pressed
                and self._pinch_since is not None
                and now_ms - self._pinch_since >= self.config.pinch_settle_ms
            ):
                self._pressed = True
                self._pressed_at = pointer
                self.click_count += 1
                events.append(
                    GestureEvent(
                        "pointer.press",
                        self.phase,
                        "Pressed.",
                        now_ms,
                        {"x": round(pointer[0], 4), "y": round(pointer[1], 4)},
                    )
                )
        else:
            events.extend(self._release_pointer(now_ms, "Pinch released."))
            self.pinching = False
            self._pinch_since = None

        return events

    def _arm_scroll(
        self,
        pose: bool,
        pointer: tuple[float, float] | None,
        now_ms: int,
    ) -> None:
        """Decide whether a closed-hand pose is a wheel or a fist.

        A real fist and the three-finger scroll curl the ring and pinky to
        almost the same values (live data: 0.56-0.67 for both), so no pose
        threshold can separate them — every grab was read as a scroll and the
        page turned instead of the window moving. Motion separates them: a fist
        held up to grab stays where it is for the 450 ms hold, while a wheel is
        a deliberate sweep. The wheel therefore stays off until the hand has
        travelled `scroll_arm_distance` since the pose formed. A pose that is
        held still re-bases its anchor instead of slowly drifting into a scroll.
        """
        if not pose or pointer is None:
            # Keep the armed state through the scroll grace window, so a one
            # frame dropout does not force the user to re-arm mid-sweep.
            if not self.scrolling:
                self._scroll_armed = False
                self._scroll_pose_since = None
                self._scroll_anchor_y = None
                self._scroll_move_ms = None
            return

        y = pointer[1]
        if self._scroll_armed:
            # Once armed, the wheel used to stay armed for as long as the pose
            # held — so a fist that travelled a little on the way up stayed a
            # wheel, the grab branch was skipped, and the status bar said
            # "Scroll" while the user was trying to grab a window.
            #
            # A real sweep keeps moving. A hand that has settled and is now
            # essentially still is a fist being held, not a wheel, so arming is
            # handed back once the hand stops travelling for `scroll_arm_ms`.
            # The accumulator is dropped with it: the wheel restarts from the
            # current position if the hand sweeps again.
            if self._scroll_anchor_y is None:
                self._scroll_anchor_y = y
                self._scroll_still_since = now_ms
                return
            if abs(y - self._scroll_anchor_y) >= self.config.scroll_arm_distance:
                self._scroll_anchor_y = y
                self._scroll_still_since = now_ms
                return
            if self._scroll_still_since is None:
                self._scroll_still_since = now_ms
                return
            if now_ms - self._scroll_still_since >= self.config.scroll_arm_ms:
                # Settled: back to being a fist, so the grab can run.
                self._scroll_armed = False
                self.scrolling = False
                self._scroll_anchor_y = None
                self._scroll_pose_since = None
                self._scroll_still_since = None
                self._scroll_accum = 0.0
                self._scroll_armed_ms = None
            return
        self._scroll_still_since = None
        if self._scroll_pose_since is None or self._scroll_anchor_y is None:
            self._scroll_pose_since = now_ms
            self._scroll_anchor_y = y
            self._scroll_move_ms = None
            return

        travel = abs(y - self._scroll_anchor_y)
        if travel < self.config.scroll_arm_distance:
            # Under the arming distance: the hand settled, so re-base once it has
            # been still for `scroll_arm_ms`. A fist that drifts up and back down
            # over a few frames never reaches the arming distance, so it stays a
            # fist and can grab.
            if now_ms - self._scroll_pose_since >= self.config.scroll_arm_ms:
                self._scroll_pose_since = now_ms
                self._scroll_anchor_y = y
            return


        # Travel big enough to arm. One frame is enough: a deliberate sweep is
        # fast, and requiring it to persist threw away real sweeps at the 5-10 fps
        # this machine drops to under load.
        self._scroll_armed = True
        self._scroll_armed_ms = now_ms
        self.scrolling = True

        # Hand the travel that armed the wheel to the accumulator instead of
        # throwing it away: at 5-10 fps it can be most of a notch.
        #
        # But only when that travel is a believable sweep. Bringing the hand into
        # position covers far more than the arming distance in a single frame, and
        # replaying *that* turned the page the moment the user cupped their hand —
        # the reported "cupping a fist in front scrolls instead of grabbing". An
        # arrival is a jump; a sweep is motion a hand can actually produce, and
        # `scroll_max_speed` already defines where that line sits.
        dt_ms = max(1, now_ms - self._scroll_pose_since)
        speed = travel / (dt_ms / 1000.0)
        believable = speed <= self.config.scroll_max_speed
        self._scroll_last_y = self._scroll_anchor_y if believable else y
        self._scroll_last_ms = self._scroll_pose_since if believable else now_ms
        self._scroll_accum = 0.0

    @property
    def desk_progress(self) -> float:
        """Travel toward the next desktop, as a fraction of one step (-1..1).

        Positive is a slide to the right, negative to the left. Published so the
        desktop can show the slide in the hand rather than only the moment it
        commits - the gesture is continuous, and so is its feedback.
        """
        return self._desk_progress

    @property
    def switcher_open(self) -> bool:
        """True while the left hand's Alt+Tab switcher is being held open."""
        return self._switch_open

    def set_window_count(self, count: int) -> None:
        """Remember how many cells the shell switcher has.

        A fixed 0.16 hand-width step is fine for four windows. With twelve in a
        single row it needs 1.76 frame widths of travel, more than an arm can
        sweep comfortably, so the last window was unreachable. The step shrinks
        with the count, keeping a whole traversal inside roughly 0.6 of the
        frame.
        """
        try:
            value = int(count)
        except (TypeError, ValueError):
            value = 0
        self._window_count = max(0, min(64, value))

    @property
    def grab_active(self) -> bool:
        """True while a window is physically held, so the fist owns the frame."""
        return self._grab_phase is not None

    def _update_window_switch(
        self,
        pinched: bool,
        pointer: tuple[float, float],
        now_ms: int,
        visible: bool = True,
    ) -> list[GestureEvent]:
        """A left-hand three-finger pinch cycles windows, like Alt+Tab held down.

        Requested: "if I pinch with 3 fingers on my LEFT HAND it should be like
        pressing alt + tab... where you can easily switch between different
        windows."

        The behaviour that makes Alt+Tab usable is that the switcher *stays open*
        and each further nudge moves the highlight, so this is a hold, not a
        series of taps: the pinch opens the switcher (`window.cycle.start`), a
        sideways slide of `switch_step` moves one window (`window.cycle.step`), and
        releasing the pinch commits (`window.cycle.end`). The desktop holds the Alt
        key down between start and end, which is what makes the shell's own
        switcher appear rather than a simulated one that would not match the
        shell's ordering.

        Direction follows the hand: sliding right walks one way, sliding left the
        other, and the same "each step re-anchors where the hand is now" rule as the
        desktop swipe keeps the movement continuous.
        """
        if not pinched:
            # Two different losses. A visible hand that stops pinching is the
            # user letting go; commit soon so the highlighted window activates
            # without a lag. A hand that is missing from the frame is usually a
            # tracker dropout - measured at 300-400 ms on this hardware - so it is
            # given much longer, otherwise the switcher closed while the user was
            # still holding the pinch.
            grace = (
                self.config.switch_release_ms
                if visible
                else self.config.switch_missing_ms
            )
            # The grace is chosen when the loss happens and only *shortened* by a
            # visible release, which starts its own countdown. Recomputing it from
            # the current frame let a momentary "hand visible but not pinched"
            # frame close a switcher that had only been missing for a few hundred
            # milliseconds, which is the opposite of what the long missing-hand
            # grace is for.
            if self._switch_lost_grace is None or grace < self._switch_lost_grace:
                self._switch_lost_ms = now_ms
            self._switch_lost_grace = grace
            # A brief loss is not the end of the gesture: this also protects the
            # two-frame open confirmation, which used to be reset by the first
            # missing frame.
            if now_ms - self._switch_lost_ms < grace:
                return []
            self._switch_frames = 0
            self._switch_lost_ms = None
            self._switch_lost_grace = None
            if not self._switch_open:
                return []
            self._switch_open = False
            self._switch_anchor_x = None
            self._switch_anchor_y = None
            self._switch_axis = None
            self._switch_last = None
            self._switch_settle_until = now_ms + self.config.switch_settle_ms
            return [GestureEvent("window.cycle.end", self.phase, "Window switcher closed.", now_ms, {})]

        self._switch_lost_ms = None
        self._switch_lost_grace = None

        # `switch_confirm_frames` pinched frames before committing: one misread
        # frame must not flash the whole desktop switcher on screen. Two, not
        # three - the pinch latch upstream already smooths the raw pose over 50 ms
        # and only reports a pinch once it is steady, so a third frame here was
        # 33-100 ms of extra latency on a gesture the user is waiting for.
        self._switch_frames += 1
        if not self._switch_open:
            if self._switch_frames < self.config.switch_confirm_frames:
                return []
            # A window is already carried in the right hand. The two hands are
            # independent, but opening the shell switcher *while* holding a window
            # leaves Alt down over a drag, and releasing either one then commits
            # or drops the other. The carry wins: it is the one physically moving
            # something.
            if self._grab_phase is not None:
                return []
            # The same hand is already sliding the desktop.
            #
            # Reported: "the app keeps confusing between left hand gestures 3 pinch
            # and fist - whenever I try to scroll between desktops it also moves
            # windows (Alt + Tab)." The service now refuses a pinch on a closed
            # hand, and this is the second lock on the same door: if the left hand
            # has banked any swipe travel at all, it is a fist doing the swipe and
            # must not also open the shell switcher. A real pinch resets that
            # travel on every pinched frame, so it can never be blocked here.
            if self._desk_anchor_x is not None or self._desk_progress:
                return []
            self._switch_open = True
            self._switch_step_at = 0
            self._switch_anchor_x = pointer[0]
            self._switch_anchor_y = pointer[1]
            self._switch_axis = None
            self._switch_last = None
            return [
                GestureEvent(
                    "window.cycle.start",
                    self.phase,
                    "Window switcher open.",
                    now_ms,
                    {"direction": "forward"},
                )
            ]

        if self._switch_anchor_x is None or self._switch_anchor_y is None:
            self._switch_anchor_x = pointer[0]
            self._switch_anchor_y = pointer[1]
            return []

        step_h = max(self.config.switch_step, 1e-6)
        step_v = max(self.config.switch_step_vertical, 1e-6)
        if self._window_count >= 2:
            # One comfortable hand sweep should cross a whole row (or column),
            # not the whole switcher. Scaling by the total count made a 12-window
            # grid step far too finely: a small movement issued several Tabs and
            # the highlight skated past the row. Windows lays the thumbnails out
            # as a balanced grid, so derive its shape from the count and spend
            # one row's travel on the row.
            columns = max(1, math.ceil(math.sqrt(self._window_count)))
            rows = max(1, math.ceil(self._window_count / columns))
            if columns > 1:
                step_h = max(0.035, min(step_h, 0.32 / (columns - 1)))
            if rows > 1:
                step_v = max(0.035, min(step_v, 0.28 / (rows - 1)))
        travel_x = pointer[0] - self._switch_anchor_x
        travel_y = pointer[1] - self._switch_anchor_y

        # The shell draws the switcher as a grid once there are more than a few
        # windows - five splits into three above and two below - and Tab only
        # walks along one row, so the lower rows were unreachable:
        #
        #   "it works for the first row, I can scroll left and right, but it
        #    doesn't work on the rows below it. I should be able to move up and
        #    down as well."
        #
        # The shell's switcher does take the arrow keys (verified on this machine
        # by `tools/switcher-probe.py`: holding Alt, one Tab, then Up, Down or
        # Right each activates a different window).
        #
        # Both axes are live, but only one at a time, and it is *locked* for the
        # gesture rather than re-chosen every frame. Choosing per frame by "which
        # travel is larger" is what still left the second row unreachable: a hand
        # moving down rotates the palm slightly as the arm drops, so the sideways
        # drift often beat the downward travel and the highlight walked along the
        # row instead of dropping. A locked axis keeps stepping the way the hand
        # started until the other axis clearly dominates.
        #
        # How far each axis has travelled, measured in *its own* step, so the
        # smaller vertical step is compared fairly.
        along_x = abs(travel_x) / step_h
        along_y = abs(travel_y) / step_v

        # A *turn* is judged from this frame's movement, not from the accumulated
        # travel. Accumulated travel keeps growing on the axis that is not being
        # stepped, so a hand that drifted sideways for half a second while moving
        # down would eventually be read as having turned even though the drift had
        # stopped - and the highlight jumped a column mid-swipe.
        last = self._switch_last
        self._switch_last = pointer
        if last is None:
            frame_x = frame_y = 0.0
        else:
            frame_x = pointer[0] - last[0]
            frame_y = pointer[1] - last[1]
        # A frame that moved further than a hand can is a re-segmentation; it must
        # not be allowed to decide the axis either.
        impossible = (
            abs(frame_x) > step_h * self.config.switch_max_jumps
            or abs(frame_y) > step_v * self.config.switch_max_jumps
        )

        vertical = self._switch_axis == "vertical"
        if self._switch_axis is None:
            vertical = along_y > along_x
        elif not impossible:
            rate_h = abs(frame_x) / step_h
            rate_v = abs(frame_y) / step_v
            held, other = (rate_v, rate_h) if vertical else (rate_h, rate_v)
            if other > 0.0 and other > held * max(self.config.switch_axis_lock, 1.0):
                # The hand has clearly turned. Drop the travel banked on the axis
                # being left, so turning a corner does not spend it in one jump.
                vertical = not vertical
                if vertical:
                    self._switch_anchor_x = pointer[0]
                else:
                    self._switch_anchor_y = pointer[1]
                travel_x = pointer[0] - self._switch_anchor_x
                travel_y = pointer[1] - self._switch_anchor_y
        self._switch_axis = "vertical" if vertical else "horizontal"
        step = step_v if vertical else step_h
        travel = travel_y if vertical else travel_x

        # A jump no hand could make is a re-segmentation, not a slide.
        #
        # The remainder was kept across frames on purpose, so a single wild frame
        # used to be spent as three or four steps at once - half the switcher in
        # one frame. Re-anchoring on an impossible jump keeps the deliberate
        # remainder (a long, real slide) while dropping the phantom one.
        if abs(travel) > step * self.config.switch_max_jumps:
            self._switch_anchor_x = pointer[0]
            self._switch_anchor_y = pointer[1]
            return []

        # Same epsilon as the desktop swipe: exactly one step must count.
        if abs(travel) < step - 1e-9:
            return []

        # One step per `switch_step_ms`. Every step is a Tab for the shell, and
        # the shell drops taps that arrive closer together than this; the travel
        # is banked rather than lost, so the next step lands where the hand did.
        #
        # `0` means "no step yet": the first slide after opening must go through
        # immediately, exactly as the first Tab after Alt is never dropped.
        if self._switch_step_at and now_ms - self._switch_step_at < self.config.switch_step_ms:
            return []
        self._switch_step_at = now_ms

        direction = 1 if travel > 0 else -1
        # Consume one step and keep the remainder, so a long slide moves through
        # several windows instead of jumping one and stopping.
        if vertical:
            # Frame y grows downwards, and so does the shell's grid, so the sign
            # needs no flipping: hand down is a row down.
            self._switch_anchor_y = self._switch_anchor_y + direction * step
            label = "Next row." if direction > 0 else "Previous row."
        else:
            self._switch_anchor_x = self._switch_anchor_x + direction * step
            label = "Next window." if direction > 0 else "Previous window."
        return [
            GestureEvent(
                "window.cycle.step",
                self.phase,
                label,
                now_ms,
                {
                    "direction": "forward" if direction > 0 else "backward",
                    # Which arrow the desktop sends. `horizontal` is Tab, as it
                    # has always been; `vertical` is Up/Down.
                    "axis": "vertical" if vertical else "horizontal",
                },
            )
        ]

    def _reset_desk_travel(self) -> None:
        """Forget any banked left-hand swipe travel.

        Used while the window switcher owns the left hand: the same sideways
        motion drives both gestures, and the desktop swipe must start from
        nowhere once the switcher is done rather than inherit the slide.
        """
        self._desk_anchor_x = None
        self._desk_progress = 0.0
        self._desk_open_since = None
        self._desk_last_x = None
        self._desk_last_ms = None

    def _update_desktop_switch(
        self,
        left_fist: bool,
        pointer: tuple[float, float],
        now_ms: int,
    ) -> list[GestureEvent]:
        """A held left fist slides between virtual desktops.

        The intended feel, in the user's words: "as I move from right to left or
        vice versa with my left fist, it should slowly move the thing in that
        direction until it eventually reaches the next desktop similar to a
        trackpad 4 finger gesture. Not a sudden jerk in that direction to move
        across desktops."

        So this is a **continuous proportion**, not a step counter. One step is
        *not* one desktop: the hand must cover a full `desktop_step` of sideways
        travel before a desktop is committed, and a short nudge does nothing at
        all. Travel accumulates across frames, and it is only consumed when a
        desktop is actually committed — so moving slowly still gets there, and
        moving a little and stopping goes nowhere.

        `desk_progress` carries the partial travel, and it is reported so the UI
        can show the slide in progress. Any reversal immediately resets it, which
        is what makes the gesture feel like it is following the hand rather than
        tallying ticks.

        Windows cannot animate the desktop slide itself — Win+Ctrl+Arrow is the
        only public entry point and it snaps — so the *decision* is progressive
        even though the shell's final move is instant.
        """
        if not left_fist:
            # A closed hand is not perfectly stable frame to frame: the service
            # logged a fist for 108 ms and then an open hand, and the anchor was
            # thrown away in between. Since a swipe needs `desktop_step` of travel
            # accumulated across frames, one flickering frame of "open" reset the
            # count and the desktop never moved at all - the reported "moving
            # between desktops still does not work".
            #
            # So an open hand only counts as a release once it has stayed open.
            # During the grace the anchor is kept and the travel continues to
            # accumulate, which is what the hand is actually doing.
            if self._desk_open_since is None:
                self._desk_open_since = now_ms
            if now_ms - self._desk_open_since < self.config.desk_release_grace_ms:
                return []
            # Released for real. Re-anchor, so the next fist is measured from
            # where it is formed rather than from where the last one ended.
            self._desk_open_since = None
            self._desk_anchor_x = None
            self._desk_progress = 0.0
            self._desk_last_x = None
            self._desk_last_ms = None
            return []

        x = pointer[0]

        # A landmark glitch is not a swipe.
        #
        # The anchor is only re-taken on a real release (see the comment below),
        # so a single bad frame could move `x` by a third of the frame and
        # commit a desktop on its own. The log shows three `desktop.switch`
        # calls 1.6 s apart, alternating direction, from a hand that was held
        # still - each one a jump the hand could not physically have made.
        #
        # A real sweep covers at most two or three frame widths a second, so
        # anything faster than `desk_max_speed` is a re-segmentation, not motion:
        # re-anchor to it instead of banking it as travel. The elapsed time is
        # capped too, so a camera hiccup does not license a wild jump.
        if self._desk_last_x is not None and self._desk_last_ms is not None:
            elapsed = min(max(now_ms - self._desk_last_ms, 1), self.config.desk_max_jump_ms) / 1000.0
            if abs(x - self._desk_last_x) > self.config.desk_max_speed * elapsed:
                self._desk_last_x = x
                self._desk_last_ms = now_ms
                self._desk_anchor_x = x
                self._desk_progress = 0.0
                return []
        self._desk_last_x = x
        self._desk_last_ms = now_ms

        # No distance heuristic here on purpose.
        #
        # A fist flickers closed/open every few frames while the hand sweeps, so
        # the gap between two *closed* frames is most of a swipe's travel. Treating
        # a large jump as "a new fist" re-anchored on nearly every closed frame and
        # the travel never reached a step - which is exactly "it detects my left
        # hand swiping but does nothing". The time-based grace above already
        # separates a flicker (tens of milliseconds) from a real release.
        # If the hand was open for longer than the grace while no frame arrived to
        # notice it, this is a new fist: measure from here.
        if (
            self._desk_open_since is not None
            and now_ms - self._desk_open_since >= self.config.desk_release_grace_ms
        ):
            self._desk_anchor_x = x
            self._desk_progress = 0.0
        self._desk_open_since = None

        if self._desk_anchor_x is None:
            self._desk_anchor_x = x
            self._desk_progress = 0.0
            return []

        step = max(self.config.desktop_step, 1e-6)

        # Direction change: start the slide over from *here*.
        #
        # The anchor is moved to the current position, so the new travel is
        # measured from the turn-around point. Leaving it behind made a reversed
        # hand keep accumulating against the old origin and commit a desktop in
        # the direction it had already abandoned.
        travel = x - self._desk_anchor_x

        # Compare with the progress already banked, which is where the hand got
        # to. Moving back toward the anchor is the reverse of that, even though
        # the travel from the anchor is still on the original side.
        #
        # Reported: stopping the hand in the middle of the slide made the bar
        # jump back to the middle. A stationary hand still jitters by a pixel or
        # two, and *any* backwards pixel used to be treated as a full reversal.
        # A small dead band keeps the banked progress through that jitter; only
        # a deliberate reverse of 12% of a step starts the slide again.
        reverse_deadband = step * 0.12
        if self._desk_progress and (travel < 0) != (self._desk_progress < 0):
            if abs(travel) < reverse_deadband:
                return []
            self._desk_anchor_x = x
            self._desk_progress = 0.0
            return []
        if self._desk_progress:
            banked = abs(self._desk_progress) * step
            if abs(travel) < banked:
                if abs(travel) < banked - reverse_deadband:
                    # A real move back toward the anchor: discard what was
                    # banked and start again from here, so the slide always
                    # follows the hand.
                    self._desk_anchor_x = x
                    self._desk_progress = 0.0
                # Within the dead band this is a stopped hand, not a reversal:
                # keep the old progress instead of creeping back with jitter.
                return []

        if now_ms < self._desk_cooldown_until:
            # Just committed. Follow the hand so the travel that continues during
            # the cooldown is not banked and dumped as a burst afterwards.
            self._desk_anchor_x = x
            self._desk_progress = 0.0
            return []

        self._desk_progress = travel / step

        # A desktop is committed when the hand has covered a whole step.
        #
        # The HUD rounds its slider to twentieths, so `deskProgress = 0.975`
        # already draws a full bar. Committing at exactly 1.0 then left the user
        # pushing further after the slider looked finished. The commit now
        # matches the bar: it fires on the same frame the bar becomes full, not
        # after another 2.5% of travel.
        #
        # The epsilon matters: a sweep of exactly one step (0.22) divides to
        # 0.9999999999999999 in binary floating point, so an exact-1.0 gate was
        # silently skipped.
        if abs(self._desk_progress) < 0.975 - 1e-9:
            return []

        direction = 1 if self._desk_progress > 0 else -1
        # Consume exactly one desktop's worth and keep the remainder, so a long
        # sweep flows desktop to desktop without the remainder being lost.
        self._desk_anchor_x += direction * step
        self._desk_progress = 0.0
        self._desk_cooldown_until = now_ms + self.config.desktop_cooldown_ms
        self.desktop_count += 1
        return [self._desk_switch(direction, now_ms)]

    def _desk_switch(self, direction: int, now_ms: int) -> GestureEvent:
        """Build one desktop-switch event."""
        label = "right" if direction > 0 else "left"
        return GestureEvent(
            "desktop.switch",
            self.phase,
            f"Desktop {label}.",
            now_ms,
            {"direction": label},
        )

    def _update_scroll(self, pointer: tuple[float, float], now_ms: int) -> list[GestureEvent]:
        """Turn vertical hand travel into wheel notches, one stream per pinch.

        The first frame only records a baseline; movement from there is
        accumulated so slow motion still scrolls and a single frame never
        produces a burst.

        The page follows the hand, like dragging it: moving the hand up moves
        the content up, which in Windows is a *negative* wheel delta. The
        earlier mapping turned the wheel the other way and read as inverted.
        """
        y = pointer[1]

        if not self.scrolling or self._scroll_last_y is None or self._scroll_last_ms is None:
            self.scrolling = True
            self._scroll_last_y = y
            self._scroll_last_ms = now_ms
            self._scroll_accum = 0.0
            return []

        dt = (now_ms - self._scroll_last_ms) / 1000.0
        delta = y - self._scroll_last_y
        self._scroll_last_y = y
        self._scroll_last_ms = now_ms
        if dt <= 0:
            return []
        # A frame that moves faster than any hand can is a landmark jump, not a
        # scroll. Test the *speed*: a fixed distance per frame rejects ordinary
        # sweeps whenever the service is running slowly.
        if abs(delta) / dt > self.config.scroll_max_speed:
            return []

        # Travel is accumulated in detents, then paid out in Windows units so the
        # page can move by less than a detent. See `scroll_send_units`.
        self._scroll_accum += delta / max(self.config.scroll_step, 1e-6) * WHEEL_UNITS

        # int() truncates toward zero, which is correct for both directions.
        units = int(self._scroll_accum)
        if units == 0:
            return []
        # Cap one frame's burst, in units, and keep what was not sent.
        limit = max(1, self.config.scroll_max_notches_per_frame) * WHEEL_UNITS
        if abs(units) > limit:
            clamped = limit if units > 0 else -limit
            self._scroll_accum -= clamped
            units = clamped
        else:
            self._scroll_accum -= units
        self.scroll_count += 1
        return [
            GestureEvent(
                "pointer.scroll",
                self.phase,
                f"Scroll {units / WHEEL_UNITS:+.2f}.",
                now_ms,
                {
                    # The desktop sends `delta` straight to the wheel; `notches`
                    # stays for anything that still reads the old shape (the HUD).
                    "delta": units,
                    "notches": round(units / WHEEL_UNITS, 3),
                },
            )
        ]

    def _maybe_end_scroll(self, now_ms: int) -> None:
        """End the scroll stream only after a short grace period.

        The pose threshold sits where real hands hover, so a frame can drop out
        and come straight back. Ending on the first miss reset `_scroll_last_y`
        and the accumulator, so a continuous sweep never reached a full notch.
        """
        if not self.scrolling:
            return
        if now_ms < self._scroll_grace_until:
            return
        self._end_scroll()

    def _end_scroll(self) -> None:
        self.scrolling = False
        self._scroll_last_y = None
        self._scroll_last_ms = None
        self._scroll_accum = 0.0
        self._scroll_grace_until = 0
        self._scroll_armed = False
        self._scroll_pose_since = None
        self._scroll_anchor_y = None
        self._scroll_move_ms = None

    def _release_pointer(self, now_ms: int, message: str) -> list[GestureEvent]:
        """Emit a mouse-up if a pinch left the button down."""
        if not self._pressed:
            return []
        self._pressed = False
        at = self.pointer or self._last_pointer or self._pressed_at
        self._pressed_at = None
        detail: dict[str, object] = {}
        if at is not None:
            detail = {"x": round(at[0], 4), "y": round(at[1], 4)}
        return [GestureEvent("pointer.release", self.phase, message, now_ms, detail)]

    def release_pointer(self, now_ms: int, message: str = "Pointer released.") -> list[GestureEvent]:
        """Public safety release for callers that stop control mid-pinch."""
        events = self._release_pointer(now_ms, message)
        self.pinching = False
        self._pinch_since = None
        self._end_scroll()
        return events

    # -- dictation (cupped hand at the mouth) ------------------------------
    def _update_dictation(self, now_ms: int, distance: float, curl: float) -> list[GestureEvent]:
        events: list[GestureEvent] = []
        # Starting dictation cancels a pending grab hold, and vice versa, so the
        # user never gets both from one continuous movement.
        self._front_since = None

        if self._mouth_since is None:
            self._mouth_since = now_ms
            self.phase = Phase.APPROACHING
            events.append(
                GestureEvent(
                    "gesture.hold",
                    self.phase,
                    "Hand cupped at mouth — hold to activate dictation.",
                    now_ms,
                    {"distance": round(distance, 3), "curl": round(curl, 3), "hold_ms": self.config.hold_ms},
                )
            )
        elif self.phase is Phase.APPROACHING and now_ms - self._mouth_since >= self.config.hold_ms:
            self.phase = Phase.LISTENING
            self.fired_count += 1
            self._last_active = True
            events.append(
                GestureEvent(
                    "dictation.start",
                    self.phase,
                    "Dictation activated by gesture. (Listening is simulated.)",
                    now_ms,
                    {"distance": round(distance, 3), "curl": round(curl, 3)},
                )
            )
        return events

    # -- grab (fist held in front) -----------------------------------------
    def _update_grab(self, now_ms: int, distance: float, curl: float) -> list[GestureEvent]:
        events: list[GestureEvent] = []
        self._mouth_since = None

        if self._front_since is None:
            self._front_since = now_ms
            events.append(
                GestureEvent(
                    "grab.hold",
                    self.phase,
                    "Fist raised — hold to grab the active window.",
                    now_ms,
                    {"distance": round(distance, 3), "curl": round(curl, 3), "hold_ms": self.config.grab_hold_ms},
                )
            )
        elif self._grab_phase is None and now_ms - self._front_since >= self.config.grab_hold_ms:
            # The left hand is driving the shell's window switcher. A right fist
            # that is also "in front" must not pick a window up underneath it:
            # the Alt held by the switcher then applies to a drag, and the two
            # releases fight over which window is committed. Re-arm the hold so
            # picking up starts cleanly once the switcher is closed.
            if self._switch_open:
                self._front_since = now_ms
                return events
            # The window is grabbed once per raise. Releasing the fist (or moving
            # it away) ends the grab; lowering it does not grab again.
            self._grab_phase = now_ms
            self.grab_count += 1
            events.append(
                GestureEvent(
                    "window.grab",
                    self.phase,
                    "Active window grabbed.",
                    now_ms,
                    {"distance": round(distance, 3), "curl": round(curl, 3)},
                )
            )
        return events

    # -- release -----------------------------------------------------------
    def _release(self, now_ms: int) -> list[GestureEvent]:
        events: list[GestureEvent] = []
        was_listening = self.phase is Phase.LISTENING

        if self._mouth_since is not None:
            held_ms = now_ms - self._mouth_since
            self._mouth_since = None
            if was_listening:
                self._cooldown_until = now_ms + self.config.cooldown_ms
                self.phase = Phase.COOLDOWN
                self._last_active = False
                events.append(
                    GestureEvent(
                        "dictation.stop",
                        self.phase,
                        "Hand lowered — dictation ended. (Simulated.)",
                        now_ms,
                        {"held_ms": held_ms},
                    )
                )
            elif held_ms < self.config.hold_ms:
                events.append(
                    GestureEvent(
                        "gesture.cancel",
                        self.phase,
                        "Released before the hold completed.",
                        now_ms,
                        {"held_ms": held_ms},
                    )
                )

        if self._front_since is not None:
            held_ms = now_ms - self._front_since
            grabbed = self._grab_phase is not None
            self._front_since = None
            self._grab_phase = None
            if grabbed:
                self._cooldown_until = now_ms + self.config.grab_cooldown_ms
                self.phase = Phase.COOLDOWN
                events.append(
                    GestureEvent(
                        "window.release",
                        self.phase,
                        "Active window released.",
                        now_ms,
                        {"held_ms": held_ms},
                    )
                )

        return events

    # -- throw -------------------------------------------------------------
    def throw(self, now_ms: int, direction: str, speed: float) -> list[GestureEvent]:
        """Record a throw, if the release was fast enough to count as one.

        Called by the service when a pinch is released. We require both a real
        direction and sufficient speed, so simply opening the fingers produces
        nothing.
        """
        if direction == "none" or speed < self.config.throw_min_speed:
            return []
        self.throw_count += 1
        return [
            GestureEvent(
                "window.throw",
                self.phase,
                f"Thrown {direction}.",
                now_ms,
                {"direction": direction, "speed": round(speed, 2)},
            )
        ]

    # -- helpers -----------------------------------------------------------
    def _active_hold(self) -> bool:
        return self._mouth_since is not None or self._front_since is not None

    def _clear_holds(self) -> None:
        self._mouth_since = None
        self._front_since = None
        self._grab_phase = None
        self._release_since = None

    # -- arming ------------------------------------------------------------
    def arm(self, now_ms: int) -> list[GestureEvent]:
        if self.armed:
            return []
        self.armed = True
        self.phase = Phase.ARMED
        return [GestureEvent("armed", self.phase, "Gesture control armed.", now_ms)]

    def disarm(self, now_ms: int) -> list[GestureEvent]:
        if not self.armed:
            return []
        self.armed = False
        # Read the grabbed state before clearing it, so we can report the release.
        was_grabbed = self._grab_phase is not None
        was_pressed = self._pressed
        self._clear_holds()
        self._end_scroll()
        self._lost_since = None
        was = self.phase
        self.phase = Phase.INACTIVE
        self._last_active = False
        events = [GestureEvent("disarmed", self.phase, "Gesture control disarmed.", now_ms)]
        if was_pressed:
            events.extend(self.release_pointer(now_ms, "Pointer released (disarmed)."))
        if was is Phase.LISTENING:
            events.append(GestureEvent("dictation.stop", self.phase, "Dictation ended (disarmed).", now_ms))
        if was_grabbed:
            events.append(
                GestureEvent(
                    "window.release",
                    self.phase,
                    "Window released (disarmed).",
                    now_ms,
                    {"cancelled": True},
                )
            )
        return events

    # -- introspection -----------------------------------------------------
    def snapshot(self) -> dict[str, object]:
        return {
            "phase": self.phase.value,
            "armed": self.armed,
            "fired": self.fired_count,
            "grabbed": self.grab_count,
            "clicked": self.click_count,
            "thrown": self.throw_count,
            "pinching": self.pinching,
            "pressed": self._pressed,
            "scrolling": self.scrolling,
            "scrolled": self.scroll_count,
            "pointer": None if self.pointer is None else [round(self.pointer[0], 4), round(self.pointer[1], 4)],
            "hold_ms": self.config.hold_ms,
            "grab_hold_ms": self.config.grab_hold_ms,
            "cooldown_ms": self.config.cooldown_ms,
        }
