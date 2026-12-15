/**
 * When a second pinch is the second half of a double-click.
 *
 * Windows decides this on the *second button-down*: it pairs the click with the
 * previous one when the new down is within `GetDoubleClickTime()` (500 ms by
 * default) of the previous down and the cursor has not left the double-click
 * rectangle (SM_CXDOUBLECLK, 4 px) since then - effectively zero slop once it has
 * classified a click, because the rect is measured from the previous *down*, not
 * from the previous up.
 *
 * A pinching hand cannot hit a 4 px rectangle twice, so the second press is
 * snapped onto the first one's point. Doing that always is wrong - a quick
 * deliberate click somewhere else would be dragged back - so the snap has two
 * limits, and both of them were guesses before this file:
 *
 * * The *time* was 500 ms measured from the previous release, which is not when
 *   Windows starts counting. A pinch is held for 80-140 ms, so a third of the
 *   window was gone before the second click could even start, and a slow first
 *   pinch (over 500 ms) left no window at all even though Windows would still
 *   pair the clicks. The limits are now read from the system: the double-click
 *   time from the previous *down*, with ~70 ms of slack for the hand itself (it
 *   must come down before Windows' deadline, and the snap must agree with what
 *   Windows is about to decide). It is now a *decision* window of 1.2 s - the
 *   time two pinches meant as one double-click take - while Windows' own 500 ms
 *   still decides whether the second half can be a single click (see
 *   `windowsPairsItself`).
 * * The *radius* was 30 px, chosen for landmark drift but meaningless next to a
 *   target: a 14 px Explorer icon is 14 px, and a second click on its neighbour
 *   also lies inside 30 px. It is now the larger of two independent limits - the
 *   hand's own drift budget (a small multiple of the recorded 7-25 px) and a
 *   fraction of the target under the first click, measured before the first press
 *   reports where the desktop is going.
 */

/** Landmark drift between two pinches: a snap must never be tighter than this. */
export const SNAP_DRIFT_PX = 28;

/**
 * How much of the double-click time is kept clear of the hand's own latency.
 *
 * This used to be 70 ms. Measured on hardware, that made the pair window 430 ms,
 * and a real double pinch is slower than that on a loaded laptop: the service
 * runs at 10-27 fps, so the pinch settle (30 ms), the first hold, the release
 * debounce (40 ms) and the second settle each cost at least one frame. At 10 fps
 * those alone are ~400 ms before the second pinch is even reported, so genuine
 * pairs kept landing outside the window and File Explorer only ever got single
 * clicks - reported as "double clicks are not registering". The injection itself
 * is immediate (it skips the 24 ms hover wait), so almost the whole Windows
 * window is usable; 15 ms covers clock granularity only.
 */
export const SNAP_LATENCY_MS = 15;

/** Above this share of the screen the rectangle is a window, not a target. */
export const MAX_TARGET_SHARE = 0.08;

/**
 * How large the thing under the first click is, from the window rectangle the
 * shell reports for it.
 *
 * The rectangle is the top-level *window*, not the icon or the list row the click
 * lands on, so it is only trusted when it is small enough to be about the thing
 * that was clicked: a desktop icon's window, a taskbar button, a flyout. A
 * maximised Explorer window is a whole screen, and pairing two clicks anywhere
 * inside it would turn two folders clicked a second apart into a double-click.
 * Untrusted sizes come back as `null`, which leaves the drift budget in charge.
 */
export function targetExtentFromWindow(
  window: { width: number; height: number } | null,
  screen: { width: number; height: number },
): number | null {
  if (!window) return null;
  const { width, height } = window;
  if (!(width > 0) || !(height > 0)) return null;
  const screenArea = screen.width * screen.height;
  if (!(screenArea > 0)) return null;
  if (width * height > screenArea * MAX_TARGET_SHARE) return null;
  // A hit-test window can be a long window-manager overlay; only its smallest
  // side says anything about the target.
  return Math.min(width, height);
}

export interface DoubleClickRules {
  /** GetDoubleClickTime(), ms. */
  timeMs: number;
  /** SM_CXDOUBLECLK, px. Windows' own rectangle. */
  slopPx: number;
}

/** Used until the helper has answered `DQ` (or on a platform without it). */
export const DEFAULT_DOUBLE_CLICK: DoubleClickRules = { timeMs: 500, slopPx: 4 };

