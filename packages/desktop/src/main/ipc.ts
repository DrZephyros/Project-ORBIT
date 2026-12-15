import {
  ipcMain,
  screen,
  session,
  shell,
  type BrowserWindow,
  type NativeImage,
  type desktopCapturer as desktopCapturerModule,
} from 'electron';
import QRCode from 'qrcode';
import type { HandPointer, SourceCatalog, WindowSource, WorkspaceState } from '@orbit/shared';
import type { OrbitClient } from './client.js';
import type { Settings } from './settings.js';
import type { GestureBridge, PointerFrameMessage } from './gestures.js';
import type { SystemPointer } from './system-pointer.js';
import { formatError, log, logDirectory, logFile, markPhase } from './log.js';
import { carryIndicator } from './carry-indicator.js';
import { gestureHud } from './gesture-hud.js';
import { peaceHud } from './peace-hud.js';
import { arbitrateGaze, laptopOpinionNow } from './gaze-owner.js';
import {
  keepCarryOnReset,
  releaseWaitsForTablet,
  tabletFistCompletesHandoff,
} from './carry-routing.js';
import { segmentDuration, segmentPoint } from './drag-segment.js';
import { screenPointForHand } from './hand-mapping.js';
import { captionDragOriginOnRestore, clampWindowDrag, pinnedOwnRect } from './window-drag-bounds.js';
import { needsOwnProbe, probeCovers, probeDenies, type OwnPointProbe } from './own-point.js';
import { chooseOwnAim } from './own-aim.js';
import { EV, IPC, type OrbitPrefs, type OrbitStatus } from '../shared/ipc.js';

interface Deps {
  client: OrbitClient;
  settings: Settings;
  getWindow: () => BrowserWindow | null;
  desktopCapturer: typeof desktopCapturerModule;
  gestures: GestureBridge;
  systemPointer: SystemPointer;
}

/** Source ids the renderer is allowed to capture, one at a time. */
let captureGrant: { sourceId: string; issuedAt: number; used: boolean } | null = null;
const GRANT_TTL_MS = 30_000;

/**
 * How often the dragged window's position is redrawn between hand samples.
 *
 * The pointer stream arrives at the *inference* rate - the service log shows
 * `infer 78-110 ms` once a hand is in view, i.e. 10-20 samples a second. Moving
 * the window only when a sample arrives made it step from place to place, with
 * the step size decided by how late the frame was. Drawing the segment between
 * samples at 60 Hz makes the window glide at the hand's own speed. See
 * `drag-segment.ts`. 16 ms is one frame at 60 Hz.
 */
const WINDOW_DRAG_TICK_MS = 16;

/**
 * How far the window travels per unit of hand travel, relative to the screen.
 *
 * 1.0 means the hand must cross the whole camera frame to move a window one
 * screen width. The hand is normally used within about the middle 40% of the
 * frame (that is the region the pointer gain is tuned for), so a 1:1 drag could
 * only ever move a window about 40% of the screen before the hand ran out - and
 * the window had to be released and picked up again to continue. Matching the
 * pointer's own effective gain (3.5 x 0.75 = 2.6), but it must be calmer: the
 * window is the thing the user is watching, so a gain that matches the cursor
 * overshoots what the hand appears to do. Reported at 2.25: "moving window is
 * way too sensitive." 1.25 means a comfortable 30% hand sweep moves the window
 * about 38% of the screen - enough to place it anywhere without a second grab,
 * while small corrections stay small.
 */
const WINDOW_DRAG_GAIN = 1.25;

/**
 * How far the hand must move before a press counts as a drag, in frame units.
 *
 * The pointer maps one frame width to about 2.6 screen widths, so these are
 * roughly 48 px and 120 px on a 1920-wide screen at the default gain - about
 * four times the per-frame landmark jitter, which is what used to cross the old
 * pixel threshold on its own.
 *
 * The larger limit applies for the first `HAND_CLICK_SETTLE_MS`, because
 * closing the fingers shifts the palm slightly and that must not turn a click
 * into a drag.
 */
const HAND_DRAG_SLOP = 0.012;
const HAND_CLICK_SLOP = 0.030;
const HAND_CLICK_SETTLE_MS = 120;
/**
 * How long a still hand may keep the button down before the click is committed.
 *
 * The cursor is deliberately frozen while the button is down, so that the click
 * lands on whatever it was aimed at. That freeze lasts as long as the button does
 * - and the button stays down for as long as the pinch does, which for a
 * deliberate click is long after the click has actually happened:
 *
 *   "when I use the pinch to click, sometimes it just momentarily freezes."
 *
 * So a press whose hand has not moved at all for this long is released here. The
 * click has landed; keeping the button down only freezes the pointer. A pinch that
 * *is* a drag moves within `HAND_CLICK_SETTLE_MS` and is unaffected, and after the
 * commit the cursor simply follows the hand again.
 */
const HAND_CLICK_COMMIT_MS = HAND_CLICK_SETTLE_MS + 50;

/**
 * How far from the screen edge the hand cursor is allowed to go, as a fraction.
 *
 * A hand-driven cursor that can sit on the outermost pixel row is a cursor that
 * can sit on a window's resize border, and at 0 the gain arithmetic clamps there
 * for as long as the hand is beyond the neutral point. Keeping 1.5% of the
 * screen unreachable leaves those edges to the mouse while still letting the
 * cursor reach the taskbar (48 px tall at the bottom) and every control that is
 * not literally on the frame.
 */
// The hand may reach the true screen edges. The old 1.5% inset stopped it just
// short of the top, which is exactly where Windows 11's snap-to-maximise target
// lives: a drag towards the top of the screen stopped a few pixels below the
// edge, so the shell never saw the pointer enter the snap zone. ORBIT's own
// non-client frame is handled separately by `handleOwnFramePress`.
const SCREEN_EDGE_INSET = 0;

/**
 * Height of the caption band of ORBIT's own window, in DIP.
 *
 * Windows' title bar is a nominal 32 px and the buttons are drawn inside it; the
 * extra few pixels are the hit padding around them.
 */
const CAPTION_BAND = 40;
/** Width of the minimise/maximise/close cluster at the right of the caption. */
const CAPTION_BUTTONS_WIDTH = 180;
/** One caption button, in DIP. Used to tell Close from Minimize. */
const CAPTION_BUTTON_WIDTH = 46;
/**
 * How long the window switcher may stay open without the hand moving before it
 * is committed anyway.
 *
 * Alt is a *global* modifier: if the service dies, the socket drops, or the
 * helper stops answering while it is held, the user is left with an Alt key that
 * makes every click and keystroke misbehave - and that survives closing ORBIT.
 * A watchdog bounds the damage to one hold. Steps re-arm it, so a deliberate
 * long slide is never cut short.
 */
const WINDOW_CYCLE_MAX_MS = 20_000;

