/**
 * Where the real cursor may sit while the left button is down and the hand has
 * not yet turned the press into a drag.
 *
 * A pinch-click used to freeze the cursor completely until the click was
 * committed or released - up to ~250 ms of dead pointer after *every* click.
 * Reported as "whenever I click, everything momentarily freezes", and most
 * obvious inside ORBIT because the preview cursor is drawn from the same
 * pointer stream.
 *
 * A click is still a click as long as the button-up lands on the control the
 * button-down hit, so the cursor does not have to freeze: it may follow the hand
 * within a tremor's distance of the press point. Beyond that distance the press
 * has already been classified as a drag and moves freely.
 *
 * The clamp is a pure function so it can be checked without a window or a mouse.
 */

/**
 * Radius, in screen pixels, the cursor may drift from the press point.
 *
 * Kept to the distance Windows itself still counts as "the pointer did not move"
 * during a click (SM_CXDRAG, 4 px). It was 6, which is visibly *not* "a few
 * pixels": the clamp keeps the cursor on the circle, so a hand resting 10-15 px
 * off the press point held the cursor up to 6 px away from it for the whole
 * press, and the release then showed the real position - reported as "after the
 * first click the cursor suddenly teleports". A radius Windows would not call a
 * move costs nothing and makes the drop at most one or two pixels.
 */
export const CLICK_HOLD_PX = 3;

/**
 * How far the *hand* must travel from where it pinched before the press is a
 * drag, in screen pixels.
 *
 * Closing and opening the fingers moves the palm: real clicks were logged as
 * "Press became a drag" after 12-50 px. A mouse or a finger on the iPad is far
 * steadier, so those keep the small threshold.
 */
export const HAND_DRAG_THRESHOLD_PX = 56;

/**
 * ...and for how long it must stay beyond that. One bad landmark frame is not
 * an intention; the next one (about 60 ms later) either confirms it or not.
 */
export const HAND_DRAG_DWELL_MS = 70;

/** State of the hand's drag decision for one press. */
export interface HandDrag {
  dragging: boolean;
  /** When the hand last crossed the threshold, or null while inside it. */
  since: number | null;
}

/** Fold one hand sample into the drag decision. */
export function judgeHandDrag(travelPx: number, since: number | null, now: number): HandDrag {
  if (!(travelPx >= HAND_DRAG_THRESHOLD_PX)) return { dragging: false, since: null };
  const started = since ?? now;
  return { dragging: now - started >= HAND_DRAG_DWELL_MS, since: started };
}

export interface ClampedPoint {
  x: number;
  y: number;
  /** True when the raw point was outside the radius and had to be pulled in. */
  clamped: boolean;
}

/**
 * Pull `point` back to within `holdPx` of `press`.
 *
 * Rounding to whole pixels happens after the clamp, in the caller, because the
 * helper takes integers.
 */
export function clampToPress(
  point: { x: number; y: number },
  press: { x: number; y: number } | null,
  holdPx: number = CLICK_HOLD_PX,
): ClampedPoint {
  if (
    press === null ||
    !Number.isFinite(point.x) ||
    !Number.isFinite(point.y) ||
    !Number.isFinite(press.x) ||
    !Number.isFinite(press.y) ||
    holdPx <= 0
  ) {
    return { x: point.x, y: point.y, clamped: false };
  }
  const dx = point.x - press.x;
  const dy = point.y - press.y;
  const distance = Math.hypot(dx, dy);
  if (distance <= holdPx) return { x: point.x, y: point.y, clamped: false };
  const k = holdPx / distance;
  return { x: press.x + dx * k, y: press.y + dy * k, clamped: true };
}

/** What the cursor should do with one pointer sample while the button is down. */
export interface PressMove {
  x: number;
  y: number;
  /** The hand moved far enough that this press is a drag, not a click. */
  dragging: boolean;
  /** The point was pulled back into the press point's tremor radius. */
  clamped: boolean;
}

