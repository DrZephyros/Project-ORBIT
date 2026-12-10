// Prove the grab picks the window the hand is *pointing at*, not the focused one.
//
// Reported: "window grabbing is very buggy ... especially when multiple windows
// are open." The helper used to return GetForegroundWindow(), falling back to the
// topmost foreign window, so with several windows open the fist always picked the
// same arbitrary one - the focus does not move while the user points.
//
// So the test needs no fixture windows: it asks for a grab at several screen
// points and requires that the answers are **not all the same window**. The old
// implementation could only ever answer one window here. It also checks that a
// point over nothing at all (the desktop) still falls back instead of failing.
//
// Prints PASS/FAIL lines and exits non-zero on failure. Run it with plain node.
import { spawn } from 'node:child_process';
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
const script = source.slice(bodyStart, end);

const scriptPath = path.join(root, 'packages/desktop/dist/main/.grab-probe.ps1');
await writeFile(scriptPath, script, 'utf8');

const results = [];
const check = (name, ok, detail = '') => {
  results.push([name, ok, detail]);
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${detail ? `  (${detail})` : ''}`);
};

const helper = spawn(
  'powershell.exe',
  ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', scriptPath],
  { stdio: ['pipe', 'pipe', 'pipe'] },
);
let buffer = '';
helper.stdout.on('data', (d) => (buffer += d.toString()));

const waitFor = async (predicate, timeoutMs = 5000) => {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const line = buffer.split(/\r?\n/).find(predicate);
    if (line) {
      buffer = buffer.slice(buffer.indexOf(line) + line.length);
      return line;
    }
    await new Promise((r) => setTimeout(r, 60));
  }
  return null;
};

const ready = await waitFor((l) => l.includes('READY'));
check('helper started', ready !== null);

/** Ask for a grab aimed at a screen point; returns the hwnd, or null for none. */
const grabAt = async (x, y) => {
  helper.stdin.write(`G ${process.pid} 0 ${x} ${y}\n`);
  const line = await waitFor((l) => l.startsWith('W ') || l.includes('NOWINDOW'));
  if (!line || line.includes('NOWINDOW')) return null;
  return Number(line.split(' ')[1]);
};

try {
  // A grid across the screen. Several windows are open on this desktop, so at
  // least two points must land on different ones.
  const points = [
    [200, 160], [700, 160], [1200, 160],
    [200, 500], [700, 500], [1200, 500],
  ];
  const picked = [];
  for (const [x, y] of points) picked.push(await grabAt(x, y));

  const found = new Set(picked.filter((h) => typeof h === 'number' && h > 0));
  // Precondition, not just a result: this needs two windows side by side. With one
  // maximised window over the whole grid every point legitimately answers the same
  // hwnd, which proves nothing either way - so say so instead of pretending it is a
  // grab failure.
  const twoVisible = found.size >= 2;
  check(
    'different points pick different windows',
    twoVisible,
    twoVisible
      ? `${found.size} distinct window(s) from ${picked.length} points: ${[...found].join(', ')}`
      : `${found.size} distinct window from ${picked.length} points (${[...found].join(', ')}) - ` +
        'if one window covers the screen this probe cannot tell; put two windows side by side and rerun',
  );

  // The fallback: a point over the desktop has no candidate window, so the grab must
  // still answer with the focused window rather than giving up.
  const corner = await grabAt(2, 862);
  check('a point over nothing falls back instead of failing', corner !== null, String(corner));
} finally {
  helper.stdin.write('Q\n');
  helper.kill();
}

const failed = results.filter(([, ok]) => !ok);
console.log(`\n${results.length - failed.length} passed, ${failed.length} failed`);
process.exit(failed.length === 0 ? 0 : 1);
