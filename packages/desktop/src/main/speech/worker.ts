/**
 * Offline Whisper, in its own process so that transcribing can never stall the
 * cursor on the main thread. No Python is involved.
 *
 * Runs as an Electron utility process (`process.parentPort`) or as a plain Node
 * child process (`process.send`), which is how the tests drive it.
 */
import { cleanTranscript, isSilent, SAMPLE_RATE } from './audio.js';

export type WorkerRequest =
  | { type: 'load' }
  | { type: 'transcribe'; id: number; audio: Float32Array };

export type WorkerReply =
  | { type: 'progress'; percent: number }
  | { type: 'ready' }
  | { type: 'load-error'; message: string }
  | { type: 'result'; id: number; text: string; error?: string };

const MODEL = process.env['ORBIT_WHISPER_MODEL'] || 'base.en';
const MODEL_ID = MODEL.includes('/') ? MODEL : `onnx-community/whisper-${MODEL}`;

type Transcriber = (audio: Float32Array, options?: Record<string, unknown>) => Promise<unknown>;

const parentPort = (process as unknown as {
  parentPort?: {
    postMessage(m: unknown): void;
    on(event: 'message', listener: (e: { data: WorkerRequest }) => void): void;
  };
}).parentPort;

const reply = (message: WorkerReply): void => {
  if (parentPort) parentPort.postMessage(message);
  else process.send?.(message);
};

let loading: Promise<Transcriber> | null = null;

function load(): Promise<Transcriber> {
  loading ??= (async () => {
    const { pipeline, env } = await import('@huggingface/transformers');
    const cache = process.env['ORBIT_MODEL_DIR'];
    if (cache) env.cacheDir = cache;
    // Overall download progress across the model's files, by bytes.
    const files = new Map<string, { loaded: number; total: number }>();
    let shown = -1;
    const transcriber = await pipeline('automatic-speech-recognition', MODEL_ID, {
      dtype: { encoder_model: 'q8', decoder_model_merged: 'q8' },
      progress_callback: (p: { status: string; file?: string; loaded?: number; total?: number }) => {
        if (p.status !== 'progress' || !p.file || !p.total) return;
        files.set(p.file, { loaded: p.loaded ?? 0, total: p.total });
        let done = 0;
        let total = 0;
        for (const f of files.values()) {
          done += f.loaded;
          total += f.total;
        }
        // Small config files finish first and would read as "100%".
        if (total < 5_000_000) return;
        const percent = Math.floor((done / total) * 100);
        if (percent !== shown) reply({ type: 'progress', percent: (shown = percent) });
      },
    });
    reply({ type: 'ready' });
    return transcriber as unknown as Transcriber;
  })().catch((error: unknown) => {
    loading = null; // A failed download is retried next time.
    throw error;
  });
  return loading;
}

const describe = (error: unknown): string => (error instanceof Error ? error.message : String(error));

async function handle(request: WorkerRequest): Promise<void> {
  if (request.type === 'load') {
    await load().catch((e) => reply({ type: 'load-error', message: describe(e) }));
    return;
  }
  const { id, audio } = request;
  try {
    if (isSilent(audio)) return reply({ type: 'result', id, text: '' });
    const transcriber = await load();
    const output = (await transcriber(
      audio,
      audio.length > SAMPLE_RATE * 29 ? { chunk_length_s: 30, stride_length_s: 5 } : {},
    )) as { text?: string };
    reply({ type: 'result', id, text: cleanTranscript(output.text ?? '') });
  } catch (e) {
    reply({
      type: 'result',
      id,
      text: '',
      error: `Voice model unavailable (first use needs internet): ${describe(e)}`,
    });
  }
}

// One at a time, so results keep the order in which they were said.
let queue: Promise<void> = Promise.resolve();
const enqueue = (request: WorkerRequest): void => {
  queue = queue.then(() => handle(request));
};

if (parentPort) parentPort.on('message', (e) => enqueue(e.data));
else process.on('message', (m) => enqueue(m as WorkerRequest));
