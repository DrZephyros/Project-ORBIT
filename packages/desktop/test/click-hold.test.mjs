/**
 * The click-hold clamp keeps a pinch-click on its target without freezing the
 * cursor. Run with `node test/click-hold.test.mjs`.
 */
import assert from 'node:assert/strict';
import {
  CLICK_HOLD_PX,
  CLICK_DRIFT_CLEAR_PX,
  CLICK_DRIFT_DEAD_PX,
  absorbClickDrift,
  applyClickDrift,
  clampToPress,
  holdWhilePressed,
  seekClamped,
} from '../dist/main/click-hold.js';

const press = { x: 500, y: 400 };

// Inside the radius the point is passed through untouched.
assert.deepEqual(clampToPress({ x: 501, y: 401 }, press), {
  x: 501,
  y: 401,
  clamped: false,
});
// sqrt(13) px out: clamped to the circle, on the same bearing.
{
  const out = clampToPress({ x: 503, y: 402 }, press);
  assert.equal(out.clamped, true);
  assert.ok(Math.abs(Math.hypot(out.x - press.x, out.y - press.y) - CLICK_HOLD_PX) < 1e-9);
  assert.ok(Math.abs((out.x - press.x) / (out.y - press.y) - 3 / 2) < 1e-9);
}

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
  let at = { ...press };
  // The hand sweeps a 12 px circle around the press point, as a resting hand
  // does. The cursor must follow it within the radius (nine whole pixels of
  // travel) rather than sitting on one pixel for the whole press.
  for (let step = 0; step < 24; step++) {
    const angle = (step / 24) * Math.PI * 2;
    const hand = { x: press.x + 12 * Math.cos(angle), y: press.y + 12 * Math.sin(angle) };
    const out = holdWhilePressed(hand, press, limits, at);
    assert.equal(out.dragging, false, 'a 12 px sweep must stay a click');
    assert.ok(Math.hypot(out.x - press.x, out.y - press.y) <= CLICK_HOLD_PX + 1e-9);
    at = out;
    seen.add(`${Math.round(out.x)},${Math.round(out.y)}`);
  }
  // 3 px in both directions is a 7 px range: at least a handful of distinct
  // positions, which is all a cursor this close to its point can show.
  assert.ok(seen.size >= 5, `the cursor must move, not stay pinned (saw ${seen.size})`);
}

// Reported: "after the first click the cursor suddenly teleports below."
//
// The first sample of a press is aimed at the raw hand, which is 13 px below the
// press point. Drawing it on the circle put the cursor 13 px down in one frame,
// and the release then showed the same raw position the other way. Walking the
// segment instead moves it by the few pixels it takes per sample: the first
// sample does not move it off the press point at all.
{
  const hand = { x: press.x, y: press.y + 13 };
  const first = holdWhilePressed(hand, press, limits, press);
  // Not 13 px down in one frame, onto the circle: one radius, the few pixels the
  // cursor is allowed to be off the hand at all.
  const jumped = Math.abs(first.y - press.y);
  assert.ok(jumped <= CLICK_HOLD_PX + 1e-9, `first sample jumped ${jumped} px`);

  // The hand stays 13 px down. Each sample ends on the circle (which is now
  // Windows' own still-a-click distance) and no further from the hand than the
  // step it took.
  let at = press;
  let previous = Math.abs(at.y - press.y);
  for (let i = 0; i < 40; i++) {
    at = holdWhilePressed(hand, press, limits, at);
    const fromPress = Math.hypot(at.x - press.x, at.y - press.y);
    assert.ok(fromPress <= CLICK_HOLD_PX + 1e-9, `sample ${i} left the radius: ${fromPress}`);
    assert.ok(Math.abs(at.y - press.y) >= previous - 1e-9, 'the cursor must not move back');
    previous = Math.abs(at.y - press.y);
  }
  // Converged onto the circle, never onto the hand - so the release afterwards
  // is a ~3 px correction, not a teleport.
  assert.ok(Math.abs(previous - CLICK_HOLD_PX) < 0.6, `converged to ${previous}`);
  assert.ok(Math.abs(hand.y - press.y) - previous > 9, 'the hand stayed 10 px beyond the clamp');

  // The reported size of the drop, 10 px, must now be under Windows' own
  // still-a-click distance from the press point: the release can only be that
  // far off, however long the pinch is held.
  const held = holdWhilePressed({ x: press.x, y: press.y + 10 }, press, limits, press);
  assert.ok(Math.hypot(held.x - press.x, held.y - press.y) <= CLICK_HOLD_PX);
  assert.ok(CLICK_HOLD_PX <= 4, 'the hold radius must stay inside Windows\' click slop');

  // The hand moves on to a new spot 9 px to the right. The cursor may only
  // travel the few pixels between it and the hand.
  const elsewhere = holdWhilePressed({ x: press.x + 9, y: press.y }, press, limits, at);
  assert.ok(elsewhere.x > at.x, 'the cursor must lean towards the new hand position');
  assert.ok(elsewhere.x <= press.x + CLICK_HOLD_PX + 1e-9, 'but never past the clamp');
}

