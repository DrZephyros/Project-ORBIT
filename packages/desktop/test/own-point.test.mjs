import assert from 'node:assert/strict';
import {
  needsOwnProbe,
  probeCovers,
  probeDenies,
  OWN_PROBE_DENY_RADIUS_PX,
  OWN_PROBE_INTERVAL_MS,
  OWN_PROBE_RADIUS_PX,
  OWN_PROBE_TTL_MS,
} from '../dist/main/own-point.js';

// The cache exists to answer one question at press time: "is ORBIT the window
// under this point?". A wrong yes moves ORBIT instead of clicking whatever the
// user aimed at; a wrong no sends the press to Windows, which can enter the
// native move/resize loop on the main thread. These assertions pin both sides.

const at = 1_000_000;
const point = { x: 400, y: 80 };

// A positive answer at the same point is proof.
assert.equal(
  probeCovers({ x: 400, y: 80, owns: true, at }, point, at + 10),
  true,
  'a fresh positive answer covers the point',
);

// ...and so is a small drift, because the hand cursor lags the press a frame.
assert.equal(
  probeCovers({ x: 412, y: 90, owns: true, at }, point, at + 10),
  true,
  'a positive answer within the radius covers a nearby point',
);

// A negative answer is never proof, however fresh.
assert.equal(
  probeCovers({ x: 400, y: 80, owns: false, at }, point, at + 10),
  false,
  'another window owning the point is never intercepted',
);

// Staleness and distance both fail closed.
assert.equal(
  probeCovers({ x: 400, y: 80, owns: true, at }, point, at + OWN_PROBE_TTL_MS + 1),
  false,
  'an answer older than the TTL is not trusted',
);
assert.equal(
  probeCovers({ x: 400 + OWN_PROBE_RADIUS_PX + 1, y: 80, owns: true, at }, point, at + 10),
  false,
  'an answer for a different point is not trusted',
);
assert.equal(
  probeCovers({ x: 400, y: 80, owns: true, at }, point, at - 1),
  false,
  'a clock that went backwards is not trusted',
);

// A missing answer fails closed.
assert.equal(probeCovers(null, point, at), false, 'no answer means no interception');

// Denial is the mirror image, used only to decide that an unfocused press on
// ORBIT's frame belongs to a window covering it.
assert.equal(
  probeDenies({ x: 400, y: 80, owns: false, at }, point, at + 10),
  true,
  'a fresh negative answer denies ORBIT',
);
assert.equal(
  probeDenies({ x: 400, y: 80, owns: true, at }, point, at + 10),
  false,
  'a positive answer never denies ORBIT',
);
assert.equal(
  probeDenies({ x: 400, y: 80, owns: false, at }, point, at + OWN_PROBE_TTL_MS + 1),
  false,
  'a stale negative answer is not proof that another window is on top',
);
assert.equal(
  probeDenies({ x: 400 + OWN_PROBE_RADIUS_PX + 1, y: 80, owns: false, at }, point, at + 10),
  false,
  'a negative answer for a different point says nothing',
);
// A denial is held to a tighter radius than a positive: it is the one answer
// that sends the press to Windows, where a wrong one can enter a modal loop.
assert.equal(
  probeDenies({ x: 400 + OWN_PROBE_DENY_RADIUS_PX, y: 80, owns: false, at }, point, at + 10),
  true,
  'a denial at the edge of its tight radius still holds',
);
assert.equal(
  probeDenies({ x: 400 + OWN_PROBE_DENY_RADIUS_PX + 1, y: 80, owns: false, at }, point, at + 10),
  false,
  'a denial further than the tight radius is not trusted',
);
assert.equal(probeDenies(null, point, at), false, 'no answer is not a denial');

// Probing: the first frame always asks, then a timer or a real move does.
assert.equal(needsOwnProbe(null, point, at), true, 'the first point is probed');
assert.equal(
  needsOwnProbe({ x: 400, y: 80, owns: false, at }, point, at + 10),
  false,
  'a still hand on a fresh answer waits',
);
assert.equal(
  needsOwnProbe({ x: 400, y: 80, owns: false, at }, point, at + OWN_PROBE_INTERVAL_MS),
  true,
  'a still hand is re-probed after the interval',
);
assert.equal(
  needsOwnProbe({ x: 400, y: 80, owns: true, at }, { x: 408, y: 80 }, at + 10),
  false,
  'hover jitter under the move threshold waits',
);
assert.equal(
  needsOwnProbe({ x: 400, y: 80, owns: true, at }, { x: 410, y: 80 }, at + 10),
  true,
  'a real move is probed immediately',
);

console.log('own-point: all assertions passed');
