/**
 * The click-hold clamp keeps a pinch-click on its target without freezing the
 * cursor. Run with `node test/click-hold.test.mjs`.
 */
import assert from 'node:assert/strict';
import { CLICK_HOLD_PX, clampToPress, holdWhilePressed } from '../dist/main/click-hold.js';

const press = { x: 500, y: 400 };

// Inside the radius the point is passed through untouched.
assert.deepEqual(clampToPress({ x: 503, y: 402 }, press), {
  x: 503,
  y: 402,
  clamped: false,
});

// Exactly on the edge is still inside.
{
  const out = clampToPress({ x: press.x + CLICK_HOLD_PX, y: press.y }, press);
  assert.equal(out.clamped, false);
  assert.equal(out.x, press.x + CLICK_HOLD_PX);
}

// A hand tremor of 30 px in any direction ends up on the circle, not beyond it.
for (const [dx, dy] of [
  [30, 0],
  [0, -30],
  [21, 21],
  [-12, 5],
]) {
  const out = clampToPress({ x: press.x + dx, y: press.y + dy }, press);
  assert.equal(out.clamped, true);
  const d = Math.hypot(out.x - press.x, out.y - press.y);
  assert.ok(
    Math.abs(d - CLICK_HOLD_PX) < 1e-9,
    `clamped distance ${d} should be ${CLICK_HOLD_PX}`,
  );
  // Direction is preserved: the cursor leans the way the hand leans.
  assert.ok(Math.sign(out.x - press.x) === Math.sign(dx) || dx === 0);
  assert.ok(Math.sign(out.y - press.y) === Math.sign(dy) || dy === 0);
}

// No press point means no clamp (the ordinary, button-up pointer path).
assert.deepEqual(clampToPress({ x: 10, y: 20 }, null), {
  x: 10,
  y: 20,
  clamped: false,
});

// Garbage never turns into a NaN cursor position.
{
  const out = clampToPress({ x: Number.NaN, y: 20 }, press);
  assert.equal(out.clamped, false);
}

// A zero radius disables the clamp rather than collapsing every point onto the
// press point.
{
  const out = clampToPress({ x: 900, y: 900 }, press, 0);
  assert.deepEqual(out, { x: 900, y: 900, clamped: false });
}

// --- holdWhilePressed -------------------------------------------------------
//
// The reported case: "whenever I click, everything momentarily freezes". The
// cursor was ignored for the whole time the button was down. It must instead
// follow the hand, clamped to the press point, without ever becoming a drag.

const limits = { settling: true, settleLimitPx: 48, dragLimitPx: 12 };

// Successive small movements while the button is down each produce a new
// position - i.e. the cursor is alive, not frozen.
{
  const seen = new Set();
  for (const dx of [3, 5, 9, 14, 20, -4, -16]) {
    const out = holdWhilePressed({ x: press.x + dx, y: press.y }, press, limits);
    assert.equal(out.dragging, false, `a ${dx} px move must stay a click`);
    assert.ok(Math.abs(out.x - press.x) <= CLICK_HOLD_PX);
    seen.add(`${Math.round(out.x)},${Math.round(out.y)}`);
  }
  assert.ok(seen.size >= 4, 'the cursor must move, not stay pinned on one pixel');
}

// At and beyond the settle limit the press is a drag and is passed through.
for (const limit of [48, 120]) {
  const out = holdWhilePressed({ x: press.x + limit, y: press.y }, press, limits);
  assert.equal(out.dragging, true);
  assert.equal(out.x, press.x + limit);
}

// After the settle window the smaller limit applies, so a 15 px move is a drag
// even though the settling limit would have called it a click.
{
  const out = holdWhilePressed({ x: press.x + 15, y: press.y }, press, {
    ...limits,
    settling: false,
  });
  assert.equal(out.dragging, true);
}

// Without a press point this is the ordinary pointer path.
assert.deepEqual(holdWhilePressed({ x: 1, y: 2 }, null, limits), {
  x: 1,
  y: 2,
  dragging: false,
  clamped: false,
});

console.log('click-hold: all assertions passed');
