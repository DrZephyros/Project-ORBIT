/**
 * Turning a normalised hand position into a pointer coordinate.
 *
 * Extracted from `ipc.ts` so the arithmetic can be checked without an Electron
 * window or a hand - the same reason `drag-segment` and `own-aim` are separate
 * modules. The mapping is the absolute one described in `pointer_position`
 * (Python): the middle of the camera frame is the middle of the screen, and a
 * uniform gain covers the rest, so the same hand position always means the same
 * place whatever is attached.
 */

export interface ScreenBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

/**
 * The pointer coordinate for a hand at `(x, y)` on a display with `bounds`.
 *
 * `x` and `y` are normalised hand fractions and are clamped to `0..1`. The
 * result is always a pixel that exists: `bounds.width` and `bounds.height` are
 * sizes, so the last addressable column and row are one less. `Math.round` on a
 * hand at the very bottom of the frame otherwise produced the row just past the
 * display - measured as every press in the 15 Dec session logging `y: 864` on a
 * 1536x864 screen. Windows clamped the cursor to 863, so the click landed a row
 * away from where the hand asked, and the taskbar test (`y >= work.y +
 * work.height`) then treated those ordinary presses as taskbar presses, which
 * turns off double-click pairing for them.
 *
 * `inset` is a fraction of the display kept unreachable at every edge. It is 0
 * in the shipping configuration - the hand is allowed to reach the true edges,
 * because Windows' snap-to-maximise target is the top pixel row.
 */
export function screenPointForHand(
  bounds: ScreenBounds,
  x: number,
  y: number,
  inset = 0,
): { x: number; y: number } {
  const cx = Math.min(1, Math.max(0, Number.isFinite(x) ? x : 0.5));
  const cy = Math.min(1, Math.max(0, Number.isFinite(y) ? y : 0.5));
  const fx = inset + cx * (1 - 2 * inset);
  const fy = inset + cy * (1 - 2 * inset);
  const maxX = Math.max(bounds.x, Math.round(bounds.x + bounds.width) - 1);
  const maxY = Math.max(bounds.y, Math.round(bounds.y + bounds.height) - 1);
  const minX = Math.round(bounds.x);
  const minY = Math.round(bounds.y);
  return {
    x: Math.min(maxX, Math.max(minX, Math.round(bounds.x + fx * bounds.width))),
    y: Math.min(maxY, Math.max(minY, Math.round(bounds.y + fy * bounds.height))),
  };
}
