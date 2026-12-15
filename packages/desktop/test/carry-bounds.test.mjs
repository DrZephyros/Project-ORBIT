import assert from 'node:assert/strict';
import { carryBounds, CARRY_PAD } from '../dist/main/carry-bounds.js';

const cases = [
  {
    what: 'the ring sits one padding outside the window on every side',
    got: carryBounds({ left: 220, top: 150, width: 880, height: 540 }),
    want: {
      x: 220 - CARRY_PAD,
      y: 150 - CARRY_PAD,
      width: 880 + CARRY_PAD * 2,
      height: 540 + CARRY_PAD * 2,
    },
  },
  {
    what: 'a window dragged past the left edge is still tracked, not clamped to the screen',
    got: carryBounds({ left: -1034, top: 80, width: 640, height: 480 }),
    want: {
      x: -1034 - CARRY_PAD,
      y: 80 - CARRY_PAD,
      width: 640 + CARRY_PAD * 2,
      height: 480 + CARRY_PAD * 2,
    },
  },
  {
    what: 'a window dragged past the right/bottom edge is still tracked',
    got: carryBounds({ left: 1700, top: 900, width: 500, height: 400 }),
    want: {
      x: 1700 - CARRY_PAD,
      y: 900 - CARRY_PAD,
      width: 500 + CARRY_PAD * 2,
      height: 400 + CARRY_PAD * 2,
    },
  },
  {
    what: 'the ring never collapses to nothing for a tiny window',
    got: carryBounds({ left: 0, top: 0, width: 10, height: 10 }),
    want: {
      x: -CARRY_PAD,
      y: -CARRY_PAD,
      width: 80,
      height: 80,
    },
  },
  {
    what: 'sub-pixel window coordinates are rounded consistently',
    got: carryBounds({ left: 10.6, top: 20.4, width: 100.6, height: 50.4 }),
    want: {
      x: 11 - CARRY_PAD,
      y: 20 - CARRY_PAD,
      width: 101 + CARRY_PAD * 2,
      height: 50 + CARRY_PAD * 2,
    },
  },
];

let failed = 0;
for (const test of cases) {
  try {
    assert.deepEqual(test.got, test.want);
    console.log(`ok   ${test.what}`);
  } catch (error) {
    failed += 1;
    console.error(`FAIL ${test.what}\n     ${error.message}`);
  }
}

if (failed > 0) process.exitCode = 1;
else console.log(`${cases.length} passed, 0 failed`);
