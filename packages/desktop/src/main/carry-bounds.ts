/**
 * Geometry for the carry overlay.
 *
 * Kept apart from `carry-indicator.ts` (which imports Electron) so the rule can
 * be checked without a browser process. See `carry-bounds.test.mjs`.
 */

/** Space around the grabbed window for the glow to spill into, in DIP. */
export const CARRY_PAD = 22;

export interface CarryRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * Window bounds for a carried rect: the rect plus the glow padding.
 *
 * This tracks the window exactly, even when it is dragged partly or wholly off
 * a display. It used to be clamped to `display.bounds`, which pinned the overlay
 * to the edge of the screen once the window crossed it: a window dragged
 * 1000 px past the left edge left the ring behind at x = -44, so the ring no
 * longer outlined anything and looked like it was drawn "outside" the window.
 * Windows can composite a partially off-screen overlay, and a window that is
 * fully off-screen has nothing to outline anyway.
 */
export function carryBounds(rect: CarryRect): {
  x: number;
  y: number;
  width: number;
  height: number;
} {
  return {
    x: Math.round(rect.left) - CARRY_PAD,
    y: Math.round(rect.top) - CARRY_PAD,
    width: Math.max(80, Math.round(rect.width) + CARRY_PAD * 2),
    height: Math.max(80, Math.round(rect.height) + CARRY_PAD * 2),
  };
}
