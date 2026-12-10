// Prove the switcher helper can step *rows*, not just along one row.
//
// Reported: with five windows open the shell draws Alt+Tab as a grid - three on
// top, two below - and the left-hand pinch could only walk the first row:
//
//   "it works for the first row, I can scroll left and right, but it doesn't work
//    on the rows below it. I should be able to move up and down as well."
//
// `tools/switcher-probe.py` answers whether the shell honours the arrow keys at
// all (it does). This answers whether *our* helper sends them: the C# class is
// extracted from the built file exactly as the desktop uses it, and the four
// variants are compared by which window is actually activated afterwards.
//
// Run with plain node (the windows it opens close themselves after two minutes):
//
//   node tools/cycle-probe.mjs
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
const script = source.slice(bodyStart, end);

const scriptPath = path.join(root, 'packages/desktop/dist/main/.cycle-probe.ps1');
await writeFile(scriptPath, script, 'utf8');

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
  ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', scriptPath],
  { stdio: ['pipe', 'pipe', 'pipe'] },
);
let out = '';
let err = '';
helper.stdout.on('data', (d) => (out += d.toString()));
helper.stderr.on('data', (d) => (err += d.toString()));

const waitFor = async (predicate, timeoutMs = 6000) => {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const line = out.split(/\r?\n/).find(predicate);
    if (line) {
      out = out.slice(out.indexOf(line) + line.length);
      return line;
    }
    await new Promise((r) => setTimeout(r, 60));
  }
  return null;
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const ready = await waitFor((l) => l.includes('READY'));
check('the helper parses and starts', ready !== null, ready ?? err.slice(0, 300));

const try_ = async (name, fn) => {
  try {
    return await fn();
  } catch (error) {
    check(name, false, String(error).slice(0, 200));
    return null;
  }
};

/**
 * Open the switcher, apply a step (if any), commit, and report which window the
 * shell activated. The helper is the only thing touching the keyboard, so what
 * happens here is what happens under the gesture.
 */
const runSwitcher = async (step) => {
  helper.stdin.write('A\n');
  await sleep(300);
  if (step) {
    helper.stdin.write(`${step}\n`);
    await sleep(350);
  }
  helper.stdin.write('N\n');
  await sleep(800);
  return py('foreground');
};

try {
  if (await try_('the five windows open', async () => {
    py('spawn', '5');
    return true;
  })) {
    const baseline = await try_('the tab step runs', async () => {
      py('activate', 'OSPROBE5');
      const landed = await runSwitcher('J 1');
      if (landed === 'OSPROBE5' || !landed) throw new Error(`landed on ${landed}`);
      return landed;
    });
    check('a plain step moves the highlight off the front window', Boolean(baseline), baseline ?? '');

    const down = await try_('the down-arrow step runs', async () => {
      py('activate', 'OSPROBE5');
      const landed = await runSwitcher('J 1 1');
      if (!landed) throw new Error('no foreground window');
      return landed;
    });
    check('a row step lands on a different window than the tab step', down !== baseline, `${down} vs ${baseline}`);

    const up = await try_('the up-arrow step runs', async () => {
      py('activate', 'OSPROBE5');
      const landed = await runSwitcher('J -1 1');
      if (!landed) throw new Error('no foreground window');
      return landed;
    });
    check('and the backwards row step is different again', up !== down && up !== baseline, `${up} vs ${down}`);

    // A step belongs to an open switcher. Without one, an arrow must not move the
    // focused window's selection in whatever app the user is in.
    py('activate', 'OSPROBE5');
    await runSwitcher('J 1 1');
    py('activate', 'OSPROBE5');
    helper.stdin.write('J 1 1\n'); // no `A` before it
    await sleep(400);
    const stray = py('foreground');
    check('a row step with no switcher open does nothing', stray === 'OSPROBE5', stray);

    helper.stdin.write('M 400 400\nG ' + process.pid + ' 0 400 400\n');
    const answered = await waitFor((l) => l.startsWith('W ') || l.includes('NOWINDOW'));
    check('the helper is still responsive afterwards', answered !== null, answered ?? 'timed out');
  }
} finally {
  helper.stdin.write('Q\n');
  helper.kill();
}

const failed = results.filter(([, ok]) => !ok);
console.log(`\n${results.length - failed.length} passed, ${failed.length} failed`);
process.exit(failed.length === 0 ? 0 : 1);
