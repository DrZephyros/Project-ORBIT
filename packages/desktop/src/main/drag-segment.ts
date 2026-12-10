/**
 * The arithmetic behind dragging a window with a hand.
 *
 * The hand landmarker reaches the desktop at 10-20 Hz on a machine where
 * inference takes 78-110 ms (see the service log), while a window move can be
 * applied 60 times a second. Drawing only the samples makes the window step;
 * easing per sample makes the step size depend on how late the sample was.
 *
 * So each sample starts a straight-line segment from wherever the window is to
 * the position that sample asks for, sized to the interval until the next sample
 * is expected, and a 60 Hz timer draws it. Linear, not eased: an exponential
 * tail would add lag on top of the inference latency that is already there, and
 * the input is already smoothed by the service's `PointerSmoother`.
 *
 * These are pure functions rather than methods on the drag state so the motion
 * can be checked without an Electron window or a hand.
 */

/** Shortest segment. Below one frame at 60 Hz a segment is just a step. */
export const SEGMENT_MIN_MS = 18;

/**
 * Longest segment. A sample that arrives after a long gap - a re-segmented
 * landmark, a dropped frame, a stalled service - must not make the window crawl
 * for that entire time.
 */
export const SEGMENT_MAX_MS = 130;

/**
 * How long the segment started by a sample at `gapMs` after the previous one
 * should last.
 *
 * The intent is "arrive exactly when the next sample is expected", so the motion
 * has the hand's own speed and no added latency. A long gap is capped, because
 * by the time it is that long the window is visibly behind the hand and should
 * catch up rather than glide slowly.
 */
export function segmentDuration(gapMs: number): number {
  if (!Number.isFinite(gapMs) || gapMs <= 0) return SEGMENT_MIN_MS;
  return Math.min(SEGMENT_MAX_MS, Math.max(SEGMENT_MIN_MS, gapMs));
}

export interface SegmentPoint {
  x: number;
  y: number;
  /** 0..1: how much of the segment has been drawn. */
  t: number;
}

/**
 * The point on the segment `from -> to` at `now`, given it started at
 * `startedAt` and lasts `durationMs`.
 *
 * Clamped at both ends, so a timer that fires slightly early draws the start and
 * one that fires after the segment is done holds the target instead of
 * overshooting past it.
 */
export function segmentPoint(
  from: { x: number; y: number },
  to: { x: number; y: number },
  startedAt: number,
  durationMs: number,
  now: number,
): SegmentPoint {
  const t =
    durationMs <= 0 ? 1 : Math.min(1, Math.max(0, (now - startedAt) / durationMs));
  return {
    x: from.x + (to.x - from.x) * t,
    y: from.y + (to.y - from.y) * t,
    t,
  };
}
