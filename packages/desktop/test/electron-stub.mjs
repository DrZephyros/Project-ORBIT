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