// A cursor inside the circle moving toward a hand outside it must reach the edge.
//
// (Both roots give this answer: with the start inside the radius, the near root is
// always negative, so the far root is the only exit. The freeze came from the
// start being left just *outside* a slightly smaller solve circle, which fuzzing
// 200k starts confirmed is the only way to make the near root positive - hence
// seekClamped clamps the start with the same radius it solves against.)
{
  const start = { x: press.x + 1, y: press.y };
  const hand = { x: press.x + 50, y: press.y };
  const out = seekClamped(start, hand, press);
  assert.ok(
    Math.abs(Math.hypot(out.x - press.x, out.y - press.y) - CLICK_HOLD_PX) < 1e-6,
    `the cursor must reach the edge of the radius, got ${(out.x - press.x).toFixed(3)} px out`,
  );
  assert.ok(out.x > start.x + 1, 'the cursor must move toward the hand');
}

// Regression: a hand drifting straight outwards must never stop the cursor.
//
// `start` used to be clamped with one radius and the circle solved with a hair
// smaller one, which left the start just outside: the exit root collapsed to ~0
// and the cursor stopped dead whenever the drift had no sideways component. A
// 24-step sweep hid it, because neighbouring angles carried the cursor round.
for (const bearing of [0, 0.7, 1.2, Math.PI / 2, 2.4, Math.PI, 4.1, 5.5]) {
  const dir = { x: Math.cos(bearing), y: Math.sin(bearing) };
  let at = { ...press };
  let previous = 0;
  for (let step = 1; step <= 6; step++) {
    // The hand walks out along one bearing: 2, 4, 6 ... 12 px from the press.
    const hand = { x: press.x + dir.x * step * 2, y: press.y + dir.y * step * 2 };
    at = seekClamped(at, hand, press);
    const distance = Math.hypot(at.x - press.x, at.y - press.y);
    assert.ok(distance <= CLICK_HOLD_PX + 1e-9, `bearing ${bearing.toFixed(2)}: left the radius`);
    assert.ok(distance >= previous - 1e-9, `bearing ${bearing.toFixed(2)}: went backwards`);
    if (previous < CLICK_HOLD_PX - 1e-6) {
      // Still inside the radius: the cursor must keep closing on the hand.
      assert.ok(
        distance > previous + 1e-6,
        `bearing ${bearing.toFixed(2)}: frozen at step ${step} (${previous} -> ${distance})`,
      );
    }
    previous = distance;
  }
  // Ends on the circle, not at the hand.
  assert.ok(Math.abs(previous - CLICK_HOLD_PX) < 1e-6, `bearing ${bearing.toFixed(2)}: ${previous}`);
}

