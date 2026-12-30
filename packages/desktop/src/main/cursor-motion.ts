/**
 * Drawing the OS cursor between hand samples.
 *
 * Camera samples arrive at 10-30 Hz and unevenly; the cursor is drawn at 60 Hz.
 * Every sample starts a straight segment **from wherever the cursor was last
 * drawn**. The previous version started from the new target whenever the last
 * segment had already finished, which happens for every sample that arrives even
 * slightly later than the one before it - so the cursor alternated between
 * gliding and teleporting.
 */
import { segmentDuration, segmentPoint } from './drag-segment.js';

export interface Point {
  x: number;
  y: number;
}

/** After this long without a sample the last drawn point is no longer trusted. */
export const MOTION_STALE_MS = 300;
/**
 * A segment lasts a little longer than the expected sample interval, so that
 * ordinary jitter in arrival time does not leave the cursor standing still
 * between two samples (stop-and-go motion).
 */
export const SEGMENT_STRETCH = 1.15;

export class CursorMotion {
  private from: Point = { x: 0, y: 0 };
  private to: Point = { x: 0, y: 0 };
  private drawn: Point | null = null;
  private startedAt = 0;
  private durationMs = 0;
  private lastSampleAt = 0;
  /** Running average of the sample interval. */
  private interval = 50;
  active = false;

  /**
   * A new hand sample. `actual` is where the OS cursor is right now; it is used
   * only when there is no recent drawn position (a hand that has just appeared).
   */
  aim(target: Point, now: number, actual: Point | null = null): void {
    const gap = this.lastSampleAt === 0 ? Number.POSITIVE_INFINITY : now - this.lastSampleAt;
    const fresh = this.drawn !== null && gap <= MOTION_STALE_MS;
    // Sample the segment in flight first, so nothing drawn so far is lost.
    if (this.active) this.step(now);
    if (gap <= MOTION_STALE_MS) this.interval = this.interval * 0.6 + gap * 0.4;
    this.lastSampleAt = now;
    const start = (fresh ? this.drawn : (actual ?? this.drawn)) ?? target;
    this.from = { x: start.x, y: start.y };
    this.drawn = { ...this.from };
    this.to = { x: target.x, y: target.y };
    this.startedAt = now;
    this.durationMs = segmentDuration(this.interval * SEGMENT_STRETCH);
    this.active = true;
  }

  /** The point to draw at `now`, or null when there is nothing left to draw. */
  step(now: number): Point | null {
    if (!this.active) return null;
    const p = segmentPoint(this.from, this.to, this.startedAt, this.durationMs, now);
    this.drawn = { x: p.x, y: p.y };
    if (p.t >= 1) this.active = false;
    return this.drawn;
  }

  /** Something else owns the cursor now: forget where it was. */
  stop(): void {
    this.active = false;
    this.drawn = null;
    this.lastSampleAt = 0;
    this.interval = 50;
  }
}
