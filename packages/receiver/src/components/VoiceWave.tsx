import { useEffect, useRef } from 'react';
import type { DictationStatus } from '@orbit/shared';
import { createEclipse, type Eclipse } from '../lib/eclipse.js';

/** The second device's dictation animation. Same renderer as the laptop's. */
export function VoiceWave({ state, level }: { state: DictationStatus['state']; level: number }) {
  const visible = state === 'listening' || state === 'transcribing';
  const canvas = useRef<HTMLCanvasElement>(null);
  const eclipse = useRef<Eclipse | null>(null);

  useEffect(() => {
    if (!visible || !canvas.current) return;
    const instance = createEclipse(canvas.current);
    eclipse.current = instance;
    instance.start();
    return () => {
      instance.stop();
      eclipse.current = null;
    };
  }, [visible]);

  useEffect(() => {
    eclipse.current?.mode(state === 'listening' ? 'listening' : 'thinking');
    eclipse.current?.level(level);
  }, [state, level]);

  if (!visible) return null;
  const listening = state === 'listening';
  return (
    <div className="voice-eclipse" role="status" aria-label={listening ? 'Listening' : 'Transcribing'}>
      <canvas ref={canvas} aria-hidden="true" />
      <span>{listening ? 'Listening' : 'Writing'}</span>
    </div>
  );
}
