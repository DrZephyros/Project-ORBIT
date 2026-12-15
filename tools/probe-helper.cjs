// Drive the extracted helper script directly and report its answers. Used to
// check the line protocol (`Q` -> DOUBLECLICK, `U x y` -> TARGET, `OWN ...` ->
// window ownership) end to end without Electron. Nothing here moves the pointer
// or clicks.
const { spawn, spawnSync } = require('node:child_process');
const path = require('node:path');

/**
 * The pid of the top-level window under a point, asked of Windows directly.
 *
 * The helper's `OWN` answer is only useful if a positive answer is possible, and
 * a hard-coded pid would be a guess. This is the same query the helper makes;
 * it runs in its own process so the check never depends on the code under test.
 */
function pidAt(x, y) {
  const script = `
Add-Type -Language CSharp @"
using System;
using System.Runtime.InteropServices;
public static class W {
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X; public int Y; }
  [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
  [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr h, uint f);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  public static uint PidAt(int x, int y) {
    POINT p; p.X = x; p.Y = y;
    IntPtr c = WindowFromPoint(p);
    if (c == IntPtr.Zero) return 0;
    IntPtr r = GetAncestor(c, 2);
    uint pid; GetWindowThreadProcessId(r, out pid);
    return pid;
  }
}
"@
[W]::PidAt(${x}, ${y})
`;
  const out = spawnSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script], {
    encoding: 'utf8',
  });
  const pid = Number.parseInt((out.stdout || '').trim(), 10);
  return Number.isFinite(pid) ? pid : 0;
}

const script = path.join(process.env.TEMP || '.', 'orbit-helper.ps1');
const child = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', script], {
  stdio: ['pipe', 'pipe', 'pipe'],
});

let buffer = '';
const waiting = [];
const stderr = [];
child.stderr.on('data', (chunk) => stderr.push(chunk.toString()));

child.stdout.on('data', (chunk) => {
  buffer += chunk.toString();
  let newline;
  while ((newline = buffer.indexOf('\n')) >= 0) {
    const line = buffer.slice(0, newline).replace(/\r$/, '');
    buffer = buffer.slice(newline + 1);
    const waiter = waiting.shift();
    if (waiter) waiter(line);
  }
});

/** Send a command and wait for the next full line. */
function ask(command, timeoutMs = 5000) {
  return new Promise((resolve) => {
    let done = false;
    const waiter = (line) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      resolve(line);
    };
    const timer = setTimeout(() => {
      if (done) return;
      done = true;
      // Take this waiter back out of the queue: leaving it there would swallow
      // the *next* command's answer after a deliberate timeout.
      const at = waiting.indexOf(waiter);
      if (at >= 0) waiting.splice(at, 1);
      resolve('<timeout>');
    }, timeoutMs);
    waiting.push(waiter);
    child.stdin.write(`${command}\n`);
  });
}

(async () => {
  const ready = await ask('');
  console.log(`READY line: ${JSON.stringify(ready)}`);
  if (ready !== 'READY') {
    console.error(`FAIL: helper never reached READY\n${stderr.join('')}`);
    child.kill();
    process.exit(1);
  }

  const rules = await ask('DQ');
  console.log(`DQ -> ${rules}`);
  const parsed = /^DOUBLECLICK (\d+) (\d+)$/.exec(rules);
  if (!parsed) {
    console.error('FAIL: DQ did not answer with the double-click rules');
    child.kill();
    process.exit(1);
  }
  const [timeMs, slopPx] = [Number(parsed[1]), Number(parsed[2])];
  if (!(timeMs >= 100 && timeMs <= 5000)) {
    console.error(`FAIL: implausible double-click time ${timeMs}`);
    child.kill();
    process.exit(1);
  }
  console.log(`   parsed: ${timeMs} ms, ${slopPx} px slop`);

  for (const [x, y, what] of [
    [5, 5, 'taskbar corner'],
    [900, 500, 'middle of the screen'],
  ]) {
    const started = Date.now();
    const id = 7 + x;
    const answer = await ask(`U ${id} ${x} ${y}`);
    console.log(`U ${id} ${x} ${y} (${what}) -> ${answer}  [${Date.now() - started} ms]`);
    const ok = new RegExp(`^TARGET ${id} (NONE|\\d+ \\d+)$`).test(answer);
    if (!ok) {
      console.error(`FAIL: U did not answer with TARGET ${id} ...`);
      child.kill();
      process.exit(1);
    }
  }

  // One malformed line must not wedge the serial loop, and must not answer with
  // an id it cannot have known.
  const after = await ask('U nope', 1500);
  console.log(`U nope -> ${after}`);
  if (!/^<timeout>$/.test(after)) {
    console.error('FAIL: a malformed target query was answered');
    child.kill();
    process.exit(1);
  }
  // ...and the helper still answers properly afterwards.
  const recovered = await ask('U 99 5 5');
  console.log(`U 99 5 5 (after the bad line) -> ${recovered}`);
  if (!/^TARGET 99 /.test(recovered)) {
    console.error('FAIL: the helper stopped answering after a malformed line');
    child.kill();
    process.exit(1);
  }

  // Window ownership: the answer that lets an unfocused ORBIT claim a pinch on
  // its own top bar without moving a pinch aimed at whatever covers it. The
  // positive answer is proved against the real pid Windows reports at the same
  // point, the negative against a pid that cannot own anything.
  const owner = pidAt(5, 5);
  if (owner === 0) {
    console.error('FAIL: could not resolve the window owner at 5,5');
    child.kill();
    process.exit(1);
  }
  const yes = await ask(`OWN 41 ${owner} 5 5`);
  console.log(`OWN 41 ${owner} 5 5 (real owner) -> ${yes}`);
  if (yes !== 'OWN 41 YES') {
    console.error('FAIL: a pid that owns the point was not reported as the owner');
    child.kill();
    process.exit(1);
  }
  const no = await ask('OWN 42 999999 5 5');
  console.log(`OWN 42 999999 5 5 (bogus pid) -> ${no}`);
  if (no !== 'OWN 42 NO') {
    console.error('FAIL: a pid that owns nothing was reported as the owner');
    child.kill();
    process.exit(1);
  }
  // A malformed ownership query must be answered with silence, not a guess...
  const badOwn = await ask('OWN 43 nope 5 5', 1500);
  console.log(`OWN 43 nope 5 5 -> ${badOwn}`);
  if (badOwn !== '<timeout>') {
    console.error('FAIL: a malformed ownership query was answered');
    child.kill();
    process.exit(1);
  }
  // ...and the serial loop still answers the next real one.
  const afterBadOwn = await ask(`OWN 44 ${owner} 5 5`);
  console.log(`OWN 44 ${owner} 5 5 (after the bad line) -> ${afterBadOwn}`);
  if (afterBadOwn !== 'OWN 44 YES') {
    console.error('FAIL: the helper stopped answering ownership queries');
    child.kill();
    process.exit(1);
  }

  child.stdin.end();
  await new Promise((resolve) => child.on('exit', resolve));
  if (stderr.length) {
    console.log(`stderr:\n${stderr.join('')}`);
  } else {
    console.log('stderr: clean');
  }
  console.log('PASS');
})().catch((error) => {
  console.error(error);
  child.kill();
  process.exit(1);
});
