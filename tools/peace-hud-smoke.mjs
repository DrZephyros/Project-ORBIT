/**
 * Smoke test for the peace-sign overlay, without a hand.
 *
 *   npx electron tools/peace-hud-smoke.mjs
 *
 * Two separate things are checked, because both were specified by the user:
 *
 *   1. It appears in the top right of the screen. The overlay is a real window,
 *      so its bounds are compared with the primary display's work area - a
 *      wrong sign in the position maths would put it off-screen or bottom left,
 *      and that is not something a code review reliably catches.
 *   2. It says the right thing while the pose is held and when the five seconds
 *      complete (the toggle announcement).
 *
 * Note on startup: everything runs inside `app.whenReady().then(...)` with no
 * top-level await. Electron's ESM loader holds the `ready` event until the entry
 * module finishes evaluating, so awaiting at the top level deadlocks the tool.
 * Development only.
 */
import { app, BrowserWindow, screen } from 'electron';
import { writeFileSync } from 'node:fs';

const REPORT = process.env.ORBIT_PEACE_REPORT || 'peace-hud-smoke.json';
const SHOT = process.env.ORBIT_PEACE_SHOT || 'tools/out/peace-hud.png';
const report = (data) => writeFileSync(REPORT, JSON.stringify(data, null, 2));

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

app.whenReady().then(async () => {
  const { peaceHud } = await import('../packages/desktop/dist/main/peace-hud.js');

  const hud = peaceHud();
  // 62% of the way through the hold, gestures currently on (so: about to turn off).
  hud.peace(0.62, true);
  await wait(1200);

  const wins = BrowserWindow.getAllWindows();
  const lines = [];
  const say = (...args) => lines.push(args.join(' '));
  say('overlay windows:', wins.length);
  if (wins.length === 0) {
    say('FAIL: no overlay was created');
    report({ ok: false, lines });
    app.exit(1);
    return;
  }

  const win = wins[wins.length - 1];
  const bounds = win.getBounds();
  const area = screen.getPrimaryDisplay().workArea;
  const rightGap = area.x + area.width - (bounds.x + bounds.width);
  const topGap = bounds.y - area.y;
  say('bounds:', JSON.stringify(bounds), 'work area:', JSON.stringify(area));
  say('gap from right:', rightGap, 'gap from top:', topGap);
  const inTopRight =
    rightGap >= 0 && rightGap <= 40 && topGap >= 0 && topGap <= 40 && bounds.width > 0;

  const shown = await win.webContents.executeJavaScript(
    `({ label: document.getElementById('label').textContent,
        sub: document.getElementById('sub').textContent,
        width: document.getElementById('fill').style.width,
        cls: document.getElementById('root').className })`,
  );
  say('hold state:', JSON.stringify(shown));
  const shot = await win.webContents.capturePage();
  writeFileSync(SHOT, shot.toPNG());
  say('wrote', SHOT);

  // The completed hold: the service flips `armed` off, so the announcement is
  // "GESTURES OFF".
  hud.flash(false);
  await wait(400);
  const flashed = await win.webContents.executeJavaScript(
    `({ label: document.getElementById('label').textContent,
        sub: document.getElementById('sub').textContent,
        cls: document.getElementById('root').className })`,
  );
  say('flash state:', JSON.stringify(flashed));

  const ok =
    inTopRight &&
    shown.cls.includes('on') &&
    shown.width.startsWith('62') &&
    /TURNING OFF/.test(shown.label) &&
    flashed.label === 'GESTURES OFF' &&
    flashed.cls.includes('flash');
  say(ok ? 'PASS' : 'FAIL');
  report({ ok, lines, bounds, area, shown, flashed });
  console.log(lines.join('\n'));
  app.exit(ok ? 0 : 1);
});
