/**
 * Install the Electron stub before the test runner loads any test file.
 *
 * `node --import ./test/register-electron-stub.mjs --test test/`
 */
import { register } from 'node:module';

register('./electron-stub-loader.mjs', import.meta.url);
