// Node test runner: `node --test test/` or `node test/double-click.test.mjs`.
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  DEFAULT_DOUBLE_CLICK,
  MAX_TARGET_SHARE,
  PAIR_INTENT_MS,
  PAIR_LOOKAHEAD_MS,
  SNAP_DRIFT_PX,
  pairWindowMs,
  parseDoubleClick,
  isSecondClick,
  snapRadiusPx,
  targetExtentFromWindow,
  windowsPairsItself,
} from '../dist/main/double-click.js';

const rules = DEFAULT_DOUBLE_CLICK;
const pair = pairWindowMs(rules);

test('the pair window counts from the previous button-down, minus hand latency', () => {
  // Windows pairs on the second down within GetDoubleClickTime of the first.
  assert.equal(rules.timeMs, 500);
  assert.equal(pair, 500 - 15);
  // The old code measured from the previous *release*, so a 140 ms pinch spent a
  // third of the window before the second click could even start.
  assert.ok(pair > 500 - 140 - 100);
  // A real double pinch at 10 fps spends ~400 ms in settle/hold/release delays
  // before the second press is even reported. A 430 ms window (500 - 70) dropped
  // those pairs; the window has to stay this wide to keep them.
  assert.ok(pair >= 470, 'the hand must have room for a slow double pinch');
});

test('system rules are parsed and sanity-checked', () => {
  assert.deepEqual(parseDoubleClick('DOUBLECLICK 900 4'), { timeMs: 900, slopPx: 4 });
  assert.deepEqual(parseDoubleClick('DOUBLECLICK 500 8\r'), { timeMs: 500, slopPx: 8 });
  // Unreadable or absurd answers keep the Windows defaults, so a broken helper
  // cannot switch the snap off or make it unbounded.
  assert.equal(parseDoubleClick('DOUBLECLICK'), null);
  assert.equal(parseDoubleClick('DOUBLECLICK 0 4'), null);
  assert.equal(parseDoubleClick('DOUBLECLICK 99999 4'), null);
  assert.equal(parseDoubleClick('DOUBLECLICK 500 999'), null);
  assert.equal(parseDoubleClick('BOUNDS 12 NONE'), null);
});

test('the snap radius never drops below hand drift', () => {
  // Logs: two quick pinches land 7-25 px apart. Anything tighter misses them.
  assert.ok(SNAP_DRIFT_PX >= 25);
  assert.equal(snapRadiusPx(null), SNAP_DRIFT_PX);
  assert.equal(snapRadiusPx(0), SNAP_DRIFT_PX);
  assert.equal(snapRadiusPx(NaN), SNAP_DRIFT_PX);
  // A small target widens it to half the target.
  assert.equal(snapRadiusPx(60), 30);
  // Half an Explorer icon does not: drift is already wider than that.
  assert.equal(snapRadiusPx(14), SNAP_DRIFT_PX);
});

test('a wider system double-click rectangle widens the snap with it', () => {
  // The slop from SM_CXDOUBLECLK is a real limit, not decoration: with the
  // accessibility setting at 12 px Windows itself pairs clicks 12 px apart.
  assert.equal(snapRadiusPx(null, 28, 12), 28, 'drift stays the floor when it is wider');
  assert.equal(snapRadiusPx(null, 6, 12), 12, 'the system slop applies when it is wider');
  // A target smaller than the slop cannot shrink the radius below it.
  assert.equal(snapRadiusPx(10, 6, 12), 12);
  // A target larger than the slop still sizes the radius.
  assert.equal(snapRadiusPx(60, 6, 12), 30);
  // Nonsense slop is ignored rather than poisoning the radius.
  assert.equal(snapRadiusPx(null, 28, NaN), 28);
});

test('a second press pairs only inside the window and on the same target', () => {
  const previous = { at: 1_000, x: 500, y: 300 };
  const near = { x: 512, y: 306 };
  // 20 px of drift, 300 ms later: a double-click.
  assert.equal(isSecondClick(near, previous, 300, rules, SNAP_DRIFT_PX), true);
  // Same place, a moment after Windows' own window: still one double-click
  // attempt. Measured double pinches are 550-720 ms apart, and this is the case
  // that used to be rejected - the file only opened after spamming the pinch.
  assert.equal(isSecondClick(near, previous, pair + 1, rules, SNAP_DRIFT_PX), true);
  assert.equal(isSecondClick(near, previous, 700, rules, SNAP_DRIFT_PX), true);
  // Much later than any hand needs for a double-click: two separate clicks.
  assert.equal(
    isSecondClick(near, previous, PAIR_INTENT_MS + 1, rules, SNAP_DRIFT_PX),
    false,
  );
  // Same moment, but somewhere else entirely: not dragged back.
  assert.equal(isSecondClick({ x: 700, y: 300 }, previous, 300, rules, SNAP_DRIFT_PX), false);
  // No previous click at all.
  assert.equal(isSecondClick(near, null, 300, rules, SNAP_DRIFT_PX), false);
  // A clock that went backwards must not pair anything.
  assert.equal(isSecondClick(near, previous, -100, rules, SNAP_DRIFT_PX), false);
  // The radius is inclusive on both axes.
  assert.equal(
    isSecondClick(
      { x: previous.x + SNAP_DRIFT_PX, y: previous.y - SNAP_DRIFT_PX },
      previous,
      200,
      rules,
      SNAP_DRIFT_PX,
    ),
    true,
  );
});