/**
 * Decide where the cursor goes for one sample of a held press.
 *
 * Below the press limit this is still a click, so the point is clamped into the
 * tremor radius around the press point - the cursor follows the hand without the
 * button-up sliding off the control. At or beyond the limit the press has become
 * a drag and the point is passed through untouched.
 */
export function holdWhilePressed(
  point: { x: number; y: number },
  press: { x: number; y: number } | null,
  options: {
    settling: boolean;
    settleLimitPx: number;
    dragLimitPx: number;
    holdPx?: number;
  },
  /** Where the cursor physically is, when it is not `point`. */
  from: { x: number; y: number } | null = null,
): PressMove {
  const passthrough = { x: point.x, y: point.y, dragging: false, clamped: false };
  if (
    press === null ||
    !Number.isFinite(point.x) ||
    !Number.isFinite(point.y) ||
    !Number.isFinite(press.x) ||
    !Number.isFinite(press.y)
  ) {
    return passthrough;
  }
  const distance = Math.hypot(point.x - press.x, point.y - press.y);
  const limit = options.settling ? options.settleLimitPx : options.dragLimitPx;
  if (distance >= limit) return { ...passthrough, dragging: true };
  const start = from !== null && Number.isFinite(from.x) && Number.isFinite(from.y) ? from : point;
  const held = seekClamped(start, point, press, options.holdPx ?? CLICK_HOLD_PX);
  return { x: held.x, y: held.y, dragging: false, clamped: held.clamped };
}

/**
 * Where to draw the cursor this sample: the furthest point along
 * `from -> point` that is still inside the click radius around `press`.
 *
 * Stopping at the edge instead of jumping onto it is what keeps the cursor
 * smooth: a hand that rests 10-15 px off the press point is out of the radius,
 * and drawing it at the projected circle point moved it there in a single frame -
 * a visible teleport. Walking the segment pulls it in by the few pixels it takes
 * per sample, so the catch-up is the glide it should be.
 *
 * `clamped` describes the hand position, not the drawn one: it is true when the
 * hand itself is outside the radius, which is what the caller reports.
 */
/**
 * How far the hand drifted while a click was held, and where it ended up.
 *
 * A pinch is not free: closing the fingers shifts where the palm reads by
 * 10-15 px, and that shift is only hidden, not removed, while the button is
 * down - the cursor is held on the press point and then follows the hand again
 * the moment the click lands. The result was reported as "whenever I double
 * click the cursor moves slightly to the right": every click left the pointer a
 * few pixels off, because the pitch of the hand changed under it.
 *
 * Absorbing the drift means the click itself never moves the cursor. The next
 * deliberate hand movement clears it (see `applyClickDrift`), and a new press
 * clears it too, so it can never accumulate into a permanent offset.
 */
export interface ClickDrift {
  /** Where the hand was asking for the cursor when the press ended. */
  handX: number;
  handY: number;
  /** Added to every sample so the cursor stays where the click left it. */
  dx: number;
  dy: number;
}

/**
 * How far the hand may move before an absorbed click drift starts to fade, and
 * the distance by which it has faded away completely.
 *
 * Well above the few pixels a pinch costs and well below any movement meant to
 * move the cursor. Between the two the offset is faded rather than dropped, so a
 * real sweep never ends in a sideways step - which is the very thing the offset
 * exists to remove.
 */
export const CLICK_DRIFT_DEAD_PX = 8;
export const CLICK_DRIFT_CLEAR_PX = 32;

/** Remember where the hand ended a click, relative to the point that was clicked. */
export function absorbClickDrift(
  press: { x: number; y: number } | null,
  hand: { x: number; y: number } | null,
): ClickDrift | null {
  if (press === null || hand === null) return null;
  if (
    !Number.isFinite(press.x) ||
    !Number.isFinite(press.y) ||
    !Number.isFinite(hand.x) ||
    !Number.isFinite(hand.y)
  ) {
    return null;
  }
  const dx = press.x - hand.x;
  const dy = press.y - hand.y;
  // Whole-pixel noise is not worth holding the pointer for.
  if (Math.hypot(dx, dy) < 1) return null;
  return { handX: hand.x, handY: hand.y, dx, dy };
}

