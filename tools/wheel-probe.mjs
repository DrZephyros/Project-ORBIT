// Prove the wheel helper accepts sub-detent deltas and stays responsive.
//
// Reported: "I tried scrolling on instagram website, it wasn't smooth at all."
// Two changes came out of that and this test covers the half that can be checked
// without a page to scroll:
//
// 1. The wheel used to be sent as whole detents (`notches * 120`). It now takes
//    Windows units directly, so the service can send a fraction of a detent per
//    frame the way a trackpad does. If the C# refuses a sub-detent value, or the
//    `PostMessage` import is wrong, the helper prints `wheel failed` - or fails to
//    parse at all - and this test fails loudly instead of the scroll silently
//    doing nothing.
// 2. The message used to be sent with `SendMessageTimeout`, which blocks the
//    serial helper loop until the target window has processed it - Chrome's wheel
//    handling includes a scroll animation, so the cursor stuttered while scrolling
//    anywhere. It is now `PostMessage`: the burst below must not stall the helper,
//    which is checked by requiring the next command to be answered.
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

const scriptPath = path.join(root, 'packages/desktop/dist/main/.wheel-probe.ps1');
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
let out = '';
let err = '';
helper.stdout.on('data', (d) => (out += d.toString()));
helper.stderr.on('data', (d) => (err += d.toString()));

const waitFor = async (predicate, timeoutMs = 5000) => {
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

const ready = await waitFor((l) => l.includes('READY'));
check('the helper parses and starts', ready !== null, ready ?? err.slice(0, 200));

try {
  // The shape a slow hand sweep produces: one small delta per frame, thirty a
  // second. Nothing here is a whole detent.
  const started = Date.now();
  for (let i = 0; i < 30; i += 1) helper.stdin.write('S -24\n');
  const written = Date.now() - started;

  // A command that needs an answer: if the wheel burst had blocked the loop, this
  // is what would never come back.
  helper.stdin.write(`M 400 400\n`);
  helper.stdin.write(`G ${process.pid} 0 400 400\n`);
  const answered = await waitFor((l) => l.startsWith('W ') || l.includes('NOWINDOW'), 5000);

  check('a burst of sub-detent wheel deltas is accepted', !/wheel failed/i.test(err), err.trim().slice(0, 200));
  check('the helper answers immediately afterwards', answered !== null, answered ?? 'timed out');
  check('and the burst cost no real time', written < 250, `${written} ms to write 30 wheel commands`);
  check('the helper is still alive', helper.exitCode === null, String(helper.exitCode));
} finally {
  helper.stdin.write('Q\n');
  helper.kill();
}

const failed = results.filter(([, ok]) => !ok);
console.log(`\n${results.length - failed.length} passed, ${failed.length} failed`);
process.exit(failed.length === 0 ? 0 : 1);
