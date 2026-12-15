/**
 * Where a fist may put a grabbed window.
 *
 * Kept apart from `ipc.ts` (which imports Electron) so the rule can be checked
 * without a window or a hand. See `window-drag-bounds.test.mjs`.
 */

/**
 * How much of a *foreign* window has to stay on screen.
 *
 * Other apps are allowed to hang off an edge: a window dragged mostly past the
 * right edge is a legitimate place to park it, and the OS still lets you pull it
 * back. Only a thin strip has to remain so it can be grabbed again.
 */
export const DRAG_MIN_VISIBLE = 72;

/** The display the window is being dragged on, plus the window's own size. */
export interface DragBounds {
  screenLeft: number;
  screenTop: number;
  screenWidth: number;
  screenHeight: number;
  width: number;
  height: number;
}

/**
 * Clamp a window origin to the display it is being dragged on.
 *
 * ORBIT's own window is clamped *fully* inside the display. Its drag is applied
 * in-process with `setPosition`, which is the only clamp it gets - unlike a real
 * Windows move there is no OS behaviour pulling it back. When it was clamped
 * with the foreign-window rule, a held fist walked its left edge to
 * `screenWidth - 72` and left the window hanging more than a screen-width past
 * the right edge: reported as "I hold the app with my fist and it just extends
 * infinitely toward the right". A full containment makes the right edge the
 * hard stop, so holding the fist still cannot push it further.
 *
 * A window wider or taller than the display pins to the top-left instead of
 * producing an inverted range, so the caption and its buttons stay reachable.
 */
export function clampWindowDrag(
  x: number,
  y: number,
  bounds: DragBounds,
  own: boolean,
): { x: number; y: number } {
  const { screenLeft, screenTop, screenWidth, screenHeight, width, height } = bounds;

  let minX: number;
  let maxX: number;
  let minY: number;
  let maxY: number;
  if (own) {
    minX = screenLeft;
    maxX = Math.max(screenLeft, screenLeft + screenWidth - width);
    minY = screenTop;
    maxY = Math.max(screenTop, screenTop + screenHeight - height);
  } else {
    minX = screenLeft - Math.max(0, width - DRAG_MIN_VISIBLE);
    maxX = screenLeft + screenWidth - DRAG_MIN_VISIBLE;
    minY = screenTop;
    maxY = screenTop + screenHeight - DRAG_MIN_VISIBLE;
  }

  // A landmark glitch or a bad display metric can hand us NaN/Infinity. Pinning
  // that to the top-left is better than passing it to `setPosition`, which
  // throws and used to poison the drag interval.
  const cx = Number.isFinite(x) ? x : minX;
  const cy = Number.isFinite(y) ? y : minY;

  return {
    x: Math.min(Math.max(cx, minX), maxX),
    y: Math.min(Math.max(cy, minY), maxY),
  };
}

/** A window rectangle, as Electron's `getBounds`/`setBounds` take it. */
export interface WindowRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** The caption drag fields that have to be re-anchored after a restore. */
export interface CaptionDragOrigin {
  left: number;
  top: number;
  width: number;
  height: number;
  cursorOffsetX: number;
  cursorOffsetY: number;
}

/** How far down the restored caption the carried cursor may sit, in DIP. */
export const CAPTION_CURSOR_MAX_Y = 20;

/**
 * Move a caption drag from the maximized rectangle onto the restored one.
 *
 * A drag that starts on a maximized window cannot keep using the maximized
 * origin. That origin is the invisible frame corner (`-8,-8` on Windows) and
 * the size is the whole display plus the frame, so the first downward sample
 * still computes a target at or above the display top: the maximize rule fires
 * again and ends the drag - the reported freeze followed by the window snapping
 * back to maximum size.
 *
 * The restored rectangle is the one Windows would have used. Keep the cursor at
 * the same fraction of the caption so the title bar stays under the hand, and
 * clamp it vertically onto the title band; a maximized window's frame is pushed
 * off-screen, so its raw offset can be below the restored caption.
 */
export function captionDragOriginOnRestore(
  drag: CaptionDragOrigin,
  normal: WindowRect,
): CaptionDragOrigin {
  const width = Math.max(1, Math.round(normal.width));
  const height = Math.max(1, Math.round(normal.height));
  const ratioX = drag.width > 0 ? drag.cursorOffsetX / drag.width : 0.5;
  return {
    left: Math.round(normal.x),
    top: Math.round(normal.y),
    width,
    height,
    cursorOffsetX: Math.round(Math.min(1, Math.max(0, ratioX)) * width),
    cursorOffsetY: Math.round(Math.min(Math.max(drag.cursorOffsetY, 0), CAPTION_CURSOR_MAX_Y)),
  };
}

/**
 * The rectangle ORBIT's own window should be given while a drag is running.
 *
 * Position-only moves did not stop the reported "it just keeps extending
 * infinitely toward the right" bug: the live log showed the window growing by
 * ~14 px *inside one hold* (1260 -> 1273) and by ~150 px between holds, so a
 * correctly clamped origin still produced an ever-wider window. The size is
 * therefore taken from the moment of the grab and re-applied on every tick, and
 * a maximised window is reported as needing a restore first because it cannot
 * take an arbitrary rectangle until it is un-maximised.
 *
 * Returns `null` for a non-finite request, so a bad landmark sample can never
 * reach `setBounds` and throw out of the drag timer. Whether a restore is
 * needed first is decided against the live window, in the caller.
 */
export function pinnedOwnRect(
  grab: { width: number; height: number },
  x: number,
  y: number,
): WindowRect | null {
  if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
  const width = Math.round(grab.width);
  const height = Math.round(grab.height);
  if (!Number.isFinite(width) || !Number.isFinite(height) || width < 1 || height < 1) return null;
  return { x: Math.round(x), y: Math.round(y), width, height };
}