export function registerIpc({ client, settings, getWindow, desktopCapturer, gestures, systemPointer }: Deps): void {
  const emit = (channel: string, ...args: unknown[]): void => {
    const win = getWindow();
    if (win && !win.isDestroyed()) win.webContents.send(channel, ...args);
  };

  // Last hand position, used when a click event arrives without coordinates.
  // Normalised [0,1] against the display that contains the ORBIT window.
  const lastPointer = { x: 0.5, y: 0.5, gaze: null as 'laptop' | 'tablet' | null };
  /** When the laptop's own router last reported, so its silence is measurable. */
  let lastPointerAt = 0;
  /**
   * The last peace-sign toggle the service reported, so one hold is acted on
   * once (the status stream repeats the marker at 12 Hz).
   */
  let lastPeaceToggle = 0;
  /**
   * The real Windows pointer is moved to the middle of the primary display once
   * per app launch, when the gesture service first comes up. The hand cursor
   * starts centred in the HUD, but the OS arrow stayed wherever it was left, so
   * the first pinch could click something far from where the user was looking.
   */
  let centeredOnStart = false;
  /**
   * The last gesture-service state announced to the renderer, so a renderer that
   * starts late can be told what is already true rather than re-showing the
   * start-up animation over a camera that has been running for minutes.
   */
  let lastGestureState: { state: string; error: string | null } | null = null;

  /**
   * True while the Windows left button is held down by a pinch.
   *
   * This is deliberately separate from the Python machine's own `_pressed`: the
   * main process can release the OS button on its own (gaze moves to the iPad,
   * the service stops), and the two must not disagree about whether an up is
   * still owed.
   */
  let osPressed = false;
  /**
   * When the hand last drove the pointer, plus a quiet period after it.
   *
   * `desktopCapturer.getSources` cannot be moved off the main thread and blocks
   * it for 380-525 ms on a three-window desktop, and the pointer stream is
   * serviced on that same thread. Enumerating windows while a hand is in the
   * camera is therefore a half-second freeze of the cursor and of every gesture,
   * so a background refresh waits for this to expire first.
   */
  let handBusyUntil = 0;
  /** How long after the hand stops the main thread is left alone. */
  const HAND_IDLE_MS = 600;
  const noteHandBusy = (): void => {
    handBusyUntil = Date.now() + HAND_IDLE_MS;
  };
  /**
   * Where the hand was when the current press started, in normalised frame
   * coordinates, and when.
   *
   * Every click was becoming a drag. The pixel thresholds in `SystemPointer`
   * are inches on screen but the hand moves in frame units, and the mapping
   * between them is steep: at the default gain one frame width is 2.6 screen
   * widths, so the 12 px drag threshold is 0.3% of the frame - the size of
   * MediaPipe's own jitter between frames. Half the clicks in the log became
   * drags, which is what makes every gesture feel broken.
   *
   * So the decision is made here, in the units the hand actually moves in.
   */
  let pressHand: { x: number; y: number } | null = null;
  let pressHandAt = 0;
  /**
   * True while the left hand's three-finger pinch has the shell's window
   * switcher open.
   *
   * Alt is held down in the OS keyboard queue for as long as this is true, so
   * every path that can end the gesture has to release it - not only the
   * `window.cycle.end` event. A missed release leaves Alt stuck down and turns
   * the user's next keystroke into a menu shortcut.
   */
  let windowCycleOpen = false;
  /**
   * Bounds how long Alt can be held if the service disappears mid-gesture.
   * Re-armed by every step, so it only fires on a hold that stopped moving.
   */
  let windowCycleTimer: NodeJS.Timeout | null = null;
  /**
   * Which real window each panel on the iPad is showing, by panel id.
   *
   * The renderer reports this when it hands a window over, because only it knows
   * which panel the transfer produced. Everything the iPad then does - the
   * cursor, the button, the keyboard - has to land on *that* window, so the
   * mapping is the whole basis of the remote control.
   */
  const castWindows = new Map<string, string>();
  /**
   * The last measured screen rectangle of a cast window.
   *
   * Every remote pointer frame used to ask the PowerShell helper for the
   * window's bounds. That is a process round trip on a 24 Hz stream, so the
   * iPad's cursor arrived visibly late even though the tracker itself was fast.
   * A rectangle is stable while a window is being poked at; it is re-read on a
   * press/release and at most every `REMOTE_RECT_TTL_MS` for moves.
   */
  const remoteRectCache = new Map<
    string,
    { rect: { left: number; top: number; right: number; bottom: number }; at: number }
  >();
  const REMOTE_RECT_TTL_MS = 400;
  /** When the iPad last steered a window on the laptop. */
  let lastRemotePointerAt = 0;

  /**
   * True while the iPad is actually operating a window on this laptop.
   *
   * Used to decide whether a gesture made while looking at the iPad still has a
   * meaning on the laptop. It does when the thing under the pointer is the window
   * the iPad is controlling - scrolling it with the hand is one of the controls
   * the user asked to have available from the tablet.
   */
  const remoteControllerActive = (): boolean =>
    castWindows.size > 0 && lastRemotePointerAt !== 0 && Date.now() - lastRemotePointerAt < 3000;
  /** Which device owned the gesture when the current window grab started. */
  let grabOwner: 'laptop' | 'tablet' = 'laptop';
  /**
   * True while the user is *carrying* a window, i.e. a fist grab is held.
   *
   * Deliberately separate from `windowDrag`, which is the physical Win32 move of
   * the window and only exists while the head is on the laptop. Turning to the
   * iPad ends the physical drag - the window must not follow the hand to a
   * screen it is not on - but it must not end the *carry*: the carry is the
   * thing the user is about to confirm. Only a real release ends it.
   */
  let grabHeld = false;
  /** When the carry started, so a lost hand cannot leave a window carried forever. */
  let grabHeldAt = 0;
  /**
   * True while the carry is waiting for the iPad camera to witness the release.
   *
   * The laptop emits `window.release` as soon as the hand leaves its own grab
   * band - which happens while the user is *turning* to the iPad. That release
   * is not the end of the carry; it ends the physical drag and leaves the window
   * in the user's hand until the iPad sees them open it.
   */
  let carryAwaitingTablet = false;
  /** Bounds the wait above, so an absent iPad cannot hold a window forever. */
  let carryAwaitTimer: NodeJS.Timeout | null = null;
  const CARRY_WAIT_MS = 12_000;
  /**
   * The laptop router's most recent opinion, `null` when it can see no face.
   *
   * Kept separate from `lastPointer.gaze` because that value is also rewritten by
   * the iPad's gaze messages. This one is only ever what the laptop camera said,
   * so it can tell "the user stayed" from "the user turned away and the laptop
   * has nothing to report".
   */
  let laptopOpinion: 'laptop' | 'tablet' | null = null;
  /**
   * When the laptop camera last actually saw the face.
   *
   * `gaze` is held through a short lost-face grace, so it keeps saying 'laptop'
   * for up to 700 ms after the user turns away - which is exactly the window in
   * which a carry reset fires and would be mistaken for "the user stayed".
   */
  let laptopFaceAt = 0;
  /**
   * The handle of the window the current carry picked up.
   *
   * Named in the hand-off event so the renderer can send *that* window to the
   * iPad. It used to pick "the held panel, or the selected one", and a stale
   * selection could send a different window than the one in the hand.
   */
  let grabHwnd: string | null = null;
  /**
   * Whether the iPad has seen a *closed* hand during the current carry.
   *
   * The transfer ends on "the hand opened", and an iPad that has just started
   * tracking reports an open hand on its first frame - which is not a release,
   * it is a camera warming up. Without this, looking over at the iPad while
   * carrying sent the window without any release gesture at all.
   */
  let tabletSawFist = false;
  /**
   * The iPad's report of whether the hand in front of it is a fist, and when.
   *
   * `null` until it has said anything. The laptop cannot answer this question
   * while the user is looking at the tablet, so the tablet's own camera is the
   * only witness to the moment the hand opens. Kept for the Gestures page and
   * for a log line that says why a carry did or did not finish.
   */
  let tabletFist: boolean | null = null;
  let tabletFistAt = 0;
  /** The single in-flight desktop repin chain, cancelled when a new one starts. */
  let repinTimer: NodeJS.Timeout | null = null;
  /** Where the current dictation should end up: a focused field, or the clipboard. */
  let dictationTarget: 'field' | 'clipboard' | null = null;
  /**
   * True while this process is holding the dictation app's push-to-talk keys.
   *
   * The chord is held down for the length of the cup, so whether it may be
   * released depends on whether we pressed it. Releasing blindly is harmless in
   * itself, but the guard is what records that dictation is running at all: a
   * start that succeeded must always be ended, whatever the gaze says by then -
   * otherwise the keys stay down and the recording never stops.
   */
  let dictationActive = false;
  /**
   * The real OS window a fist is currently moving, plus the hand position the
   * grab started at. Deltas are measured from that origin, so the window follows
   * the hand instead of snapping to it.
   */
  let windowDrag: {
    /** The real window being moved, so a top-edge drag can maximise it. */
    hwnd: string | null;
    /**
     * True when the window being moved is ORBIT's own.
     *
     * ORBIT's caption cannot be forwarded to Windows: a synthetic press on its
     * own title bar enters the modal move loop on the main thread and freezes
     * the app (see `ownFrameHit`). So the drag is applied in-process with
     * `win.setPosition` instead, using the same interpolation as any other
     * window - reported: "I can't even drag around the app window by clicking
     * and holding the top bar and moving it around."
     */
    own: boolean;
    left: number;
    top: number;
    width: number;
    height: number;
    screenWidth: number;
    screenHeight: number;
    /**
     * The hand position the drag started from.
     *
     * `null` until the first pointer frame after the helper replies. The grab
     * event and the reply are a few frames apart, and using the hand position
     * from the event meant the first drag frame applied all the movement in
     * between at once - the window jumped on pickup. Waiting for the first frame
     * pins the origin to the hand that is actually there.
     */
    grabX: number | null;
    grabY: number | null;
    /** The position being drawn right now: the end of the last segment. */
    smoothX: number | null;
    smoothY: number | null;
    /** Where the current segment started and where it is heading. */
    fromX: number;
    fromY: number;
    toX: number | null;
    toY: number | null;
    segmentStart: number;
    segmentMs: number;
    /** When the last hand sample arrived, to size the next segment. */
    lastFrameAt: number;
    /** Last integer position actually sent, so a still hand sends nothing. */
    sentX: number;
    sentY: number;
    /** Last position the carry overlay was placed at. */
    overlayX: number;
    overlayY: number;
    /** Screen bounds in DIP, so the window can be kept on the laptop. */
    screenLeft: number;
    screenTop: number;
    /** Set once the window has been pushed past the edge to hand to the iPad. */
    handedOff: boolean;
    /**
     * The window is not being physically dragged (the system pointer is off), so
     * the ring stays where the window was picked up. Capture and sending still
     * work; only the follow-the-hand part is skipped.
     */
    pinned: boolean;
  } | null = null;
  /**
   * A pinch held on ORBIT's own title bar.
   *
   * A press there cannot be forwarded to Windows - it enters the modal move loop
   * and freezes the app - so the window is dragged in-process instead. This is
   * recorded separately from `windowDrag` because it starts from the caption
   * press, not from a fist grab, and it must be released by the same pinch.
   */
  let ownCaptionDrag: {
    /** Where the hand was when the caption press landed, in frame units. */
    grabX: number;
    grabY: number;
    /** The window origin at that moment, in DIP. */
    left: number;
    top: number;
    /** When the caption press landed, for the click-vs-drag settle. */
    startedAt: number;
    /** The window size at that moment, so a clamp cannot fight the display. */
    width: number;
    height: number;
    /**
     * True when the press landed on a maximized window.
     *
     * The first real movement must restore it and re-anchor the drag on the
     * normal rectangle before any target is computed. Keeping the maximized
     * origin (-8,-8) made the first downward sample look like a push to the
     * display top, so the maximize rule fired again and the drag ended.
     */
    startedMaximized: boolean;
    /**
     * Where the OS cursor sat inside the window when the press landed.
     *
     * A real caption press moves the window *and* the cursor together - Windows
     * owns both - so the pointer stays over the same spot on the caption. The
     * in-process drag only moves the window, so the cursor has to be carried by
     * the same delta or it is visibly left behind while the window runs away.
     */
    cursorOffsetX: number;
    cursorOffsetY: number;
    /** Display bounds in DIP, fixed for the drag. */
    screenLeft: number;
    screenTop: number;
    screenWidth: number;
    screenHeight: number;
    /** The interpolated position currently being drawn, and the last one sent. */
    smoothX: number;
    smoothY: number;
    sentX: number;
    sentY: number;
    fromX: number;
    fromY: number;
    toX: number;
    toY: number;
    segmentStart: number;
    segmentMs: number;
    lastFrameAt: number;
    /** The 60 Hz timer that draws the segment between hand samples. */
    timer: NodeJS.Timeout | null;
  } | null = null;
  /**
   * A pinch held on one of ORBIT's own borders or corners.
   *
   * Like the caption drag, the resize is applied in-process: forwarding the
   * press to Windows enters this thread's modal resize loop and freezes the app.
   * Which edges follow the hand is fixed at the press, so the opposite edge
   * stays where it was.
   */
  let ownResize: {
    edges: { left: boolean; right: boolean; top: boolean; bottom: boolean };
    /** Where the hand pressed, in screen DIP. */
    grabX: number;
    grabY: number;
    /** The window rectangle at the press. */
    start: { x: number; y: number; width: number; height: number };
  } | null = null;
  /** Invalidates an in-flight `grabWindow` when the grab is cancelled. */
  let windowGrabToken = 0;
  /**
   * The iPad's own face tracker. A `null` / stale reading means "no opinion";
   * the laptop's gaze router stays authoritative in that case.
   */
  let tabletGaze: { looking: boolean | null; at: number } = { looking: null, at: 0 };
  /**
   * When `tabletGaze.looking` last changed.
   *
   * The iPad's face reading flaps on dropouts. A single decided `false` is not a
   * reliable "the user is back at the laptop": it can land in the middle of a
   * genuine hand-off and cancel the transfer. A negative has to stand for
   * `GAZE_SETTLE_MS` before it is allowed to end a carry.
   */
  let tabletGazeChangedAt = 0;
  const TABLET_GAZE_TTL_MS = 2500;
  /**
   * When the gaze was first decided as 'tablet', or 0.
   *
   * A glance at the iPad must not end a drag. Reported: "Moving of windows with
   * the right fist is not reliable as it works but it is not continuous." The
   * pointer frame handler ends the physical drag the moment the gaze is 'tablet',
   * which is right for a deliberate hand-off - but one frame of head movement, or
   * the iPad's own tracker reporting "looking" while the user glances at it
   * mid-drag, stopped the window dead and it had to be picked up again. Requiring
   * the gaze to stay there for `GAZE_SETTLE_MS` is the difference between "hand it
   * over" and "keep dragging".
   */
  let gazeOnTabletSince = 0;
  /**
   * When the user first looked back at the laptop while a carry waited for the
   * iPad. Any return cancels the carry, but only after `GAZE_SETTLE_MS` so a
   * single transitional frame during the turn cannot throw it away.
   */
  let laptopReturnSince = 0;
  const GAZE_SETTLE_MS = 320;

  const tabletGazeFresh = (): boolean =>
    tabletGaze.looking !== null && Date.now() - tabletGaze.at <= TABLET_GAZE_TTL_MS;

  /**
   * True when a paired iPad is actually connected.
   *
   * Mouse control must never depend on one. Without a receiver, a gaze that
   * happens to point at where the iPad would sit must not swallow a pinch or a
   * grab: both stay on the laptop, which is the only screen that exists.
   */
  const receiverConnected = (): boolean => (client.session?.receivers?.length ?? 0) > 0;

  const tabletReading = (): { looking: boolean | null; fresh: boolean } => ({
    looking: tabletGaze.looking,
    fresh: tabletGazeFresh(),
  });

  /**
   * The laptop router's opinion, but only while it is genuinely its own.
   *
   * Two gates. Pointer frames must still be arriving (a router that stopped has
   * no opinion), and the camera must have seen the face within
   * `FACE_OPINION_GRACE_MS`. The second matters because `gaze` is held through a
   * lost-face grace: without it, a held 'laptop' would keep answering for the
   * laptop after the user turned, and would cancel the very hand-off the turn
   * was starting.
   */
  const freshLaptopOpinion = (): 'laptop' | 'tablet' | null =>
    laptopOpinionNow(laptopOpinion, lastPointerAt, laptopFaceAt, Date.now());

  const currentOwner = (): 'laptop' | 'tablet' => {
    if (!receiverConnected()) return 'laptop';
    return arbitrateGaze(freshLaptopOpinion(), tabletReading(), lastPointer.gaze);
  };

  /** Decide which screen a gesture belongs to. */
  const resolveGaze = (detailGaze: unknown): 'laptop' | 'tablet' => {
    const local: 'laptop' | 'tablet' | null =
      detailGaze === 'tablet' || detailGaze === 'laptop' ? detailGaze : null;
    const decided = arbitrateGaze(local, tabletReading(), lastPointer.gaze);
    return decided === 'tablet' && !receiverConnected() ? 'laptop' : decided;
  };

  /**
   * The iPad can see the user and has said, for long enough to trust it, that
   * they are looking at the laptop.
   *
   * A fresh negative is the one clear signal that a carry must not be handed
   * over: the user stayed. A `null` is not that signal - the iPad's face tracker
   * drops out regularly while the user is looking at it, and treating "no face
   * this instant" as "back at the laptop" is what abandoned every transfer the
   * moment the head moved. For the same reason a negative must survive
   * `GAZE_SETTLE_MS`: one flipped reading mid-turn is not the user returning.
   */
  const tabletSaysLaptop = (): boolean =>
    tabletGazeFresh() &&
    tabletGaze.looking === false &&
    Date.now() - tabletGazeChangedAt >= GAZE_SETTLE_MS;

  const clearCarryWait = (): void => {
    if (carryAwaitTimer !== null) {
      clearTimeout(carryAwaitTimer);
      carryAwaitTimer = null;
    }
    carryAwaitingTablet = false;
  };

  /** Let go of a carried window that is not being physically dragged. */
  const dropCarry = (reason: string): void => {
    if (!grabHeld) return;
    const heldMs = grabHeldAt === 0 ? null : Date.now() - grabHeldAt;
    clearCarryWait();
    grabHeld = false;
    grabHeldAt = 0;
    grabHwnd = null;
    carryIndicator().finish('dropped');
    // The release that started the wait was deliberately withheld from the
    // renderer so the carry card would stay up while the user turned. Now that
    // the carry is really over, tell it: otherwise the card and `heldPanel`
    // linger into the next gesture.
    emit(EV.gestureEvent, {
      type: 'gesture',
      kind: 'window.release',
      detail: { gaze: 'laptop', cancelled: false, dropped: true, reason },
    });
    log.info('ipc', 'A carried window was let go.', { reason, held_ms: heldMs });
  };

  /**
   * Hold a carry open while the iPad is given a chance to witness the release.
   *
   * Bounded, because an iPad that goes away mid-carry must not leave a window
   * claimed forever. The timer is cancelled by the hand-off, a new grab, or a
   * return to the laptop.
   */
  const armCarryWait = (): void => {
    clearCarryWait();
    carryAwaitingTablet = true;
    carryAwaitTimer = setTimeout(() => {
      carryAwaitTimer = null;
      if (!grabHeld) {
        carryAwaitingTablet = false;
        return;
      }
      // A physical drag owns the frame again; the pointer handler will re-arm
      // this wait when the drag ends, so this timer has nothing left to do.
      if (windowDrag) return;
      log.info('ipc', 'The iPad never saw the hand open; letting the carry go.', {});
      dropCarry('ipad-never-confirmed');
    }, CARRY_WAIT_MS);
    carryAwaitTimer.unref?.();
  };

  const releaseOsPointer = (): void => {
    if (!osPressed) return;
    osPressed = false;
    pressHand = null;
    systemPointer.release();
  };

  // A pinch that became an injected double-click never presses or releases: the
  // helper writes both halves itself. `press()` has already declined to set
  // `osPressed`, so there is deliberately nothing to release here - but the next
  // release must not be treated as the end of a press that never began.
  systemPointer.onInjectedDoubleClick = (point) => {
    osPressed = false;
    pressHand = null;
    log.info('ipc', 'Pointer press became a double-click.', { x: point.x, y: point.y });
  };

  /**
   * Release the Alt key the window switcher holds down.
   *
   * Idempotent, and callable from any safety path: a service that stops, an
   * error, a disarm, or the app quitting must all commit-or-cancel the switcher
   * rather than leave a modifier jammed in the OS input queue.
   */
  const endWindowCycle = (reason: string): void => {
    if (windowCycleTimer) {
      clearTimeout(windowCycleTimer);
      windowCycleTimer = null;
    }
    if (!windowCycleOpen) return;
    windowCycleOpen = false;
    log.info('ipc', 'Window switcher closed.', { reason });
    systemPointer.cycleEnd();
  };

  /** (Re)start the hold timer; see `WINDOW_CYCLE_MAX_MS`. */
  const armWindowCycleWatchdog = (): void => {
    if (windowCycleTimer) clearTimeout(windowCycleTimer);
    windowCycleTimer = setTimeout(() => {
      windowCycleTimer = null;
      endWindowCycle('held too long without moving');
    }, WINDOW_CYCLE_MAX_MS);
    windowCycleTimer.unref?.();
  };

  /** The 60 Hz timer that draws the drag between hand samples. */
  let dragTimer: NodeJS.Timeout | null = null;
  const stopDragTimer = (): void => {
    if (dragTimer === null) return;
    clearInterval(dragTimer);
    dragTimer = null;
  };

  /**
   * The cursor, drawn at display rate between hand samples.
   *
   * The hand landmarker reaches the desktop at 10-27 Hz, so moving the OS cursor
   * once per sample stepped it: each step was as large as the hand had travelled
   * since the last sample, and the steps arrived unevenly. That is "the cursor
   * doesn't move smoothly with my hand".
   *
   * The window drag already solved this with `segmentPoint`, and the cursor uses
   * the same arithmetic: every sample starts a straight segment from wherever the
   * cursor has been drawn to, sized to the interval until the next sample is
   * expected, and a 60 Hz timer draws it. Linear, so no lag is added on top of
   * the inference latency, and the service's `PointerSmoother` has already
   * filtered the target.
   */
  const cursor = {
    fromX: 0,
    fromY: 0,
    toX: 0,
    toY: 0,
    x: 0,
    y: 0,
    startedAt: 0,
    segmentMs: 0,
    lastSampleAt: 0,
    live: false,
    timer: null as NodeJS.Timeout | null,
  };

  const stopCursorLoop = (): void => {
    if (cursor.timer !== null) {
      clearInterval(cursor.timer);
      cursor.timer = null;
    }
    cursor.live = false;
  };

  const stepCursor = (now = Date.now()): void => {
    if (!cursor.live) {
      stopCursorLoop();
      return;
    }
    const point = segmentPoint(
      { x: cursor.fromX, y: cursor.fromY },
      { x: cursor.toX, y: cursor.toY },
      cursor.startedAt,
      cursor.segmentMs,
      now,
    );
    cursor.x = point.x;
    cursor.y = point.y;
    systemPointer.move(point.x, point.y);
    if (point.t >= 1) stopCursorLoop();
  };

  /** Send the OS cursor towards a screen point, drawing the trip at 60 Hz. */
  const aimCursor = (x: number, y: number): void => {
    const now = Date.now();
    const gap = cursor.lastSampleAt === 0 ? 60 : now - cursor.lastSampleAt;
    cursor.lastSampleAt = now;
    cursor.fromX = cursor.live ? cursor.x : x;
    cursor.fromY = cursor.live ? cursor.y : y;
    cursor.toX = x;
    cursor.toY = y;
    cursor.startedAt = now;
    cursor.segmentMs = segmentDuration(gap);
    cursor.live = true;
    if (cursor.timer === null) {
      cursor.timer = setInterval(() => stepCursor(), WINDOW_DRAG_TICK_MS);
      cursor.timer.unref?.();
    }
    stepCursor(now);
  };

  /**
   * Draw the dragged window at the point the current segment has reached.
   *
   * Called both when a hand sample arrives (so the new target takes effect
   * immediately) and by the 60 Hz timer (so the window keeps moving between
   * samples). Everything here works from `fromX/fromY -> toX/toY`, never from
   * wall-clock easing that would depend on how many samples happened to arrive.
   */
  /**
   * Maximise a carried window and re-fit the carry ring to its new rect.
   *
   * The ring was sized to the window as it was grabbed, so once the window
   * grows to full screen the ring stayed small and was then destroyed, which
   * read as a glitch. The helper answers a bounds query in order, so the rect
   * read after the maximise is the real one.
   */
  const maximizeCarried = (hwnd: string): void => {
    systemPointer.maximizeWindow(hwnd);
    void systemPointer.bounds(hwnd).then((rect) => {
      if (!rect) return;
      carryIndicator().follow({
        left: rect.left,
        top: rect.top,
        width: rect.right - rect.left,
        height: rect.bottom - rect.top,
      });
    });
  };

  /**
   * TEMPORARY diagnostic: log ORBIT's own real window bounds.
   *
   * A held fist grows ORBIT's window by ~10-15 px per grab and compounds across
   * grabs, yet nothing in this process resizes it. Until the writer is proven
   * from live numbers, this records content bounds, window bounds and the
   * maximised flag together so a grab and each tick can be compared.
   */
  /**
   * Keep ORBIT's own window at the size it had when it was grabbed.
   *
   * Position alone was not enough. The live log showed the window growing by
   * ~1% *within* a single hold (1260 -> 1273) and by ~150 px between grabs, so
   * the hand appeared to drag it out sideways without limit even though every
   * position sent was clamped. Whatever re-sizes it, `setBounds` is the only
   * call that pins both axes: re-asserting the grab-time rectangle each tick
   * makes growth impossible instead of merely bounding where it can grow to.
   */
  const pinOwnWindow = (
    drag: { width: number; height: number },
    x: number,
    y: number,
  ): void => {
    const win = getWindow();
    if (!win || win.isDestroyed()) return;
    const rect = pinnedOwnRect(drag, x, y);
    if (rect === null) return;
    const current = win.getBounds();
    if (
      current.x === rect.x &&
      current.y === rect.y &&
      current.width === rect.width &&
      current.height === rect.height
    ) {
      return;
    }
    // A maximised window must be restored before it can take an arbitrary
    // rectangle; the grab already restored it through the helper, so this only
    // guards against the shell re-maximising it mid-drag.
    if (win.isMaximized()) win.unmaximize();
    // The freeze detector names this call if `setBounds` is ever the one that
    // blocks; moving any window is the heaviest synchronous work on the frame
    // path, so it is the first suspect to rule in or out.
    markPhase('own window setBounds');
    win.setBounds(rect, false);
    markPhase('idle');
  };

  const stepWindowDrag = (now = Date.now()): void => {
    const drag = windowDrag;
    if (!drag || drag.toX === null || drag.toY === null) return;
    const point = segmentPoint(
      { x: drag.fromX, y: drag.fromY },
      { x: drag.toX, y: drag.toY },
      drag.segmentStart,
      drag.segmentMs,
      now,
    );
    const x = point.x;
    const y = point.y;
    drag.smoothX = x;
    drag.smoothY = y;

    // The window only ever moves inside the laptop's display now. Transfer is
    // confirmed by opening the fist (the iPad reports it); pushing the window
    // over an edge while looking at the iPad used to send it by itself, which is
    // not "release my fist to send" and left the real window parked off-screen.

    // Keep a strip of the window on screen in every direction. The older clamp
    // held only the top-left corner inside the display, which still allowed a
    // 800 px window to be dragged fully off a 1536 px screen at x = 1536 - with
    // no way to get it back except Win+arrow.
    //
    // ORBIT's own window is the exception: it is clamped *fully* inside the
    // display. Its move is applied here with `setPosition`, so this clamp is the
    // only thing bounding it - a held fist used to walk it off the right edge
    // without limit. See `window-drag-bounds.ts`.
    const clamped = clampWindowDrag(x, y, drag, drag.own);
    const sendX = clamped.x;
    const sendY = clamped.y;

    // Whole pixels only, and only when they changed: a still hand would
    // otherwise send the same position 60 times a second and keep the helper
    // and the overlay busy for nothing.
    const ix = Math.round(sendX);
    const iy = Math.round(sendY);
    if (!drag.pinned && (ix !== drag.sentX || iy !== drag.sentY)) {
      drag.sentX = ix;
      drag.sentY = iy;
      if (drag.own) {
        // ORBIT's own window: moving it through Win32 would re-enter the modal
        // move loop on this thread. Electron's own `setBounds` has no such loop
        // *and* pins the size, so a hold can move the window but never stretch
        // it - which is what "it just keeps extending infinitely toward the
        // right" was: a growing window whose left edge was clamped correctly.
        pinOwnWindow(drag, ix, iy);
      } else {
        systemPointer.moveWindow(ix, iy);
      }
    }
    // The overlay follows the same interpolated position as the window, on every
    // changed pixel. Throttling it to 20 Hz left the ring up to 50 ms behind the
    // window it is supposed to outline - reported as "even the outline around
    // the window doesn't keep up." Two compositor moves per 16 ms tick is more
    // work, but a ring that trails the window is worse than no ring.
    if (ix !== drag.overlayX || iy !== drag.overlayY) {
      drag.overlayX = ix;
      drag.overlayY = iy;
      carryIndicator().move(ix, iy);
    }
  };

  /**
   * Stop physically moving a grabbed window.
   *
   * Incrementing the token first also cancels a grab whose helper reply has not
   * arrived yet, so a late answer cannot start a drag the user already released.
   */
  const endWindowDrag = (): void => {
    windowGrabToken += 1;
    stopDragTimer();
    if (!windowDrag) return;
    windowDrag = null;
    systemPointer.endWindowMove();
  };

  /**
   * Finish a carry by sending the held window to the iPad.
   *
   * Two things can finish it, and both are the same intent:
   *
   *  * the laptop camera sees the fist open while the head is still on the
   *    laptop (`via: 'release'`), and
   *  * the iPad camera sees it open after the head has turned to the iPad
   *    (`via: 'tablet-fist'`).
   *
   * The second one is not a fallback: it is the normal path. By the time the
   * user is looking at the iPad the laptop's webcam is pointed at the side or
   * back of their head, so it usually cannot see the hand, and cannot see the
   * face it needs before it will process a gesture at all. Requiring the laptop
   * to witness the release is why the transfer only sometimes happened.
   *
   * `grabHeld` is cleared here rather than in the caller, so the two paths cannot
   * both fire for one carry.
   */
  const handOffToTablet = (via: 'release' | 'tablet-fist'): boolean => {
    if (!grabHeld) return false;
    if (!receiverConnected()) return false;
    // ORBIT is never cast to the iPad. The grab of its own window creates no
    // panel, so this is the second half of the same rule.
    if (grabHwnd !== null && grabHwnd === ownWindowHandle()) {
      log.info('ipc', 'Refused to hand ORBIT itself to the iPad.', { via });
      gestureHud().flash('ORBIT STAYS HERE', 'its own window cannot be sent to the iPad');
      clearCarryWait();
      grabHeld = false;
      grabHeldAt = 0;
      grabHwnd = null;
      endWindowDrag();
      return false;
    }
    clearCarryWait();
    grabHeld = false;
    grabHeldAt = 0;
    const handed = grabHwnd;
    endWindowDrag();
    // The carry drag restores a maximised window to move it, and a normal
    // window is left wherever the hand stopped - often a corner. That rect was
    // then what the iPad's cursor was mapped onto, so the pointer felt broken.
    // Put the real window back to full screen before the iPad starts steering;
    // its bounds are now the whole display and every remote point maps cleanly.
    if (handed) maximizeCarried(handed);
    // Flash green over the window that is leaving, so the hand-off is confirmed
    // on the laptop too and not only on the tablet the user is looking at.
    carryIndicator().finish('sent');
    log.info('ipc', 'Window handed to the iPad.', { via, hwnd: grabHwnd });
    emit(EV.gestureEvent, {
      type: 'gesture',
      kind: 'window.handoff',
      detail: { direction: 'gaze', gaze: 'tablet', via, hwnd: grabHwnd },
    });
    // Cleared with the carry: a later hand-off must name its own window.
    grabHwnd = null;
    return true;
  };

  /**
   * Ask the helper for the window a fist should move. The foreground window is
   * the target; when ORBIT is focused (which is where the Gestures page lives)
   * the helper falls back to the topmost other window, skipping ORBIT's own PID.
   */
  /**
   * Re-pin ORBIT's window onto the desktop that is now current.
   *
   * The switch is animated by the shell, so the new desktop is not current the
   * instant `switchDesktop` returns. Polling briefly is more reliable than one
   * delayed attempt, and it stops as soon as the helper reports success.
   */
  const scheduleRepin = (): void => {
    const win = getWindow();
    if (!win || win.isDestroyed()) return;
    // `getNativeWindowHandle` is a little-endian buffer of the HWND.
    const handle = win.getNativeWindowHandle();
    if (handle.length < 4) return;
    const hwnd = handle.length >= 8 ? handle.readBigUInt64LE(0) : BigInt(handle.readUInt32LE(0));
    if (hwnd === 0n) return;

    // Only one repin chain at a time.
    //
    // Reported: "it just crashes a lot."
    //
    // Every desktop switch started its own chain of six timers, and each tick
    // asked the helper to create a COM VirtualDesktopManager to answer which
    // desktop is current. A sweep that switched several desktops in a row
    // therefore had dozens of overlapping chains, each spawning COM objects
    // against a desktop the shell was still animating. Cancelling the previous
    // chain means the newest position always wins and at most one chain exists.
    if (repinTimer !== null) {
      clearTimeout(repinTimer);
      repinTimer = null;
    }

    let tries = 0;
    const attempt = (): void => {
      tries += 1;
      systemPointer.pinToCurrentDesktop(hwnd);
      // The shell animates the switch; keep re-pinning briefly so the window
      // lands on the desktop that is finally current.
      if (tries < 6) {
        repinTimer = setTimeout(attempt, 120);
      } else {
        repinTimer = null;
      }
    };
    attempt();
  };

  /**
   * Which capturable window belongs to the handle the fist is holding.
   *
   * Exact by handle first, because that is the only answer that cannot be wrong:
   * a capture source id is `window:<hwnd>:<n>`, and the PowerShell helper returns
   * the HWND it grabbed, so the two can simply be matched.
   *
   * The fallback is deliberately narrow. It used to take the first bright window
   * in the list, and when the grabbed handle was not enumerable it sent a
   * completely different one: the log showed a grab of `hwnd 329546` resolving to
   * `window:394942:0` "Task Switching". A wrong window is worse than a missing
   * one - the carry, the preview and the transfer would all be about the wrong
   * thing - so the fallback only applies when exactly one candidate exists.
   */
  const resolveGrabSource = async (hwnd: string): Promise<{ id: string; name: string } | null> => {
    const exactIn = (
      list: { id: string; name: string }[],
    ): { id: string; name: string } | null => {
      const exact =
        list.find((s) => s.id === `window:${hwnd}:0`) ??
        list.find((s) => s.id.startsWith(`window:${hwnd}:`));
      return exact ? { id: exact.id, name: exact.name } : null;
    };
    // The cached list answers the common case without touching the capturer,
    // which is what a grab needs: enumerating windows blocks the thread the
    // drag is being serviced on, so a grab used to freeze the hand for half a
    // second at the exact moment the window was picked up. It is a *filtered*
    // list, though (no black thumbnails), so it may legitimately not contain the
    // grabbed window - it must never answer with a different one.
    if (sourceCache) {
      const hit = exactIn(sourceCache);
      if (hit) return hit;
    }

    let sources: Awaited<ReturnType<typeof desktopCapturer.getSources>>;
    try {
      markPhase('listing windows for a grab');
      sources = await desktopCapturer.getSources({
        types: ['window'],
        thumbnailSize: { width: 320, height: 200 },
        fetchWindowIcons: false,
      });
      markPhase('idle');
    } catch (error) {
      log.warn('ipc', 'Could not list windows for the grabbed handle.', error);
      return null;
    }

    const named = sources.filter((s) => Boolean(s.name?.trim()));
    const exact = exactIn(named.map((s) => ({ id: s.id, name: s.name })));
    if (exact) return exact;

    const usable = named.filter((s) => {
      const size = s.thumbnail.getSize();
      if (size.width <= 0 || size.height <= 0) return false;
      if (s.name.startsWith('ORBIT')) return false;
      // Shell surfaces that are visible, titled and large enough to pass the
      // helper's own filter but are not a window the user can carry.
      if (SHELL_WINDOW_NAMES.has(s.name.trim().toLowerCase())) return false;
      return thumbnailBrightness(s.thumbnail) > BLACK_THUMBNAIL_MAX;
    });
    if (usable.length === 1) {
      const only = usable[0]!;
      log.warn('ipc', 'The grabbed window was not enumerable; using the only candidate.', {
        hwnd,
        source: only.id,
        name: only.name,
      });
      return { id: only.id, name: only.name };
    }
    log.warn('ipc', 'The grabbed window has no exact capture source; refusing to guess.', {
      hwnd,
      candidates: usable.map((s) => s.name).slice(0, 6),
    });
    return null;
  };

  const beginWindowDrag = (): void => {
    // Resolving *which* window the fist is holding must happen even when the
    // system pointer is off: with it off the window is not physically dragged,
    // but it is still captured and can still be sent to the iPad.
    const dragWindow = settings.prefs.systemPointer;
    // Capture the hand position now: the helper reply arrives a few frames
    // later, and using the position at reply time would jump the window.
    const grabX = lastPointer.x;
    const grabY = lastPointer.y;
    const token = ++windowGrabToken;
    // The grab targets the window the hand is pointing at, not the focused one.
    // `grabX/grabY` are the hand position at the moment of the grab, which is
    // what the cursor was showing then.
    const aimed = toScreenPoint(grabX, grabY);
    const request = systemPointer.grabWindow(
      process.pid,
      ownWindowHandle() ?? undefined,
      aimed,
    );
    void request.then((result) => {
      if (token !== windowGrabToken) return;
      if (!result) {
        log.warn('ipc', 'Grab found no window to move.');
        emit(EV.error, 'gesture', 'No window to move. Focus a window, then raise your fist again.');
        return;
      }
      if (result.kind === 'fullscreen') {
        // The window stayed in its own fullscreen even after F11. No drag can
        // move it, so fail visibly instead of drawing a carry ring around a
        // window that will not follow the hand - the reported "the box moves
        // but the window does not".
        log.warn('ipc', 'Grab refused a window that would not leave fullscreen.');
        gestureHud().flash('STILL FULLSCREEN', 'that window did not leave fullscreen, so it cannot be moved');
        return;
      }
      const target = result.target;
      log.info('ipc', 'Grabbed a window.', target);
      grabHwnd = target.hwnd;
      // The clamp that keeps the window on screen must use the display the
      // *grabbed* window is on, not the one ORBIT lives on. With a second
      // monitor, the old choice let the drag run to the wrong edge (or refused
      // to reach the other screen's) while the overlay followed the window.
      let grabWidth = Math.max(1, target.right - target.left);
      let grabHeight = Math.max(1, target.bottom - target.top);
      let grabLeft = target.left;
      let grabTop = target.top;
      // ORBIT's own window is pinned with Electron's `setBounds`, which takes
      // DIP, while the helper's `GetWindowRect` is DPI-virtualised physical
      // pixels. Mixing the two made every 16 ms tick re-apply a rectangle a few
      // percent off the real one, so the window resized continuously and its
      // text reflowed up and down - reported as "the text keeps glitching like
      // oscillating when I drag the app with my fist". Take the own window's
      // rectangle from Electron, so the pin matches what `getBounds` reports and
      // a tick is a no-op unless the hand actually moved.
      if (target.hwnd === ownWindowHandle()) {
        const own = getWindow();
        if (own && !own.isDestroyed()) {
          const ownBounds = own.getBounds();
          grabLeft = ownBounds.x;
          grabTop = ownBounds.y;
          grabWidth = Math.max(1, ownBounds.width);
          grabHeight = Math.max(1, ownBounds.height);
        }
      }
      const display = screen.getDisplayMatching({
        x: target.left,
        y: target.top,
        width: grabWidth,
        height: grabHeight,
      });
      windowDrag = {
        hwnd: target.hwnd,
        own: target.hwnd === ownWindowHandle(),
        left: grabLeft,
        top: grabTop,
        width: grabWidth,
        height: grabHeight,
        screenWidth: display.bounds.width,
        screenHeight: display.bounds.height,
        grabX: null,
        grabY: null,
        smoothX: null,
        smoothY: null,
        fromX: 0,
        fromY: 0,
        toX: null,
        toY: null,
        segmentStart: 0,
        segmentMs: 0,
        lastFrameAt: 0,
        sentX: Number.NaN,
        sentY: Number.NaN,
        overlayX: Number.NaN,
        overlayY: Number.NaN,
        screenLeft: display.bounds.x,
        screenTop: display.bounds.y,
        handedOff: false,
        // With the system pointer off the ring is still drawn (it shows what
        // was picked up) but `moveWindow` is never called for it.
        pinned: !dragWindow,
      };
      // Draw the "you are holding this" ring around the window that is about to
      // move. Sized from the bounds the helper just measured, then dragged along
      // with it below.
      carryIndicator().show({
        left: target.left,
        top: target.top,
        width: Math.max(1, target.right - target.left),
        height: Math.max(1, target.bottom - target.top),
      });
      // Re-fit the ring once the window has settled.
      //
      // The rectangle above is measured at the moment of the grab, and a
      // maximised window is restored at that same moment: the app can lay itself
      // out a frame or two later, so the grabbed width and height may describe
      // the window as it *was*. The ring is then a box around where the window
      // used to be - reported as "the box does not drop properly around the
      // window. It's way off." One measurement after the settle costs nothing and
      // puts the ring on the window that is actually on screen.
      // The local is what this callback is about: `windowDrag` may be nulled by
      // a release before the timer fires, and the assignment above is narrowed
      // only for this statement.
      const dragStart = windowDrag;
      if (dragStart === null) return;
      const dragHwnd = dragStart.hwnd;
      const dragIsOwn = dragStart.own;
      setTimeout(() => {
        if (windowDrag !== dragStart || dragHwnd === null) return;
        // ORBIT's own window is measured by Electron, never by the helper.
        //
        // The helper is DPI-unaware, so on a scaled display its rectangle is in
        // virtualised pixels and differs from the DIP rectangle `setBounds`
        // takes. Refitting the drag size from it made every grab adopt a rect a
        // few percent larger than the real one, which `pinOwnWindow` then
        // enforced - the window grew at each grab. Nothing here may resize it.
        if (dragIsOwn) {
          const own = getWindow();
          if (!own || own.isDestroyed()) return;
          const ownBounds = own.getBounds();
          dragStart.width = Math.max(1, ownBounds.width);
          dragStart.height = Math.max(1, ownBounds.height);
          carryIndicator().resize(dragStart.width, dragStart.height);
          return;
        }
        void systemPointer.bounds(dragHwnd).then((rect) => {
          if (windowDrag !== dragStart || !rect) return;
          const width = Math.max(1, rect.right - rect.left);
          const height = Math.max(1, rect.bottom - rect.top);
          if (
            Math.abs(width - dragStart.width) <= 1 &&
            Math.abs(height - dragStart.height) <= 1
          ) {
            return;
          }
          log.info('ipc', 'The grabbed window settled to a different size; refitting the ring.', {
            before: { width: dragStart.width, height: dragStart.height },
            after: { width, height },
            measured: { left: rect.left, top: rect.top },
          });
          // Size only. The drag position is owned by the hand from here on -
          // rewriting `left`/`top` mid-drag would apply the hand's movement
          // twice and make the window jump.
          dragStart.width = width;
          dragStart.height = height;
          carryIndicator().resize(width, height);
        });
      }, 220).unref?.();
      // Redraw the window at 60 Hz between hand samples. See stepWindowDrag.
      if (dragTimer === null) {
        dragTimer = setInterval(() => stepWindowDrag(), WINDOW_DRAG_TICK_MS);
        dragTimer.unref?.();
      }
      // Tell the renderer *which* window to capture, by handle.
      //
      // Reported: "it was a small black window with the title status." The
      // renderer used to choose its capture source itself, from the front of a
      // list it could not check, and a hidden helper window wins that race every
      // time. The helper already knows the HWND it grabbed and a capture source id
      // is `window:<hwnd>:0`, so the exact window is named instead of guessed.
      if (target.hwnd === ownWindowHandle()) {
        // Requested: "you shouldn't be able to transfer this window to the iPad,
        // otherwise it would get very confusing." The window can be dragged - it
        // is grabbed and moved like any other - but it is never captured, so no
        // panel is created and no release can send it across.
        log.info('ipc', 'Grabbed ORBIT itself; it cannot be sent to the iPad.');
        gestureHud().flash('ORBIT STAYS HERE', 'its own window cannot be sent to the iPad');
        return;
      }
      void resolveGrabSource(target.hwnd).then((source) => {
        if (token !== windowGrabToken) return;
        if (!source) {
          log.warn('ipc', 'The grabbed window has no capture source.', { hwnd: target.hwnd });
          emit(EV.grabTarget, { hwnd: target.hwnd, sourceId: null, title: '' });
          return;
        }
        log.info('ipc', 'Grab target resolved.', { hwnd: target.hwnd, source: source.id, name: source.name });
        emit(EV.grabTarget, { hwnd: target.hwnd, sourceId: source.id, title: source.name });
      });
    });
  };

  /**
   * Map a normalised hand position onto the coordinate space `SetCursorPos` uses.
   *
   * The hand coords are fractions of the screen the user is facing, which is the
   * one ORBIT is on.
   *
   * These must be *DIP* (logical) pixels, not physical ones. `dipToScreenPoint`
   * returns physical pixels, and `SetCursorPos` on a DPI-unaware process — which
   * the PowerShell helper is — interprets its arguments in the virtualised
   * logical space. At 125% scaling those differ by 1.25x: asking for the physical
   * (1875, 1000) put the OS cursor at (1500, 800), and a click aimed at the
   * bottom-right landed off-screen and hit nothing.
   *
   * `display.bounds` is already in DIPs and is the same space the helper sees
   * (measured: 1536x864 on a 1920x1080 display at 125%), so it needs no
   * conversion at all.
   */
  const toScreenPoint = (x: number, y: number): { x: number; y: number } => {
    const win = getWindow();
    // The *primary* display, not the one ORBIT happens to be on.
    //
    // Reported: "whenever i try clicking on the taskbar to open an app it
    // doesn't work. I can see it clicking but it doesn't open."
    //
    // The taskbar lives at the edge of the primary display. Mapping the hand
    // onto whichever display held the ORBIT window meant that on a multi-monitor
    // machine - or with ORBIT restored onto a different screen - a hand at the
    // bottom of the frame resolved to the bottom of *that* screen, which has no
    // taskbar on it. The click was real, it just landed on empty desktop.
    //
    // `bounds` is deliberately used rather than `workArea`: the work area stops
    // above the taskbar, so clamping to it made the taskbar itself unreachable
    // even on a single monitor.
    const display = screen.getPrimaryDisplay();
    const bounds = display.bounds;
    // The arithmetic lives in `hand-mapping` so it can be checked without a
    // window; see `screenPointForHand` for why the last row and column are
    // included in the clamp.
    return screenPointForHand(bounds, x, y, SCREEN_EDGE_INSET);
  };

  /**
   * True when a point falls on ORBIT's own minimise/maximise/close buttons.
   *
   * Reported: "it crashes immediately after it boots."
   *
   * The log showed a gesture press at exactly the top-right corner of the screen
   * 0.5 s after startup, followed by "Window closed" and a clean quit - not a
   * crash at all. The hand cursor had been clamped into that corner, and the
   * top-right corner of a maximised window *is* its close button. The process was
   * doing exactly what it was told.
   *
   * The service no longer emits a position before it has learned a neutral
   * point, which is what put the cursor there. This is the second line of
   * defence: a hand-driven click can never press a control that quits the app it
   * is being used to control. Only ORBIT's own window is affected, and only while
   * it has focus, so clicking another app's title bar still works.
   */
  /**
   * ORBIT's own main window, as a decimal handle string.
   *
   * The helper skips this process's windows so the click-through overlays can
   * never be grabbed - which also made ORBIT itself ungrabbable. This handle is
   * passed back to the helper as the one exception.
   */
  const ownWindowHandle = (): string | null => {
    const win = getWindow();
    if (!win || win.isDestroyed()) return null;
    try {
      const buffer = win.getNativeWindowHandle();
      // Windows pointers are 8 bytes little-endian on x64 and 4 on ia32.
      const value =
        buffer.length >= 8 ? buffer.readBigUInt64LE(0) : BigInt(buffer.readUInt32LE(0));
      return value.toString();
    } catch (error) {
      log.warn('ipc', 'Could not read the app window handle.', error);
      return null;
    }
  };

  /**
   * Which of ORBIT's own caption buttons a point lands on, if any.
   *
   * Only called once `ownFrameHit` has established that the point is inside the
   * caption, so this is purely the horizontal split of the button cluster.
   * Reported: "even minimizing doesn't work (although I wish it did)". The older
   * band-wide guard swallowed all three buttons; Close is the only one a hand
   * must never press.
   */
  const ownCaptionButton = (
    point: { x: number; y: number },
  ): 'close' | 'maximize' | 'minimize' | null => {
    const win = getWindow();
    // No focus guard here: `ownFrameHit` has already proved the press belongs
    // to ORBIT's own caption, and an unfocused press is focused in-process by
    // its caller before this runs.
    if (!win || win.isDestroyed() || win.isMinimized()) return null;
    const bounds = win.getBounds();
    const fromRight = bounds.x + bounds.width - point.x;
    // The whole cluster is `CAPTION_BUTTONS_WIDTH` wide, and each button inside
    // it is about `CAPTION_BUTTON_WIDTH`. Anything right of the cluster is not a
    // caption button at all.
    if (fromRight < 0 || fromRight > CAPTION_BUTTONS_WIDTH) return null;
    if (fromRight <= CAPTION_BUTTON_WIDTH) return 'close';
    if (fromRight <= CAPTION_BUTTON_WIDTH * 2) return 'maximize';
    return 'minimize';
  };

  /**
   * The latest answer to "does ORBIT own the top-level window at this point?".
   *
   * Needed only while ORBIT is unfocused. A pinch on the visible top bar must
   * be handled in-process, because forwarding it to Windows starts the modal
   * move loop and freezes the pointer. But a pinch aimed at a window that
   * covers that point must reach that window, and ORBIT's rectangle says
   * nothing about z-order. The pointer helper reports the window under the
   * point by process id; the answer is cached for the hover before a pinch, so
   * the press itself never waits on a round trip.
   */
  let ownPointProbe: OwnPointProbe | null = null;
  let ownPointProbeInFlight = false;

  /**
   * Keep the ownership answer warm while ORBIT is under the hand.
   *
   * Called from the pointer stream, never the press. One query per 200 ms is
   * invisible on the helper's serial loop and covers both a still hand and a
   * window moving underneath it. It runs even while ORBIT is focused: the
   * answer is what makes the *first* pinch after focus moves to another app
   * safe, and a hand hovering over ORBIT has already paid for it.
   */
  const refreshOwnPointProbe = (point: { x: number; y: number }): void => {
    const win = getWindow();
    if (!win || win.isDestroyed() || win.isMinimized() || !win.isVisible()) {
      return;
    }
    const bounds = win.getBounds();
    if (
      point.x < bounds.x ||
      point.x > bounds.x + bounds.width ||
      point.y < bounds.y ||
      point.y > bounds.y + bounds.height
    ) {
      return;
    }
    if (ownPointProbeInFlight) return;
    if (!needsOwnProbe(ownPointProbe, point, Date.now())) return;
    ownPointProbeInFlight = true;
    void systemPointer
      .ownsPoint(point.x, point.y)
      .then((owns) => {
        ownPointProbe = { x: point.x, y: point.y, owns, at: Date.now() };
      })
      .catch(() => undefined)
      .finally(() => {
        ownPointProbeInFlight = false;
      });
  };

  /**
   * Which part of ORBIT's own non-client frame a screen point falls on.
   *
   * This is pure geometry: it says nothing about whether ORBIT is the window on
   * top. `handleOwnFramePress` adds that proof before a press may be claimed.
   */
  const ownFrameZone = (point: { x: number; y: number }): 'caption' | 'resize' | null => {
    const win = getWindow();
    if (!win || win.isDestroyed() || win.isMinimized() || !win.isVisible()) {
      return null;
    }
    const bounds = win.getBounds();
    if (
      point.x < bounds.x ||
      point.x > bounds.x + bounds.width ||
      point.y < bounds.y ||
      point.y > bounds.y + bounds.height
    ) {
      return null;
    }

    const content = win.getContentBounds();
    const frameTop = content.y - bounds.y;
    const frameLeft = content.x - bounds.x;
    const frameRight = bounds.x + bounds.width - (content.x + content.width);
    const frameBottom = bounds.y + bounds.height - (content.y + content.height);

    // The caption is everything above the client area. Fall back to the nominal
    // band if a frameless/hidden-frame window reports no measurable frame.
    if (frameTop >= 8 && point.y <= content.y) return 'caption';
    if (frameTop < 8 && point.y <= bounds.y + CAPTION_BAND) return 'caption';

    // A real frame is non-zero on every side. Clamp so a maximised window, whose
    // frame is pushed off-screen, cannot produce a negative band.
    const pad = (value: number): number => Math.max(0, value);
    if (
      point.x <= bounds.x + pad(frameLeft) ||
      point.x >= bounds.x + bounds.width - pad(frameRight) ||
      point.y <= bounds.y + pad(frameTop) ||
      point.y >= bounds.y + bounds.height - pad(frameBottom)
    ) {
      return 'resize';
    }

    return null;
  };

  /**
   * Handle a hand press that lands on ORBIT's own non-client frame.
   *
   * Returns true when the press was consumed and must not reach Windows. This is
   * deliberately in-process: Minimize and Maximize are applied with the Electron
   * API, and every other part of the frame (the title text, the resize border)
   * is dropped. Forwarding any of it as a synthetic click is what caused the
   * modal loop and the freeze.
   *
   * Close is still refused; a hand must never quit the app that is driving it.
   */
  const handleOwnFramePress = (
    point: { x: number; y: number },
    hand: { x: number; y: number } | null = null,
  ): boolean => {
    const zone = ownFrameZone(point);
    if (zone === null) return false;
    const win = getWindow();
    if (!win || win.isDestroyed()) return false;

    // Proving the press belongs to ORBIT's frame matters most when ORBIT is
    // unfocused: forwarding it would enter Windows' modal move/resize loop on
    // this thread and freeze everything. Focus proves it outright. Otherwise
    // the pointer helper's answer about the top-level window under the point
    // decides:
    //   * a fresh YES claims the press for an in-process drag/resize;
    //   * a fresh NO means another window covers the point, so the press must
    //     reach that window and is forwarded;
    //   * no answer is not a licence to risk the freeze. That press is dropped
    //     (once, and logged) rather than sent into a modal loop blind.
    if (!win.isFocused() && !probeCovers(ownPointProbe, point, Date.now())) {
      if (probeDenies(ownPointProbe, point, Date.now())) return false;
      log.info('ipc', "Dropped a press on ORBIT's frame before the window under it was known.", {
        ...point,
        zone,
      });
      return true;
    }

    // The hit (focus, or a positive top-window probe) has already established
    // that this press belongs to ORBIT. Activate it in-process so the first
    // pinch on an unfocused top bar focuses and acts, instead of being
    // forwarded to Windows, which would start the modal loop.
    if (!win.isFocused()) win.focus();

    if (zone === 'caption') {
      const button = ownCaptionButton(point);
      if (button === 'close') {
        log.warn('ipc', "Refused a hand click on ORBIT's own Close button.", point);
        gestureHud().flash('CLOSE BUTTON', 'the hand cannot close ORBIT · use the mouse');
        return true;
      }
      if (button === 'minimize') {
        log.info('ipc', "Hand click on ORBIT's own minimize button; minimizing in-process.", point);
        win.minimize();
        return true;
      }
      if (button === 'maximize') {
        const maximized = win.isMaximized();
        log.info(
          'ipc',
          `Hand click on ORBIT's own maximize button; ${maximized ? 'restoring' : 'maximizing'} in-process.`,
          point,
        );
        if (maximized) win.unmaximize();
        else win.maximize();
        return true;
      }
      // The empty part of the caption is the title bar: a pinch held here drags
      // the window in-process. A synthetic press cannot do it - see below.
      if (hand !== null) {
        const bounds = win.getBounds();
        const display = screen.getDisplayMatching(bounds);
        // The OS cursor is read back rather than derived from the hand: the
        // pointer's own smoothing and drift absorb put it a few pixels from the
        // raw map, and that is the point the user is actually looking at.
        const cursorPoint = screen.getCursorScreenPoint();
        ownCaptionDrag = {
          grabX: hand.x,
          grabY: hand.y,
          startedAt: Date.now(),
          left: bounds.x,
          top: bounds.y,
          width: bounds.width,
          height: bounds.height,
          startedMaximized: win.isMaximized(),
          cursorOffsetX: cursorPoint.x - bounds.x,
          cursorOffsetY: cursorPoint.y - bounds.y,
          screenLeft: display.bounds.x,
          screenTop: display.bounds.y,
          screenWidth: display.bounds.width,
          screenHeight: display.bounds.height,
          smoothX: bounds.x,
          smoothY: bounds.y,
          sentX: bounds.x,
          sentY: bounds.y,
          fromX: bounds.x,
          fromY: bounds.y,
          toX: bounds.x,
          toY: bounds.y,
          segmentStart: 0,
          segmentMs: 0,
          lastFrameAt: 0,
          timer: null,
        };
        log.info('ipc', "Started dragging ORBIT's own window from its caption.", {
          ...point,
          bounds: { x: bounds.x, y: bounds.y },
        });
      }
      return true;
    }

    // The resize border. A synthetic press there enters Windows' modal resize
    // loop inside ORBIT and freezes the app, so it is never forwarded. It is
    // applied in-process instead, exactly like the caption: reported as "before
    // you could just drag the window up and enlarge it ... now that feature does
    // not work", which was this branch dropping every border press.
    if (zone === 'resize') {
      if (hand === null) {
        log.debug('ipc', "Ignored a hand press on ORBIT's own resize border.", {
          ...point,
          hit: zone,
        });
        return true;
      }
      beginOwnResize(win, point);
      log.info('ipc', "Started resizing ORBIT's own window.", { ...point, hit: zone });
      return true;
    }
    log.debug('ipc', "Ignored a hand press on ORBIT's own window frame.", { ...point, hit: zone });
    return true;
  };

  /**
   * Start an in-process resize from whichever border or corner was pressed.
   *
   * Windows' own modal resize loop may not be entered on this thread (it blocks
   * every timer and socket the app runs on - the same freeze the caption press
   * caused), so the rectangle is computed here and applied with `setBounds` at
   * 60 Hz. The pressed edge(s) follow the hand; the opposite edge stays put.
   */
  const beginOwnResize = (win: BrowserWindow, point: { x: number; y: number }): void => {
    const bounds = win.getBounds();
    const content = win.getContentBounds();
    // The frame around the content: the title bar on top and a thin border on
    // the other sides. A press lands on an edge when it is within the frame
    // plus a comfortable margin, so a pinch a few pixels inside the content
    // still grabs the border the way a mouse would.
    const frameLeft = Math.max(2, content.x - bounds.x);
    const frameTop = Math.max(2, content.y - bounds.y);
    const frameRight = Math.max(2, bounds.x + bounds.width - (content.x + content.width));
    const frameBottom = Math.max(2, bounds.y + bounds.height - (content.y + content.height));
    const grasp = 14;
    const edges = {
      left: point.x <= bounds.x + frameLeft + grasp,
      right: point.x >= bounds.x + bounds.width - frameRight - grasp,
      top: point.y <= bounds.y + frameTop + grasp,
      bottom: point.y >= bounds.y + bounds.height - frameBottom - grasp,
    };
    if (!edges.left && !edges.right && !edges.top && !edges.bottom) return;
    ownResize = {
      edges,
      grabX: point.x,
      grabY: point.y,
      start: bounds,
    };
  };

  /**
   * One frame of the in-process resize: the pressed edges follow the pointer.
   *
   * Sizes are clamped to the window's minimum so a pinch held near the left or
   * top border cannot invert the rectangle.
   */
  const stepOwnResize = (point: { x: number; y: number }): void => {
    const resize = ownResize;
    if (resize === null) return;
    const win = getWindow();
    if (!win || win.isDestroyed()) {
      ownResize = null;
      return;
    }
    const [minWidth, minHeight] = win.getMinimumSize() as [number, number];
    const start = resize.start;
    let left = start.x;
    let top = start.y;
    let right = start.x + start.width;
    let bottom = start.y + start.height;
    if (resize.edges.left) left = Math.round(start.x + (point.x - resize.grabX));
    if (resize.edges.top) top = Math.round(start.y + (point.y - resize.grabY));
    if (resize.edges.right) right = Math.round(start.x + start.width + (point.x - resize.grabX));
    if (resize.edges.bottom) bottom = Math.round(start.y + start.height + (point.y - resize.grabY));
    if (right - left < minWidth) {
      if (resize.edges.left) left = right - minWidth;
      else right = left + minWidth;
    }
    if (bottom - top < minHeight) {
      if (resize.edges.top) top = bottom - minHeight;
      else bottom = top + minHeight;
    }
    const width = right - left;
    const height = bottom - top;
    if (![left, top, width, height].every((v) => Number.isFinite(v))) {
      // Never leave a non-finite sample in charge of the frame: the mode would
      // be non-null forever and the cursor would never be aimed again.
      log.warn('ipc', 'Ended an ORBIT window resize on a non-finite sample.', {
        left,
        top,
        width,
        height,
      });
      endOwnResize();
      return;
    }
    if (win.isMaximized()) win.unmaximize();
    markPhase('own window resize setBounds');
    win.setBounds({ x: left, y: top, width, height }, false);
    markPhase('idle');
  };

  const endOwnResize = (): void => {
    if (ownResize === null) return;
    ownResize = null;
  };

  /**
   * When the last pointer frame arrived.
   *
   * The in-process modes - the caption drag and the border resize - each take
   * over the pointer stream and `return` before `aimCursor`, on purpose: the
   * window follows the hand and the cursor should not race it across the screen.
   * That makes the stream itself the thing that keeps them alive, so a stream
   * that stops must end them. It has happened twice: a timer that threw on every
   * tick, and a pinch whose release never arrived. Either way the mode stayed
   * non-null, every later frame was swallowed, and the cursor was stuck for good
   * - reported as an "invisible box" that cannot reach the right or bottom edge,
   * with dictation dead at the same time because the gesture machine was still
   * holding the grab.
   */
  let lastPointerFrameAt = 0;
  const MODE_STALL_MS = 1200;
  const modeWatchdog = setInterval(() => {
    if (lastPointerFrameAt === 0) return;
    if (Date.now() - lastPointerFrameAt < MODE_STALL_MS) return;
    if (ownCaptionDrag === null && ownResize === null) return;
    log.warn('ipc', 'The hand stopped reporting; releasing the in-process window mode.', {
      caption: ownCaptionDrag !== null,
      resize: ownResize !== null,
    });
    endOwnCaptionDrag();
    endOwnResize();
    stopCursorLoop();
  }, 500);
  modeWatchdog.unref?.();

  /**
   * How far the hand must move on the caption before ORBIT's window follows.
   *
   * The same click-vs-drag rule as the pointer, in frame units: for the first
   * `HAND_CLICK_SETTLE_MS` after the press a pinch's own palm drift must not
   * nudge the window (the press is still a click on the caption, which does
   * nothing), and only a deliberate move after that starts the drag.
   */
  const ownCaptionSlop = (drag: { startedAt: number }, now: number): number =>
    now - drag.startedAt < HAND_CLICK_SETTLE_MS ? HAND_CLICK_SLOP : HAND_DRAG_SLOP;

  /**
   * Draw one tick of the in-process caption drag at the interpolated position.
   *
   * The 60 Hz timer used to call this directly, and a single non-finite number
   * reaching `win.setPosition` threw out of the timer callback. Because the
   * interval was never cleared, the exception repeated forever, `ownCaptionDrag`
   * stayed non-null, and the pointer frame handler kept taking its
   * "a caption drag owns the frame" early return - which stops the cursor loop
   * and drops the frame. The visible result was exactly the reported "invisible
   * box around the cursor that never reaches the screen edges", starting the
   * moment a caption pinch had been tried. Every path here therefore has to end
   * the drag and give the cursor back rather than throw.
   */
  const drawOwnCaptionDrag = (now = Date.now()): void => {
    const drag = ownCaptionDrag;
    if (drag === null) return;
    if (drag.timer === null) {
      // The timer is cleared by `endOwnCaptionDrag`; this only stops a stray tick.
      return;
    }
    const win = getWindow();
    if (!win || win.isDestroyed()) {
      endOwnCaptionDrag();
      endOwnResize();
      return;
    }
    try {
      const point = segmentPoint(
        { x: drag.fromX, y: drag.fromY },
        { x: drag.toX, y: drag.toY },
        drag.segmentStart,
        drag.segmentMs,
        now,
      );
      // A landmark glitch, a bad display metric or a stale segment can all make
      // one of these non-finite. `setPosition` cannot take that, so bail out
      // without touching the window and let the next good sample rebuild the
      // segment (see `stepOwnCaptionDrag`).
      if (!Number.isFinite(point.x) || !Number.isFinite(point.y)) return;
      drag.smoothX = point.x;
      drag.smoothY = point.y;
      // Same rule as a fist grab: ORBIT's own window is dragged in-process, so
      // this clamp is its only bound and it must stay fully reachable.
      const clamped = clampWindowDrag(point.x, point.y, drag, true);
      const x = Math.round(clamped.x);
      const y = Math.round(clamped.y);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      if (x === drag.sentX && y === drag.sentY) return;
      drag.sentX = x;
      drag.sentY = y;
      // Same pin as a fist grab: moving by position alone let the window grow
      // while it travelled, so the rectangle it was dragged in was not the one
      // it ended up with. Re-asserting the grab-time size makes it a move.
      pinOwnWindow(drag, x, y);
      // Carry the cursor with the window, the way a real caption press does.
      //
      // Windows moves both together because it owns the move loop; this in-process
      // drag only moves the window, so without this the pointer stayed put while
      // the window ran away from it. The offset is fixed at the press point, so
      // the cursor keeps the same spot on the caption for the whole drag.
      const cursorX = Math.round(x + drag.cursorOffsetX);
      const cursorY = Math.round(y + drag.cursorOffsetY);
      if (Number.isFinite(cursorX) && Number.isFinite(cursorY)) {
        systemPointer.place(cursorX, cursorY);
      }
    } catch (err) {
      // Anything the window or the helper rejects ends the drag instead of
      // poisoning the interval. The cursor loop is live again on the next
      // pointer frame because `ownCaptionDrag` is null by then.
      log.warn('ipc', "ORBIT's own caption drag failed; ending it.", err);
      endOwnCaptionDrag();
      endOwnResize();
    }
  };

  /** Stop an in-process caption drag; safe to call when none is running. */
  const endOwnCaptionDrag = (): void => {
    const drag = ownCaptionDrag;
    if (drag === null) return;
    ownCaptionDrag = null;
    if (drag.timer !== null) clearInterval(drag.timer);
  };

  /**
   * Move ORBIT's own window with the hand while a caption pinch is held.
   *
   * Uses `setPosition` rather than a Win32 move: a real non-client press would
   * enter this thread's modal move loop and freeze every timer and socket the
   * app runs on. The gain is the window drag's own, and the motion is drawn at
   * 60 Hz between hand samples for the same reason: a window that only moved
   * when a sample arrived stepped at the landmarker's 10-27 Hz.
   */
  const stepOwnCaptionDrag = (hand: { x: number; y: number }, now: number): void => {
    const drag = ownCaptionDrag;
    if (drag === null) return;
    if (!Number.isFinite(hand.x) || !Number.isFinite(hand.y)) return;
    const dx = hand.x - drag.grabX;
    const dy = hand.y - drag.grabY;
    if (!Number.isFinite(dx) || !Number.isFinite(dy)) return;
    // Below the slop the press is still a click on the caption, which does
    // nothing - the window must not creep while the fingers close.
    if (Math.hypot(dx, dy) < ownCaptionSlop(drag, now)) return;

    // A real move on a maximized window restores it before anything is
    // calculated from the old origin.
    //
    // The maximized rectangle starts at the invisible frame corner (-8,-8 on
    // Windows) and is as large as the display. Keeping that origin made the
    // first downward sample still look like a push through the display top, so
    // the maximize branch below fired again and ended the drag: the reported
    // freeze followed by the window snapping back to maximum size. Restore to
    // the normal rectangle, keep the cursor at the same fraction of the
    // caption, and let the next sample drag from there.
    if (drag.startedMaximized) {
      const win = getWindow();
      if (!win || win.isDestroyed()) {
        endOwnCaptionDrag();
        return;
      }
      const normal = win.getNormalBounds();
      if (
        !Number.isFinite(normal.width) ||
        !Number.isFinite(normal.height) ||
        normal.width < 1 ||
        normal.height < 1
      ) {
        // No usable normal rectangle: stop rather than shrink the window to a
        // sliver. The next press can try again.
        endOwnCaptionDrag();
        return;
      }
      const anchor = captionDragOriginOnRestore(drag, normal);
      // The restored rectangle can be on a different display from the maximized
      // one. The clamp and the push-to-top rule must use the display the window
      // is now on, not the one it covered a moment ago.
      const restoredDisplay = screen.getDisplayMatching({
        x: anchor.left,
        y: anchor.top,
        width: anchor.width,
        height: anchor.height,
      });
      drag.screenLeft = restoredDisplay.bounds.x;
      drag.screenTop = restoredDisplay.bounds.y;
      drag.screenWidth = restoredDisplay.bounds.width;
      drag.screenHeight = restoredDisplay.bounds.height;
      win.unmaximize();
      markPhase('own window restore setBounds');
      win.setBounds(
        { x: anchor.left, y: anchor.top, width: anchor.width, height: anchor.height },
        false,
      );
      markPhase('idle');
      drag.left = anchor.left;
      drag.top = anchor.top;
      drag.width = anchor.width;
      drag.height = anchor.height;
      drag.cursorOffsetX = anchor.cursorOffsetX;
      drag.cursorOffsetY = anchor.cursorOffsetY;
      drag.grabX = hand.x;
      drag.grabY = hand.y;
      drag.smoothX = anchor.left;
      drag.smoothY = anchor.top;
      drag.sentX = anchor.left;
      drag.sentY = anchor.top;
      drag.fromX = anchor.left;
      drag.fromY = anchor.top;
      drag.toX = anchor.left;
      drag.toY = anchor.top;
      drag.segmentStart = now;
      drag.segmentMs = 0;
      drag.lastFrameAt = now;
      // Use the drag slop for the next sample, not the click-settle slop: the
      // user has already made a deliberate move.
      drag.startedAt = now - HAND_CLICK_SETTLE_MS;
      drag.startedMaximized = false;
      systemPointer.place(anchor.left + anchor.cursorOffsetX, anchor.top + anchor.cursorOffsetY);
      return;
    }

    const gap = drag.lastFrameAt === 0 ? 60 : now - drag.lastFrameAt;
    drag.lastFrameAt = now;
    drag.segmentMs = segmentDuration(gap);
    drag.segmentStart = now;
    drag.fromX = drag.smoothX;
    drag.fromY = drag.smoothY;
    drag.toX = drag.left + dx * drag.screenWidth * WINDOW_DRAG_GAIN;
    drag.toY = drag.top + dy * drag.screenHeight * WINDOW_DRAG_GAIN;
    // Pushing the caption past the top of its display maximizes the window, the
    // way a native caption drag snaps. The in-process drag cannot ask Windows to
    // do this - entering its modal move loop would freeze every timer and socket
    // the app runs on - so it is applied directly. The target is checked before
    // the clamp because the clamp pins the window's origin to the display top.
    if (drag.toY <= drag.screenTop) {
      const win = getWindow();
      if (win && !win.isDestroyed() && !win.isMaximized()) {
        endOwnCaptionDrag();
        win.maximize();
        log.info('ipc', "Maximized ORBIT's own window by pushing its caption to the top.");
        return;
      }
    }
    // A segment that starts or ends on a non-finite number would only be
    // rejected in the draw, leaving the window behind the hand. Drop the
    // sample instead; the next good one re-anchors from the current position.
    if (
      !Number.isFinite(drag.fromX) ||
      !Number.isFinite(drag.fromY) ||
      !Number.isFinite(drag.toX) ||
      !Number.isFinite(drag.toY) ||
      !Number.isFinite(drag.segmentMs)
    ) {
      return;
    }
    if (drag.timer === null) {
      drag.timer = setInterval(() => {
        if (ownCaptionDrag === null) return;
        drawOwnCaptionDrag();
      }, WINDOW_DRAG_TICK_MS);
      drag.timer.unref?.();
    }
    drawOwnCaptionDrag(now);
  };

  /**
   * Whether a screen point lands on ORBIT's own window.
   *
   * Used while the window switcher is open: the switcher holds Alt down, so a
   * click that reaches the desktop is applied to whichever window the switcher
   * would activate, which is not necessarily the one under the cursor. A click
   * inside ORBIT's own window cannot do that - it is ORBIT's own UI, and the
   * window previews and their caption buttons live there.
   */
  const pointInOwnWindow = (point: { x: number; y: number }): boolean => {
    const win = getWindow();
    if (!win || win.isDestroyed() || win.isMinimized() || !win.isVisible()) return false;
    const bounds = win.getBounds();
    return (
      point.x >= bounds.x &&
      point.x <= bounds.x + bounds.width &&
      point.y >= bounds.y &&
      point.y <= bounds.y + bounds.height
    );
  };

  const status = (): OrbitStatus => ({
    link: linkState,
    desktop: client.device,
    session: client.session,
    pairing: client.pairing,
    receivers: client.session?.receivers ?? [],
    lastError: lastError,
    sources: [],
  });

  let linkState: OrbitStatus['link'] = 'connecting';
  let lastError: OrbitStatus['lastError'] = null;

  client.on('status', (state: OrbitStatus['link']) => {
    linkState = state;
    emit(EV.status, status());
  });

  client.on('tabletGaze', (looking: boolean | null) => {
    // Timestamp on receipt, not from the iPad's clock: a tablet whose clock is
    // minutes ahead would otherwise look "fresh" forever and keep control after
    // it had gone away. The wire `at` is only a diagnostic.
    const changed = tabletGaze.looking !== looking;
    tabletGaze = { looking, at: Date.now() };
    if (changed) {
      tabletGazeChangedAt = Date.now();
      log.info('ipc', 'Tablet gaze changed.', { looking });
    }
    // The iPad taking over is the moment the laptop must let go of the mouse.
    // A held drag that crossed screens would otherwise continue invisibly on
    // the laptop while the user is looking at the iPad.
    //
    // It must *not* let go of the carry. `endWindowDrag` stops the physical
    // Win32 move; `grabHeld` is what says "a window is still in the user's
    // hand", and the whole transfer gesture depends on it surviving the head
    // turn. Clearing it here meant looking at the iPad cancelled the very thing
    // the user was about to complete.
    if (looking === true) {
      releaseOsPointer();
      endWindowDrag();
      // The ring stays - the window is still in the hand - but it now says what
      // the next move is, which is the one thing the user could not see.
      if (grabHeld) carryIndicator().setState('aim');
    } else if (grabHeld) {
      carryIndicator().setState('hold');
    }
    // A fresh opinion does not overwrite `lastPointer.gaze` any more.
    //
    // That value is now only what the *laptop* router said. Writing the iPad's
    // opinion into it let a tablet that saw a face all session keep answering
    // for the laptop, which froze the OS cursor in bursts. The iPad is consulted
    // through `tabletGaze` (and `tabletGazeFresh`) only when the laptop has no
    // opinion, so there is nothing to latch here.
  });
  /**
   * The iPad's hand opened (or closed) in front of it.
   *
   * This is the half of the carry gesture the laptop physically cannot observe:
   * "grab it while looking at the laptop, look at the iPad, then open your hand".
   * While the user is looking at the tablet the laptop's webcam has no face to
   * track, so the service stops emitting gestures entirely and `window.release`
   * never arrives. The tablet does have the hand in view, so it reports the
   * change and the transfer is completed here.
   *
   * Only a fist -> open transition counts, and only while a carry is actually
   * held, so an idle hand in front of the iPad sends nothing.
   */
  client.on('tabletFist', (fist: boolean) => {
    const previousAt = tabletFistAt;
    tabletFist = fist;
    tabletFistAt = Date.now();
    if (fist) {
      if (grabHeld) {
        tabletSawFist = true;
        // The user is at the iPad with the hand still closed. Restart the wait
        // so the "never confirmed" timer cannot expire while they are deciding;
        // opening the hand is what completes the transfer.
        if (!windowDrag) armCarryWait();
      }
      return;
    }
    log.debug('ipc', 'iPad reports the hand open.', {
      carrying: grabHeld,
      afterFistFor: previousAt === 0 ? null : tabletFistAt - previousAt,
    });
    if (!grabHeld) return;
    if (!tabletSawFist) {
      // A hand that was never seen closed cannot have opened.
      log.debug('ipc', 'Ignored an iPad release: no fist was seen in this carry.');
      return;
    }
    // A fist seen closed and then opened *by the iPad* is the transfer. See
    // `tabletFistCompletesHandoff` for why a live gaze is not required here.
    const completes = tabletFistCompletesHandoff({
      grabHeld,
      sawFist: tabletSawFist,
    });
    if (!completes) return;
    handOffToTablet('tablet-fist');
  });
  /**
   * Move the real cursor to a position on the window the iPad is showing.
   *
   * Requested: "my hand movements should not control a dummy cursor. It should
   * control a working one." The iPad's cursor used to be a drawing with DOM
   * events dispatched under it; that can press ORBIT's own buttons but cannot
   * operate a real application. So a position inside the panel is mapped onto the
   * window's actual bounds and the Windows cursor is moved there.
   */
  client.on('remotePointer', (panelId: string, x: number, y: number, kind: string) => {
    const hwnd = castWindows.get(panelId);
    if (!hwnd) return;
    lastRemotePointerAt = Date.now();
    const cached = remoteRectCache.get(panelId);
    const fresh = kind === 'down' || kind === 'up';
    const bounds =
      !fresh && cached && Date.now() - cached.at < REMOTE_RECT_TTL_MS
        ? Promise.resolve(cached.rect)
        : systemPointer.bounds(hwnd).then((rect) => {
            if (rect) remoteRectCache.set(panelId, { rect, at: Date.now() });
            return rect;
          });
    void bounds.then((rect) => {
      if (!rect) {
        // The window is gone (closed, or on another desktop). Forget it rather
        // than aiming clicks at a stale rectangle.
        castWindows.delete(panelId);
        remoteRectCache.delete(panelId);
        return;
      }
      const width = Math.max(1, rect.right - rect.left);
      const height = Math.max(1, rect.bottom - rect.top);
      const px = Math.round(rect.left + x * width);
      const py = Math.round(rect.top + y * height);
      if (kind === 'down') {
        systemPointer.place(px, py);
        systemPointer.press(px, py);
        osPressed = true;
        return;
      }
      if (kind === 'up') {
        systemPointer.place(px, py);
        if (osPressed) {
          osPressed = false;
          systemPointer.release();
        }
        return;
      }
      systemPointer.place(px, py);
    });
  });

  /**
   * Type on the iPad, into the window on the iPad.
   *
   * The window is focused first: a keystroke has no position, so unlike a click
   * there is nothing that tells the shell which window it was meant for.
   */
  client.on('remoteKey', (panelId: string, text?: string, key?: string) => {
    const hwnd = castWindows.get(panelId);
    if (!hwnd) return;
    systemPointer.focus(hwnd);
    if (text) systemPointer.typeText(text);
    if (key) systemPointer.pressKey(key);
  });

  client.on('welcome', ({ session: s, pairing }) => {
    if (pairing) emit(EV.pairing, pairing);
    emit(EV.status, { ...status(), session: s, pairing: pairing ?? client.pairing });
  });
  client.on('session', (s) => emit(EV.status, { ...status(), session: s }));
  client.on('pairing', (p) => emit(EV.pairing, p));
  client.on('error', (code: string, message: string) => {
    lastError = { code, message, at: Date.now() };
    emit(EV.error, code, message);
    emit(EV.status, status());
  });
  client.on('workspace', (msg) => {
    if (msg.t === 'server.workspace') emit(EV.workspace, msg.state);
  });
  client.on('panelSelect', (id: string) => emit(EV.panelSelect, id));
  client.on('panelClose', (id: string) => {
    castWindows.delete(id);
    remoteRectCache.delete(id);
    emit(EV.panelClose, id);
  });
  client.on('panelReturn', (id: string) => {
    castWindows.delete(id);
    remoteRectCache.delete(id);
    emit(EV.panelReturn, id);
  });
  client.on('panelMove', (id: string, rect: unknown) => emit(EV.panelMove, id, rect));
  client.on('modeSet', (mode: string) => emit(EV.modeSet, mode));
  client.on('command', (text: string, mode: string) => emit(EV.command, text, mode));
  client.on('stop', () => emit(EV.stop));
  client.on('approval', (id: string, accept: boolean) => emit(EV.approvalResponse, id, accept));
  client.on('signal', (msg: { t: string; req?: { sdp: string }; panelId: string; candidate?: unknown }) => {
    if (msg.t === 'server.answer' && msg.req) emit(EV.answer, msg.panelId, msg.req.sdp);
    if (msg.t === 'server.ice' && msg.candidate) emit(EV.iceRemote, msg.panelId, msg.candidate);
  });

  // ------------------------------------------------------------------------
  // Display capture: the renderer calls getDisplayMedia; this handler decides
  // exactly which window is captured and refuses anything not explicitly
  // granted a moment earlier.
  // ------------------------------------------------------------------------
  session.defaultSession.setDisplayMediaRequestHandler(
    async (_request, callback) => {
      const win = getWindow();
      if (!win || win.isDestroyed()) return callback({});

      const grant = captureGrant;
      if (!grant || grant.used || Date.now() - grant.issuedAt > GRANT_TTL_MS) {
        // No grant: deny. A page can never escalate to whole-desktop capture.
        return callback({});
      }
      grant.used = true;

      try {
        const sources = await desktopCapturer.getSources({ types: ['window'], thumbnailSize: { width: 0, height: 0 } });
        const target = sources.find((s) => s.id === grant.sourceId);
        if (!target) return callback({});
        callback({ video: target });
      } catch {
        callback({});
      }
    },
    { useSystemPicker: false },
  );

  // ------------------------------------------------------------------------
  // Renderer-facing handlers
  // ------------------------------------------------------------------------
  ipcMain.handle(IPC.getStatus, () => status());

  ipcMain.handle(IPC.getPrefs, (): OrbitPrefs => settings.prefs as OrbitPrefs);

  ipcMain.handle(IPC.setPrefs, (_e, patch: Partial<OrbitPrefs>): OrbitPrefs => {
    // Only known keys are written; anything else from the renderer is ignored.
    const clean: Partial<OrbitPrefs> = {};
    if (Array.isArray(patch.allowList)) {
      clean.allowList = {
        apps: asStringList(patch.allowList.apps),
        sites: asStringList(patch.allowList.sites),
        folders: asStringList(patch.allowList.folders),
      };
    }
    if (typeof patch.broadcastSourceId === 'string' || patch.broadcastSourceId === null) {
      clean.broadcastSourceId = patch.broadcastSourceId;
    }
    if (patch.voiceProvider === 'groq' || patch.voiceProvider === 'local' || patch.voiceProvider === 'none') {
      clean.voiceProvider = patch.voiceProvider;
    }
    if (typeof patch.retainTranscripts === 'boolean') clean.retainTranscripts = patch.retainTranscripts;
    if (typeof patch.onboardingComplete === 'boolean') clean.onboardingComplete = patch.onboardingComplete;
    if (typeof patch.gestureArmedByDefault === 'boolean') clean.gestureArmedByDefault = patch.gestureArmedByDefault;
    // Without this allow-list entry the Enable tracking box wrote nothing and
    // silently reverted on the next launch.
    if (typeof patch.gestureTrackingEnabled === 'boolean') {
      clean.gestureTrackingEnabled = patch.gestureTrackingEnabled;
    }
    if (typeof patch.systemPointer === 'boolean') {
      clean.systemPointer = patch.systemPointer;
      // Turning the system pointer off mid-drag must not strand the button or
      // leave a window following the hand.
      if (!patch.systemPointer) {
        releaseOsPointer();
        endWindowDrag();
        endOwnCaptionDrag();
        endOwnResize();
      }
    }
    return settings.update(clean) as OrbitPrefs;
  });

  /** The last list handed to the renderer, so a page can open without capturing. */
  let sourceCache: WindowSource[] | null = null;
  let sourceCapturedAt = 0;
  let sourceRefreshTimer: NodeJS.Timeout | null = null;
  /** How long a cached list is served before a background refresh is worth it. */
  const SOURCE_CACHE_TTL_MS = 3000;

  const handIsIdle = (): boolean =>
    Date.now() >= handBusyUntil && !osPressed && !windowDrag && !grabHeld;

  const captureSources = async (wantsThumbs: boolean): Promise<WindowSource[]> => {
    markPhase('capturing window thumbnails');
    const sources = await desktopCapturer.getSources({
      types: ['window'],
      thumbnailSize: { width: 320, height: 200 },
      fetchWindowIcons: false,
    });
    markPhase('reading window thumbnails');
    const win = getWindow();
    const selfTitle = win && !win.isDestroyed() ? win.getTitle() : '';

    const list = sources
      .filter((s) => {
        const name = s.name?.trim();
        if (!name) return false;
        if (name === selfTitle || name.startsWith('ORBIT')) return false;
        // A window with no thumbnail has no surface to capture. This is the
        // filter that would have stopped 'status' from being offered at all.
        const size = s.thumbnail.getSize();
        if (size.width <= 0 || size.height <= 0) return false;
        // ...and a uniformly black thumbnail has no surface either, even though it
        // reports a size. That is what the size check missed: a hidden helper
        // window named "Status" enumerates with a 158x200 all-black thumbnail,
        // sits at the top of the z-order, and so became the first entry here -
        // which is the window a fist picked up.
        return thumbnailBrightness(s.thumbnail) > BLACK_THUMBNAIL_MAX;
      })
      .map((s) => ({
        id: s.id,
        name: s.name,
        native: false,
        thumbnailDataUrl:
          wantsThumbs && !s.thumbnail.isEmpty() ? s.thumbnail.toDataURL() : undefined,
      }));

    sourceCache = list;
    sourceCapturedAt = Date.now();
    markPhase('idle');
    return list;
  };

  /**
   * Re-read the window list once the hand is out of the camera, then announce it.
   *
   * The capture is unavoidable and unavoidably blocking, so the only thing that
   * can be controlled is *when* it happens: never while a hand is steering.
   */
  const scheduleSourceRefresh = (wantsThumbs: boolean): void => {
    if (sourceRefreshTimer) return;
    if (sourceCache && Date.now() - sourceCapturedAt < SOURCE_CACHE_TTL_MS) return;
    const attempt = (): void => {
      sourceRefreshTimer = null;
      if (!handIsIdle()) {
        sourceRefreshTimer = setTimeout(attempt, 120);
        return;
      }
      void captureSources(wantsThumbs)
        .then((list) => emit(EV.sourceList, list))
        .catch((error) => log.warn('ipc', 'Background window refresh failed.', formatError(error)));
    };
    sourceRefreshTimer = setTimeout(attempt, 120);
  };

  ipcMain.handle(IPC.requestSources, async (_e, options: { thumbnails?: boolean; fresh?: boolean }) => {
    // Always ask for a thumbnail, even when the caller does not need one.
    //
    // Reported: "When I drop a window onto the iPad, it renders as a really
    // small black rectangle with the title 'status' I can't actually see the
    // window I dropped."
    //
    // That was a hidden helper window being treated as a capturable source. With
    // `thumbnailSize: {0,0}` there is no way to tell a real window from an
    // invisible 0x0 shell window: both enumerate with a name, and the invisible
    // one then captures as pure black. The thumbnail is the only cheap evidence
    // of whether a window actually has pixels, so it is now always requested and
    // the result is used as a filter.
    const wantsThumbs = options?.thumbnails !== false;
    // `fresh` is the user pressing "Refresh windows". Anything else - opening the
    // Workspace page above all - is answered from the cache, because the capture
    // below blocks the thread the pointer runs on for up to half a second.
    const fresh = options?.fresh === true;

    // Only the explicit "Refresh windows" button may block. Every other caller -
    // the Workspace page opening, above all - is answered from the cache and the
    // capture is moved to the background.
    if (!fresh) {
      // Reported: "whenever I click on the app, especially the left bar, the
      // cursor just freezes for a while." Clicking the sidebar to Workspace
      // asked for the window list on mount. With no cache yet that ran
      // `captureSources` inline, and `desktopCapturer.getSources` blocks the
      // main thread for 380-525 ms - the same thread that draws the hand cursor
      // and processes every gesture. `handIsIdle()` had just gone true after the
      // sidebar click committed, so the guard let it through exactly then.
      //
      // The list is decoration until the user picks from it, so a stale or empty
      // answer is always better than a dead pointer. Serve it now and let the
      // idle refresh announce the real list when the capture finishes.
      scheduleSourceRefresh(wantsThumbs);
      return sourceCache ?? [];
    }
    return captureSources(wantsThumbs);
  });

  /**
   * Remember which window a handed-off panel is showing.
   *
   * `hwnd` is the handle the fist actually grabbed, which the renderer already
   * holds from `orbit:ev-grab-target`. Passing it here is what lets every later
   * pointer event find the real window instead of guessing at the frontmost one.
   */
  ipcMain.handle(IPC.registerCastPanel, (_e, panelId: string, hwnd: string | null) => {
    if (typeof panelId !== 'string' || !panelId) return { ok: false };
    if (typeof hwnd === 'string' && /^\d+$/.test(hwnd)) castWindows.set(panelId, hwnd);
    else castWindows.delete(panelId);
    remoteRectCache.delete(panelId);
    return { ok: true };
  });

  ipcMain.handle(IPC.grantCapture, (_e, sourceId: string) => {
    if (typeof sourceId !== 'string' || !/^(window|screen):/.test(sourceId)) {
      return { ok: false, reason: 'Unsupported source id.' };
    }
    if (sourceId.startsWith('screen:')) {
      // Whole-desktop sharing is a separate, clearly labelled mode later on.
      return { ok: false, reason: 'Desktop capture is not enabled. Choose a single window.' };
    }
    captureGrant = { sourceId, issuedAt: Date.now(), used: false };
    return { ok: true };
  });

  ipcMain.handle(IPC.startSession, (_e, catalog: SourceCatalog) => {
    client.startSession(sanitiseCatalog(catalog));
  });

  ipcMain.handle(IPC.stopSession, () => {
    client.stopSession();
  });

  ipcMain.handle(IPC.setActiveSource, (_e, sourceId: string | null) => {
    settings.update({ broadcastSourceId: typeof sourceId === 'string' ? sourceId : null });
    ipcMain.emit('orbit:source-changed');
  });

  ipcMain.handle(IPC.pushWorkspace, (_e, state: WorkspaceState) => {
    client.pushWorkspace(state);
  });

  ipcMain.handle(IPC.offer, (_e, panelId: string, sdp: string) => {
    client.offer({ kind: 'offer', sdp }, panelId);
  });

  ipcMain.handle(IPC.ice, (_e, panelId: string, candidate: { candidate: string; sdpMid: string | null; sdpMLineIndex: number | null }) => {
    client.ice(candidate, panelId);
  });

  ipcMain.handle(IPC.streamStop, (_e, panelId: string) => {
    client.streamStop(panelId);
  });

  ipcMain.handle(
    IPC.pushPointer,
    (_e, pointer: HandPointer, phase?: 'move' | 'click' | 'down' | 'up') => {
      if (!pointer || typeof pointer.x !== 'number' || typeof pointer.y !== 'number') return;
      const safe: HandPointer = {
        x: Math.min(1, Math.max(0, pointer.x)),
        y: Math.min(1, Math.max(0, pointer.y)),
        visible: Boolean(pointer.visible),
        target: pointer.target === 'tablet' || pointer.target === 'laptop' ? pointer.target : null,
      };
      const type =
        phase === 'click'
          ? 'desktop.pointer.click'
          : phase === 'down'
            ? 'desktop.pointer.down'
            : phase === 'up'
              ? 'desktop.pointer.up'
              : 'desktop.pointer';
      client.send({ t: type, pointer: safe });
    },
  );

  ipcMain.handle(IPC.revoke, (_e, receiverId: string) => {
    client.revoke(receiverId);
  });

  ipcMain.handle(IPC.pushTask, (_e, task) => {
    if (task) client.send({ t: 'desktop.task', task });
  });

  ipcMain.handle(IPC.pushApproval, (_e, approval) => {
    if (approval) client.send({ t: 'desktop.approval.request', approval });
  });

  ipcMain.handle(IPC.pushTranscript, (_e, transcript) => {
    if (transcript) client.send({ t: 'desktop.transcript', transcript });
  });

  ipcMain.handle(IPC.pushVoiceState, (_e, state: 'idle' | 'listening' | 'transcribing') => {
    client.send({ t: 'desktop.voice.state', state });
  });

  ipcMain.handle(IPC.openReceiverPage, async (_e, url?: string) => {
    const p = client.pairing;
    if (!p) return;
    // The renderer may ask for the laptop (plain HTTP) address. Reject anything
    // that is not a local receiver URL rather than opening an arbitrary link.
    const target = typeof url === 'string' && /^https?:\/\//.test(url) ? url : p.url;
    await shell.openExternal(target);
  });

  ipcMain.handle(IPC.newPairingCode, () => {
    if (!client.requestPairing()) {
      return { ok: false, message: 'Not connected to the local server yet. Try again in a moment.' };
    }
    return { ok: true, message: 'New code issued. It replaces the old one straight away.' };
  });

  ipcMain.handle(IPC.openLogFolder, async () => {
    const dir = logDirectory();
    log.info('ipc', 'Opening the log folder.', { dir });
    const error = await shell.openPath(dir);
    return { ok: error === '', path: dir, file: logFile(), error: error || null };
  });

  ipcMain.handle(IPC.renderQr, async (_e, payload: string) => {
    if (typeof payload !== 'string' || payload.length > 512) throw new Error('Bad QR payload.');
    return QRCode.toDataURL(payload, {
      margin: 1,
      width: 400,
      errorCorrectionLevel: 'M',
      color: { dark: '#08090c', light: '#ffffff' },
    });
  });

  // ------------------------------------------------------------------------
  // Gesture service. The renderer can start/stop it and arm/disarm the
  // detector; everything else flows back as events.
  // ------------------------------------------------------------------------
  gestures.on('state', (state: string, error: string | null) => {
    // The service can stop or crash while a pinch is held; the OS button must
    // not outlive it, and a grabbed window must stop following a dead hand.
    if (state !== 'running') {
      releaseOsPointer();
      endWindowDrag();
      endOwnCaptionDrag();
      endOwnResize();
      endWindowCycle('gesture service stopped');
      // A held push-to-talk chord must not outlive the service that pressed it.
      // Unlike the old Win+H tap, Ctrl+Space is *down* for the whole cup, and a
      // service that died mid-sentence would otherwise leave Ctrl stuck on the
      // keyboard with the microphone still recording.
      if (dictationActive) {
        dictationActive = false;
        dictationTarget = null;
        systemPointer.stopDictation();
      }
      // Its monotonic clock restarts with the process, so an old marker would
      // otherwise be replayed (or a real one ignored) on the next connection.
      lastPeaceToggle = 0;
    }
    log.info('ipc', `Gesture service state: ${state}.`, error ? { error } : undefined);
    // Remembered so a renderer that starts after the service is already up (a
    // reload, a second window) is told where things stand instead of guessing
    // and re-showing the "Starting the camera" animation over a working camera.
    lastGestureState = { state, error };
    if (state === 'running' && !centeredOnStart) {
      centeredOnStart = true;
      if (settings.prefs.systemPointer) {
        const bounds = screen.getPrimaryDisplay().bounds;
        const x = Math.round(bounds.x + bounds.width / 2);
        const y = Math.round(bounds.y + bounds.height / 2);
        systemPointer.place(x, y);
        log.info('ipc', 'Centred the system pointer for startup.', { x, y });
      }
    }
    if (state === 'running' && settings.prefs.gestureArmedByDefault) gestures.arm();
    emit(EV.gestureState, { state, error });
  });
  gestures.on('status', (status: unknown) => {
    // The iPad's gaze opinion rides along with the laptop's own reading.
    //
    // The renderer draws the carried-window preview from this, and it has to be
    // the *tablet's* opinion: the moment the user turns their head to the iPad
    // the laptop's webcam loses the face and its router reports no target at
    // all. Building the preview on that reading meant it appeared for the
    // fraction of a second between the turn and the loss, then vanished exactly
    // when the user was looking at it.
    const withTablet =
      status && typeof status === 'object'
        ? { ...(status as Record<string, unknown>), tabletGaze: { ...tabletGaze } }
        : status;
    emit(EV.gestureStatus, withTablet);
    // The left hand gets a picture of its own: it is the only gesture with no
    // visible result until a screen has already moved, so "is it even seeing my
    // hand?" is otherwise unanswerable in the moment.
    if (status && typeof status === 'object') {
      const reading = status as {
        leftFist?: unknown;
        leftThreePinch?: unknown;
        deskProgress?: unknown;
        peaceProgress?: unknown;
        peaceToggle?: unknown;
        armed?: unknown;
      };
      // Pinch first: the pinch pill owns the overlay while it is showing.
      gestureHud().leftHandPinch(reading.leftThreePinch === true);
      gestureHud().leftHand(
        reading.leftFist === true,
        Number.isFinite(Number(reading.deskProgress)) ? Number(reading.deskProgress) : 0,
      );

      // The peace sign: a counter at the top right while it is held, and one
      // announcement when the hold completes. The service flips its own
      // armed flag at that moment, so this only mirrors it - the checkbox, the
      // overlay and the state machine all read that same flag and cannot
      // disagree.
      const armed = reading.armed === true;
      peaceHud().peace(
        Number.isFinite(Number(reading.peaceProgress)) ? Number(reading.peaceProgress) : 0,
        armed,
      );
      const toggleAt = Number.isFinite(Number(reading.peaceToggle))
        ? Number(reading.peaceToggle)
        : 0;
      if (toggleAt > 0 && toggleAt !== lastPeaceToggle) {
        lastPeaceToggle = toggleAt;
        // Persist with the action, like the arm/disarm commands do: a peace-sign
        // disarm must survive a camera restart, or the next `running`
        // transition would hand control back on its own.
        settings.update({ gestureArmedByDefault: armed });
        peaceHud().flash(armed);
        log.info('ipc', `Peace sign toggled gestures ${armed ? 'on' : 'off'}.`);
      }
    }
  });
  gestures.on('event', (event: unknown) => {
    const msg = event as {
      kind?: unknown;
      detail?: Record<string, unknown>;
      [key: string]: unknown;
    };
    const kind = String(msg.kind ?? '');
    const detail = msg.detail ?? (msg.detail = {});

    if (kind === 'pointer.press' || kind === 'pointer.release') {
      const x = Number(detail['x'] ?? lastPointer.x);
      const y = Number(detail['y'] ?? lastPointer.y);
      if (Number.isFinite(x) && Number.isFinite(y)) {
        lastPointer.x = x;
        lastPointer.y = y;
      }
      // The iPad's own gaze overrides the laptop's router, so the renderer's
      // relay decision and the OS action below always agree.
      const gaze = resolveGaze(detail['gaze']);
      detail['gaze'] = gaze;
      // Echo the preference the main process actually used. The renderer's
      // copy can be one React render behind a toggle, and disagreeing about
      // who performs the click would either double it or drop it.
      detail['systemPointer'] = settings.prefs.systemPointer;
      emit(EV.gestureEvent, msg);

      if (kind === 'pointer.press') {
        if (!settings.prefs.systemPointer || gaze === 'tablet') return;
        if (!Number.isFinite(x) || !Number.isFinite(y)) return;
        const point = toScreenPoint(x, y);
        // The switcher holds Alt down, so a click that lands outside ORBIT goes
        // to whichever window the switcher would activate rather than the one
        // the user aimed at - so it is still dropped. A click inside ORBIT's own
        // window is the reported case: hold the switcher with the left hand,
        // close a preview with the right. Those click ORBIT's own UI, and there
        // is no alt-held ambiguity about them.
        if (windowCycleOpen && !pointInOwnWindow(point)) {
          log.debug(
            'ipc',
            'Ignored a pointer press outside ORBIT while the window switcher is open.',
          );
          return;
        }
        // ORBIT's own frame is aimed with the visible cursor, not the raw hand.
        //
        // The pointer is smoothed, so while the hand travels towards the title
        // bar the hand sample leads the drawn cursor by tens of pixels. The
        // caption is only ~30 px tall, so the sample landed above the window and
        // the pinch did nothing - reported as "clicks don't work on the top bar
        // of the window". The cursor is the pixel the user is actually looking
        // at, so the own-frame hit test uses it while the hand sample and cursor
        // still agree that they are tracking the same target. If the cursor is
        // merely resting over ORBIT's frame while the hand aims elsewhere, the
        // fallback would hijack the press and must not be used. Every other
        // press still uses the hand sample: the rest of the click path is
        // deliberately unchanged.
        const cursorPoint = screen.getCursorScreenPoint();
        const cursorOnOwnFrame = ownFrameZone(cursorPoint) !== null;
        const ownAim = chooseOwnAim(point, cursorPoint, cursorOnOwnFrame);
        if (ownAim.usedCursor) {
          log.debug('ipc', "Aimed a press on ORBIT's own frame with the cursor.", {
            hand: point,
            cursor: cursorPoint,
          });
        } else if (cursorOnOwnFrame) {
          log.debug(
            'ipc',
            "Ignored a resting cursor on ORBIT's own frame for a press aimed elsewhere.",
            { hand: point, cursor: cursorPoint },
          );
        }
        // The hand position is passed through so a press on ORBIT's own caption
        // can start an in-process drag: the window is moved with `setPosition`,
        // never by forwarding the press to Windows, which would enter the modal
        // move loop and freeze the app.
        if (handleOwnFramePress(ownAim, { x, y })) {
          return;
        }
        log.info('ipc', 'Pointer press.', { x: point.x, y: point.y, gaze });
        // The taskbar is outside the display's work area. A press there must be
        // a click even if the hand drifts: dragging a taskbar button hands the
        // mouse to the shell, which can leave a jump list or task view owning
        // the capture and swallow the next gestures. See `taskbarPress`.
        const work = screen.getPrimaryDisplay().workArea;
        const onTaskbar =
          point.x < work.x ||
          point.y < work.y ||
          point.x >= work.x + work.width ||
          point.y >= work.y + work.height;
        // `press()` answers whether a real button is down now. It says no when
        // this pinch was the second half of a double-click (the helper wrote
        // both halves itself) or when the same pinch was already held. Recording
        // `osPressed` blindly left the main process believing in a press that
        // does not exist, so the next release ended nothing and the pinch after
        // it looked like a drag.
        markPhase('pointer press');
        const pressed = systemPointer.press(point.x, point.y, onTaskbar);
        markPhase('idle');
        if (!pressed) return;
        osPressed = true;
        pressHand = { x, y };
        pressHandAt = Date.now();
        return;
      }

      // A release is always safe to perform locally: the press may have
      // happened before the head moved, and an unmatched up is harmless while
      // a missing one leaves the desktop stuck in a drag.
      if (osPressed) {
        log.info('ipc', 'Pointer release.', { held_ms: Date.now() - pressHandAt });
      }
      // The pinch that was dragging ORBIT's own caption has ended. Nothing on
      // the desktop side is held - the drag never went through Windows - so
      // this is the only thing that has to stop.
      endOwnCaptionDrag();
      endOwnResize();
      markPhase('pointer release');
      releaseOsPointer();
      markPhase('idle');
      return;
    }

    if (kind === 'pointer.scroll') {
      // Windows units, 120 to a detent. The service sends the fraction of a
      // detent the hand actually travelled, so a slow sweep arrives as many small
      // deltas instead of one jump - that is what makes the page move smoothly.
      // `notches` is still accepted for an older service build.
      const delta = Number(detail['delta'] ?? Number(detail['notches'] ?? 0) * 120);
      const gaze = resolveGaze(detail['gaze']);
      detail['gaze'] = gaze;
      detail['systemPointer'] = settings.prefs.systemPointer;
      emit(EV.gestureEvent, msg);
      // One wheel message per event, in the event's own direction. The service
      // has already accumulated slow hand movement, so this is the only place
      // that knows how many units make a detent.
      if (!settings.prefs.systemPointer) return;
      if (windowCycleOpen) {
        log.debug('ipc', 'Ignored a scroll while the window switcher is open.');
        return;
      }
      // The wheel goes wherever the cursor is, and while the iPad is driving a
      // window the cursor is on that window - so the scroll belongs to it. With
      // nothing under remote control, a scroll aimed at the iPad has no laptop
      // meaning and is dropped, as before.
      if (gaze === 'tablet' && !remoteControllerActive()) return;
      if (Number.isFinite(delta) && delta !== 0) systemPointer.wheel(delta);
      return;
    }

    // Left hand, three fingers pinched: cycle windows like Alt+Tab held down.
    //
    // The service emits `start` once the pose has held for two frames, a `step`
    // for every `switch_step` of sideways travel, and `end` when the pinch is
    // released. The desktop holds Alt between start and end, which is what makes
    // the *shell's* switcher appear - its ordering is the one the user knows,
    // and it also draws the highlight, so there is nothing to imitate here.
    if (
      kind === 'window.cycle.start' ||
      kind === 'window.cycle.step' ||
      kind === 'window.cycle.end'
    ) {
      detail['systemPointer'] = settings.prefs.systemPointer;
      emit(EV.gestureEvent, msg);

      if (kind === 'window.cycle.end') {
        // Always release, whatever the other gates say: this is the frame where
        // the user has let go of the pinch, and a held Alt is a stuck modifier.
        endWindowCycle('pinch released');
        return;
      }

      if (!settings.prefs.systemPointer) return;

      if (kind === 'window.cycle.start') {
        // A window is physically held in the right hand: the left hand is
        // resting, not asking to switch. Same rule as the desktop slide.
        if (windowDrag || grabHeld) {
          log.debug('ipc', 'Ignored the window switcher while a window is held.');
          return;
        }
        if (windowCycleOpen) return;
        // Anything the hand was already holding is let go first, so the button
        // cannot stay down while Alt owns the keyboard.
        releaseOsPointer();
        windowCycleOpen = true;
        log.info('ipc', 'Window switcher open.');
        // The switcher is a grid with more than a few windows open, so both axes
        // are live. See `cycleStep`.
        gestureHud().flash('WINDOWS', 'left pinch · slide to move · up/down for rows');
        // Count the shell's windows and let the service scale its hand travel.
        // Fire-and-forget: the first step is ~90 ms away, so the count lands
        // before the hand has moved far.
        void systemPointer.windowCount().then((count) => {
          if (count !== null && count > 0) gestures.windowCount(count);
        });
        systemPointer.cycleBegin();
        armWindowCycleWatchdog();
        return;
      }

      // A step belongs to an open switcher. Without this a stale step (the
      // service opened it, the desktop refused the start) would tap Tab into
      // whatever the user is doing.
      if (!windowCycleOpen) return;
      // The shell's switcher is a grid once a few windows are open, so a step is
      // either along the row (Tab) or between rows (Up/Down). The service picks
      // the axis from whichever way the hand actually travelled.
      systemPointer.cycleStep(
        detail['direction'] === 'backward' ? -1 : 1,
        detail['axis'] === 'vertical' ? 'vertical' : 'horizontal',
      );
      armWindowCycleWatchdog();
      return;
    }

    if (kind === 'desktop.switch') {
      const direction = String(detail['direction'] ?? 'right');
      const gaze = resolveGaze(detail['gaze']);
      detail['gaze'] = gaze;
      detail['systemPointer'] = settings.prefs.systemPointer;
      emit(EV.gestureEvent, msg);
      // A left-hand fist switches the *laptop's* desktops, always.
      //
      // Reported: "the desktop switching is not working".
      //
      // It was gated on `gaze === 'tablet'` returning early, but the machine
      // emits `desktop.switch` with no gaze field of its own, so `resolveGaze`
      // fell through to `lastPointer.gaze` — the *right* hand's routing
      // decision. Once the right hand had been pointed at the iPad that value
      // stuck, and every subsequent left-fist sweep was silently discarded.
      // The two hands are independent gestures; the left one must not be
      // disabled by where the right one last went.
      //
      // The iPad is not involved either way: virtual desktops are a Windows
      // concept with no counterpart on the tablet, so there is nothing to route.
      // Only the master switch (systemPointer) still applies.
      if (!settings.prefs.systemPointer) return;
      if (windowCycleOpen) {
        // The pinched hand is driving the switcher; a desktop slide underneath
        // it would leave Alt held over the wrong desktop.
        log.debug('ipc', 'Ignored a desktop slide while the window switcher is open.');
        return;
      }

      // One gesture, two meanings, chosen by which screen the user is on.
      //
      // Requested: "enable swiping between windows that are transferred to the
      // iPad with the left closed fist motions, when I am looking at the iPad",
      // and separately "changing between desktops when I am looking at the
      // laptop". A four-finger trackpad swipe means "slide to the next screen in
      // that direction", and which screens those are depends on where the head
      // is pointing - desktops on the laptop, cast windows on the iPad.
      //
      // The tablet's own gaze is the witness, not `lastPointer.gaze`: once the
      // head turns to the iPad the laptop's webcam loses the face, so only the
      // iPad can still say where the user is looking (see `tabletGazeFresh`).
      // A window is physically held: the left hand is almost certainly just
      // resting, and switching desktops mid-drag teleports the window to another
      // desktop and strands ORBIT there. A drag always wins over a slide.
      if (windowDrag || grabHeld) {
        log.debug('ipc', 'Ignored a desktop/panel slide while a window is held.');
        return;
      }

      // The service's own router is the fallback for an iPad that is not
      // reporting (camera off, or booting): `lastPointer.gaze` is recomputed from
      // the live frame every pointer update, so it means what it says here.
      const onTablet = tabletGazeFresh()
        ? tabletGaze.looking === true
        : lastPointer.gaze === 'tablet';
      if (onTablet) {
        log.info('ipc', 'Panel swipe.', { direction });
        gestureHud().flash(
          direction === 'left' ? 'PREVIOUS WINDOW' : 'NEXT WINDOW',
          'left fist · sideways slide',
        );
        emit(EV.cyclePanel, direction === 'left' ? 'left' : 'right');
        return;
      }

      log.info('ipc', 'Desktop switch.', { direction });
      gestureHud().flash(
        direction === 'left' ? 'DESKTOP LEFT' : 'DESKTOP RIGHT',
        'left fist · sideways slide',
      );
      systemPointer.switchDesktop(direction === 'left' ? -1 : 1);
      // ORBIT is the screen the user is controlling from, so it must not ride
      // along to the desktop they just left. The swipe moves *everything*, ORBIT
      // included; without this the app ended up on the far desktop and looked
      // dead. Sent after the switch, once the new desktop exists to move onto.
      scheduleRepin();
      return;
    }

    if (kind === 'window.grab') {
      // One carry per fist. The gesture service emits a fresh `window.grab`
      // whenever the laptop camera sees the fist start, and it can see the same
      // fist again after a hand-off has already cleared the carry. Re-arming it
      // here renamed nothing (`grabHwnd` is null by then) and left a second
      // carry for the next release to try to send, which is how a successful
      // hand-off was followed by "no iPad connected".
      if (grabHeld) {
        log.debug('ipc', 'Ignored a repeated grab while a carry is held.', {});
        return;
      }
      // A grab always belongs to the machine the hand is in front of.
      //
      // Reported: "When I look at the laptop and try to grab a window, nothing
      // happens, i cant drag the window around."
      //
      // This used to bail out whenever `currentOwner()` said 'tablet', and that
      // owner is derived from `lastPointer.gaze` — a value that latches to
      // 'tablet' as soon as the head turns to the iPad and does not reset on its
      // own. So after any session on the iPad, every later laptop grab was
      // discarded before it could start. Exactly the same latch that broke
      // desktop switching, in a second place.
      //
      // The machine emits `window.grab` only when the right hand is physically
      // held in front, and it emits `window.release` with a fresh gaze reading
      // at the end. Routing is decided there, on release, where the head really
      // is pointing — never inherited from a stale pointer frame.
      grabOwner = 'laptop';
      // A new carry, from the only camera that can see it start.
      clearCarryWait();
      grabHeld = true;
      grabHeldAt = Date.now();
      tabletSawFist = false;
      emit(EV.gestureEvent, msg);
      // The renderer adds the captured panel; this moves the real window too.
      beginWindowDrag();
      return;
    }

    if (kind === 'window.release') {
      // Whether this release actually ends a carry. A hand-off already cleared
      // `grabHeld` and flashed green; a late release from the same fist must not
      // paint a grey "dropped" over that confirmation, which made a successful
      // transfer look like a failure.
      const wasCarrying = grabHeld;
      endWindowDrag();
      // Disarming is a cancel, not a routing decision: whatever the user was
      // looking at when they turned gestures off, the window stays where it is.
      const cancelled = detail['cancelled'] === true;
      const localGaze = detail['gaze'];
      const gaze = cancelled ? 'laptop' : resolveGaze(localGaze);
      detail['gaze'] = gaze;
      const fromTablet = grabOwner === 'tablet';
      grabOwner = 'laptop';
      // A grab that never reached the laptop has no laptop window to release.
      if (fromTablet) return;
      // Do not treat losing the hand as the release confirmation by itself.
      //
      // The laptop emits `window.release` the moment the fist leaves its own
      // grab band, and that is exactly what happens while the user is *turning*
      // to the iPad - often before the iPad has even started tracking the hand.
      // Only a release on which the laptop is certain the user stayed (its own
      // router said "laptop") is an ordinary drop. A `null` from the laptop
      // router means it has no face to decide with, so the carry is kept and the
      // iPad camera is given the chance to witness the actual hand opening.
      // A clear "looking at the laptop" from the iPad also ends it.
      const waitForTablet = releaseWaitsForTablet({
        cancelled,
        wasCarrying,
        receiverConnected: receiverConnected(),
        gaze,
        localGaze,
        tabletSaysLaptop: tabletSaysLaptop(),
      });
      if (waitForTablet) {
        endWindowDrag();
        // The physical drag is over but the hand is still closed in front of the
        // iPad until the iPad says otherwise. The wait is bounded so a tablet
        // that goes away cannot claim the window forever.
        armCarryWait();
        grabHeldAt = Date.now();
        log.info('ipc', 'Fist left the laptop while looking at the iPad; waiting for the iPad camera.', {
          gaze,
          laptopGaze: localGaze ?? null,
        });
        // Deliberately no `window.release` to the renderer: that event clears
        // `heldPanel` and the carry card, and the card is the prompt asking the
        // user to open their hand on the iPad.
        return;
      }
      emit(EV.gestureEvent, msg);
      // Releasing while looking at the laptop is an ordinary drop, never a send.
      // The carry is over: released, or nowhere to go.
      clearCarryWait();
      grabHeld = false;
      grabHeldAt = 0;
      grabHwnd = null;
      if (gaze === 'tablet' && wasCarrying) {
        // An iPad that has gone away mid-carry: the release still ends the
        // carry, it just has nowhere to send it.
        log.info('ipc', 'Released a carried window with no iPad connected.', {});
      }
      // A hand-off already flashed green; grey over the top would erase it.
      if (wasCarrying) carryIndicator().finish('dropped');
      return;
    }

    if (kind === 'gesture.reset' || kind === 'tracking.lost') {
      // Only a real reset ends the grab. `tracking.lost` fires on the first
      // frame the hand or face is missing, and it fires on single-frame
      // MediaPipe dropouts too; ending the drag there released the window
      // before the 300 ms grace in the service had a chance to hold it. The
      // service emits `gesture.reset` once tracking has been gone long enough.
      if (kind === 'gesture.reset') {
        // A stale ownership answer must not outlive the hand that was hovering.
        ownPointProbe = null;
        // A reset means the service has decided the hand is really gone, so a
        // button this process put down has no one left to lift it. Left down, it
        // turns every later frame into a drag of whatever the cursor happens to
        // be over - and dictation, which is a *held* chord, stays dead too.
        releaseOsPointer();
        endWindowDrag();
        endOwnCaptionDrag();
        endOwnResize();
        endWindowCycle('gesture reset');
        // A dictation this process started must not outlive the tracking that
        // started it. The service sends `dictation.stop` next to the reset when
        // it was listening, but this path is also what a dying or restarted
        // service looks like, and a microphone left recording is the one thing
        // that has to stop either way.
        if (dictationActive) {
          dictationActive = false;
          emit(EV.gestureEvent, {
            type: 'gesture',
            kind: 'dictation.stop',
            detail: { reason: 'gesture reset' },
          });
          systemPointer.stopDictation();
        }
        // A reset caused by the head turning to the iPad is not a cancel: the
        // carry is what the turn is for, and the iPad will report the release.
        // Keep it when the laptop has no live opinion (it lost the face on the
        // turn) and the iPad is not clearly saying the user stayed. Anything
        // else - the user lowered the hand at the laptop, the camera died - is a
        // real cancel.
        const keepForTablet = keepCarryOnReset({
          grabHeld,
          receiverConnected: receiverConnected(),
          freshLaptop: freshLaptopOpinion(),
          tabletSaysLaptop: tabletSaysLaptop(),
        });
        if (keepForTablet) {
          armCarryWait();
          log.info('ipc', 'Tracking reset while carrying; keeping the carry for the iPad camera.', {});
        } else {
          dropCarry('gesture reset');
        }
      }
    }

    if (kind === 'dictation.start') {
      if (currentOwner() === 'tablet') {
        log.info('ipc', 'Dictation start ignored: the iPad owns the gesture.');
        return;
      }
      // A cup that is already dictating must not start again.
      //
      // Reported as dictation that "stops and then does not come back". The live
      // log showed four `Dictation started.` lines for one hold: every repeat
      // of the gesture re-sent the push-to-talk chord, and because the chord is
      // a hold, the second press released it — the microphone went quiet under
      // the user's sentence while the machine still believed it was listening.
      // Only the hold's own release decides when dictation ends.
      if (dictationActive) {
        log.debug('ipc', 'Ignored dictation.start while already active.');
        return;
      }
      emit(EV.gestureEvent, msg);
      if (!settings.prefs.systemPointer) {
        log.info('ipc', 'Dictation start ignored: hand control is off.');
        return;
      }
      if (windowCycleOpen) {
        log.debug('ipc', 'Ignored dictation while the window switcher is open.');
        return;
      }
      // Dictation behaves like WisprFlow rather than a bare toggle: the user's
      // own dictation app (Hex) listens on push-to-talk while the fist stays at
      // the mouth.
      //
      // Reported: "I need dictation to work properly as well. Similar to
      // wisprflow. I should be able to dictate and it will paste that text into
      // the selected text field or if no text field is selected, there should be
      // a copy option."
      //
      // So: work out *now*, before speaking starts, whether a text field has
      // focus. That decides what happens when the cup ends — paste into the
      // field, or leave the transcription on the clipboard. Checking at the end
      // would be wrong: the act of gesturing can move focus.
      dictationTarget = null;
      void systemPointer.hasFocusedTextField().then((focused) => {
        dictationTarget = focused ? 'field' : 'clipboard';
        emit(EV.gestureEvent, {
          type: 'gesture',
          kind: 'dictation.mode',
          detail: { target: dictationTarget },
        });
      });
      dictationActive = true;
      systemPointer.startDictation();
      // Logged because the sound feedback is the microphone, not the screen:
      // when nothing is transcribed there is no other way to tell whether the
      // cup was recognised and the push-to-talk chord was sent at all.
      log.info('ipc', 'Dictation started. {"chord":"Ctrl+Space"}');
      return;
    }

    if (kind === 'dictation.stop') {
      // Ending is deliberately *not* conditional on ownership or preferences.
      //
      // Only a dictation this process started is ended here, and it is always
      // ended: leaving the microphone recording is the one failure that cannot
      // be taken back. A gaze reading that moved ownership to the tablet
      // mid-sentence used to drop this event, and turning hand control off while
      // dictating did the same.
      if (!dictationActive) return;
      dictationActive = false;
      log.info('ipc', 'Dictation stopped.');
      emit(EV.gestureEvent, msg);
      // Releasing Space and then Ctrl is what ends the recording; holding them
      // was what started it, so there is no toggle to wait for and the stop is
      // immediate however late this event arrives.
      systemPointer.stopDictation();
      // Most dictation apps insert straight into the focused field when there is
      // one, so the paste is only needed when we do not have that path. When
      // there is no field the transcription is left on the clipboard, and the
      // renderer offers it to the user.
      if (dictationTarget === 'clipboard') {
        emit(EV.gestureEvent, {
          type: 'gesture',
          kind: 'dictation.copied',
          detail: { target: 'clipboard' },
        });
      }
      dictationTarget = null;
      return;
    }

    if (kind === 'pointer.click') {
      // Legacy one-shot. Keep it consistent with press/release so a stale
      // service build cannot disagree with the renderer about which screen
      // owns the click, or double-click because both sides acted on it.
      detail['gaze'] = resolveGaze(detail['gaze']);
      detail['systemPointer'] = settings.prefs.systemPointer;
    }

    emit(EV.gestureEvent, msg);

    // Legacy one-shot click. The service now emits press/release, but a stale
    // helper or a replayed event must still click rather than do nothing.
    if (kind !== 'pointer.click' || !settings.prefs.systemPointer) return;
    if (detail['gaze'] === 'tablet') return;
    const x = Number(detail['x'] ?? lastPointer.x);
    const y = Number(detail['y'] ?? lastPointer.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    lastPointer.x = x;
    lastPointer.y = y;
    const point = toScreenPoint(x, y);
    if (handleOwnFramePress(point)) {
      return;
    }
    systemPointer.click(point.x, point.y);
  });
  gestures.on('pointer', (frame: PointerFrameMessage) => {
    lastPointerFrameAt = Date.now();
    // Disarmed means "no hand-driven mouse control", movement included. The
    // preview still receives the position through the status stream, but the
    // real cursor must not be moved by a control the user turned off.
    if (!frame.armed) {
      releaseOsPointer();
      endWindowDrag();
      endOwnCaptionDrag();
      endOwnResize();
      endWindowCycle('disarmed');
      stopCursorLoop();
      clearCarryWait();
      if (grabHeld) carryIndicator().finish('dropped');
      grabHeld = false;
      grabHeldAt = 0;
      grabHwnd = null;
      return;
    }
    // The iPad has already applied smoothing and dwell. Its fresh reading must
    // outrank the laptop router's lost-face grace, or the next pointer frame
    // immediately takes back the handoff and the OS cursor keeps moving here.
    const local = frame.gaze === 'tablet' || frame.gaze === 'laptop' ? frame.gaze : null;
    // The laptop's raw opinion, kept separately from the arbitrated result and
    // from the iPad's messages. A reset or release can then tell "the user
    // stayed" from "the laptop lost the face as the user turned".
    if (frame.faceVisible) laptopFaceAt = Date.now();
    laptopOpinion = local;
    const decided = arbitrateGaze(local, tabletReading(), lastPointer.gaze);
    // No iPad: keep the OS cursor on this laptop even if the head is turned
    // toward where the iPad would be. Otherwise movement stops at the worst
    // possible moment and the user reasonably reads it as "gestures are broken".
    const gaze = decided === 'tablet' && !receiverConnected() ? 'laptop' : decided;
    // Hold the decision for a moment before it is allowed to take *a window*
    // away from the laptop. See `gazeOnTabletSince`.
    //
    // Only while a carry is in flight: the settle exists so a glance across the
    // iPad cannot drop a window mid-drag. Applying it to the cursor as well made
    // the pointer ignore the hand for a third of a second at a time, which is the
    // "cursor movement is way worse now" report.
    let settled = true;
    if (gaze === 'tablet' && grabHeld) {
      if (gazeOnTabletSince === 0) gazeOnTabletSince = Date.now();
      settled = Date.now() - gazeOnTabletSince >= GAZE_SETTLE_MS;
    } else {
      gazeOnTabletSince = 0;
    }
    lastPointer.gaze = settled ? gaze : 'laptop';
    lastPointerAt = Date.now();
    if (frame.handVisible) noteHandBusy();

    // A carry that is only waiting for the iPad must not survive the user
    // returning to the laptop. Nothing is left to hand over, and the carry also
    // blocks the next grab (a second `window.grab` is ignored while one is
    // held). Only a settled reading counts, so a single transition frame during
    // the turn cannot throw the carry away.
    if (grabHeld && !windowDrag && carryAwaitingTablet) {
      if (settled && gaze === 'laptop') {
        if (laptopReturnSince === 0) laptopReturnSince = Date.now();
        if (Date.now() - laptopReturnSince >= GAZE_SETTLE_MS) {
          dropCarry('returned to the laptop');
        }
      } else {
        laptopReturnSince = 0;
      }
    } else {
      laptopReturnSince = 0;
    }

    if (settled && gaze === 'tablet') {
      // The hand follows the head: while the user looks at the iPad the OS
      // cursor stays put and the receiver draws the local iPad cursor instead.
      // The physical drag ends too - the window must not travel to a screen it
      // is not on - but the carry itself survives, so releasing the hand on the
      // iPad can still complete it.
      releaseOsPointer();
      endWindowDrag();
      endOwnCaptionDrag();
      endOwnResize();
      // Keep the carry open for the iPad camera, bounded so a tablet that goes
      // away cannot claim the window forever. Armed once, not per frame.
      if (grabHeld && !carryAwaitingTablet) armCarryWait();
      return;
    }
    if (!frame.handVisible || frame.x === null || frame.y === null) {
      // Freeze both the cursor and a grabbed window where they are. A single
      // MediaPipe dropout used to drop the window instantly; the service keeps
      // the grab through its grace window and emits `gesture.reset` when
      // tracking is really gone, which is what ends the physical move.
      return;
    }
    if (!settings.prefs.systemPointer) {
      // The user turned hand control off: a segment already in flight must not
      // keep steering the real cursor.
      stopCursorLoop();
      return;
    }
    lastPointer.x = frame.x;
    lastPointer.y = frame.y;

    // Keep the "is ORBIT under this point?" answer warm while the hand hovers,
    // so a pinch on an unfocused top bar can be claimed in-process without the
    // press waiting on a helper round trip. A focused ORBIT answers from focus
    // alone and this is a no-op.
    refreshOwnPointProbe(toScreenPoint(frame.x, frame.y));

    // While scrolling, keep the cursor where it is: the vertical hand motion is
    // the wheel, and dragging the pointer across the screen at the same time
    // makes the page impossible to aim at.
    //
    // A grabbed window is the exception. Bailing out here for the drag too meant
    // a fist that drifted a few frames into the scroll *pose* stopped the window
    // dead and started scrolling the page instead — the "moving windows does not
    // work at all" report. Once a window is physically held, the drag owns the
    // frame: the whole point of the grab is to move the window, not the page.
    if (frame.scrolling && !windowDrag && !ownCaptionDrag) return;

    // A pinch held on ORBIT's own caption owns the frame: the window follows the
    // hand in-process and the cursor is not aimed anywhere else. This is the only
    // drag that does not go through Windows - see `ownFrameHit` for why.
    if (ownCaptionDrag !== null) {
      stopCursorLoop();
      stepOwnCaptionDrag({ x: frame.x, y: frame.y }, Date.now());
      return;
    }

    // A pinch held on ORBIT's own border resizes it in-process, the same way
    // the caption drag moves it. The hand position is mapped to screen pixels
    // so the pressed edge tracks the pointer the user is looking at.
    if (ownResize !== null) {
      stopCursorLoop();
      const mapped = toScreenPoint(frame.x, frame.y);
      stepOwnResize(mapped);
      return;
    }

    if (!windowDrag) {
      // A press stays a click until the *hand* has moved far enough.
      //
      // The limits are in frame units, which is what the hand does: 1.2% of the
      // frame is about 48 px at the default gain on a 1920-wide screen, and 3% is
      // a deliberate move. See `pressHand` for why this cannot be done in px.
      if (osPressed && pressHand) {
        const held = Date.now() - pressHandAt;
        const settling = held < HAND_CLICK_SETTLE_MS;
        const slop = settling ? HAND_CLICK_SLOP : HAND_DRAG_SLOP;
        if (Math.hypot(frame.x - pressHand.x, frame.y - pressHand.y) < slop) {
          if (held >= HAND_CLICK_COMMIT_MS && !frame.pinch) {
            // Only an already-open hand may end the press. While the pinch is
            // still held the user may be about to drag, and committing at 170 ms
            // was exactly what stopped a slow drag from ever starting: the button
            // went up, the next movement was only a cursor move, and the window
            // or text selection never followed. The service's `pointer.release`
            // is the real end of a press; this path only clears a press whose
            // pinch state was already lost.
            releaseOsPointer();
            pressHand = null;
            log.debug('ipc', 'Click committed after the pinch ended.', {
              held_ms: held,
            });
          } else {
            // Still deciding whether this is a click. The cursor keeps following
            // the hand here; `SystemPointer.move` holds it within a few pixels of
            // the press point, so the click cannot slide off its target. Freezing
            // it instead is what made every click look like a momentary freeze.
            const frozen = toScreenPoint(frame.x, frame.y);
            aimCursor(frozen.x, frozen.y);
            return;
          }
        } else {
          // The hand really moved: from here on this is a drag.
          pressHand = null;
        }
      }
      const point = toScreenPoint(frame.x, frame.y);
      aimCursor(point.x, point.y);
      return;
    }

    // Direct manipulation: a hand movement of one screen width moves the window
    // the same distance. The origin is taken from the *first drag frame*, not
    // from the grab event; see `grabX` above.
    stopCursorLoop();
    if (windowDrag.grabX === null || windowDrag.grabY === null) {
      windowDrag.grabX = frame.x;
      windowDrag.grabY = frame.y;
    }
    const targetX =
      windowDrag.left +
      (frame.x - windowDrag.grabX) * windowDrag.screenWidth * WINDOW_DRAG_GAIN;
    const targetY =
      windowDrag.top +
      (frame.y - windowDrag.grabY) * windowDrag.screenHeight * WINDOW_DRAG_GAIN;

    // Start a new segment from wherever the window has been drawn to.
    //
    // The pointer stream is the hand landmarker's rate - 10-20 Hz once a hand is
    // in view, which is what "it feels like it is trying to react but is being
    // slowed down by something" was describing. A window that only moved when a
    // sample arrived stepped, and the step was bigger the later the sample was.
    // Drawing a straight line to the new target over one sample interval, at
    // 60 Hz, keeps the window's speed equal to the hand's and removes the steps
    // without adding an easing tail on top of the inference latency.
    const now = Date.now();
    const gap = windowDrag.lastFrameAt === 0 ? 60 : now - windowDrag.lastFrameAt;
    windowDrag.lastFrameAt = now;
    windowDrag.segmentMs = segmentDuration(gap);
    windowDrag.segmentStart = now;
    windowDrag.fromX = windowDrag.smoothX ?? targetX;
    windowDrag.fromY = windowDrag.smoothY ?? targetY;
    windowDrag.toX = targetX;
    windowDrag.toY = targetY;
    stepWindowDrag(now);
  });
  gestures.on('error', (message: string) => {
    log.error('ipc', 'Gesture bridge reported an error.', message);
    releaseOsPointer();
    endWindowDrag();
    endOwnCaptionDrag();
    endOwnResize();
    endWindowCycle('gesture error');
    // Remembered too, so a renderer that starts later sees the reason instead of
    // an unexplained "the camera could not start".
    lastGestureState = { state: 'failed', error: message };
    emit(EV.gestureState, { state: 'failed', error: message });
  });

  ipcMain.handle(IPC.gestureStart, () => gestures.start());
  ipcMain.handle(IPC.gestureRestart, () => {
    releaseOsPointer();
    endWindowDrag();
    endOwnCaptionDrag();
    endOwnResize();
    endWindowCycle('restart');
    return gestures.restart();
  });
  ipcMain.handle(IPC.gestureStop, () => {
    releaseOsPointer();
    endWindowDrag();
    endOwnCaptionDrag();
    endOwnResize();
    endWindowCycle('stopped');
    gestures.stop();
  });
  ipcMain.handle(IPC.gestureArm, () => {
    const ok = gestures.arm();
    // Persist the choice here, with the action, so a camera restart keeps the
    // user's intent even if the renderer never gets to write the preference.
    if (ok) settings.update({ gestureArmedByDefault: true });
    return {
      ok,
      message: ok
        ? 'Armed. Pinch to click and hold to drag; raise a fist in front to grab the active window.'
        : 'The gesture service is not running yet.',
    };
  });
  ipcMain.handle(IPC.gestureDisarm, () => {
    // Do not wait for the service to acknowledge: a disarm is a safety action,
    // and a wedged helper must not leave the OS button down or a window moving.
    releaseOsPointer();
    endWindowDrag();
    endOwnCaptionDrag();
    endOwnResize();
    endWindowCycle('disarmed');
    const ok = gestures.disarm();
    if (ok) settings.update({ gestureArmedByDefault: false });
    return {
      ok,
      message: ok
        ? 'Disarmed. The hand no longer moves the cursor, and clicks and grabs are off.'
        : 'The gesture service is not running.',
    };
  });
  ipcMain.handle(IPC.gestureGazeCalibrate, (_e, target: 'laptop' | 'tablet') => {
    const which: 'laptop' | 'tablet' = target === 'tablet' ? 'tablet' : 'laptop';
    const ok = gestures.calibrateGaze(which);
    return {
      ok,
      message: ok
        ? which === 'tablet'
          ? 'Recording this head angle as “looking at the iPad”. Now look at the laptop and press the other button.'
          : 'Recording this head angle as “looking at the laptop”. Now look at the iPad and press the other button.'
        : 'The gesture service is not running.',
    };
  });
  ipcMain.handle(IPC.gestureState, () => ({
    state: gestures.state,
    error: lastGestureState?.state === 'failed' ? lastGestureState.error : null,
  }));
}

/**
 * Mean brightness of a window thumbnail, 0..255.
 *
 * Used to recognise windows that have no pixels to capture. On this machine a
 * Wispr Flow helper window titled "Status" sits above everything in the window
 * list, enumerates with a normal name and a non-zero thumbnail size, and
 * captures as pure black - so it passed every earlier check and became
 * "a small black window with the title status" on the iPad.
 */
function thumbnailBrightness(image: NativeImage): number {
  try {
    const { width, height } = image.getSize();
    if (width <= 0 || height <= 0) return 0;
    const data = image.resize({ width: 8, height: 8, quality: 'good' }).toBitmap();
    let sum = 0;
    let count = 0;
    for (let i = 0; i + 3 < data.length; i += 4) {
      sum += (data[i]! + data[i + 1]! + data[i + 2]!) / 3;
      count += 1;
    }
    return count === 0 ? 0 : sum / count;
  } catch {
    // A thumbnail that cannot be read is not evidence of content.
    return 0;
  }
}

/** Below this, a thumbnail is indistinguishable from a window with no pixels. */
const BLACK_THUMBNAIL_MAX = 2;

/**
 * Visible shell surfaces that are not carryable windows.
 *
 * These pass the helper's "titled, large, visible" filter but show no app
 * content, so a capture of one is either a frozen desktop or the alt-tab surface.
 * Kept as lower-case names because matches are case-insensitive.
 */
const SHELL_WINDOW_NAMES = new Set([
  'program manager',
  'task switching',
  'task view',
  'start',
  'search',
  'windows input experience',
  'action center',
  'notification center',
]);

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((v): v is string => typeof v === 'string').slice(0, 200);
}

function sanitiseCatalog(catalog: SourceCatalog): SourceCatalog {
  const sources = Array.isArray(catalog?.sources)
    ? catalog.sources
        .filter((s) => typeof s?.id === 'string' && typeof s?.name === 'string')
        .slice(0, 100)
    : [];
  const activeSourceId =
    typeof catalog?.activeSourceId === 'string' && sources.some((s) => s.id === catalog.activeSourceId)
      ? catalog.activeSourceId
      : null;
  return { sources, activeSourceId };
}
