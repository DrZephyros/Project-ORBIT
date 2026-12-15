import assert from 'node:assert/strict';
import { screenPointForHand } from '../dist/main/hand-mapping.js';

// The measured display from the 15 Dec session: 1536x864 DIP (a 1920x1080 panel
// at 125%), which is where every press logged `y: 864`.
const bounds = { x: 0, y: 0, width: 1536, height: 864 };

// --- A point is always inside the display it was computed for ---------------
assert.equal(
  screenPointForHand(bounds, 0.5, 0.5).y,
  432,
  'the middle of the frame is the middle of the screen',
);
assert.equal(
  screenPointForHand(bounds, 0.5, 1).y,
  863,
  'a hand at the bottom row addresses the last real row, not one past it',
);
assert.equal(
  screenPointForHand(bounds, 1, 0.5).x,
  1535,
  'a hand at the right edge addresses the last real column',
);
assert.equal(
  screenPointForHand(bounds, 0, 0).y,
  0,
  'the top row stays reachable: snap-to-maximise lives there',
);

// Every corner and edge, including a hand beyond the frame.
for (const [x, y] of [
  [0, 0],
  [1, 0],
  [0, 1],
  [1, 1],
  [0.999, 0.999],
  [-4, 2],
  [Number.NaN, Number.NaN],
]) {
  const p = screenPointForHand(bounds, x, y);
  assert.ok(p.x >= 0 && p.x <= 1535, `x inside the display for ${x},${y}: ${p.x}`);
  assert.ok(p.y >= 0 && p.y <= 863, `y inside the display for ${x},${y}: ${p.y}`);
}

// A broken sample aims at the centre rather than the corner.
assert.deepEqual(
  screenPointForHand(bounds, Number.NaN, Number.NaN),
  screenPointForHand(bounds, 0.5, 0.5),
  'a non-finite hand is aimed at the middle, never at a corner',
);

// --- Displays that do not start at the origin (a second monitor) ------------
const right = { x: 1536, y: 0, width: 1920, height: 1080 };
assert.deepEqual(
  screenPointForHand(right, 0, 0),
  { x: 1536, y: 0 },
  'the first pixel of a display right of the primary',
);
assert.deepEqual(
  screenPointForHand(right, 1, 1),
  { x: 3455, y: 1079 },
  'the last pixel of a display right of the primary',
);

// --- The optional inset still works, and cannot push a point outside --------
const inset = screenPointForHand(bounds, 0.5, 1, 0.015);
assert.ok(inset.y < 863, 'an inset keeps the hand off the true edge');
assert.ok(inset.y >= 0 && inset.y <= 863);

// --- Ordinary aiming is unchanged by the clamp ------------------------------
// The palm positions the live session actually reported, mapped as before.
for (const y of [0.3, 0.45, 0.6, 0.7]) {
  const mapped = screenPointForHand(bounds, 0.5, y);
  assert.ok(mapped.y >= 0 && mapped.y <= 863);
}
// 0.7 is proportional and untouched; only the saturated 1.0 is clamped.
assert.equal(
  screenPointForHand(bounds, 0.5, 0.7).y,
  Math.round(0.7 * 864),
  'ordinary aiming is a straight scaling of the frame',
);
assert.equal(
  screenPointForHand(bounds, 0.5, 1).y,
  863,
  'the bottom is reachable without an out-of-bounds coordinate',
);

console.log('hand-mapping: all assertions passed');
