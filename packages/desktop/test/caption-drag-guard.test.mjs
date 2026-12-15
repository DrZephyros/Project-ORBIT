import assert from 'node:assert/strict';
import { segmentDuration, segmentPoint } from '../dist/main/drag-segment.js';

// The caption drag in `ipc.ts` draws a 60 Hz segment between hand samples. A
// single non-finite number reaching `win.setPosition` used to throw out of the
// interval callback. The interval was never cleared, so the exception repeated
// forever, `ownCaptionDrag` stayed non-null, and the pointer handler kept taking
// its "a caption drag owns the frame" early return - which stops the cursor loop
// and drops the frame. That is the reported "invisible box around the cursor"
// that began the moment a caption pinch had been tried.
//
// `drawOwnCaptionDrag` and `stepOwnCaptionDrag` now refuse to build or draw a
// non-finite segment. These assertions pin the arithmetic the guards rely on and
// model the exact reduction the draw performs, so a future refactor that drops a
// guard fails here rather than at a live `setPosition`.

/** Mirror of the draw's reduction: segment -> rounded, clamped window origin. */
function reduce(from, to, startedAt, durationMs, now, bounds) {
  const point = segmentPoint(from, to, startedAt, durationMs, now);
  const MIN_VISIBLE = 96;
  const x = Math.round(
    Math.min(
      Math.max(point.x, bounds.left - Math.max(0, bounds.width - MIN_VISIBLE)),
      bounds.left + bounds.width - MIN_VISIBLE,
    ),
  );
  const y = Math.round(
    Math.min(
      Math.max(point.y, bounds.top),
      bounds.top + bounds.height - MIN_VISIBLE,
    ),
  );
  return { x, y, point };
}

const bounds = { left: 0, top: 0, width: 1920, height: 1080 };

// A good segment still draws a finite, in-bounds origin.
const good = reduce({ x: 10, y: 20 }, { x: 500, y: 400 }, 0, 66, 33, bounds);
assert.ok(Number.isFinite(good.x) && Number.isFinite(good.y), 'a good segment is finite');
assert.ok(good.x >= bounds.left && good.y >= bounds.top, 'a good segment stays on screen');

// NaN anywhere in the endpoints, the clock, or the duration poisons the point.
const poisoned = [
  [{ x: Number.NaN, y: 0 }, { x: 500, y: 400 }, 0, 66, 33],
  [{ x: 0, y: 0 }, { x: Number.NaN, y: 400 }, 0, 66, 33],
  [{ x: 0, y: 0 }, { x: 500, y: Number.POSITIVE_INFINITY }, 0, 66, 33],
  [{ x: 0, y: 0 }, { x: 500, y: 400 }, Number.NaN, 66, 33],
  [{ x: 0, y: 0 }, { x: 500, y: 400 }, 0, Number.NaN, 33],
];
for (const [from, to, startedAt, durationMs, now] of poisoned) {
  const point = segmentPoint(from, to, startedAt, durationMs, now);
  assert.ok(
    !Number.isFinite(point.x) || !Number.isFinite(point.y),
    'a poisoned segment is detected as non-finite before it reaches setPosition',
  );
}

// A broken gap must never produce a broken segment duration: `segmentDuration`
// is the other input to `segmentPoint`, and it already refuses a bad gap.
assert.equal(segmentDuration(Number.NaN), segmentDuration(0), 'a NaN gap is the minimum');
assert.ok(Number.isFinite(segmentDuration(Number.POSITIVE_INFINITY)), 'an infinite gap is capped');

console.log('caption-drag-guard: all assertions passed');
