/**
 * Keeping the pointer helper and Electron in the same pixel space.
 *
 * Electron works in DIP (`Display.bounds`): 1536x864 on this laptop's
 * 1920x1080 display at 125%. The helper drives the real cursor with
 * `SetCursorPos` and measures windows with `GetWindowRect`, and those calls use
 * whatever space *its* process is DPI-aware in.
 *
 * The helper is pinned to the virtualised (DPI-unaware) space at startup, which
 * makes both spaces identical. This module is the belt to that braces: if the
 * pin ever fails - an older Windows, a future Electron change, a different
 * display - the numbers still cross the boundary correctly instead of
 * silently shrinking the reachable screen.
 *
 * Why it matters: when the helper is DPI-aware and Electron is not, every
 * coordinate the desktop sends is a DIP *number* used as a physical pixel. At
 * 125% that confines the cursor to the top-left 80% of the display - reported
 * as "the bottom part and the right side are boxed up, it cannot move there".
 * The same 1.25x made every grabbed window rectangle look 25% too large, which
 * compounded into "it keeps extending infinitely toward the right".
 *
 * Pure functions, so the arithmetic is checked without a window or a DPI
 * (see `coordinate-space.test.mjs`).
 */

export interface SpaceSize {
  width: number;
  height: number;
}

export interface SpaceScale {
  x: number;
  y: number;
}

/** No conversion needed - the two spaces agree, or one of them is unknown. */
export const UNIT_SCALE: SpaceScale = { x: 1, y: 1 };

/**
 * Ratio that turns a DIP coordinate into the helper's coordinate.
 *
 * `helper` is the size the helper itself reports for its virtual screen (what
 * `GetSystemMetrics` answers inside it). When it equals the display's DIP size
 * the ratio is exactly 1 and every function below is a no-op.
 *
 * Non-finite or non-positive sizes return 1 rather than a bad ratio: a wrong
 * scale would send the cursor somewhere random, while no scale leaves it in the
 * space the code was written for.
 */
export function spaceScale(helper: SpaceSize | null, dip: SpaceSize | null): SpaceScale {
  if (!helper || !dip) return UNIT_SCALE;
  if (
    !Number.isFinite(helper.width) ||
    !Number.isFinite(helper.height) ||
    !Number.isFinite(dip.width) ||
    !Number.isFinite(dip.height) ||
    helper.width <= 0 ||
    helper.height <= 0 ||
    dip.width <= 0 ||
    dip.height <= 0
  ) {
    return UNIT_SCALE;
  }
  const x = helper.width / dip.width;
  const y = helper.height / dip.height;
  if (!Number.isFinite(x) || !Number.isFinite(y) || x <= 0 || y <= 0) return UNIT_SCALE;
  return { x, y };
}

/** True when a conversion is actually in force. */
export function isScaled(scale: SpaceScale): boolean {
  return Math.abs(scale.x - 1) > 1e-9 || Math.abs(scale.y - 1) > 1e-9;
}

const scaled = (value: number, factor: number): number => {
  const out = value * factor;
  return Number.isFinite(out) ? Math.round(out) : value;
};

/** The exact inverse, for a reply travelling the other way. */
const unscaled = (value: number, factor: number): number => {
  const out = value / factor;
  return Number.isFinite(out) ? Math.round(out) : value;
};

/**
 * Convert one outgoing helper command from DIP to the helper's space.
 *
 * Only the commands that carry screen coordinates are touched. `G` (grab) has
 * a pid and a window handle before its point, `U` (target query) has a request
 * id, and everything else is a button/key transition with no position at all.
 * An unrecognised or malformed line is returned untouched, so a protocol change
 * degrades to "no conversion" rather than corrupting the command.
 */
export function scaleOutgoing(line: string, scale: SpaceScale): string {
  if (!isScaled(scale)) return line;
  const parts = line.split(' ');
  const head = parts[0];

  // "<cmd> <x> <y>"
  if ((head === 'M' || head === 'DD' || head === 'DC' || head === 'P') && parts.length === 3) {
    return `${head} ${scaled(Number(parts[1]!), scale.x)} ${scaled(Number(parts[2]!), scale.y)}`;
  }
  // "U <id> <x> <y>"
  if (head === 'U' && parts.length === 4) {
    return `${head} ${parts[1]} ${scaled(Number(parts[2]!), scale.x)} ${scaled(
      Number(parts[3]!),
      scale.y,
    )}`;
  }
  // "G <pid> <hwnd> <x> <y>" - the point is optional, and omitted when absent.
  if (head === 'G' && parts.length === 5) {
    return `${head} ${parts[1]} ${parts[2]} ${scaled(Number(parts[3]!), scale.x)} ${scaled(
      Number(parts[4]!),
      scale.y,
    )}`;
  }
  // "OWN <id> <pid> <x> <y>" - the window-ownership probe for the same point.
  if (head === 'OWN' && parts.length === 5) {
    return `${head} ${parts[1]} ${parts[2]} ${scaled(Number(parts[3]!), scale.x)} ${scaled(
      Number(parts[4]!),
      scale.y,
    )}`;
  }
  return line;
}

/**
 * Convert one incoming helper reply from its space back to DIP.
 *
 * `W` is the grabbed window rectangle, `BOUNDS` the same for a named handle,
 * and `TARGET` reports the size of the thing under the pointer. Sizes and
 * positions are both divided back, because the caller compares them against
 * `Display.bounds`.
 */
export function scaleIncoming(line: string, scale: SpaceScale): string {
  if (!isScaled(scale)) return line;
  const parts = line.split(' ');
  const head = parts[0];

  // "W <hwnd> <left> <top> <right> <bottom> <zoomed>"
  if (head === 'W' && parts.length >= 7) {
    const hwnd = parts[1];
    const left = unscaled(Number(parts[2]!), scale.x);
    const top = unscaled(Number(parts[3]!), scale.y);
    const right = unscaled(Number(parts[4]!), scale.x);
    const bottom = unscaled(Number(parts[5]!), scale.y);
    const zoomed = parts[6];
    return `${head} ${hwnd} ${left} ${top} ${right} ${bottom} ${zoomed}`;
  }
  // "BOUNDS <hwnd> <left> <top> <right> <bottom>"
  if (head === 'BOUNDS' && parts.length >= 6) {
    const hwnd = parts[1];
    const left = unscaled(Number(parts[2]!), scale.x);
    const top = unscaled(Number(parts[3]!), scale.y);
    const right = unscaled(Number(parts[4]!), scale.x);
    const bottom = unscaled(Number(parts[5]!), scale.y);
    return `${head} ${hwnd} ${left} ${top} ${right} ${bottom}`;
  }
  // "TARGET <id> <width> <height>" or "TARGET <id> NONE"
  if (head === 'TARGET' && parts.length === 4 && parts[2] !== 'NONE') {
    const width = unscaled(Number(parts[2]!), scale.x);
    const height = unscaled(Number(parts[3]!), scale.y);
    return `${head} ${parts[1]} ${width} ${height}`;
  }
  return line;
}

/** Reduce a helper's reported screen to a `SpaceSize`, or `null` if unusable. */
export function parseScreenReply(line: string): SpaceSize | null {
  if (!line.startsWith('SCREEN ')) return null;
  const parts = line.slice('SCREEN '.length).trim().split(/\s+/);
  const width = Number(parts[0]);
  const height = Number(parts[1]);
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return null;
  }
  return { width, height };
}
