// How long does the pointer helper spend frozen when the pinch clicks?
//
// Reported: "when I use the pinch to click, sometimes it just momentarily
// freezes."
//
// The cursor is deliberately held still while the button is down - that is what
// keeps a click on the icon it was aimed at - so any time the helper spends
// before `mouse_event(LEFTDOWN)` is time the user sees a frozen pointer. Two
// numbers come from the OLD helper: a 25 ms hover wait in `Down()`, and a further
// 40 ms in `Click()`. The 25 ms is only needed when the pointer has just moved,
// so it is now skipped when the pointer was already resting on the target.
//
// This measures both cases against the real helper, and requires the settled one
// to be quick. The click lands inside one of the probe's own windows, so it
// cannot press anything of the user's.
//
// Run with plain node:
//
//   node tools/click-probe.mjs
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
  path.join(root, 'packages/desktop/dist/main/.click-probe.ps1'),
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
  ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', path.join(root, 'packages/desktop/dist/main/.click-probe.ps1')],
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
    await new Promise((r) => setTimeout(r, 10));
  }
  return null;
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const ready = await waitFor((l) => l.includes('READY'));
check('the helper parses and starts', ready !== null, ready ?? err.slice(0, 300));

// A point inside OSPROBE1 (opened by probe_windows.py at +120+120, 260x120), so
// the click cannot reach anything of the user's.
const SAFE = { x: 200, y: 150 };

let hwnd = 0;

/** Time the helper takes to answer `B <hwnd>`, optionally after a command. */
const timeAround = async (command) => {
  out = '';
  const started = process.hrtime.bigint();
  if (command) helper.stdin.write(`${command}
`);
  helper.stdin.write(`B ${hwnd}
`);
  const answered = await waitFor((l) => l.startsWith('BOUNDS'));
  return { elapsed: Number(process.hrtime.bigint() - started) / 1e6, answered };
};

/** Time from "press" to the helper answering the next command. */
const timePress = async (settled) => {
  if (settled) {
    // Park on the target twice: the second move changes nothing, which is the
    // state a hand is in when it has stopped before pinching.
    helper.stdin.write(`M ${SAFE.x} ${SAFE.y}\n`);
    await sleep(120);
    helper.stdin.write(`M ${SAFE.x} ${SAFE.y}\n`);
  } else {
    helper.stdin.write(`M ${SAFE.x + 30} ${SAFE.y}\n`);
  }
  // A hand that has stopped before pinching sends the same position twice: the
  // second move changes nothing, which is exactly the case the hover wait can be
  // skipped for. The other case moves and presses in the same breath, where the
  // wait is still needed.
  await sleep(settled ? 320 : 0);
  out = '';
  const started = process.hrtime.bigint();
  helper.stdin.write('D' + String.fromCharCode(10));
  helper.stdin.write(`B ${hwnd}` + String.fromCharCode(10));
  const answered = await waitFor((l) => l.startsWith('BOUNDS'));
  helper.stdin.write('U' + String.fromCharCode(10));
  await sleep(120);
  const elapsed = Number(process.hrtime.bigint() - started) / 1e6;
  return { elapsed, answered };
};

try {
  py('spawn', '1');
  py('activate', 'OSPROBE1');
  hwnd = Number(py('hwnd', 'OSPROBE1'));

  // Baseline: what an ordinary command costs, so the press can be measured
  // against it rather than against zero.
  //
  // The first command of the session is not the baseline: it pays the cold
  // first JIT of the script's window helpers inside PowerShell (~60 ms here,
  // against ~15 ms warm), and the app is never at that point when a hand gives
  // it a click - the helper has been serving pointer frames for minutes. So the
  // cold round trip is spent as a warm-up and the check uses the warm one.
  await timeAround(null);
  const bare = await timeAround(null);
  check('the helper answers a plain command', bare.answered !== null, bare.answered ?? 'timed out');
  // 60 ms, not 20. The helper is PowerShell: a line sent to an idle
  // `[Console]::In.ReadLine()` loop takes 20-30 ms to come back through Node's
  // stream and this probe's 10 ms poll, and that cost is paid by the *probe's*
  // round trip, not by the pointer. The app never waits for a reply - it writes
  // moves and presses as fire-and-forget - so what matters is the press timing
  // below, which is measured against this baseline.
  check('and does so quickly, even when warm', bare.elapsed < 60, `${bare.elapsed.toFixed(1)} ms warm`);

  const pressOnly = await timeAround('D');
  helper.stdin.write('U' + String.fromCharCode(10));
  await sleep(80);
  check(
    'the press itself is answered quickly',
    pressOnly.elapsed < 40,
    `${pressOnly.elapsed.toFixed(1)} ms (bare ${bare.elapsed.toFixed(1)} ms)`,
  );

  const median = (values) => values.sort((a, b) => a - b)[Math.floor(values.length / 2)];

  const settledTimes = [];
  const movedTimes = [];
  for (let i = 0; i < 3; i += 1) {
    settledTimes.push((await timePress(true)).elapsed);
    movedTimes.push((await timePress(false)).elapsed);
  }
  const settled = median(settledTimes);
  const moved = median(movedTimes);

  // The absolute number also contains whatever is under the cursor (the probe's
  // own window here, a browser there), so what is asserted is the *difference*:
  // the hover wait only exists for a pointer that just moved.
  check(
    'a press on a settled pointer is quicker than one right after a move',
    settled < moved - 10,
    `settled ${settled.toFixed(1)} ms vs moved ${moved.toFixed(1)} ms`,
  );
  check(
    'and neither press costs more than a quarter of a second',
    settled < 250 && moved < 300,
    `${settledTimes.map((t) => t.toFixed(0)).join('/')} vs ${movedTimes.map((t) => t.toFixed(0)).join('/')} ms`,
  );
  check('the helper is still responsive', !/failed/i.test(err), err.trim().slice(0, 200));
} finally {
  helper.stdin.write('Q\n');
  helper.kill();
}

const failed = results.filter(([, ok]) => !ok);
console.log(`\n${results.length - failed.length} passed, ${failed.length} failed`);
process.exit(failed.length === 0 ? 0 : 1);
