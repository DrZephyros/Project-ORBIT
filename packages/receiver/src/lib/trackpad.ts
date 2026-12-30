/**
 * Touch gestures for controlling the laptop. Pure logic, no DOM.
 *
 *   one finger move           move the cursor (faster swipes travel further)
 *   one finger tap            left click
 *   hold still, then move     drag
 *   two finger tap            right click
 *   two finger slide          scroll
 */
import type { ControlAction } from '@orbit/shared';

export const TAP_SLOP = 10;
export const HOLD_MS = 450;
const SCROLL_UNITS_PER_PX = 3;

interface Touch {
  x: number;
  y: number;
  startX: number;
  startY: number;
  at: number;
}

/**
 * Laptop pixels per iPad pixel. Slow movement is precise; a quick swipe crosses
 * even a very wide screen.
 */
export function acceleration(pxPerMs: number, sensitivity = 1): number {
  return sensitivity * (1 + Math.min(3, Math.max(0, pxPerMs - 0.1) * 1.8));
}

export class Trackpad {
  sensitivity = 1;
  dragging = false;
  private touches = new Map<number, Touch>();
  private startedAt = 0;
  private lastMoveAt = 0;
  private maxFingers = 0;
  private travelled = false;
  private scrollRemainder = 0;

  constructor(private readonly emit: (action: ControlAction) => void) {}

  down(id: number, x: number, y: number, t: number): void {
    if (this.touches.size === 0) {
      this.startedAt = t;
      this.maxFingers = 0;
      this.travelled = false;
      this.scrollRemainder = 0;
    }
    this.touches.set(id, { x, y, startX: x, startY: y, at: t });
    this.maxFingers = Math.max(this.maxFingers, this.touches.size);
    this.lastMoveAt = t;
  }

  /** Call once `HOLD_MS` after the first finger lands. */
  tick(t: number): boolean {
    if (this.dragging || this.travelled || this.maxFingers !== 1 || this.touches.size !== 1) return false;
    if (t - this.startedAt < HOLD_MS) return false;
    this.dragging = true;
    this.emit({ kind: 'down' });
    return true;
  }

  move(id: number, x: number, y: number, t: number): void {
    const touch = this.touches.get(id);
    if (!touch) return;
    const dx = x - touch.x;
    const dy = y - touch.y;
    touch.x = x;
    touch.y = y;
    if (Math.hypot(x - touch.startX, y - touch.startY) > TAP_SLOP) this.travelled = true;

    if (this.maxFingers === 2) {
      if (!this.travelled || this.touches.size !== 2) return;
      // Content follows the fingers. Each finger contributes half.
      this.scrollRemainder += (dy / 2) * SCROLL_UNITS_PER_PX;
      const delta = Math.trunc(this.scrollRemainder / 10) * 10;
      if (delta !== 0) {
        this.scrollRemainder -= delta;
        this.emit({ kind: 'scroll', delta });
      }
      return;
    }
    if (this.maxFingers !== 1) return;
    const gap = Math.max(8, t - this.lastMoveAt);
    this.lastMoveAt = t;
    // Hold the tap slop back so a tap never nudges the cursor off its target.
    if (!this.travelled) return;
    const gain = acceleration(Math.hypot(dx, dy) / gap, this.sensitivity);
    this.emit({ kind: 'move', dx: dx * gain, dy: dy * gain });
  }

  up(id: number, t: number): void {
    if (!this.touches.delete(id) || this.touches.size > 0) return;
    if (this.dragging) {
      this.dragging = false;
      this.emit({ kind: 'up' });
      return;
    }
    // Any still touch that has not become a drag is a tap: no dead time between.
    if (this.travelled || t - this.startedAt >= HOLD_MS) return;
    if (this.maxFingers === 1) this.emit({ kind: 'click', button: 'left' });
    else if (this.maxFingers === 2) this.emit({ kind: 'click', button: 'right' });
  }

  /** The system took the touches away: never leave a button held. */
  cancel(): void {
    this.touches.clear();
    if (this.dragging) this.emit({ kind: 'up' });
    this.dragging = false;
  }
}

/**
 * Where a touch lands inside the video picture, as fractions of the picture.
 * The video is letterboxed (`object-fit: contain`), so the element's own box is
 * not the window: mapping to the box put touches next to their target.
 */
export function videoPoint(
  clientX: number,
  clientY: number,
  box: { left: number; top: number; width: number; height: number },
  videoWidth: number,
  videoHeight: number,
): { x: number; y: number } {
  const vw = videoWidth > 0 ? videoWidth : box.width;
  const vh = videoHeight > 0 ? videoHeight : box.height;
  const scale = Math.min(box.width / vw, box.height / vh) || 1;
  const width = vw * scale;
  const height = vh * scale;
  const left = box.left + (box.width - width) / 2;
  const top = box.top + (box.height - height) / 2;
  return {
    x: Math.min(1, Math.max(0, (clientX - left) / width)),
    y: Math.min(1, Math.max(0, (clientY - top) / height)),
  };
}
