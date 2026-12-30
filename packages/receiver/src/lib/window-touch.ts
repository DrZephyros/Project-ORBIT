/** The gesture rules for a shared window, with no DOM or React. */
import type { ControlAction } from '@orbit/shared';
import { HOLD_MS, TAP_SLOP } from './trackpad.js';

export type RemoteTouch =
  | { t: 'pointer'; panelId: string; x: number; y: number; kind: 'move' | 'down' | 'up' }
  | { t: 'control'; action: ControlAction };

interface Fraction {
  x: number;
  y: number;
}

export class WindowTouch {
  private fingers = new Map<number, number>();
  private first: { id: number; x: number; y: number; at: Fraction } | null = null;
  private state: 'idle' | 'pending' | 'drag' | 'scroll' | 'done' = 'idle';
  private hold: ReturnType<typeof setTimeout> | null = null;
  private scrollRemainder = 0;
  private lastAt: Fraction = { x: 0, y: 0 };

  constructor(
    private readonly panelId: string,
    private readonly emit: (msg: RemoteTouch) => void,
  ) {}

  down(id: number, clientX: number, clientY: number, at: Fraction): void {
    this.fingers.set(id, clientY);
    if (this.fingers.size === 1) {
      this.first = { id, x: clientX, y: clientY, at };
      this.lastAt = at;
      this.state = 'pending';
      this.hold = setTimeout(() => {
        if (this.state !== 'pending') return;
        this.state = 'done';
        this.pointer('move', at);
        this.emit({ t: 'control', action: { kind: 'click', button: 'right' } });
      }, HOLD_MS);
    } else if (this.state === 'pending') {
      this.clearHold();
      this.state = 'scroll';
      this.scrollRemainder = 0;
      // The wheel turns whatever is under the pointer, so put it there first.
      this.pointer('move', this.first!.at);
    }
  }

  move(id: number, clientX: number, clientY: number, at: Fraction): void {
    const previousY = this.fingers.get(id);
    if (previousY === undefined) return;
    this.fingers.set(id, clientY);
    if (this.state === 'scroll') {
      this.scrollRemainder += ((clientY - previousY) / 2) * 3;
      const delta = Math.trunc(this.scrollRemainder / 10) * 10;
      if (delta !== 0) {
        this.scrollRemainder -= delta;
        this.emit({ t: 'control', action: { kind: 'scroll', delta } });
      }
      return;
    }
    const first = this.first;
    if (!first || id !== first.id) return;
    if (this.state === 'pending' && Math.hypot(clientX - first.x, clientY - first.y) > TAP_SLOP) {
      this.clearHold();
      this.state = 'drag';
      this.pointer('down', first.at);
    }
    if (this.state === 'drag') {
      this.lastAt = at;
      this.pointer('move', at);
    }
  }

  up(id: number, at: Fraction): void {
    if (!this.fingers.delete(id)) return;
    if (this.state === 'pending') {
      this.clearHold();
      this.pointer('down', this.first!.at);
      this.pointer('up', this.first!.at);
      this.state = 'done';
    } else if (this.state === 'drag' && id === this.first?.id) {
      this.pointer('up', at);
      this.state = 'done';
    }
    if (this.fingers.size === 0) this.state = 'idle';
  }

  cancel(): void {
    this.clearHold();
    if (this.state === 'drag') this.pointer('up', this.lastAt);
    this.fingers.clear();
    this.state = 'idle';
  }

  private pointer(kind: 'move' | 'down' | 'up', at: Fraction): void {
    this.emit({ t: 'pointer', panelId: this.panelId, x: at.x, y: at.y, kind });
  }

  private clearHold(): void {
    if (this.hold) clearTimeout(this.hold);
    this.hold = null;
  }
}
