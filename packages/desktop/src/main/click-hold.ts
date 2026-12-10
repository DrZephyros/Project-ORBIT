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

/** Radius, in screen pixels, the cursor may drift from the press point. */
export const CLICK_HOLD_PX = 6;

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
  const held = clampToPress(point, press, options.holdPx ?? CLICK_HOLD_PX);
  return { x: held.x, y: held.y, dragging: false, clamped: held.clamped };
}
