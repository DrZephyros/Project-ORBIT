import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CursorMotion } from '../dist/main/cursor-motion.js';

/** Replay a steady sweep with jittery sample arrival; return every drawn step. */
function sweep() {
  let seed = 7;
  const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const samples = [];
  for (let t = 1000; t < 4000; ) samples.push((t += Math.round(40 + rnd() * 70)));
  const motion = new CursorMotion();
  const steps = [];
  let drawn = null;
  let i = 0;
  for (let now = 1000; now <= samples.at(-1); now += 1) {
    if (samples[i] === now) {
      motion.aim({ x: now * 0.6, y: 0 }, now, drawn);
      i += 1;
    }
    if (now % 16 !== 0) continue;
    const p = motion.step(now);
    if (!p) continue;
    if (drawn) steps.push(p.x - drawn.x);
    drawn = p;
  }
  return steps;
}

test('a steady hand sweep never teleports the cursor', () => {
  const steps = sweep();
  // 600 px/s is ~10 px per tick. The old interpolator stepped 64 px.
  assert.ok(Math.max(...steps) < 30, `largest step ${Math.max(...steps)}`);
  assert.ok(Math.min(...steps) >= -0.001, 'never moves backwards');
});

test('a sample arriving after the segment finished continues from the drawn point', () => {
  const m = new CursorMotion();
  m.aim({ x: 0, y: 0 }, 1000);
  m.step(1200);
  m.aim({ x: 100, y: 0 }, 1200);
  assert.equal(m.step(1200).x, 0);
});

test('a reappearing hand glides from where the real cursor is', () => {
  const m = new CursorMotion();
  m.aim({ x: 0, y: 0 }, 1000);
  m.step(1200);
  m.aim({ x: 500, y: 0 }, 5000, { x: 300, y: 0 });
  assert.equal(m.step(5000).x, 300);
});

test('stop forgets the old position', () => {
  const m = new CursorMotion();
  m.aim({ x: 0, y: 0 }, 1000);
  m.stop();
  assert.equal(m.step(1010), null);
  m.aim({ x: 50, y: 0 }, 1020, { x: 40, y: 0 });
  assert.equal(m.step(1020).x, 40);
});
