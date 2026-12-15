import assert from 'node:assert/strict';
import {
  UNIT_SCALE,
  isScaled,
  parseScreenReply,
  scaleIncoming,
  scaleOutgoing,
  spaceScale,
} from '../dist/main/coordinate-space.js';

// The measured numbers that produced the bug report: a 1536x864 DIP display on
// a 1920x1080 panel at 125%, and a pointer helper that was per-monitor DPI-aware
// and therefore working in physical pixels.
const dip = { width: 1536, height: 864 };
const physical = { width: 1920, height: 1080 };

const physicalScale = spaceScale(physical, dip);
assert.deepEqual(physicalScale, { x: 1.25, y: 1.25 }, '125% is a 1.25x space');
assert.equal(isScaled(physicalScale), true);

// --- The normal case is a no-op, byte for byte -----------------------------
const agreeing = spaceScale(dip, dip);
assert.deepEqual(agreeing, UNIT_SCALE, 'equal spaces need no conversion');
assert.equal(isScaled(agreeing), false);
for (const line of [
  'M 0 0',
  'M 1552 880',
  'G 1234 5678 700 400',
  'W 1509544 164 156 1428 862 0',
  'TARGET 3 40 40',
  'U 9 100 200',
  'OWN 4 1234 100 200',
  'D',
]) {
  assert.equal(scaleOutgoing(line, agreeing), line, `outgoing untouched: ${line}`);
  assert.equal(scaleIncoming(line, agreeing), line, `incoming untouched: ${line}`);
}

// --- Outgoing: DIP numbers become the helper's pixels ----------------------
assert.equal(
  scaleOutgoing('M 1536 864', physicalScale),
  'M 1920 1080',
  'the far corner reaches the physical corner',
);
assert.equal(
  scaleOutgoing('M 769 432', physicalScale),
  'M 961 540',
  'the middle of the screen stays the middle',
);
assert.equal(scaleOutgoing('P 700 400', physicalScale), 'P 875 500', 'target query');
assert.equal(scaleOutgoing('DD 10 20', physicalScale), 'DD 13 25', 'double-click down');
assert.equal(scaleOutgoing('DC 10 20', physicalScale), 'DC 13 25', 'double-click centre');
assert.equal(
  scaleOutgoing('U 4 120 80', physicalScale),
  'U 4 150 100',
  'target reply query keeps its id',
);
assert.equal(
  scaleOutgoing('G 1234 5678 700 400', physicalScale),
  'G 1234 5678 875 500',
  'grab keeps pid and hwnd, scales only the point',
);
// A grab with no point: the point is optional and must stay absent.
assert.equal(scaleOutgoing('G 1234 0', physicalScale), 'G 1234 0', 'no point to scale');
assert.equal(
  scaleOutgoing('OWN 7 1234 700 400', physicalScale),
  'OWN 7 1234 875 500',
  'the ownership probe keeps its id and pid, scales only the point',
);

// Button and key transitions carry no coordinates and must never be touched.
for (const line of ['D', 'U', 'C', 'E', 'DQ', 'SP', 'S 120 4321', 'N', 'T']) {
  assert.equal(scaleOutgoing(line, physicalScale), line, `not a coordinate: ${line}`);
}

// --- Incoming: the helper's pixels become DIP ------------------------------
// The logged grab: a 1580x883 physical window is really 1264x706 of DIP.
assert.equal(
  scaleIncoming('W 1509544 205 195 1785 1078 0', physicalScale),
  'W 1509544 164 156 1428 862 0',
  'the grabbed rectangle is converted back to DIP',
);
assert.equal(
  scaleIncoming('BOUNDS 1509544 0 0 1920 1080', physicalScale),
  'BOUNDS 1509544 0 0 1536 864',
  'the bounds of a named window are converted too',
);
assert.equal(
  scaleIncoming('TARGET 3 50 50', physicalScale),
  'TARGET 3 40 40',
  'a target extent is converted so it can be compared with the screen',
);
assert.equal(
  scaleIncoming('TARGET 3 NONE', physicalScale),
  'TARGET 3 NONE',
  'NONE is not a number',
);
assert.equal(
  scaleIncoming('W 1509544 205 195 1785 1078 1', physicalScale),
  'W 1509544 164 156 1428 862 1',
  'the zoomed flag is passed through untouched',
);
for (const line of [
  'COUNT 12',
  'TEXTFIELD True',
  'NOWINDOW',
  'DOUBLECLICK 500 4 4',
  'OWN 7 YES',
  'OWN 7 NO',
]) {
  assert.equal(scaleIncoming(line, physicalScale), line, `not a rectangle: ${line}`);
}

// --- Unusable input degrades to no conversion ------------------------------
for (const bad of [
  null,
  { width: 0, height: 0 },
  { width: -1920, height: 1080 },
  { width: Number.NaN, height: 1080 },
]) {
  assert.deepEqual(spaceScale(bad, dip), UNIT_SCALE, 'a broken helper size is ignored');
}
assert.deepEqual(spaceScale(physical, null), UNIT_SCALE, 'an unknown display is ignored');
assert.deepEqual(
  spaceScale(physical, { width: 0, height: 0 }),
  UNIT_SCALE,
  'a zero display never divides by zero',
);

// A malformed coordinate in an otherwise recognisable command is preserved as
// the original line rather than becoming "M NaN 500".
assert.equal(
  scaleOutgoing('M 12 34 56', physicalScale),
  'M 12 34 56',
  'a four-field M is not guessed at',
);

// --- Parsing the helper's own statement of its space ----------------------
assert.deepEqual(parseScreenReply('SCREEN 1536 864'), { width: 1536, height: 864 });
assert.deepEqual(parseScreenReply('SCREEN 1920 1080'), { width: 1920, height: 1080 });
assert.equal(parseScreenReply('SCREEN 0 0'), null, 'a failed pin reports nothing usable');
assert.equal(parseScreenReply('SCREEN 1536'), null, 'half a size is not a size');
assert.equal(parseScreenReply('READY'), null);
assert.equal(parseScreenReply('W 1509544 1 2 3 4 0'), null);

console.log('coordinate-space: all assertions passed');
