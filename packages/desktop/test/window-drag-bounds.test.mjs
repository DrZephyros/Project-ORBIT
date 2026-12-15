import assert from 'node:assert/strict';
import {
  captionDragOriginOnRestore,
  clampWindowDrag,
  pinnedOwnRect,
  CAPTION_CURSOR_MAX_Y,
  DRAG_MIN_VISIBLE,
} from '../dist/main/window-drag-bounds.js';

// A 1536x864 display, as measured on this machine at 125% scaling.
const display = {
  screenLeft: 0,
  screenTop: 0,
  screenWidth: 1536,
  screenHeight: 864,
};

// --- ORBIT's own window is fully contained -------------------------------
const own = { ...display, width: 1260, height: 702 };
// maxY for a 702-tall window on an 864-tall display is 162.
assert.deepEqual(
  clampWindowDrag(5000, 100, own, true),
  { x: 1536 - 1260, y: 100 },
  'holding right stops with the right edge on the display edge',
);
assert.deepEqual(
  clampWindowDrag(-5000, -5000, own, true),
  { x: 0, y: 0 },
  'holding left/up stops at the top-left corner',
);
assert.deepEqual(
  clampWindowDrag(200, 100, own, true),
  { x: 200, y: 100 },
  'a window already inside the display is not moved',
);
assert.deepEqual(
  clampWindowDrag(200, 700, own, true),
  { x: 200, y: 162 },
  'holding down stops with the bottom edge on the display edge',
);
// The reported bug: a held fist must never put ORBIT's origin past the point
// where its right edge leaves the screen, however long it is held.
for (const x of [1000, 1200, 1400, 1536, 4000, 100000]) {
  const clamped = clampWindowDrag(x, 0, own, true);
  assert.ok(
    clamped.x + own.width <= display.screenWidth,
    `the right edge must stay on screen (x=${x} -> ${clamped.x})`,
  );
}

// A window bigger than the display pins to the top-left rather than inverting.
const bigger = { ...display, width: 2000, height: 1200 };
assert.deepEqual(
  clampWindowDrag(5000, 5000, bigger, true),
  { x: 0, y: 0 },
  'an oversized window is pinned to the corner, not sent off the other side',
);

// A second monitor: the clamp is relative to that display's own origin.
const second = {
  screenLeft: 1536,
  screenTop: -200,
  screenWidth: 1920,
  screenHeight: 1080,
  width: 800,
  height: 600,
};
assert.deepEqual(
  clampWindowDrag(9999, 9999, second, true),
  { x: 1536 + 1920 - 800, y: -200 + 1080 - 600 },
  'the clamp uses the display the window is on',
);
assert.deepEqual(
  clampWindowDrag(1600, 0, second, true),
  { x: 1600, y: 0 },
  'the second display has its own origin (y=0 is inside -200..280)',
);

// --- A foreign window keeps its thin strip on screen ---------------------
const foreign = { ...display, width: 800, height: 600 };
assert.deepEqual(
  clampWindowDrag(9999, 400, foreign, false),
  { x: 1536 - DRAG_MIN_VISIBLE, y: 400 },
  'another app may hang off the right edge, but not fully',
);
assert.deepEqual(
  clampWindowDrag(-9999, 400, foreign, false),
  { x: -(800 - DRAG_MIN_VISIBLE), y: 400 },
  'another app may hang off the left edge, but a strip stays grabbable',
);

// --- Broken input never reaches setPosition ------------------------------
assert.deepEqual(
  clampWindowDrag(Number.NaN, Number.POSITIVE_INFINITY, own, true),
  { x: 0, y: 0 },
  'a non-finite sample pins to the corner instead of throwing in setPosition',
);

// --- A held fist moves ORBIT's own window, it never resizes it ------------
//
// Reported: "it just keeps extending infinitely toward the right." The log
// showed the window growing by ~14 px inside one hold (1260 -> 1273) and by
// ~150 px between holds, so a correctly clamped *origin* still left a window
// that widened every frame. The size must come from the grab and never move.
const grabSize = { width: 1260, height: 702 };
assert.deepEqual(
  pinnedOwnRect(grabSize, 200, 100),
  { x: 200, y: 100, width: 1260, height: 702 },
  'the grab-time size is re-applied with the new position',
);
// However far and however many times the drag is stepped, the size is fixed.
for (const x of [0, 200, 276, 9999]) {
  const rect = pinnedOwnRect(grabSize, x, 50);
  assert.equal(rect.width, 1260, `width must not grow (x=${x})`);
  assert.equal(rect.height, 702, `height must not grow (x=${x})`);
}
assert.deepEqual(
  pinnedOwnRect({ width: Number.NaN, height: 702 }, 0, 0),
  null,
  'a broken grab size never reaches setBounds',
);
assert.deepEqual(
  pinnedOwnRect(grabSize, Number.NaN, 0),
  null,
  'a broken hand sample never reaches setBounds',
);
assert.deepEqual(
  pinnedOwnRect(grabSize, 10.4, 20.6),
  { x: 10, y: 21, width: 1260, height: 702 },
  'the rect is whole pixels, as Electron requires',
);

// --- A drag that starts maximized is re-anchored on restore ----------------
//
// Reported: dragging a maximized ORBIT down by its caption "freezes and then
// just goes back to being at maximum size". The drag kept the maximized origin
// (-8,-8) and size, so the next downward sample still looked like a push to the
// display top and the maximize rule fired again. The restored rectangle is the
// only valid origin from then on.
const maximizedDrag = {
  left: -8,
  top: -8,
  width: 1552,
  height: 904,
  cursorOffsetX: 1308,
  cursorOffsetY: 30,
};
const normal = { x: 138, y: 80, width: 1260, height: 702 };
const restored = captionDragOriginOnRestore(maximizedDrag, normal);
assert.deepEqual(
  { left: restored.left, top: restored.top, width: restored.width, height: restored.height },
  { left: 138, top: 80, width: 1260, height: 702 },
  'the drag continues from the window\'s normal rectangle, not the maximized one',
);
assert.ok(
  restored.top > 0,
  'the restored origin is below the display top, so a downward drag cannot re-maximize',
);
assert.ok(
  restored.cursorOffsetY >= 0 && restored.cursorOffsetY <= CAPTION_CURSOR_MAX_Y,
  'the carried cursor stays on the restored title band',
);
const expectedX = Math.round((1308 / 1552) * 1260);
assert.equal(
  restored.cursorOffsetX,
  expectedX,
  'the cursor keeps the same fraction of the caption across the resize',
);
console.log('window-drag-bounds: all assertions passed');
