/**
 * Choosing between the visible cursor and the raw hand sample for a press on
 * ORBIT's own window frame.
 *
 * The cursor is smoothed and drawn at 60 Hz while the hand landmarks arrive at
 * 10-27 Hz, so while the hand travels towards the narrow title bar the raw hand
 * sample can already be outside the window while the visible cursor is still on
 * the caption. Hit-testing that press at the raw sample missed ORBIT's own
 * frame entirely - reported as "clicks don't work on the top bar of the window".
 * The cursor is the pixel the user is actually looking at, so the own-frame hit
 * test prefers it in that situation.
 *
 * That preference must not run unconditionally, though: if the cursor merely
 * happens to be resting over ORBIT's own frame while the user pinches to click
 * somewhere else, using the cursor hijacks the press and starts a caption drag
 * or presses an ORBIT window button instead. The raw hand point and the drawn
 * cursor only disagree because of smoothing while they are still tracking the
 * same target, so the cursor fallback is allowed only while the two agree
 * within a short distance.
 *
 * Kept pure so the boundary can be tested without Electron or a live camera.
 */

export interface AimPoint {
  x: number;
  y: number;
}

export interface OwnAimChoice extends AimPoint {
  /** True when the press point came from the visible cursor, not the hand sample. */
  usedCursor: boolean;
}

/**
 * Largest hand/cursor disagreement still treated as smoothing lag on one
 * target, in screen pixels.
 *
 * Measured successful own-frame presses on the 1536x864 display disagreed by
 * 2-19 px, including a bottom-border press whose smoothed cursor lagged 19 px
 * horizontally. Fast hand motion at the adaptive filter's limits plus the 60 Hz
 * segment can put the sample tens of pixels ahead of the drawn cursor, so 48 px
 * leaves room for that lag. A cursor left resting on ORBIT's frame while the
 * hand aims elsewhere is much farther away than this, and falls back to the
 * hand sample.
 */
export const OWN_AIM_MAX_GAP_PX = 48;

/**
 * Pick the own-frame hit-test point for a press.
 *
 * `cursorOnOwnFrame` is the caller's geometry test for the cursor point. The
 * cursor is used only when it is on ORBIT's frame and the hand sample agrees
 * with it; otherwise the hand sample is used unchanged. Non-finite points fail
 * closed to the hand sample.
 */
export function chooseOwnAim(
  hand: AimPoint,
  cursor: AimPoint,
  cursorOnOwnFrame: boolean,
  maxGapPx: number = OWN_AIM_MAX_GAP_PX,
): OwnAimChoice {
  const handFinite = Number.isFinite(hand.x) && Number.isFinite(hand.y);
  const cursorFinite = Number.isFinite(cursor.x) && Number.isFinite(cursor.y);
  if (
    !cursorOnOwnFrame ||
    !handFinite ||
    !cursorFinite ||
    !Number.isFinite(maxGapPx) ||
    maxGapPx < 0
  ) {
    return { x: hand.x, y: hand.y, usedCursor: false };
  }
  const gap = Math.hypot(cursor.x - hand.x, cursor.y - hand.y);
  if (gap <= maxGapPx) {
    return { x: cursor.x, y: cursor.y, usedCursor: true };
  }
  return { x: hand.x, y: hand.y, usedCursor: false };
}
