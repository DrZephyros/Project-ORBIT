/**
 * Hold-to-talk: the cup-at-mouth detector and the microphone recorder.
 */

interface Point {
  x: number;
  y: number;
}

export interface Mouth extends Point {
  /** Face width in the same normalised units. */
  faceWidth: number;
}

/** A curled hand right at the mouth, like holding a walkie-talkie. */
export function isCupAtMouth(hand: Point[], mouth: Mouth | null, curl: number): boolean {
  if (!mouth || hand.length < 21 || curl < 0.3 || mouth.faceWidth <= 0) return false;
  // Knuckles and middle joints: the part of a cupped hand nearest the lips.
  const nearest = Math.min(
    ...[2, 3, 5, 6, 9, 10].map((i) => Math.hypot(hand[i]!.x - mouth.x, hand[i]!.y - mouth.y)),
  );
  const palm = Math.hypot(hand[5]!.x - hand[17]!.x, hand[5]!.y - hand[17]!.y);
  // A small, distant hand that merely overlaps the face is not at the mouth.
  return nearest <= mouth.faceWidth * 0.55 && palm >= mouth.faceWidth * 0.2;
}

export const TALK_ENTER_MS = 300;
export const TALK_EXIT_MS = 400;

/** Turns noisy per-frame readings into one press and one release. */
export class HoldGate {
  holding = false;
  private since: number | null = null;

  constructor(private readonly onChange: (holding: boolean) => void) {}

  update(present: boolean, now: number): void {
    if (present === this.holding) {
      this.since = null;
      return;
    }
    this.since ??= now;
    if (now - this.since >= (present ? TALK_ENTER_MS : TALK_EXIT_MS)) this.set(present);
  }

  end(): void {
    this.since = null;
    if (this.holding) this.set(false);
  }

  private set(holding: boolean): void {
    this.holding = holding;
    this.since = null;
    this.onChange(holding);
  }
}

export const TARGET_RATE = 16_000;

/** Average down to 16 kHz PCM16. */
export function downsample(input: Float32Array, fromRate: number): Int16Array {
  const ratio = Math.max(1, fromRate / TARGET_RATE);
  const out = new Int16Array(Math.floor(input.length / ratio));
  for (let i = 0; i < out.length; i += 1) {
    const start = Math.floor(i * ratio);
    const end = Math.max(start + 1, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j += 1) sum += input[j] ?? 0;
    out[i] = Math.round(Math.max(-1, Math.min(1, sum / (end - start))) * 32767);
  }
  return out;
}

function base64(samples: Int16Array): string {
  const bytes = new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]!);
  return btoa(binary);
}

let context: AudioContext | null = null;

/** Safari only lets audio start from a tap, so call this from the first one. */
export function unlockAudio(): void {
  if (typeof AudioContext === 'undefined') return;
  context ??= new AudioContext();
  if (context.state === 'suspended') void context.resume().catch(() => undefined);
}

export interface Recording {
  /** Flush the last words and release the microphone. */
  stop: () => Promise<void>;
}

export async function record(onChunk: (data: string) => void): Promise<Recording> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error('The microphone needs the https:// address.');
  }
  unlockAudio();
  const stream = await navigator.mediaDevices.getUserMedia({
    // Whisper copes with noise better than with a voice reshaped by filters.
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: true },
  });
  const audio = context!;
  // Without a prior tap Safari leaves `resume` pending for ever: do not hang.
  await Promise.race([audio.resume().catch(() => undefined), new Promise((r) => setTimeout(r, 500))]);
  if (audio.state !== 'running') {
    stream.getTracks().forEach((track) => track.stop());
    throw new Error('Tap the screen once, then hold to talk again.');
  }
  const source = audio.createMediaStreamSource(stream);
  // Deprecated but supported by every iPad Safari, with no worklet file to serve.
  const processor = audio.createScriptProcessor(4096, 1, 1);
  let buffered: number[] = [];
  const flush = (): void => {
    if (buffered.length === 0) return;
    onChunk(base64(Int16Array.from(buffered)));
    buffered = [];
  };
  processor.onaudioprocess = (event) => {
    for (const s of downsample(event.inputBuffer.getChannelData(0), audio.sampleRate)) buffered.push(s);
    if (buffered.length >= TARGET_RATE / 2) flush();
  };
  source.connect(processor);
  processor.connect(audio.destination);
  return {
    stop: async () => {
      await new Promise((resolve) => setTimeout(resolve, 300));
      processor.onaudioprocess = null;
      flush();
      source.disconnect();
      processor.disconnect();
      stream.getTracks().forEach((track) => track.stop());
    },
  };
}
