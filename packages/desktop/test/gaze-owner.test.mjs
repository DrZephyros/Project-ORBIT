import assert from 'node:assert/strict';
import {
  arbitrateGaze,
  FACE_OPINION_GRACE_MS,
  laptopOpinionNow,
  POINTER_OPINION_TTL_MS,
} from '../dist/main/gaze-owner.js';

const cases = [
  {
    name: 'a live laptop reading outranks an iPad that sees a face',
    local: 'laptop',
    tablet: { looking: true, fresh: true },
    fallback: 'tablet',
    expected: 'laptop',
  },
  {
    name: 'a live laptop turn still outranks the mirrored iPad reading',
    local: 'tablet',
    tablet: { looking: false, fresh: true },
    fallback: 'laptop',
    expected: 'tablet',
  },
  {
    name: 'looking away from the iPad returns control to the laptop',
    local: null,
    tablet: { looking: false, fresh: true },
    fallback: 'tablet',
    expected: 'laptop',
  },
  {
    name: 'the iPad decides when the laptop has no face',
    local: null,
    tablet: { looking: true, fresh: true },
    fallback: 'laptop',
    expected: 'tablet',
  },
  {
    name: 'a stale iPad claim cannot steal laptop control',
    local: 'laptop',
    tablet: { looking: true, fresh: false },
    fallback: 'tablet',
    expected: 'laptop',
  },
  {
    name: 'the remembered target survives a fresh iPad with no opinion',
    local: null,
    tablet: { looking: null, fresh: false },
    fallback: 'tablet',
    expected: 'tablet',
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

const NOW = 1_000_000;
const opinionCases = [
  {
    name: 'a live laptop opinion with a visible face is trusted',
    args: ['laptop', NOW - 20, NOW - 20, NOW],
    expected: 'laptop',
  },
  {
    name: 'a turn the laptop has already decided is trusted',
    args: ['tablet', NOW - 20, NOW - 20, NOW],
    expected: 'tablet',
  },
  {
    name: 'the held target stops counting once the face is gone',
    args: ['laptop', NOW - 20, NOW - (FACE_OPINION_GRACE_MS + 50), NOW],
    expected: null,
  },
  {
    name: 'a face seen within the grace keeps the opinion through a blink',
    args: ['laptop', NOW - 20, NOW - (FACE_OPINION_GRACE_MS - 50), NOW],
    expected: 'laptop',
  },
  {
    name: 'a router that stopped sending frames has no opinion',
    args: ['laptop', NOW - (POINTER_OPINION_TTL_MS + 50), NOW - 20, NOW],
    expected: null,
  },
  {
    name: 'no pointer frame yet means no opinion',
    args: ['laptop', 0, NOW - 20, NOW],
    expected: null,
  },
  {
    name: 'no face seen yet means no opinion',
    args: ['laptop', NOW - 20, 0, NOW],
    expected: null,
  },
];

for (const test of opinionCases) {
  try {
    assert.equal(laptopOpinionNow(...test.args), test.expected);
    console.log(`ok   ${test.name}`);
  } catch (error) {
    failed += 1;
    console.error(`FAIL ${test.name}\n     ${error.message}`);
  }
}

const total = cases.length + opinionCases.length;
if (failed > 0) process.exitCode = 1;
else console.log(`${total} passed, 0 failed`);
