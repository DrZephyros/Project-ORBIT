import type { DictationStatus } from '@orbit/shared';

const LAYERS = [
  { color: '#00d1ff', period: 1.1, scale: 1 },
  { color: '#ff3dac', period: 1.6, scale: 0.8 },
  { color: '#7a5cff', period: 0.9, scale: 0.65 },
];

/** The soundwave shown while dictating. `level` is the microphone loudness, 0..1. */
export function VoiceWave({ state, level }: { state: DictationStatus['state']; level: number }) {
  if (state !== 'listening' && state !== 'transcribing') return null;
  const height = state === 'listening' ? 0.3 + level * 0.7 : 0.25;
  return (
    <div className="voice-wave" role="status" aria-label={state === 'listening' ? 'Listening' : 'Transcribing'}>
      <svg viewBox="0 0 200 60" preserveAspectRatio="none" aria-hidden="true">
        {LAYERS.map((layer) => (
          <g key={layer.color} style={{ transform: `scaleY(${height * layer.scale})` }}>
            {/* Two periods wide, so sliding by one loops seamlessly. */}
            <path
              fill={layer.color}
              d="M0 30 Q25 0 50 30 T100 30 T150 30 T200 30 T250 30 T300 30 Q275 60 250 30 T200 30 T150 30 T100 30 T50 30 T0 30Z"
              style={{ animationDuration: `${layer.period}s` }}
            />
          </g>
        ))}
      </svg>
      <span>{state === 'listening' ? 'Listening…' : 'Transcribing…'}</span>
    </div>
  );
}
