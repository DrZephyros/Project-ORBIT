/** Pure audio helpers for dictation: 16 kHz mono PCM16 in, numbers out. */

export const SAMPLE_RATE = 16_000;
export const BYTES_PER_SECOND = SAMPLE_RATE * 2;
export const MAX_BYTES = BYTES_PER_SECOND * 95;
export const MIN_BYTES = BYTES_PER_SECOND / 4;

/** Loudest 30 ms window below this RMS is silence (about -46 dBFS). */
const SPEECH_RMS = 0.005;

export function pcm16ToFloat32(pcm: Uint8Array): Float32Array {
  const view = new DataView(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  const out = new Float32Array(Math.floor(pcm.byteLength / 2));
  for (let i = 0; i < out.length; i += 1) out[i] = view.getInt16(i * 2, true) / 32768;
  return out;
}

export function rms(samples: Float32Array, start = 0, end = samples.length): number {
  let sum = 0;
  for (let i = start; i < end; i += 1) sum += samples[i]! * samples[i]!;
  return end > start ? Math.sqrt(sum / (end - start)) : 0;
}

/** Whisper invents words for silence, so silence never reaches it. */
export function isSilent(samples: Float32Array): boolean {
  const window = Math.round(SAMPLE_RATE * 0.03);
  for (let at = 0; at < samples.length; at += window) {
    if (rms(samples, at, Math.min(samples.length, at + window)) >= SPEECH_RMS) return false;
  }
  return true;
}

/** Loudness of one chunk as 0..1, for the soundwave. */
export function level(pcm: Uint8Array): number {
  return Math.min(1, Math.sqrt(rms(pcm16ToFloat32(pcm))) * 1.8);
}

/** Drop Whisper's non-speech tags such as "[BLANK_AUDIO]" or "(music)". */
export function cleanTranscript(text: string): string {
  return text
    .replace(/\[[^\]]*\]|\([^)]*(?:music|audio|silence|noise|applause|laughs?|coughs?|sighs?)[^)]*\)|\*[^*]*\*/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}
