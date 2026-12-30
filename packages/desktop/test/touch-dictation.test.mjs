// Drives the real `registerIpc` wiring with a fake pointer, server link and
// gesture service: iPad touch control, hold-to-talk from both devices, and the
// hand/finger handoff.
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { clipboard, screen } from './electron-stub.mjs';
import { registerIpc } from '../dist/main/ipc.js';
import { clampToDisplays } from '../dist/main/touch-control.js';
import { screenPointForHand } from '../dist/main/hand-mapping.js';

const tick = () => new Promise((resolve) => setTimeout(resolve, 5));

function setup({ textField = true, touchControl = true } = {}) {
  const calls = [];
  const sent = [];
  const commands = [];
  const pointer = new Proxy(
    {
      hasFocusedTextField: async () => textField,
      press: (x, y) => (calls.push(['press', x, y]), true),
      bounds: async () => (await tick(), { left: 100, top: 100, right: 300, bottom: 200 }),
      ownsPoint: async () => false,
      windowCount: async () => 1,
    },
    { get: (t, key) => t[key] ?? (key === 'supported' ? true : (...args) => (calls.push([key, ...args]), undefined)) },
  );
  const client = Object.assign(new EventEmitter(), {
    pairing: null,
    send: (msg) => (sent.push(msg), true),
    session: { receivers: [{ id: 'ipad' }], phase: 'live' },
  });
  const gestures = Object.assign(new EventEmitter(), {
    send: (msg) => (commands.push(msg), true),
    arm: () => true,
    setWindowCount: () => true,
    status: null,
  });
  const settings = { prefs: { systemPointer: true, touchControl, gestureArmedByDefault: false, allowList: {} } };
  let answer = () => {};
  const speech = {
    handle: (msg) => (commands.push(msg), true),
    onResult: (listener) => (answer = listener),
    show: () => {},
  };
  registerIpc({ client, settings, gestures, speech, systemPointer: pointer, getWindow: () => null, desktopCapturer: {} });
  client.emit('session', client.session);
  calls.length = 0;
  return { calls, sent, commands, client, gestures, answer: (r) => answer(r) };
}

const names = (calls) => calls.map((c) => c[0]);

test('the centre of the camera frame is the centre of the screen', () => {
  assert.deepEqual(screenPointForHand({ x: 0, y: 0, width: 1536, height: 864 }, 0.5, 0.5), { x: 768, y: 432 });
});

test('a finger can reach every corner, including a second monitor', () => {
  const t = setup();
  screen.cursor = { x: 768, y: 432 };
  t.client.emit('control', { kind: 'move', dx: -4000, dy: -4000 });
  assert.deepEqual(t.calls.at(-1), ['place', 0, 0]);
  t.client.emit('control', { kind: 'move', dx: 4000, dy: 4000 });
  assert.deepEqual(t.calls.at(-1), ['place', 3455, 1079]);
  assert.deepEqual(clampToDisplays([{ x: 0, y: 0, width: 100, height: 100 }], 150, -3), { x: 99, y: 0 });
});

test('slow finger movement accumulates instead of rounding away', () => {
  const t = setup();
  screen.cursor = { x: 10, y: 10 };
  for (let i = 0; i < 10; i += 1) t.client.emit('control', { kind: 'move', dx: 0.3, dy: 0 });
  assert.deepEqual(t.calls.at(-1), ['place', 13, 10]);
});

test('click, right click, drag, scroll, text and keys reach the pointer helper', () => {
  const t = setup();
  t.client.emit('control', { kind: 'click', button: 'left' });
  t.client.emit('control', { kind: 'click', button: 'right' });
  t.client.emit('control', { kind: 'down' });
  t.client.emit('control', { kind: 'move', dx: 50, dy: 0 });
  t.client.emit('control', { kind: 'up' });
  t.client.emit('control', { kind: 'scroll', delta: -120 });
  t.client.emit('control', { kind: 'text', text: 'hi' });
  t.client.emit('control', { kind: 'key', key: 'Ctrl+C' });
  assert.deepEqual(names(t.calls), ['press', 'release', 'rightClick', 'press', 'move', 'release', 'wheel', 'typeText', 'pressKey']);
});

test('a held button is let go when the iPad disconnects', () => {
  const t = setup();
  t.client.emit('control', { kind: 'down' });
  t.client.session = { receivers: [], phase: 'waiting' };
  t.client.emit('session', t.client.session);
  assert.equal(names(t.calls).at(-1), 'release');
});

test('touch control can be switched off', () => {
  const t = setup({ touchControl: false });
  t.client.emit('control', { kind: 'click', button: 'left' });
  assert.equal(t.calls.length, 0);
});

test('the hand does not fight a finger for the cursor', () => {
  const t = setup();
  t.client.emit('control', { kind: 'move', dx: 1, dy: 1 });
  t.calls.length = 0;
  t.gestures.emit('pointer', { x: 0.9, y: 0.9, handVisible: true, armed: true, faceVisible: true, gaze: 'laptop', pinch: false, scrolling: false, at: Date.now() });
  assert.ok(!t.calls.some((c) => c[0] === 'move' || c[0] === 'place'), JSON.stringify(t.calls));
});

test('pointer events for a window that is not shared do nothing', async () => {
  const t = setup();
  t.client.emit('remotePointer', 'unknown', 0.5, 0.5, 'down');
  await tick();
  assert.equal(t.calls.length, 0);
});

test('cup on the laptop records, types into the focused field, never sends Ctrl+Space', async () => {
  const t = setup();
  const event = (kind, detail = {}) => t.gestures.emit('event', { type: 'gesture', kind, detail });
  event('dictation.start');
  event('dictation.start');
  assert.deepEqual(t.commands.map((c) => c.t), ['dictation.record']);
  event('dictation.stop');
  assert.deepEqual(t.commands.map((c) => c.t), ['dictation.record', 'dictation.finish']);
  t.answer({ id: t.commands[0].id, text: ' hello world ' });
  await tick();
  assert.deepEqual(t.calls.filter((c) => c[0] === 'typeText'), [['typeText', 'hello world']]);
});

test('iPad hold-to-talk is forwarded, and copied when no field has focus', async () => {
  const t = setup({ textField: false });
  t.client.emit('dictationAudio', 'start');
  t.client.emit('dictationAudio', 'chunk', 'AAAA');
  // The laptop cup cannot interrupt the iPad.
  t.gestures.emit('event', { type: 'gesture', kind: 'dictation.start', detail: {} });
  t.gestures.emit('event', { type: 'gesture', kind: 'dictation.stop', detail: {} });
  t.client.emit('dictationAudio', 'stop');
  assert.deepEqual(t.commands.map((c) => c.t), ['dictation.record', 'dictation.chunk', 'dictation.finish']);
  t.answer({ id: t.commands[0].id, text: 'note' });
  await tick();
  assert.equal(clipboard.text, 'note');
  const states = t.sent.filter((m) => m.t === 'desktop.dictation').map((m) => m.status.state);
  assert.deepEqual(states, ['listening', 'transcribing', 'copied']);
});
