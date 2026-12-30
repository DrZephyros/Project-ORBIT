/**
 * Hold-to-talk dictation, from either device, with no external app.
 *
 * The gesture service records (laptop microphone) or receives (iPad microphone)
 * the audio and turns it into text with a local Whisper model. This controller
 * owns who is talking and where the words go.
 *
 * No Electron imports, so it runs under `node --test`.
 */
import type { DictationPhase, DictationStatus } from '@orbit/shared';

export type DictationSource = 'laptop' | 'tablet';

export interface DictationDeps {
  /** Send a command to the gesture service; false when it is not connected. */
  send: (message: Record<string, unknown>) => boolean;
  /** Whether a text field has keyboard focus right now. */
  hasTextField: () => Promise<boolean>;
  type: (text: string) => void;
  copy: (text: string) => void;
  report: (status: DictationStatus, source: DictationSource) => void;
}

/** A recording that never got its release is closed after this long. */
export const MAX_RECORDING_MS = 90_000;
/** A transcription that never answers is given up on (covers a first download). */
export const TRANSCRIBE_TIMEOUT_MS = 180_000;

interface Job {
  id: number;
  source: DictationSource;
  textField: Promise<boolean>;
  timer: ReturnType<typeof setTimeout>;
}

export class Dictation {
  private current: Job | null = null;
  private pending = new Map<number, Job>();
  private nextId = 0;

  constructor(private readonly deps: DictationDeps) {}

  get recording(): DictationSource | null {
    return this.current?.source ?? null;
  }

  /** Begin recording. The first device to start wins until it lets go. */
  start(source: DictationSource): boolean {
    if (this.current) return false;
    const id = ++this.nextId;
    if (!this.deps.send({ t: 'dictation.record', id, source })) {
      this.deps.report(
        { state: 'error', message: 'Dictation needs the gesture service. Start gestures on the laptop.' },
        source,
      );
      return false;
    }
    this.current = {
      id,
      source,
      // Asked now, before speaking: gesturing can move focus.
      textField: this.deps.hasTextField().catch(() => false),
      timer: this.timeout(() => this.stop(source), MAX_RECORDING_MS),
    };
    this.deps.report({ state: 'listening' }, source);
    return true;
  }

  chunk(data: string): void {
    if (this.current?.source !== 'tablet') return;
    this.deps.send({ t: 'dictation.chunk', id: this.current.id, data });
  }

  stop(source: DictationSource): void {
    const job = this.current;
    if (!job || job.source !== source) return;
    this.current = null;
    clearTimeout(job.timer);
    if (!this.deps.send({ t: 'dictation.finish', id: job.id })) {
      this.deps.report({ state: 'error', message: 'The gesture service stopped.' }, source);
      return;
    }
    job.timer = this.timeout(() => {
      this.pending.delete(job.id);
      this.deps.report({ state: 'error', message: 'Transcription timed out.' }, source);
    }, TRANSCRIBE_TIMEOUT_MS);
    this.pending.set(job.id, job);
    this.deps.report({ state: 'transcribing' }, source);
  }

  /** Throw the recording away. With no source, whoever is talking. */
  cancel(source?: DictationSource): void {
    const job = this.current;
    if (!job || (source && job.source !== source)) return;
    this.current = null;
    clearTimeout(job.timer);
    this.deps.send({ t: 'dictation.cancel', id: job.id });
    this.deps.report({ state: 'idle' }, job.source);
  }

  /** Messages from the iPad's hold-to-talk. */
  fromTablet(phase: DictationPhase, data?: string): void {
    if (phase === 'start') {
      if (!this.start('tablet') && this.current) {
        this.deps.report({ state: 'error', message: 'The laptop is already dictating.' }, 'tablet');
      }
    } else if (phase === 'chunk') {
      if (data) this.chunk(data);
    } else if (phase === 'stop') {
      this.stop('tablet');
    } else {
      this.cancel('tablet');
    }
  }

  /** The gesture service's answer for one recording. */
  async result(id: number, text: string, error?: string): Promise<void> {
    let job = this.pending.get(id);
    if (!job && this.current?.id === id) {
      job = this.current;
      this.current = null;
    }
    if (!job) return;
    this.pending.delete(id);
    clearTimeout(job.timer);
    if (error) return this.deps.report({ state: 'error', message: error }, job.source);
    const words = text.trim();
    if (!words) {
      return this.deps.report({ state: 'error', message: 'No speech was heard.' }, job.source);
    }
    if (await job.textField) {
      this.deps.type(words);
      this.deps.report({ state: 'typed', message: words }, job.source);
    } else {
      this.deps.copy(words);
      this.deps.report({ state: 'copied', message: words }, job.source);
    }
  }

  /** The service died: nothing in flight will ever answer. */
  reset(): void {
    for (const job of [this.current, ...this.pending.values()]) {
      if (!job) continue;
      clearTimeout(job.timer);
      this.deps.report({ state: 'idle' }, job.source);
    }
    this.current = null;
    this.pending.clear();
  }

  private timeout(run: () => void, ms: number): ReturnType<typeof setTimeout> {
    const timer = setTimeout(run, ms);
    timer.unref?.();
    return timer;
  }
}
