import assert from 'node:assert/strict';
import {
  chooseOwnAim,
  OWN_AIM_MAX_GAP_PX,
} from '../dist/main/own-aim.js';

// The own-frame press fallback was added for the top title bar: the smoothed
// cursor is on the narrow caption while the raw hand sample has already moved a
// few tens of pixels above the window. Using the cursor there made the bar
// clickable. Using it unconditionally hijacked every press whenever the cursor
// happened to rest over ORBIT's caption or border, even when the hand aimed
// somewhere else. These assertions pin both directions of that boundary.

// Cursor not on ORBIT's frame: the hand sample is always used.
{
  const hand = { x: 400, y: 300 };
  const cursor = { x: 401, y: 301 };
  assert.deepEqual(chooseOwnAim(hand, cursor, false), {
    x: 400,
    y: 300,
    usedCursor: false,
  });
}

// Cursor on ORBIT's caption, hand just above it (the title-bar lag case):
// the visible cursor is the intended point.
{
  const hand = { x: 744, y: 63 };
  const cursor = { x: 744, y: 68 };
  assert.deepEqual(chooseOwnAim(hand, cursor, true), {
    x: 744,
    y: 68,
    usedCursor: true,
  });
}

// Dec 13's real own-frame presses disagreed by 2-19 px, including a bottom
// border press where the cursor trailed 19 px horizontally. All are smoothing
// lag on the same target and must stay on the cursor path.
for (const [hand, cursor] of [
  [{ x: 858, y: 19 }, { x: 860, y: 22 }],
  [{ x: 784, y: 47 }, { x: 780, y: 51 }],
  [{ x: 843, y: 864 }, { x: 824, y: 863 }],
]) {
  const picked = chooseOwnAim(hand, cursor, true);
  assert.equal(picked.usedCursor, true);
  assert.equal(picked.x, cursor.x);
  assert.equal(picked.y, cursor.y);
}

// The edge of the agreement radius is inclusive, matching the other proximity
// checks. The cursor still wins at exactly the limit and loses one pixel past it.
{
  const hand = { x: 400, y: 100 };
  const atLimit = { x: 400 + OWN_AIM_MAX_GAP_PX, y: 100 };
  const pastLimit = { x: 400 + OWN_AIM_MAX_GAP_PX + 1, y: 100 };
  assert.equal(chooseOwnAim(hand, atLimit, true).usedCursor, true);
  assert.deepEqual(chooseOwnAim(hand, pastLimit, true), {
    x: 400,
    y: 100,
    usedCursor: false,
  });
  assert.equal(
    chooseOwnAim(hand, { x: 400, y: 100 + OWN_AIM_MAX_GAP_PX }, true).usedCursor,
    true,
    'distance is radial, not only horizontal',
  );
}

// Cursor resting on ORBIT's own caption/border while the hand aims at the
// middle of another window: never hijack that press onto ORBIT.
{
  const hand = { x: 768, y: 432 };
  const cursor = { x: 780, y: 20 };
  assert.deepEqual(chooseOwnAim(hand, cursor, true), {
    x: 768,
    y: 432,
    usedCursor: false,
  });
}

// A custom radius is honoured, so callers/tests can pin the pure rule.
{
  const hand = { x: 100, y: 100 };
  const cursor = { x: 120, y: 100 };
  assert.equal(chooseOwnAim(hand, cursor, true, 20).usedCursor, true);
  assert.equal(chooseOwnAim(hand, cursor, true, 19).usedCursor, false);
}

// Non-finite geometry fails closed to the hand sample instead of turning into a
// cursor point (or a NaN press).
{
  const hand = { x: 100, y: 100 };
  assert.equal(
    chooseOwnAim(hand, { x: Number.NaN, y: 100 }, true).usedCursor,
    false,
  );
  assert.equal(
    chooseOwnAim(hand, { x: 100, y: Number.POSITIVE_INFINITY }, true).usedCursor,
    false,
  );
  assert.equal(
    chooseOwnAim({ x: Number.NaN, y: 100 }, { x: 100, y: 100 }, true).usedCursor,
    false,
  );
  assert.equal(chooseOwnAim(hand, { x: 101, y: 100 }, true, Number.NaN).usedCursor, false);
}

console.log('own-aim: all assertions passed');
