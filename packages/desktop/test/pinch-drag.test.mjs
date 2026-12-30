// A pinch moves the palm as the fingers close and open. That must stay a click,
// while a deliberate hand movement still becomes a drag.
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  HAND_DRAG_DWELL_MS,
  HAND_DRAG_THRESHOLD_PX,
  judgeHandDrag,
} from '../dist/main/click-hold.js';
import { SystemPointer } from '../dist/main/system-pointer.js';

function makePointer() {
  const pointer = new SystemPointer('C:\\nonexistent\\orbit-pointer.ps1');
  const sent = [];
  Object.defineProperty(pointer, 'supported', { get: () => true });
  pointer['ready'] = true;
  pointer['send'] = (line) => sent.push(line);
  return { pointer, sent };
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const moves = (sent) => sent.filter((line) => line.startsWith('M '));

test('the drag decision needs both distance and time', () => {
  const far = HAND_DRAG_THRESHOLD_PX + 1;
  assert.deepEqual(judgeHandDrag(50, null, 1000), { dragging: false, since: null });
  assert.deepEqual(judgeHandDrag(far, null, 1000), { dragging: false, since: 1000 });
  assert.equal(judgeHandDrag(far, 1000, 1000 + HAND_DRAG_DWELL_MS).dragging, true);
  // Coming back inside forgets the excursion.
  assert.equal(judgeHandDrag(10, 1000, 2000).since, null);
});

test('12-50 px of pinch drift stays a click on the press point', async () => {
  const { pointer, sent } = makePointer();
  pointer.press(500, 300, false, true);
  await sleep(200);
  sent.length = 0;
  for (const dx of [12, 25, 40, 50]) {
    pointer.move(500 + dx, 300);
    await sleep(40);
  }
  assert.deepEqual(moves(sent), [], 'the cursor stayed where it pressed');
  pointer.release();
  assert.equal(sent.at(-1), 'U');
});

test('one spiking frame is not a drag', async () => {
  const { pointer, sent } = makePointer();
  pointer.press(500, 300, false, true);
  await sleep(40);
  sent.length = 0;
  pointer.move(700, 300);
  await sleep(20);
  pointer.move(505, 300);
  await sleep(HAND_DRAG_DWELL_MS);
  pointer.move(506, 300);
  assert.deepEqual(moves(sent), []);
  pointer.release();
});

test('a deliberate movement becomes a drag and follows the hand', async () => {
  const { pointer, sent } = makePointer();
  pointer.press(500, 300, false, true);
  await sleep(40);
  sent.length = 0;
  pointer.move(600, 300);
  await sleep(HAND_DRAG_DWELL_MS + 10);
  pointer.move(620, 300);
  pointer.move(622, 300);
  assert.deepEqual(moves(sent), ['M 620 300', 'M 622 300']);
  pointer.release();
});

test('drift absorbed from the last click does not count towards the next drag', async () => {
  const { pointer, sent } = makePointer();
  pointer.press(500, 300, false, true);
  await sleep(40);
  pointer.move(545, 300);
  pointer.release();
  await sleep(900); // outside the double-click window

  // Same hand position: the press lands on the old point, 45 px from the hand.
  pointer['lastDownPoint'] = null;
  pointer.press(545, 300, false, true);
  await sleep(40);
  sent.length = 0;
  pointer.move(570, 300);
  await sleep(HAND_DRAG_DWELL_MS + 10);
  pointer.move(570, 300);
  assert.deepEqual(moves(sent), [], '25 px of hand travel is still a click');
  pointer.release();
});

test('a touch press keeps the small drag threshold', async () => {
  const { pointer, sent } = makePointer();
  pointer.press(500, 300);
  await sleep(200);
  sent.length = 0;
  pointer.move(520, 300);
  assert.deepEqual(moves(sent), ['M 520 300']);
  pointer.release();
});
