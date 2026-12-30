import { useCallback, useRef, useState } from 'react';
import type { ClientMessage, DictationStatus } from '@orbit/shared';
import { record, type Recording } from './talk.js';

/**
 * The iPad's walkie-talkie. `begin` and `end` may come from the talk button or
 * from the cup gesture; the audio goes to the laptop, which types the words.
 */
export function useTalk(send: (msg: ClientMessage) => boolean, panelId: () => string | null) {
  const [status, setStatus] = useState<DictationStatus>({ state: 'idle' });
  const job = useRef<{ recording: Promise<Recording | null> } | null>(null);
  // Messages of one recording must not overtake the previous one's `stop`.
  const previous = useRef<Promise<unknown>>(Promise.resolve());
  const clear = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [level, setLevel] = useState(0);

  const show = useCallback((next: DictationStatus) => {
    if (clear.current) clearTimeout(clear.current);
    setStatus(next);
    if (next.state === 'typed' || next.state === 'copied' || next.state === 'error') {
      clear.current = setTimeout(() => setStatus({ state: 'idle' }), 5000);
    }
  }, []);

  const begin = useCallback(() => {
    if (job.current) return;
    setLevel(0);
    show({ state: 'listening' });
    const recording = previous.current.then(() => {
      const target = panelId();
      send({ t: 'receiver.dictation', phase: 'start', ...(target ? { panelId: target } : {}), at: Date.now() });
      return record((data) => {
        setLevel(loudness(data));
        send({ t: 'receiver.dictation', phase: 'chunk', data, at: Date.now() });
      }).catch((err: unknown) => {
        send({ t: 'receiver.dictation', phase: 'cancel', at: Date.now() });
        show({ state: 'error', message: err instanceof Error ? err.message : 'Microphone blocked.' });
        return null;
      });
    });
    job.current = { recording };
  }, [panelId, send, show]);

  const end = useCallback(() => {
    const current = job.current;
    if (!current) return;
    job.current = null;
    previous.current = current.recording.then(async (recording) => {
      if (!recording) return;
      await recording.stop();
      send({ t: 'receiver.dictation', phase: 'stop', at: Date.now() });
    });
  }, [send]);

  return { status, level, begin, end, report: show };
}

/** Loudness 0..1 of one base64 PCM16 chunk, for the soundwave. */
function loudness(data: string): number {
  const bytes = atob(data);
  let sum = 0;
  for (let i = 0; i + 1 < bytes.length; i += 2) {
    const value = (((bytes.charCodeAt(i) | (bytes.charCodeAt(i + 1) << 8)) << 16) >> 16) / 32768;
    sum += value * value;
  }
  return bytes.length < 2 ? 0 : Math.min(1, Math.sqrt(Math.sqrt(sum / (bytes.length / 2))) * 1.8);
}
