/**
 * Touch control of the laptop from the iPad.
 *
 * The iPad sends relative movement, like a trackpad, so every pixel of every
 * display is reachable from a screen of any size. The cursor position is kept
 * here as a float so slow, fine movement is not lost to rounding, and it is
 * re-read from Windows after a pause so a move made with the laptop's own mouse
 * or hand is picked up rather than undone.
 *
 * No Electron imports, so it runs under `node --test`.
 */
import type { ControlAction } from '@orbit/shared';

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface TouchPointer {
  place(x: number, y: number): void;
  move(x: number, y: number): void;
  press(x: number, y: number): boolean;
  release(): void;
  rightClick(): void;
  wheel(delta: number): void;
  typeText(text: string): void;
  pressKey(name: string): void;
}

export interface TouchControlDeps {
  pointer: TouchPointer;
  cursor: () => { x: number; y: number };
  displays: () => Rect[];
  enabled: () => boolean;
  now?: () => number;
}

/** After this long without touch input the real cursor position is re-read. */
export const RESYNC_MS = 500;
/** How long after the last touch the hand is kept from moving the cursor. */
export const TOUCH_PRIORITY_MS = 800;
/** A button held this long with no word from the iPad is let go. */
export const HOLD_LIMIT_MS = 20_000;

/** The nearest point that is actually on a display. */
export function clampToDisplays(displays: Rect[], x: number, y: number): { x: number; y: number } {
  let best = { x, y };
  let bestDistance = Number.POSITIVE_INFINITY;
  for (const d of displays) {
    const cx = Math.min(d.x + d.width - 1, Math.max(d.x, x));
    const cy = Math.min(d.y + d.height - 1, Math.max(d.y, y));
    const distance = Math.hypot(cx - x, cy - y);
    if (distance < bestDistance) {
      best = { x: cx, y: cy };
      bestDistance = distance;
    }
    if (distance === 0) break;
  }
  return best;
}

export class TouchControl {
  private position: { x: number; y: number } | null = null;
  private lastAt = Number.NEGATIVE_INFINITY;
  private held = false;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private readonly now: () => number;

  constructor(private readonly deps: TouchControlDeps) {
    this.now = deps.now ?? Date.now;
  }

  /** True while the iPad's finger should win over the laptop's hand tracking. */
  get active(): boolean {
    return this.held || this.now() - this.lastAt < TOUCH_PRIORITY_MS;
  }

  /** A touch on a shared window also outranks the hand for a moment. */
  note(): void {
    this.lastAt = this.now();
    this.position = null;
  }

  handle(action: ControlAction): void {
    if (!this.deps.enabled()) return;
    const at = this.now();
    if (!this.position || (!this.held && at - this.lastAt > RESYNC_MS)) {
      this.position = this.deps.cursor();
    }
    this.lastAt = at;
    if (this.held) this.armTimeout();
    const { pointer } = this.deps;
    switch (action.kind) {
      case 'move': {
        this.position = clampToDisplays(
          this.deps.displays(),
          this.position.x + action.dx,
          this.position.y + action.dy,
        );
        const x = Math.round(this.position.x);
        const y = Math.round(this.position.y);
        // `move` understands an active press (click versus drag).
        if (this.held) pointer.move(x, y);
        else pointer.place(x, y);
        return;
      }
      case 'down': {
        if (this.held) return;
        // `press` answers false when it completed a double-click by itself.
        this.held = pointer.press(Math.round(this.position.x), Math.round(this.position.y));
        if (this.held) this.armTimeout();
        return;
      }
      case 'up':
        this.release();
        return;
      case 'click': {
        this.release();
        if (action.button === 'right') {
          pointer.rightClick();
        } else if (pointer.press(Math.round(this.position.x), Math.round(this.position.y))) {
          pointer.release();
        }
        return;
      }
      case 'scroll':
        pointer.wheel(action.delta);
        return;
      case 'text':
        pointer.typeText(action.text);
        return;
      case 'key':
        pointer.pressKey(action.key);
        return;
    }
  }

  /** Let go of anything held. Safe to call at any time. */
  release(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    if (!this.held) return;
    this.held = false;
    this.deps.pointer.release();
  }

  private armTimeout(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => this.release(), HOLD_LIMIT_MS);
    this.timer.unref?.();
  }
}
