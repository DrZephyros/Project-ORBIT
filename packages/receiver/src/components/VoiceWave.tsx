import type { CSSProperties } from 'react';
import type { DictationStatus } from '@orbit/shared';

/**
 * The listening orb.
 *
 * A liquid-glass sphere that glows cyan, pink and purple and breathes with the
 * microphone level. It replaces the three sine-wave ribbons, which read as a
 * copy of the Siri waveform.
 *
 * The loudness is passed to CSS as `--energy` (0..1) so the glow, the scale and
 * the halo all move from one value without a re-render per frame: the number is
 * a plain style property, and every animation in `styles.css` is a transform or
 * an opacity change so the iPad keeps it at full frame rate.
 */
export function VoiceWave({ state, level }: { state: DictationStatus['state']; level: number }) {
  if (state !== 'listening' && state !== 'transcribing') return null;
  const listening = state === 'listening';
  // While transcribing there is no microphone level to follow, so the orb holds
  // a mid glow and spins faster - it is working, not hearing.
  const energy = listening ? Math.min(1, Math.max(0, level)) : 0.45;
  return (
    <div
      className={`voice-orb${listening ? '' : ' is-transcribing'}`}
      role="status"
      aria-label={listening ? 'Listening' : 'Transcribing'}
      style={{ '--energy': energy.toFixed(3) } as CSSProperties}
    >
      <span className="voice-orb-halo" aria-hidden="true" />
      <span className="voice-orb-ring" aria-hidden="true" />
      <span className="voice-orb-glass" aria-hidden="true" />
      <span className="voice-orb-sheen" aria-hidden="true" />
      <span className="voice-orb-label">{listening ? 'Listening…' : 'Transcribing…'}</span>
    </div>
  );
}
