// The second device must judge "fist in front of the mouth" exactly as the
// laptop does. The fixtures are scenes answered by the Python implementation.
// Run with: npm run test:receiver
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { assessMouth, DictationLatch, REARM_MS } from '../../../node_modules/.cache/orbit/mouth-zone.mjs';

const { width, height, cases } = JSON.parse(readFileSync(new URL('./mouth-zone.fixtures.json', import.meta.url)));
const point = ([x, y, z]) => ({ x, y, z });
const read = (c) => {
  const face = Array.from({ length: 478 }, (_, i) => point(c.face[i] ?? [0.5, 0.5, 0]));
  return assessMouth(c.hand.map(point), c.world.map(point), face, width, height);
};

test(`matches the laptop on ${cases.length} scenes`, () => {
  cases.forEach((c, i) => {
    const r = read(c);
    assert.deepEqual([r.enter, r.hold, r.nearFace, r.eyeContact], c.want, `scene ${i}`);
  });
});

test('one gesture gives one session on the second device too', () => {
  const near = read(cases.find((c) => c.want[0]));
  const latch = new DictationLatch();
  assert.equal(latch.update(0, near, true, false), true);
  assert.equal(latch.update(50, near, true, true), true);
  for (let t = 100; t < 5000; t += 100) assert.equal(latch.update(t, near, true, false), false);
  for (let t = 5000; t <= 5000 + REARM_MS; t += 100) latch.update(t, null, false, false);
  assert.equal(latch.update(6000, near, true, false), true);
});
