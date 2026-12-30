// iPad trackpad, shared-window touch and hold-to-talk logic.
//   node --test packages/receiver/test/touch.test.mjs
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import ts from 'typescript';

const out = mkdtempSync(join(tmpdir(), 'orbit-receiver-'));
writeFileSync(join(out, 'package.json'), '{"type":"module"}');
for (const name of ['trackpad', 'talk', 'window-touch']) {
  const source = readFileSync(new URL(`../src/lib/${name}.ts`, import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });
  writeFileSync(join(out, `${name}.js`), outputText);
}
const { Trackpad, videoPoint } = await import(join(out, 'trackpad.js'));
const { HoldGate, isCupAtMouth, downsample } = await import(join(out, 'talk.js'));
const { WindowTouch } = await import(join(out, 'window-touch.js'));

const pad = () => {
  const actions = [];
  return { actions, p: new Trackpad((a) => actions.push(a)) };
};

test('tap is a left click and does not move the cursor', () => {
  const { actions, p } = pad();
  p.down(1, 50, 50, 0);
  p.move(1, 53, 52, 20);
  p.up(1, 90);
  assert.deepEqual(actions, [{ kind: 'click', button: 'left' }]);
});

test('two finger tap is a right click; two finger slide scrolls', () => {
  const a = pad();
  a.p.down(1, 50, 50, 0);
  a.p.down(2, 90, 50, 10);
  a.p.up(1, 80);
  a.p.up(2, 90);
  assert.deepEqual(a.actions, [{ kind: 'click', button: 'right' }]);

  const b = pad();
  b.p.down(1, 50, 200, 0);
  b.p.down(2, 90, 200, 0);
  b.p.move(1, 50, 150, 30);
  b.p.move(2, 90, 150, 30);
  b.p.up(1, 100);
  b.p.move(2, 90, 100, 120);
  b.p.up(2, 130);
  assert.ok(b.actions.length > 0);
  assert.ok(b.actions.every((x) => x.kind === 'scroll' && x.delta < 0));
});

test('a slow tap still clicks', () => {
  const { actions, p } = pad();
  p.down(1, 50, 50, 0);
  p.up(1, 400);
  assert.deepEqual(actions, [{ kind: 'click', button: 'left' }]);
});

test('fast swipes travel further than slow ones', () => {
  const travel = (stepMs) => {
    const { actions, p } = pad();
    p.down(1, 0, 0, 0);
    for (let i = 1; i <= 10; i += 1) p.move(1, i * 20, 0, i * stepMs);
    return actions.reduce((sum, a) => sum + (a.dx ?? 0), 0);
  };
  assert.ok(travel(10) > travel(200) * 2);
});

test('hold then slide drags, and a cancelled touch releases the button', () => {
  const { actions, p } = pad();
  p.down(1, 0, 0, 0);
  assert.equal(p.tick(450), true);
  p.move(1, 40, 0, 500);
  p.cancel();
  assert.deepEqual(actions.map((a) => a.kind), ['down', 'move', 'up']);
});

test('touches map through the letterboxed video, to all four corners', () => {
  const box = { left: 0, top: 0, width: 1000, height: 1000 };
  assert.deepEqual(videoPoint(500, 500, box, 1600, 800), { x: 0.5, y: 0.5 });
  assert.deepEqual(videoPoint(0, 250, box, 1600, 800), { x: 0, y: 0 });
  assert.deepEqual(videoPoint(1000, 750, box, 1600, 800), { x: 1, y: 1 });
});

test('a shared window: tap clicks, slide drags, two fingers scroll', () => {
  const run = (script) => {
    const out = [];
    const w = new WindowTouch('p', (m) => out.push(m.t === 'pointer' ? m.kind : m.action.kind));
    script(w);
    w.cancel();
    return out;
  };
  const at = { x: 0.5, y: 0.5 };
  assert.deepEqual(run((w) => { w.down(1, 0, 0, at); w.up(1, at); }), ['down', 'up']);
  assert.deepEqual(run((w) => { w.down(1, 0, 0, at); w.move(1, 40, 0, at); w.up(1, at); }), ['down', 'move', 'up']);
  assert.deepEqual(
    run((w) => { w.down(1, 0, 100, at); w.down(2, 50, 100, at); w.move(1, 0, 40, at); w.up(1, at); w.up(2, at); }),
    ['move', 'scroll'],
  );
  // Interrupted mid-drag: the button must come back up.
  assert.deepEqual(run((w) => { w.down(1, 0, 0, at); w.move(1, 40, 0, at); }), ['down', 'move', 'up']);
});

const hand = (x, y) => Array.from({ length: 21 }, (_, i) => ({ x: x + (i === 17 ? 0.08 : 0), y }));
const mouth = { x: 0.5, y: 0.6, faceWidth: 0.25 };

test('only a curled hand at the mouth counts as the walkie-talkie', () => {
  assert.equal(isCupAtMouth(hand(0.52, 0.62), mouth, 0.5), true);
  assert.equal(isCupAtMouth(hand(0.52, 0.62), mouth, 0.05), false);
  assert.equal(isCupAtMouth(hand(0.9, 0.9), mouth, 0.5), false);
  assert.equal(isCupAtMouth(hand(0.52, 0.62), null, 0.5), false);
});

test('talking starts after a short hold and survives a dropped frame', () => {
  const changes = [];
  const gate = new HoldGate((h) => changes.push(h));
  gate.update(true, 0);
  gate.update(false, 100);
  gate.update(true, 200);
  gate.update(true, 510);
  gate.update(false, 600);
  gate.update(true, 700);
  gate.update(false, 800);
  gate.update(false, 1250);
  assert.deepEqual(changes, [true, false]);
});

test('audio is downsampled to 16 kHz', () => {
  assert.equal(downsample(new Float32Array(4800).fill(0.5), 48000).length, 1600);
});
