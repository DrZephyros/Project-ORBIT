import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cleanTranscript, isSilent, level, pcm16ToFloat32 } from '../dist/main/speech/audio.js';
import { SpeechEngine } from '../dist/main/speech/engine.js';

/** `seconds` of a 220 Hz tone as 16 kHz PCM16. */
const tone = (seconds, amplitude = 0.3) => {
  const out = Buffer.alloc(Math.round(16000 * seconds) * 2);
  for (let i = 0; i < out.length / 2; i += 1) {
    out.writeInt16LE(Math.round(Math.sin((i * 2 * Math.PI * 220) / 16000) * amplitude * 32767), i * 2);
  }
  return out;
};

function setup({ onStart = () => {} } = {}) {
  const log = [];
  const heard = [];
  let done;
  const result = new Promise((resolve) => (done = resolve));
  const engine = new SpeechEngine(
    { start: (id) => (log.push(['start', id]), onStart(engine, id)), stop: async (id) => void log.push(['stop', id]) },
    { transcribe: async (_id, audio) => (heard.push(audio.length), { text: 'hello' }) },
    1,
  );
  engine.onResult = done;
  return { engine, log, heard, result };
}

test('the laptop microphone is recorded and transcribed', async () => {
  const t = setup();
  t.engine.handle({ t: 'dictation.record', id: 1, source: 'laptop' });
  t.engine.audio(1, tone(1));
  t.engine.handle({ t: 'dictation.finish', id: 1 });
  t.engine.audio(1, tone(0.1)); // the tail still counts
  assert.deepEqual(await t.result, { id: 1, text: 'hello' });
  assert.deepEqual(t.heard, [17600]);
  assert.deepEqual(t.log, [['start', 1], ['stop', 1]]);
});

test('iPad chunks arrive as base64 and never open the laptop microphone', async () => {
  const t = setup();
  const levels = [];
  t.engine.onLevel = (v) => levels.push(v);
  t.engine.handle({ t: 'dictation.record', id: 2, source: 'tablet' });
  t.engine.handle({ t: 'dictation.chunk', id: 2, data: tone(0.5).toString('base64') });
  t.engine.handle({ t: 'dictation.finish', id: 2 });
  assert.equal((await t.result).text, 'hello');
  assert.deepEqual(t.log, []);
  assert.ok(levels[0] > 0.3);
});

test('a blocked microphone is reported, not swallowed', async () => {
  const t = setup({ onStart: (engine, id) => engine.microphoneError(id, 'blocked') });
  t.engine.handle({ t: 'dictation.record', id: 3, source: 'laptop' });
  t.engine.handle({ t: 'dictation.finish', id: 3 });
  assert.match((await t.result).error, /Microphone unavailable: blocked/);
});

test('cancel closes the microphone and transcribes nothing', async () => {
  const t = setup();
  t.engine.handle({ t: 'dictation.record', id: 4, source: 'laptop' });
  t.engine.handle({ t: 'dictation.cancel', id: 4 });
  t.engine.handle({ t: 'dictation.finish', id: 4 });
  assert.match((await t.result).error, /Nothing was recorded/);
  assert.deepEqual(t.heard, []);
});

test('a tap too short to hold a word gives no text', async () => {
  const t = setup();
  t.engine.handle({ t: 'dictation.record', id: 5, source: 'tablet' });
  t.engine.handle({ t: 'dictation.chunk', id: 5, data: tone(0.1).toString('base64') });
  t.engine.handle({ t: 'dictation.finish', id: 5 });
  assert.deepEqual(await t.result, { id: 5, text: '' });
});

test('silence is detected and non-speech tags are removed', () => {
  assert.equal(isSilent(new Float32Array(16000)), true);
  assert.equal(isSilent(pcm16ToFloat32(tone(1))), false);
  assert.equal(level(Buffer.alloc(320)), 0);
  assert.equal(cleanTranscript(' [BLANK_AUDIO] '), '');
  assert.equal(cleanTranscript('Hello (music) there *cough*'), 'Hello there');
  assert.equal(cleanTranscript('Call me (tomorrow)'), 'Call me (tomorrow)');
});
