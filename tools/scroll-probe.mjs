/**
 * Does a sub-detent wheel delta actually scroll a Chromium page?
 *
 *   npx electron tools/scroll-probe.mjs
 *
 * The service now sends the wheel as a *fraction* of a detent - 24 units instead
 * of 120 - so that a slow hand sweep moves the page smoothly instead of in 100 px
 * steps. That is documented behaviour on Windows (WHEEL_DELTA is 120, the message
 * carries a signed delta, applications scale by delta / 120) but nobody had watched
 * it happen: the user only reported "scrolling doesn't work properly", which could
 * equally mean the small deltas are being thrown away by the browser.
 *
 * So this drives the real pointer helper against a real Chromium page and reads the
 * scroll position back. Electron and Chrome use the same Blink wheel pipeline, so
 * what happens here is what happens on Instagram.
 *
 * Results go to a JSON file: Electron on Windows is a GUI subsystem binary and
 * nothing it writes to stdout reaches the console that started it.
 */
import { app, BrowserWindow } from 'electron';
import { spawn } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const REPORT = path.join(root, 'tools', 'out', 'scroll-probe.json');
const results = [];
const say = (...parts) => results.push(parts.join(' '));

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

/** Pull the C# helper out of the built main bundle and start it. */
function startHelper() {
  const source = readFileSync(path.join(root, 'packages/desktop/dist/main/system-pointer.js'), 'utf8');
  const match = /String\.raw\s*`/.exec(source);
  if (!match) throw new Error('helper source not found');
  const bodyStart = match.index + match[0].length;
  const end = source.indexOf('`', bodyStart);
  const script = source.slice(bodyStart, end);
  const scriptPath = path.join(root, 'packages/desktop/dist/main/.scroll-probe.ps1');
  writeFileSync(scriptPath, script, 'utf8');
  const child = spawn('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', scriptPath], {
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  let out = '';
  let err = '';
  child.stdout.on('data', (d) => (out += d.toString()));
  child.stderr.on('data', (d) => (err += d.toString()));
  return {
    child,
    out: () => out,
    err: () => err,
    send: (line) => child.stdin.write(`${line}\n`),
  };
}

const PAGE = `data:text/html,${encodeURIComponent(`<!doctype html>
<html><body style="margin:0">
<div id="list"></div>
<script>
  const list = document.getElementById('list');
  for (let i = 0; i < 400; i += 1) {
    const d = document.createElement('div');
    d.style.cssText = 'height:80px;border-bottom:1px solid #ccc;font:16px sans-serif';
    d.textContent = 'row ' + i;
    list.appendChild(d);
  }
  window.__setScroll = (y) => { window.scrollTo(0, y); return window.scrollY; };
</script></body></html>`)}`;

app.whenReady().then(async () => {
  const win = new BrowserWindow({
    x: 120,
    y: 120,
    width: 620,
    height: 460,
    show: true,
    focusable: true,
    webPreferences: { backgroundThrottling: false },
  });
  await win.loadURL(PAGE);
  await wait(600);
  win.focus();

  const helper = startHelper();
  // The helper's own ready line, so the first wheel cannot race the C# class.
  for (let i = 0; i < 60 && !helper.out().includes('READY'); i += 1) await wait(100);
  say('helper started:', helper.out().includes('READY'));

  const [wx, wy] = win.getPosition();
  const [ww, wh] = win.getSize();
  const cx = Math.round(wx + ww / 2);
  const cy = Math.round(wy + wh / 2);
  helper.send(`M ${cx} ${cy}`);
  await wait(200);

  const scrollY = async () => win.webContents.executeJavaScript('window.scrollY');
  const setScroll = async (y) => win.webContents.executeJavaScript(`window.__setScroll(${y})`);

  const trial = async (delta) => {
    await setScroll(2000);
    await wait(160);
    const before = await scrollY();
    helper.send(`S ${delta}`);
    await wait(320);
    const after = await scrollY();
    return { delta, before, after, moved: after - before };
  };

  try {
    const trials = [];
    for (const delta of [120, 240, -120, 60, 40, 24]) trials.push(await trial(delta));

    for (const t of trials) {
      say(
        `delta ${String(t.delta).padStart(4)}: page moved ${String(t.moved).padStart(5)} px ` +
          `(${t.moved === 0 ? 'NOTHING' : (t.moved / t.delta).toFixed(2) + ' px/unit'})`,
      );
    }

    const detent = trials.find((t) => t.delta === 120);
    const small = trials.filter((t) => t.delta > 0 && t.delta < 120);
    const up = trials.find((t) => t.delta === -120);

    const check = (name, ok, detail = '') => {
      say(`  ${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` (${detail})` : ''}`);
      return ok;
    };
    const all = [];
    all.push(check('a whole detent scrolls', detent.moved !== 0, `${detent.moved} px`));
    all.push(check('a negative delta scrolls the other way', up.moved > 0, `${up.moved} px`));
    for (const t of small) {
      all.push(
        check(
          `a sub-detent delta of ${t.delta} still scrolls`,
          t.moved !== 0,
          `${t.moved} px`,
        ),
      );
    }
    all.push(
      check(
        'a smaller delta scrolls less than a whole detent',
        small.every((t) => Math.abs(t.moved) < Math.abs(detent.moved)),
        small.map((t) => `${t.delta}:${t.moved}`).join(' '),
      ),
    );

    say(`\n${all.filter(Boolean).length} passed, ${all.filter((x) => !x).length} failed`);
    const err = helper.err().trim();
    if (err) say(`helper stderr: ${err.slice(0, 400)}`);
    writeFileSync(REPORT, JSON.stringify({ ok: all.every(Boolean), trials, lines: results }, null, 2));
    console.log(results.join('\n'));
  } finally {
    helper.send('Q');
    helper.child.kill();
    app.exit(0);
  }
});
