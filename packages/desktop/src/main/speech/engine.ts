/**
 * Records and transcribes for the `Dictation` controller.
 *
 * The laptop microphone is captured by the voice overlay window; the iPad streams
 * its own. No Electron imports: the recorder and the transcriber are injected.
 */
import { level, MAX_BYTES, MIN_BYTES, pcm16ToFloat32 } from './audio.js';

export interface Recorder {
  /** Start the laptop microphone. Audio and errors come back via the engine. */
  start(id: number): void;
  /** Stop it, resolving once the last audio has been delivered. */
  stop(id: number): Promise<void>;
}

export interface Transcriber {
  transcribe(id: number, audio: Float32Array): Promise<{ text: string; error?: string }>;
}

export interface SpeechResult {
  id: number;
  text: string;
  error?: string;
}

interface Recording {
  source: string;
  chunks: Uint8Array[];
  bytes: number;
  error?: string;
}

/** Keep listening this long after the release, so the last word is not clipped. */
export const TAIL_MS = 250;

export class SpeechEngine {
  private recordings = new Map<number, Recording>();
  private finishing = new Map<number, Recording>();
  onResult: (result: SpeechResult) => void = () => {};
  /** Loudness 0..1 of iPad audio, for the soundwave. */
  onLevel: (value: number) => void = () => {};

  constructor(
    private readonly recorder: Recorder,
    private readonly transcriber: Transcriber,
    private readonly tailMs = TAIL_MS,
  ) {}

  /** A `dictation.*` command from the controller. */
  handle(message: Record<string, unknown>): boolean {
    const id = Number(message['id']);
    if (!Number.isInteger(id)) return false;
    if (message['t'] === 'dictation.record') {
      const source = String(message['source'] ?? 'laptop');
      this.recordings.set(id, { source, chunks: [], bytes: 0 });
      if (source === 'laptop') this.recorder.start(id);
    } else if (message['t'] === 'dictation.chunk') {
      const data = Buffer.from(String(message['data'] ?? ''), 'base64');
      this.audio(id, data);
      this.onLevel(level(data));
    } else if (message['t'] === 'dictation.cancel') {
      if (this.recordings.get(id)?.source === 'laptop') void this.recorder.stop(id);
      this.recordings.delete(id);
    } else if (message['t'] === 'dictation.finish') {
      void this.finish(id);
    } else {
      return false;
    }
    return true;
  }

  audio(id: number, chunk: Uint8Array): void {
    const recording = this.recordings.get(id) ?? this.finishing.get(id);
    if (!recording || recording.bytes >= MAX_BYTES) return;
    recording.chunks.push(chunk);
    recording.bytes += chunk.byteLength;
  }

  microphoneError(id: number, reason: string): void {
    const recording = this.recordings.get(id) ?? this.finishing.get(id);
    if (recording) recording.error = `Microphone unavailable: ${reason}`;
  }

  private async finish(id: number): Promise<void> {
    const recording = this.recordings.get(id);
    if (!recording) return this.onResult({ id, text: '', error: 'Nothing was recorded.' });
    this.recordings.delete(id);
    this.finishing.set(id, recording);
    try {
      if (recording.source === 'laptop') {
        await new Promise((resolve) => setTimeout(resolve, this.tailMs));
        await this.recorder.stop(id);
      }
      if (recording.error) return this.onResult({ id, text: '', error: recording.error });
      if (recording.bytes < MIN_BYTES) return this.onResult({ id, text: '' });
      const audio = pcm16ToFloat32(Buffer.concat(recording.chunks));
      this.onResult({ id, ...(await this.transcriber.transcribe(id, audio)) });
    } catch (error) {
      this.onResult({ id, text: '', error: `Transcription failed: ${String(error)}` });
    } finally {
      this.finishing.delete(id);
    }
  }
}