// A held press whose hand creeps along one bearing, the case the sweep missed:
// the cursor must keep moving until it is on the circle, never stall half way.
{
  let at = { ...press };
  const distanceAfter = [];
  for (let step = 1; step <= 10; step++) {
    at = seekClamped(at, { x: press.x, y: press.y + step }, press);
    distanceAfter.push(Math.hypot(at.x - press.x, at.y - press.y));
  }
  for (let i = 1; i < distanceAfter.length; i++) {
    assert.ok(distanceAfter[i] >= distanceAfter[i - 1] - 1e-9, `stalled: ${distanceAfter.join(', ')}`);
  }
  assert.ok(distanceAfter[distanceAfter.length - 1] > 2.9, `never reached the edge: ${distanceAfter.join(', ')}`);
}

// seekClamped is the same walk as a pure function.
{
  // Already inside: follows the hand.
  const inside = seekClamped({ x: press.x + 1, y: press.y }, { x: press.x + 2, y: press.y }, press);
  assert.deepEqual(inside, { x: press.x + 2, y: press.y, clamped: false });

  // Outside: stops on the radius, on the way there.
  const edge = seekClamped({ x: press.x, y: press.y }, { x: press.x + 100, y: press.y }, press);
  assert.equal(edge.clamped, true);
  assert.ok(Math.abs(edge.x - (press.x + CLICK_HOLD_PX)) < 1e-6);

  // A cursor that ended up off the circle (a drag handed back, a window drag)
  // is pulled in first.
  const back = seekClamped(
    { x: press.x + 40, y: press.y },
    { x: press.x + 41, y: press.y },
    press,
  );
  assert.ok(Math.abs(Math.hypot(back.x - press.x, back.y - press.y) - CLICK_HOLD_PX) < 1e-6);
}

// Regression: the first root of the segment must not freeze the cursor.
//
// `start` is clamped onto the circle, so the equation's entry root is ~0. Choosing
// it unconditionally returned the same point every sample: the hand kept moving
// and the cursor stopped dead for the whole press. That is the "cursor freezes"
// report, and it is exactly what picking the wrong root looks like.
{
  // Start on the circle, hand 20 px further out along the same bearing. The
  // cursor is against the edge, so the right answer is a plain "no further".
  const onEdge = clampToPress({ x: press.x + 20, y: press.y }, press);
  assert.ok(Math.abs(Math.hypot(onEdge.x - press.x, onEdge.y - press.y) - CLICK_HOLD_PX) < 1e-6);
  const stuck = seekClamped(onEdge, { x: press.x + 20, y: press.y }, press);
  assert.ok(Math.abs(Math.hypot(stuck.x - press.x, stuck.y - press.y) - CLICK_HOLD_PX) < 1e-6);

  // From the press point itself, walking toward a hand 12 px away: the first
  // sample lands on the edge, because the hand is further out than the radius.
  // The point being checked is that it *moves* - off the press point, onto the
  // circle - and then holds.
  let step = { ...press };
  const seen = [];
  for (let i = 0; i < 4; i++) {
    step = seekClamped(step, { x: press.x + 12, y: press.y }, press);
    seen.push(Number(step.x.toFixed(3)));
  }
  assert.ok(seen[0] > press.x + 1, `the first sample did not leave the press point: ${seen}`);
  assert.ok(Math.abs(seen[0] - (press.x + CLICK_HOLD_PX)) < 1e-6, `first sample: ${seen}`);
  assert.deepEqual(seen.slice(1), [seen[0], seen[0], seen[0]], `it must hold at the edge: ${seen}`);

  // The same walk along a diagonal, where the entry root is not zero: the cursor
  // stops on the circle, strictly short of the hand, and does not get stuck at
  // the point it started from.
  const diag = seekClamped(press, { x: press.x + 9, y: press.y + 9 }, press);
  const diagRadius = Math.hypot(diag.x - press.x, diag.y - press.y);
  assert.ok(Math.abs(diagRadius - CLICK_HOLD_PX) < 1e-6, `diagonal radius ${diagRadius}`);
  assert.ok(diag.x > press.x + 1 && diag.y > press.y + 1, `the diagonal did not move: ${JSON.stringify(diag)}`);
  const diag2 = seekClamped(diag, { x: press.x + 10, y: press.y + 9 }, press);
  assert.ok(Math.hypot(diag2.x - press.x, diag2.y - press.y) <= CLICK_HOLD_PX + 1e-9);
}