/**
 * How far a second press may land from the first and still be snapped onto it.
 *
 * `targetExtentPx` is how large the thing under the first click is, when known:
 * an Explorer icon is `iconSize + ((space - iconSize) / 2)` in Explorer's own
 * layout, a window caption several hundred pixels wide. The snap is allowed to
 * cover half of it, so a press that is still on the same target is paired and a
 * press on its neighbour is not. The drift budget applies when nothing is known:
 * the taskbar, a menu item, an empty desktop.
 *
 * The radius is always at least the system's own double-click slop: a Windows
 * setting that widens the rectangle (accessibility, a shaky hand) widens the
 * snap with it, so the two never disagree. It is never *only* the slop - a hand
 * cannot hit a 4 px rectangle twice - so the drift budget is the floor in practice.
 */
export function snapRadiusPx(
  targetExtentPx: number | null,
  driftPx: number = SNAP_DRIFT_PX,
  slopPx: number = DEFAULT_DOUBLE_CLICK.slopPx,
): number {
  const floor = Math.max(driftPx, Number.isFinite(slopPx) ? slopPx : 0);
  if (targetExtentPx === null || !Number.isFinite(targetExtentPx) || targetExtentPx <= 0) {
    return floor;
  }
  return Math.max(floor, Math.round(targetExtentPx / 2));
}

/** The longest gap between the first and second button-down that Windows pairs. */
export function pairWindowMs(rules: DoubleClickRules): number {
  return Math.max(0, rules.timeMs - SNAP_LATENCY_MS);
}

/**
 * How far apart two pinches may be and still be one double-click attempt.
 *
 * This is deliberately *not* the Windows window. A hand-click is not a
 * mouse-click: each pinch has to settle (30 ms), be held long enough to be a
 * click (~200 ms) and be released (40 ms debounce) before the next one can even
 * begin - a measured double pinch lands 550-720 ms apart on a 20 fps laptop.
 * The rejected pairs in the logs are exactly that: gap_ms 543, 658, 719.
 *
 * Pairing only inside 485 ms is what made a file open only after "spamming" the
 * pinch ten times: the user had to beat their own hand's timing. What the snap
 * actually needs to decide is whether the two pinches were aimed at the same
 * thing, and that is the radius's job; the time limit only has to separate one
 * attempt from a later, deliberate click.
 */
export const PAIR_INTENT_MS = 1_200;

/**
 * Whether Windows will pair the next button-down with the first one by itself.
 *
 * If it will, only the second half of the pair has to be injected: one real
 * click followed by one identical click at the same pixel is a double-click.
 * Sending a whole extra pair there would make three downs, and a third down is
 * a triple-click, which nothing in this app means.
 */
export function windowsPairsItself(gapMs: number, rules: DoubleClickRules): boolean {
  return gapMs >= 0 && gapMs <= pairWindowMs(rules);
}

/**
 * How long before the pair window closes the target probe is worth starting.
 *
 * The probe describes the *second* click's target and has to be answered before
 * that click lands; it costs a few milliseconds and is sent with the press.
 */
export const PAIR_LOOKAHEAD_MS = 50;

/**
 * Whether a press that began at `previous.at` should become an injected pair.
 *
 * "Close enough" is deliberately generous. Windows itself will not pair these
 * clicks - it wants 4 px between two button-downs - so the pair is injected, and
 * the injected pair lands on one point exactly. The only job left for the
 * distance is telling two pinches on one target from two pinches on different
 * targets, which is why the radius is half the measured target rather than the
 * 4 px Windows uses.
 */
export function isSecondClick(
  position: { x: number; y: number },
  previous: { at: number; x: number; y: number } | null,
  gapMs: number,
  rules: DoubleClickRules,
  radiusPx: number,
): boolean {
  if (previous === null) return false;
  if (!(gapMs >= 0) || gapMs > Math.max(pairWindowMs(rules), PAIR_INTENT_MS)) return false;
  return (
    Math.abs(position.x - previous.x) <= radiusPx &&
    Math.abs(position.y - previous.y) <= radiusPx
  );
}

/**
 * The same rules as reported by the helper (`DQ` → `DOUBLECLICK <time> <slop>`).
 *
 * Anything unreadable keeps the Windows defaults: a broken answer must not turn
 * the snap off or make it unbounded.
 */
export function parseDoubleClick(line: string): DoubleClickRules | null {
  const match = /^DOUBLECLICK\s+(\d+)\s+(\d+)$/.exec(line.trim());
  if (!match) return null;
  const timeMs = Number(match[1]);
  const slopPx = Number(match[2]);
  if (!(timeMs >= 100 && timeMs <= 5000)) return null;
  if (!(slopPx >= 0 && slopPx <= 32)) return null;
  return { timeMs, slopPx };
}
