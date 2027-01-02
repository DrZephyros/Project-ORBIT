// The whole transfer, driven through the real `registerIpc` wiring: grab on the
// laptop, look at the second device, open the hand.
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import './electron-stub.mjs';
import { arbitrateGaze } from '../dist/main/gaze-owner.js';
import { registerIpc } from '../dist/main/ipc.js';

const tick = (ms = 10) => new Promise((resolve) => setTimeout(resolve, ms));

function setup({ connected = true } = {}) {
  const ui = [];
  const calls = [];
  const pointer = new Proxy(
    {
      grabWindow: async () => ({ kind: 'normal', target: { hwnd: '4242', left: 100, top: 100, right: 700, bottom: 500, title: 'Notes' } }),
      hasFocusedTextField: async () => false,
      bounds: async () => ({ left: 100, top: 100, right: 700, bottom: 500 }),
      ownsPoint: async () => false,
      windowCount: async () => 1,
    },
    { get: (t, key) => t[key] ?? (key === 'supported' ? true : (...args) => (calls.push([key, ...args]), undefined)) },
  );
  const client = Object.assign(new EventEmitter(), {
    pairing: null,
    send: () => true,
    session: { receivers: connected ? [{ id: 'second' }] : [], phase: 'live' },
  });
  const gestures = Object.assign(new EventEmitter(), { send: () => true, arm: () => true, setWindowCount: () => true, status: null });
  const settings = { prefs: { systemPointer: true, touchControl: true, gestureArmedByDefault: false, allowList: {} } };
  const speech = { handle: () => true, onResult: () => {}, show: () => {} };
  const window = new Proxy(
    { isDestroyed: () => false, webContents: { send: (channel, value) => ui.push([channel, value]) } },
    { get: (t, key) => t[key] ?? (key === 'then' ? undefined : key === 'getNativeWindowHandle' ? () => Buffer.alloc(8) : () => false) },
  );
  registerIpc({ client, settings, gestures, speech, systemPointer: pointer, getWindow: () => window, desktopCapturer: { getSources: async () => [] } });

  const event = (kind, detail = {}) => gestures.emit('event', { type: 'gesture', kind, detail, message: '', at: Date.now() });
  const frame = (gaze, yaw = null, faceVisible = true) =>
    gestures.emit('pointer', { x: 0.5, y: 0.5, handVisible: true, pinch: false, scrolling: false, armed: true, faceVisible, gaze, yaw });
  const handoffs = () => ui.filter(([, v]) => v?.kind === 'window.handoff').map(([, v]) => v.detail);
  return { client, event, frame, handoffs, ui, calls };
}

async function grab(t) {
  t.frame('laptop', 2);
  t.event('window.grab');
  await tick();
}

const turnToSecond = (t) => {
  t.client.emit('tabletGaze', true, Date.now(), 3);
  t.frame('tablet', 28); // the laptop camera sees the head turn away
};

test('grab, look across, laptop loses the hand, second device sees fist then open', async () => {
  const t = setup();
  await grab(t);
  turnToSecond(t);
  t.event('window.release', { gaze: null, handOpen: false });
  assert.equal(t.handoffs().length, 0, 'losing sight of the hand is not a release');
  t.client.emit('tabletFist', true);
  t.client.emit('tabletFist', false);
  assert.equal(t.handoffs().length, 1);
  assert.equal(t.handoffs()[0].hwnd, '4242');
});

test('a quick hand that opens before the second device saw the fist still transfers', async () => {
  const t = setup();
  await grab(t);
  t.event('window.release', { gaze: null, handOpen: false });
  turnToSecond(t);
  t.client.emit('tabletFist', false);
  assert.equal(t.handoffs().length, 1);
});

test('the laptop seeing the hand open while both cameras agree transfers at once', async () => {
  const t = setup();
  await grab(t);
  turnToSecond(t);
  t.event('window.release', { gaze: 'tablet', handOpen: true });
  assert.deepEqual(t.handoffs().map((h) => h.via), ['release']);
  t.client.emit('tabletFist', false);
  assert.equal(t.handoffs().length, 1, 'one grab, one transfer');
});

test('opening the hand while still looking at the laptop keeps the window here', async () => {
  const t = setup();
  await grab(t);
  t.event('window.release', { gaze: 'laptop', handOpen: true });
  t.client.emit('tabletFist', false);
  assert.equal(t.handoffs().length, 0);
});

test('an open hand on the second device with no grab does nothing', () => {
  const t = setup();
  turnToSecond(t);
  t.client.emit('tabletFist', false);
  assert.equal(t.handoffs().length, 0);
});

test('with no second device the window stays on the laptop', async () => {
  const t = setup({ connected: false });
  await grab(t);
  t.event('window.release', { gaze: 'tablet', handOpen: true });
  assert.equal(t.handoffs().length, 0);
});

test('two transfers in a row both work', async () => {
  const t = setup();
  for (let i = 0; i < 2; i += 1) {
    await grab(t);
    turnToSecond(t);
    t.event('window.release', { gaze: 'tablet', handOpen: true });
  }
  assert.equal(t.handoffs().length, 2);
});

test('a small head turn counts when the second screen is faced more squarely', async () => {
  const t = setup();
  await grab(t);
  turnToSecond(t);
  t.frame('laptop', 20);
  t.event('window.release', { gaze: 'laptop', handOpen: true });
  assert.equal(t.handoffs().length, 1);
});

test('the screen faced most squarely takes control, and a near tie changes nothing', () => {
  const seeing = (yaw) => ({ looking: true, fresh: true, yaw });
  assert.equal(arbitrateGaze('laptop', seeing(3), 'laptop', 20), 'tablet');
  assert.equal(arbitrateGaze('tablet', seeing(28), 'tablet', 4), 'laptop');
  assert.equal(arbitrateGaze('laptop', seeing(12), 'laptop', 15), 'laptop');
  assert.equal(arbitrateGaze('laptop', seeing(12), 'tablet', 15), 'tablet');
  assert.equal(arbitrateGaze('laptop', { looking: true, fresh: false, yaw: 0 }, 'tablet', 40), 'laptop');
});
