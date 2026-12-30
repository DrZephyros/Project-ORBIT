// Turning "Enable tracking" off and on again must bring the service back.
import assert from 'node:assert/strict';
import test from 'node:test';
import { GestureBridge } from '../dist/main/gestures.js';

function bridge() {
  const b = new GestureBridge('/nonexistent', '/nonexistent');
  let spawns = 0;
  b['serviceDir'] = () => '/nonexistent';
  b['findPython'] = async () => 'python';
  b['spawnWhenPortFree'] = () => { spawns += 1; };
  return { b, spawns: () => spawns };
}

test('start works again after stop', async () => {
  const { b, spawns } = bridge();
  await b.start();
  b.stop();
  const result = await b.start();
  assert.equal(result.ok, true, result.message);
  assert.equal(spawns(), 2);
  assert.equal(b.state, 'starting');
  b.stop();
});

test('a stop while the interpreter is being probed still wins', async () => {
  const { b, spawns } = bridge();
  const pending = b.start();
  b.stop();
  assert.equal((await pending).ok, false);
  assert.equal(spawns(), 0);
});
