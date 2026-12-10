import assert from 'node:assert/strict';
import { arbitrateGaze } from '../dist/main/gaze-owner.js';

const cases = [
  {
    name: 'a fresh iPad look takes control from a stale laptop reading',
    local: 'laptop',
    tablet: { looking: true, fresh: true },
    fallback: 'laptop',
    expected: 'tablet',
  },
  {
    name: 'looking away from the iPad returns control to the laptop',
    local: 'laptop',
    tablet: { looking: false, fresh: true },
    fallback: 'tablet',
    expected: 'laptop',
  },
  {
    name: 'a fresh iPad negative overrides the remembered tablet target',
    local: 'tablet',
    tablet: { looking: false, fresh: true },
    fallback: 'tablet',
    expected: 'laptop',
  },
  {
    name: 'a stale iPad claim cannot steal laptop control',
    local: 'laptop',
    tablet: { looking: true, fresh: false },
    fallback: 'tablet',
    expected: 'laptop',
  },
  {
    name: 'the laptop router works while iPad tracking is unavailable',
    local: 'tablet',
    tablet: { looking: null, fresh: false },
    fallback: 'laptop',
    expected: 'tablet',
  },
  {
    name: 'the laptop is the safe default without any gaze reading',
    local: null,
    tablet: { looking: null, fresh: false },
    fallback: null,
    expected: 'laptop',
  },
];

let failed = 0;
for (const test of cases) {
  try {
    assert.equal(arbitrateGaze(test.local, test.tablet, test.fallback), test.expected);
    console.log(`ok   ${test.name}`);
  } catch (error) {
    failed += 1;
    console.error(`FAIL ${test.name}\n     ${error.message}`);
  }
}

if (failed > 0) process.exitCode = 1;
else console.log(`${cases.length} passed, 0 failed`);
