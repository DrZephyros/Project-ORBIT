/**
 * Minimal stand-in for Electron in Node-run tests.
 *
 * The pure desktop tests import the built main bundle, and `log.ts` imports
 * `{ app } from 'electron'`. Under plain Node the installed `electron` package
 * exports the path to its binary, not the runtime API, so that import throws
 * before any test runs. Only the surface the main bundle touches during these
 * tests is provided; nothing here talks to a real window or app lifecycle.
 */
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const userData = mkdtempSync(join(tmpdir(), 'orbit-test-'));

export const app = {
  getPath: () => userData,
  getVersion: () => '0.0.0-test',
  getName: () => 'orbit-test',
  on: () => {},
  whenReady: async () => {},
};

export default { app };

// Surface used when a test drives `registerIpc` itself.
export const clipboard = { text: '', writeText(value) { this.text = value; }, readText() { return this.text; } };
export const ipcMain = { handle: () => {}, on: () => {} };
export const shell = { openExternal: async () => {}, openPath: async () => '' };
export const session = { defaultSession: { setDisplayMediaRequestHandler: () => {} } };
const primary = { id: 1, bounds: { x: 0, y: 0, width: 1536, height: 864 }, workArea: { x: 0, y: 0, width: 1536, height: 824 }, scaleFactor: 1.25 };
const external = { id: 2, bounds: { x: 1536, y: 0, width: 1920, height: 1080 }, workArea: { x: 1536, y: 0, width: 1920, height: 1040 }, scaleFactor: 1 };
export const screen = {
  cursor: { x: 768, y: 432 },
  getCursorScreenPoint() { return { ...this.cursor }; },
  getPrimaryDisplay: () => primary,
  getAllDisplays: () => [primary, external],
  getDisplayNearestPoint: () => primary,
  getDisplayMatching: () => primary,
  dipToScreenPoint: (p) => p,
  screenToDipPoint: (p) => p,
  on: () => {},
};
const anything = () => new Proxy(function () {}, { get: (_t, key) => (key === 'then' ? undefined : anything()), apply: () => anything() });
export class BrowserWindow {
  constructor() { return anything(); }
  static getAllWindows() { return []; }
}