// A cursor that has overshot the circle is pulled straight back onto it, never
// left outside.
{
  const far = seekClamped({ x: press.x + 20, y: press.y }, { x: press.x + 21, y: press.y }, press);
  assert.ok(Math.hypot(far.x - press.x, far.y - press.y) <= CLICK_HOLD_PX + 1e-9);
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

// --- click drift -----------------------------------------------------------
//
// Reported: "whenever I double click the cursor moves slightly to the right."
// The pinch shifts the palm a few pixels, the clamp hides that while the button
// is down, and the release then handed the cursor back to the hand. The click
// point must win instead.

// A hand 11 px to the right of the point that was clicked absorbs that offset.
{
  const drift = absorbClickDrift(press, { x: press.x + 11, y: press.y });
  assert.equal(drift.dx, -11);
  assert.equal(drift.dy, 0);
  // The hand has not moved: the cursor stays exactly on the click point.
  const next = applyClickDrift({ x: press.x + 11, y: press.y }, drift);
  assert.equal(next.x, press.x);
  assert.equal(next.y, press.y);
  assert.ok(next.drift, 'a still hand keeps the absorbed offset');

  // A little landmark jitter moves the absorbed cursor by the same jitter only,
  // not by the whole pinch displacement.
  const jittered = applyClickDrift({ x: press.x + 13, y: press.y + 1 }, drift);
  assert.ok(Math.abs(jittered.x - press.x - 2) < 1e-9);
}

// Once the hand really moves, the offset is given up so it cannot fight the user
// or accumulate from click to click - and it fades out on the way, so the sweep
// that ends it does not end in a step.
{
  const drift = absorbClickDrift(press, { x: press.x, y: press.y + 9 });
  const swept = applyClickDrift(
    { x: press.x + CLICK_DRIFT_CLEAR_PX + 1, y: press.y + 9 },
    drift,
  );
  assert.equal(swept.drift, null);
  assert.equal(swept.x, press.x + CLICK_DRIFT_CLEAR_PX + 1, 'the raw sample is used unchanged');

  // Halfway through the fade the pointer carries half the offset; the total
  // movement of the drawn cursor is continuous across the whole range.
  const mid = (CLICK_DRIFT_DEAD_PX + CLICK_DRIFT_CLEAR_PX) / 2;
  const half = applyClickDrift({ x: press.x + mid, y: press.y + 9 }, drift);
  assert.ok(Math.abs(half.y - (press.y + 9) - drift.dy / 2) < 1e-9);
  // Up to the dead distance the offset is whole; past it, it starts to go.
  const edge = applyClickDrift({ x: press.x, y: press.y + 9 + CLICK_DRIFT_DEAD_PX }, drift);
  assert.equal(edge.y, press.y + 9 + CLICK_DRIFT_DEAD_PX + drift.dy);
  const past = applyClickDrift({ x: press.x, y: press.y + 9 + CLICK_DRIFT_DEAD_PX + 1 }, drift);
  // The offset here is upwards (the hand is below the click point), so fading it
  // means the cursor sits slightly lower than a full offset would put it - and
  // higher than the raw hand would.
  assert.ok(past.y > edge.y, 'the offset must begin to fade as the hand moves');
  assert.ok(past.y < press.y + 9 + CLICK_DRIFT_DEAD_PX + 1, 'but it must not vanish at once');
  assert.equal(edge.drift, drift);
  assert.ok(past.drift, 'and not be dropped while it is still partly in force');
}

// A click that was already on the pixel keeps no offset at all.
assert.equal(absorbClickDrift(press, { x: press.x, y: press.y }), null);
// Garbage never becomes a NaN cursor position.
assert.equal(absorbClickDrift(press, { x: Number.NaN, y: 0 }), null);
assert.equal(absorbClickDrift(null, press), null);
assert.deepEqual(applyClickDrift({ x: 4, y: 5 }, null), { x: 4, y: 5, drift: null });

console.log('click-hold: all assertions passed');
