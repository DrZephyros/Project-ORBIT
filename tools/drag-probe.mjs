// Does a grabbed window actually follow a sequence of P moves?
//
// The drag path is: hand frame -> ipc.ts maps it to screen pixels -> helper
// `P x y` -> SetWindowPos. ipc.ts's maths is covered by review, but the helper
// half (DIP coordinates, the handle staying valid across moves, the window
// really moving by the delta asked for) is not, and "dragging windows around
// not working good enough" is exactly a failure of that half.
//
// The probe opens its own Tk window with tools/probe_windows.py, grabs it by
// pointing at it, moves it, and reads the bounds back. Nothing of the user's is
// touched. Run with plain node:
//
//   node tools/drag-probe.mjs
import { spawn, execFileSync } from 'node:child_process';
import { readFile, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const dist = path.join(root, 'packages/desktop/dist/main/system-pointer.js');
const source = await readFile(dist, 'utf8');

const match = /String\.raw\s*`/.exec(source);
if (!match) throw new Error('helper source not found in ' + dist);
const bodyStart = match.index + match[0].length;
const end = source.indexOf('`', bodyStart);
if (end < 0) throw new Error('unterminated helper source in ' + dist);
await writeFile(
  path.join(root, 'packages/desktop/dist/main/.drag-probe.ps1'),
  source.slice(bodyStart, end),
  'utf8',
);

const results = [];
const check = (name, ok, detail = '') => {
  results.push([name, ok, detail]);
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${detail ? `  (${detail})` : ''}`);
};

const py = (...args) =>
  execFileSync('py', ['-3', path.join(root, 'tools/probe_windows.py'), ...args], {
    encoding: 'utf8',
  }).trim();

const helper = spawn(
  'powershell.exe',
  [
    '-NoProfile',
    '-ExecutionPolicy',
    'Bypass',
    '-File',
    path.join(root, 'packages/desktop/dist/main/.drag-probe.ps1'),
  ],
  { stdio: ['pipe', 'pipe', 'pipe'] },
);
let out = '';
helper.stdout.on('data', (d) => (out += d.toString()));

const waitFor = async (predicate, timeoutMs = 5000) => {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const line = out.split(/\r?\n/).find(predicate);
    if (line) {
      out = out.slice(out.indexOf(line) + line.length);
      return line;
    }
    await new Promise((r) => setTimeout(r, 15));
  }
  return null;
};

const bounds = async (hwnd) => {
  helper.stdin.write(`B ${hwnd}\n`);
  const line = await waitFor((l) => l.startsWith('BOUNDS'));
  if (!line) return null;
  const [, , l, t, r, b] = line.split(' ').map(Number);
  return { left: l, top: t, right: r, bottom: b };
};

const settle = (ms = 120) => new Promise((r) => setTimeout(r, ms));

let hwnd = 0;
try {
  py('spawn', '1');
  py('activate', 'OSPROBE1');
  hwnd = Number(py('hwnd', 'OSPROBE1'));
  const ready = await waitFor((l) => l.includes('READY'));
  check('helper started', ready !== null);

  // Grab by pointing at the window, exactly as the app does with the hand.
  helper.stdin.write(`G ${process.pid} 0 200 150\n`);
  const grabbed = await waitFor((l) => l.startsWith('W '));
  const grabbedHwnd = grabbed ? Number(grabbed.split(' ')[1]) : 0;
  check(
    'the point over the probe window grabs that window',
    grabbedHwnd === hwnd,
    `asked ${hwnd}, got ${grabbedHwnd}`,
  );

  const start = await bounds(hwnd);
  check('bounds are reported before the move', start !== null, JSON.stringify(start));

  // The ipc layer asks for absolute positions, one per pointer frame. Move in
  // three steps and check the window lands where each step asked.
  const steps = [
    { x: start.left + 80, y: start.top + 40 },
    { x: start.left + 160, y: start.top + 90 },
    { x: start.left + 240, y: start.top + 140 },
  ];
  let last = start;
  let followed = true;
  for (const step of steps) {
    helper.stdin.write(`P ${step.x} ${step.y}\n`);
    await settle();
    last = await bounds(hwnd);
    if (!last || last.left !== step.x || last.top !== step.y) {
      followed = false;
      break;
    }
  }
  check(
    'the window follows each move exactly',
    followed,
    last ? `at ${last.left},${last.top}` : 'no reply',
  );

  // A window that has been minimised or closed frees its handle. The helper must
  // survive that and keep answering, or the pipe it writes to dies with it.
  py('close', 'OSPROBE1');
  await settle(200);
  helper.stdin.write(`P ${start.left + 300} ${start.top + 40}\n`);
  await settle();
  helper.stdin.write('B 0\n');
  const alive = await waitFor((l) => l.startsWith('BOUNDS'));
  check('the helper survives its target disappearing', alive !== null, alive ?? 'no reply');
  hwnd = 0;
} finally {
  try {
    if (hwnd) py('close', 'OSPROBE1');
  } catch {
    /* already gone */
  }
  helper.stdin.write('Q\n');
  helper.kill();
}

const failed = results.filter(([, ok]) => !ok);
console.log(`\n${results.length - failed.length} passed, ${failed.length} failed`);
process.exit(failed.length === 0 ? 0 : 1);
