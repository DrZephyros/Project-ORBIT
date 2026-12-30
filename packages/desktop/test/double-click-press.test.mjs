// The double-click decision in SystemPointer: when does a second pinch become
// an injected pair?
//
// The helper's `DD` is verified against real Windows in
// tools/probe-doubleclick.ps1. What is checked here is the logic that decides to
// send it, which no other test reaches: the press/release state machine.
//
// The helper process is replaced by a recorder, so every line the class would
// have written is captured instead.
import assert from 'node:assert/strict';
import test from 'node:test';
import { SystemPointer } from '../dist/main/system-pointer.js';

/**
 * A SystemPointer whose helper is a recorder.
 *
 * `press`/`release` are the public API; everything below them is private, so the
 * fields the state machine depends on are seeded through the same door the class
 * itself uses - by calling `press` and reading what was sent.
 */
function makePointer() {
  const pointer = new SystemPointer('C:\\nonexistent\\orbit-pointer.ps1');
  const sent = [];
  // Stand in for the child process: record instead of writing to a pipe.
  // `supported` is a getter over process.platform; force it so the state
  // machine is exercised on any OS, not only on Windows.
  Object.defineProperty(pointer, 'supported', { get: () => true });
  pointer['ready'] = true;
  pointer['child'] = { stdin: { write: (line) => { sent.push(line); return true; } } };
  pointer['send'] = (line) => sent.push(line);
  return { pointer, sent };
}

/** Wait for the hover timer that holds the real button-down back. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 40));

test('two quick pinches on one point become one injected double-click', async () => {
  const { pointer, sent } = makePointer();
  let injected = null;
  pointer.onInjectedDoubleClick = (point) => { injected = point; };

  pointer.press(500, 300);
  await settle();
  assert.deepEqual(sent.filter((l) => l === 'D' || l.startsWith('DD')), ['D'], 'the first pinch is a real click');
  pointer.release();
  sent.length = 0;

  // The cursor loop follows the hand between pinches.
  pointer.move(515, 305);

  // 15 px away, a hand's drift, still inside Windows' own double-click time:
  // the first down counts, so only the second click has to be written. Sending
  // a whole pair here would be a third down, i.e. a triple-click.
  pointer.press(515, 305);
  await settle();

  assert.deepEqual(sent.filter((l) => l.startsWith('DD') || l.startsWith('DC') || l === 'D'), ['DC 500 300']);
  assert.deepEqual(injected, { x: 500, y: 300 }, 'the pair is written at the first click');
  assert.equal(pointer['pressed'], false, 'the injected pair leaves no button held');
});

test('the next release after an injected pair does not send a stray button-up', async () => {
  const { pointer, sent } = makePointer();
  pointer.press(500, 300);
  await settle();
  pointer.release();
  pointer.move(510, 300);
  pointer.press(510, 300);
  await settle();
  sent.length = 0;

  // The renderer still reports the release of the pinch that became a pair.
  pointer.release();
  assert.deepEqual(sent, [], 'nothing is held, so nothing is released');
});

test('a second pinch slower than Windows is still a double-click, written in full', async () => {
  // Measured double pinches land 550-720 ms apart, past Windows' 500 ms. The
  // pair then has to be self-contained, because the first down no longer counts.
  const { pointer, sent } = makePointer();
  let injected = null;
  pointer.onInjectedDoubleClick = (point) => { injected = point; };

  pointer.press(500, 300);
  await settle();
  pointer.release();
  await new Promise((resolve) => setTimeout(resolve, 600));
  sent.length = 0;

  pointer.press(500, 300);
  await settle();
  assert.deepEqual(sent.filter((l) => l.startsWith('DD') || l.startsWith('DC')), ['DD 500 300']);
  assert.deepEqual(injected, { x: 500, y: 300 });
  assert.equal(sent.includes('D'), false, 'the whole pair is injected, not a third click');
});

test('two pinches much further apart stay two clicks', async () => {
  const { pointer, sent } = makePointer();
  pointer.onInjectedDoubleClick = () => assert.fail('must not pair');

  pointer.press(500, 300);
  await settle();
  pointer.release();
  await new Promise((resolve) => setTimeout(resolve, 1_300));
  sent.length = 0;

  pointer.press(500, 300);
  await settle();
  assert.equal(sent.some((l) => l.startsWith('DD') || l.startsWith('DC')), false);
  assert.equal(sent.includes('D'), true);
});

test('a second pinch far away is not merged into the first', async () => {
  const { pointer, sent } = makePointer();
  pointer.onInjectedDoubleClick = () => assert.fail('must not pair');

  pointer.press(500, 300);
  await settle();
  pointer.release();
  sent.length = 0;

  pointer.move(700, 300);
  pointer.press(700, 300);
  await settle();
  assert.equal(sent.some((l) => l.startsWith('DD') || l.startsWith('DC')), false);
  assert.equal(sent.includes('D'), true);
});

test('a held pinch is never treated as the second half of a pair', async () => {
  // The interpolator calls press() on every sample while the button is down.
  // Those samples used to be compared with the press *itself* (distance 0) and
  // overwrote the click point, so the pair was measured from wherever the hand
  // had drifted to by then - the bug that broke double-clicks outright.
  const { pointer, sent } = makePointer();
  const injections = [];
  pointer.onInjectedDoubleClick = (point) => injections.push(point);

  pointer.press(500, 300);
  await settle();
  sent.length = 0;
  // The hand drifts while still pinching.
  pointer.press(520, 310);
  pointer.press(540, 320);
  await settle();

  assert.equal(sent.some((l) => l.startsWith('DD') || l.startsWith('DC')), false);
  assert.equal(sent.includes('D'), false, 'one press, one button-down');
  assert.deepEqual(injections, [], 'a held pinch is not a pair');

  // The click point is still where the press began, so the next pinch pairs
  // with the point the user actually clicked - not where the hand had drifted
  // to by the end of the previous pinch.
  pointer.release();
  sent.length = 0;
  pointer.move(515, 305);
  pointer.press(515, 305);
  await settle();
  assert.deepEqual(sent.filter((l) => l.startsWith('DD') || l.startsWith('DC')), ['DC 500 300']);
});

test('a taskbar press is never injected', async () => {
  // Dragging a taskbar button hands the mouse to the shell; a jump list must
  // never be double-actuated.
  const { pointer, sent } = makePointer();
  pointer.onInjectedDoubleClick = () => assert.fail('must not pair on the taskbar');

  pointer.press(500, 300);
  await settle();
  pointer.release();
  sent.length = 0;

  pointer.move(505, 302);
  pointer.press(505, 302, true);
  await settle();
  assert.equal(sent.some((l) => l.startsWith('DD') || l.startsWith('DC')), false);
  assert.equal(sent.includes('D'), true);
});

test('a third pinch after a pair is a fresh click, not a triple-click', async () => {
  const { pointer, sent } = makePointer();
  const injections = [];
  pointer.onInjectedDoubleClick = (point) => injections.push(point);

  pointer.press(500, 300);
  await settle();
  pointer.release();
  pointer.move(505, 300);
  pointer.press(505, 300);
  await settle();
  pointer.move(540, 300);
  sent.length = 0;
  pointer.press(540, 300);
  await settle();

  // The pair is complete; a third pinch is the start of something new, so it is
  // an ordinary press instead of another injected double-click.
  assert.equal(injections.length, 1);
  assert.equal(sent.some((l) => l.startsWith('DD') || l.startsWith('DC')), false);
  assert.deepEqual(sent.filter((l) => l === 'D' || l.startsWith('M ')), ['M 540 300', 'D']);
});