/**
 * Apply an absorbed click drift to a new sample.
 *
 * Returns the sample to use and the drift that survives: the full offset while
 * the hand is still where the click left it, a shrinking share of it during a
 * real movement, and `null` once that movement has carried the pointer freely
 * for `CLICK_DRIFT_CLEAR_PX`, so the switch back to the raw hand is invisible.
 */
export function applyClickDrift(
  point: { x: number; y: number },
  drift: ClickDrift | null,
  deadPx: number = CLICK_DRIFT_DEAD_PX,
  clearPx: number = CLICK_DRIFT_CLEAR_PX,
): { x: number; y: number; drift: ClickDrift | null } {
  if (drift === null) return { x: point.x, y: point.y, drift };
  const moved = Math.hypot(point.x - drift.handX, point.y - drift.handY);
  // A large offset is faded over a proportionally longer movement, so the cursor
  // never runs at more than about one and a half times the hand while it goes.
  const clear = Math.max(clearPx, deadPx + 2 * Math.hypot(drift.dx, drift.dy));
  if (moved <= deadPx) {
    return { x: point.x + drift.dx, y: point.y + drift.dy, drift };
  }
  if (moved >= clear) return { x: point.x, y: point.y, drift: null };
  const share = 1 - (moved - deadPx) / (clear - deadPx);
  return { x: point.x + drift.dx * share, y: point.y + drift.dy * share, drift };
}

export function seekClamped(
  from: { x: number; y: number },
  point: { x: number; y: number },
  press: { x: number; y: number },
  holdPx: number = CLICK_HOLD_PX,
): ClampedPoint {
  const outside = Math.hypot(point.x - press.x, point.y - press.y) > holdPx;
  if (holdPx <= 0) return { x: point.x, y: point.y, clamped: outside };
  // One radius for the start and for the circle it is solved against. Using a
  // slightly smaller circle here than `clampToPress` leaves the cursor on put
  // `start` a hair *outside* the region, and the exit root collapsed to ~0 - the
  // cursor then stopped dead whenever the hand drifted straight outwards, with no
  // sideways component to carry it round.
  const start =
    Math.hypot(from.x - press.x, from.y - press.y) > holdPx
      ? clampToPress(from, press, holdPx)
      : { x: from.x, y: from.y, clamped: false };
  // The hand is inside the circle: the cursor may simply follow it.
  if (!outside) return { x: point.x, y: point.y, clamped: false };
  const dx = point.x - start.x;
  const dy = point.y - start.y;
  const lengthSq = dx * dx + dy * dy;
  if (lengthSq < 1e-12) return { x: start.x, y: start.y, clamped: true };

  // Solve |start + t d - press| = holdPx for the furthest t in [0, 1].
  //
  // `start` is inside or on the circle and the hand is outside it, so the
  // segment leaves the circle exactly once, at the larger root - the cursor may
  // travel that far this sample and no further. When the cursor is already on the
  // circle travelling along it, both roots are equal and the answer is the
  // circle point; that is correct, not a stall.
  const ox = start.x - press.x;
  const oy = start.y - press.y;
  const b = 2 * (ox * dx + oy * dy);
  const c = ox * ox + oy * oy - holdPx * holdPx;
  const disc = b * b - 4 * lengthSq * c;
  if (disc <= 0) {
    // Tangent to the circle: there is no exit to walk to, so stop at the edge.
    return { ...clampToPress(point, press, holdPx), clamped: true };
  }
  const t = Math.min(1, (-b + Math.sqrt(disc)) / (2 * lengthSq));
  if (!(t > 0)) return { ...clampToPress(point, press, holdPx), clamped: true };
  return { x: start.x + dx * t, y: start.y + dy * t, clamped: outside };
}
