// Pull the PowerShell helper out of the compiled main bundle so its syntax and
// its answers can be checked without starting Electron.
const fs = require('node:fs');
const path = require('node:path');

const bundle = path.join(__dirname, '..', 'packages', 'desktop', 'dist', 'main', 'system-pointer.js');
const source = fs.readFileSync(bundle, 'utf8');
const marker = 'POINTER_AGENT_SOURCE = String.raw';
const start = source.indexOf(marker);
if (start < 0) {
  console.error('POINTER_AGENT_SOURCE not found in', bundle);
  process.exit(1);
}
const text = source.slice(start + marker.length).replace(/^\s*/, '');
if (text[0] !== '`') {
  console.error('the helper is no longer a template literal');
  process.exit(1);
}
const end = text.indexOf('`', 1);
if (end < 0) {
  console.error('unterminated helper literal');
  process.exit(1);
}
let out = text.slice(1, end);
// A stray backtick or `${` inside the helper ends the TypeScript template early.
// `tsc` catches it, but it points at the template rather than at the offending
// line, so say it plainly here too.
const forbidden = out.split('\n').find((line) => line.includes('`') || line.includes('${'));
if (forbidden) {
  console.error(`the helper contains a backtick or \${}: ${forbidden.trim()}`);
  process.exit(1);
}
// String.raw keeps backslashes, but a template literal still needs `${` escaped.
out = out.replace(/\$\{/g, '${');
const target = process.argv[2] || path.join(process.env.TEMP || '.', 'orbit-helper.ps1');
fs.writeFileSync(target, out, 'utf8');
console.log(`wrote ${out.length} chars to ${target}`);
