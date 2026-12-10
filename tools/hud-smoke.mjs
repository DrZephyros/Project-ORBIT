/**
 * Smoke test for the left-hand overlay, without a hand.
 *
 *   npx electron tools/hud-smoke.mjs
 *
 * Creates the real overlay through the real code path and asks it what it is
 * displaying. The overlay is only ever created by a closed left hand, so without
 * this its page could be broken and nothing would say so until the user tried the
 * gesture. Development only.
 *
 * Note on startup: everything runs inside `app.whenReady().then(...)` and the
 * entry module has no top-level `await` before that. Electron's ESM loader holds
 * the `ready` event until the entry module has finished evaluating, so awaiting
 * `whenReady()` (or anything else) at the top level of this file deadlocks - which
 * is exactly what this tool used to do: it hung forever and wrote no report.
 */
import { app, BrowserWindow } from 'electron';
import { writeFileSync } from 'node:fs';

// Electron on Windows is a GUI subsystem binary: nothing it writes to stdout
// reaches the console that started it. Results go to a file instead.
const REPORT = process.env.ORBIT_HUD_REPORT || 'hud-smoke.json';
const report = (data) => writeFileSync(REPORT, JSON.stringify(data, null, 2));

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

app.whenReady().then(async () => {
  const { gestureHud } = await import('../packages/desktop/dist/main/gesture-hud.js');

  const hud = gestureHud();
  hud.leftHand(true, 0.45);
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
  const state = await win.webContents.executeJavaScript(
    `({ label: document.getElementById('label').textContent,
        sub: document.getElementById('sub').textContent,
        width: document.getElementById('fill').style.width,
        cls: document.getElementById('root').className })`,
  );
  say('slide state:', JSON.stringify(state));
  win.webContents.executeJavaScript(`hud.flash('DESKTOP LEFT', 'left fist')`).catch(() => {});
  await wait(400);
  const flashed = await win.webContents.executeJavaScript(
    `({ label: document.getElementById('label').textContent, cls: document.getElementById('root').className })`,
  );
  say('flash state:', JSON.stringify(flashed));
  const ok = flashed.label === 'DESKTOP LEFT' && flashed.cls.includes('flash');
  say(ok ? 'PASS' : 'FAIL');
  report({ ok, lines, state, flashed });
  console.log(lines.join('\n'));
  app.exit(ok ? 0 : 1);
});