test('the pair is injected, so hand drift cannot break it', () => {
  // Measured on real Windows (tools/probe-clickcontol.ps1): two clicks 3 px
  // apart are TWO singles. Windows pairs on SM_CXDOUBLECLK (4 px) between the
  // two button-downs, so a hand - which lands 7-25 px away - never pairs
  // physically. That is why double-clicking a file only selected it.
  //
  // The fix does not try to be closer than that. The helper injects both halves
  // of the pair at one identical point (OrbitMouse.DoubleClickAt, `DD`), so the
  // down-to-down distance Windows measures is exactly 0, for any drift at all:
  // verified end to end in tools/probe-doubleclick.ps1, where `DD` yields
  // WM_LBUTTONDBLCLK and two physical clicks at 7 or 15 px do not.
  //
  // What this predicate still has to do is decide *when* to inject, and the
  // radius must therefore be wider than drift while staying inside one target.
  const drift = 25;
  const icon = snapRadiusPx(48); // an Explorer icon on the desktop grid
  assert.ok(icon >= drift, 'a realistic drift must still count as the same target');
  assert.ok(icon < 48, '...but must not reach into the neighbouring icon');
});

test('a longer system double-click time widens both limits', () => {
  const slow = { timeMs: 900, slopPx: 4 };
  const previous = { at: 1_000, x: 500, y: 300 };
  // This far apart is beyond any hand's double-click, on either setting.
  assert.equal(
    isSecondClick({ x: 505, y: 302 }, previous, 1_300, rules, SNAP_DRIFT_PX),
    false,
  );
  assert.equal(
    isSecondClick({ x: 505, y: 302 }, previous, 1_300, slow, SNAP_DRIFT_PX),
    false,
  );
  assert.equal(pairWindowMs(slow), 900 - 15);
});

test('within Windows\' own window only the second click needs injecting', () => {
  // Inside it the real first down still counts, so one identical click is the
  // whole pair. Writing a full pair there would be a triple-click.
  assert.equal(windowsPairsItself(300, rules), true);
  assert.equal(windowsPairsItself(pair, rules), true);
  assert.equal(windowsPairsItself(pair + 1, rules), false);
  // A slower system setting moves the boundary with it, so the shortcut can
  // never disagree with what Windows is about to decide.
  assert.equal(windowsPairsItself(700, { timeMs: 900, slopPx: 4 }), true);
  assert.equal(windowsPairsItself(-1, rules), false);
  // ...and the outer intent window is always the wider of the two.
  assert.ok(PAIR_INTENT_MS > pairWindowMs({ timeMs: 900, slopPx: 4 }));
});

test('only small hit-test windows are trusted as "the target"', () => {
  const screen = { width: 1920, height: 1080 };
  // A desktop icon's window: trusted, and its smallest side is the size.
  assert.equal(targetExtentFromWindow({ width: 80, height: 96 }, screen), 80);
  // A maximised Explorer window is the whole screen: it says nothing about the
  // icon under the click, so it must not turn distant clicks into a pair.
  assert.equal(targetExtentFromWindow({ width: 1920, height: 1040 }, screen), null);
  assert.equal(targetExtentFromWindow({ width: 2600, height: 1400 }, screen), null);
  assert.equal(1920 * 1040 > 1920 * 1080 * MAX_TARGET_SHARE, true);
  // A taskbar button: trusted.
  assert.equal(targetExtentFromWindow({ width: 44, height: 40 }, screen), 40);
  // Nonsense and missing answers.
  assert.equal(targetExtentFromWindow(null, screen), null);
  assert.equal(targetExtentFromWindow({ width: 0, height: 96 }, screen), null);
  assert.equal(targetExtentFromWindow({ width: 80, height: 96 }, { width: 0, height: 0 }), null);
});

test('the probe is worth starting a little before the window closes', () => {
  // Otherwise the second click of a pair would arrive with no size to check.
  assert.ok(PAIR_LOOKAHEAD_MS > 0 && PAIR_LOOKAHEAD_MS < pair);
});
