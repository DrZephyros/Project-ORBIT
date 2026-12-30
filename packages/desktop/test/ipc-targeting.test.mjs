// The preload passes a device id for every WebRTC signalling call. The main
// process once dropped it, so a window sent to one device was offered to both.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const source = readFileSync(new URL('../dist/main/ipc.js', import.meta.url), 'utf8');

test('offer, ice and streamStop forward the device id to the client', () => {
  assert.match(source, /client\.offer\(\{ kind: 'offer', sdp \}, panelId, deviceId\)/);
  assert.match(source, /client\.ice\(candidate, panelId, deviceId\)/);
  assert.match(source, /client\.streamStop\(panelId, deviceId\)/);
});
