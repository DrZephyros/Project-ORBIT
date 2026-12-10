import assert from 'node:assert/strict';
import { SEGMENT_MAX_MS, SEGMENT_MIN_MS, segmentDuration, segmentPoint } from '../dist/main/drag-segment.js';

// --- segmentDuration --------------------------------------------------------
assert.equal(segmentDuration(0), SEGMENT_MIN_MS, 'no gap falls back to the minimum');
assert.equal(segmentDuration(Number.NaN), SEGMENT_MIN_MS, 'a broken gap is not a long one');
assert.equal(segmentDuration(4), SEGMENT_MIN_MS, 'a 4 ms gap is still drawn over one frame');
assert.equal(segmentDuration(66), 66, 'a 15 Hz sample is expected to last 66 ms');
assert.equal(segmentDuration(5000), SEGMENT_MAX_MS, 'a stalled service is capped');

// --- segmentPoint -----------------------------------------------------------
const from = { x: 100, y: 200 };
const to = { x: 400, y: 100 };
const start = 1000;

assert.deepEqual(
  segmentPoint(from, to, start, 60, start),
  { x: 100, y: 200, t: 0 },
  'at the start the window is where it was',
);
assert.deepEqual(
  segmentPoint(from, to, start, 60, start + 30),
  { x: 250, y: 150, t: 0.5 },
  'halfway through the segment the window is halfway there',
);
assert.deepEqual(
  segmentPoint(from, to, start, 60, start + 60),
  { x: 400, y: 100, t: 1 },
  'the segment ends exactly on the target',
);
assert.deepEqual(
  segmentPoint(from, to, start, 60, start + 500),
  { x: 400, y: 100, t: 1 },
  'a late timer holds the target instead of overshooting',
);
assert.deepEqual(
  segmentPoint(from, to, start, 60, start - 10),
  { x: 100, y: 200, t: 0 },
  'an early timer cannot draw behind the start',
);
assert.deepEqual(
  segmentPoint(from, to, start, 0, start + 10),
  { x: 400, y: 100, t: 1 },
  'a zero-length segment is already at its target',
);

// A 60 Hz tick over a 66 ms sample cycle must not repeat any position and must
// never move backwards, which is what "the window steps" looked like.
let previous = Number.NEGATIVE_INFINITY;
const drawn = [];
for (let tick = 0; tick <= 4; tick += 1) {
  const point = segmentPoint({ x: 0, y: 0 }, { x: 1000, y: 0 }, 0, 66, tick * 16);
  assert.ok(point.x >= previous, 'the window must not move backwards between ticks');
  assert.ok(point.x <= 1000, 'the window must not pass its target');
  previous = point.x;
  drawn.push(point.x);
}
assert.equal(new Set(drawn).size, drawn.length, 'every 60 Hz tick draws a new position');
assert.ok(drawn.at(-1) >= 900, 'the 66 ms sample is almost fully drawn by the fifth tick');
assert.equal(
  segmentPoint({ x: 0, y: 0 }, { x: 1000, y: 0 }, 0, 66, 80).x,
  1000,
  'the sample is exactly on target once its interval has elapsed',
);

// A retarget mid-segment starts from where the window is, never from the last
// target: otherwise skipping one sample would jump the window forward.
const midway = segmentPoint({ x: 0, y: 0 }, { x: 600, y: 0 }, 0, 66, 33);
const retarget = segmentPoint(midway, { x: 900, y: 0 }, 33, 66, 33);
assert.equal(retarget.x, midway.x, 'a retarget begins at the drawn position');

console.log('drag-segment: all assertions passed');
