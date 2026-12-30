/**
 * The Electron side of dictation: the overlay window (microphone + soundwave)
 * and the Whisper utility process, wired to a `SpeechEngine`.
 */
import { app, BrowserWindow, ipcMain, screen, utilityProcess, type UtilityProcess } from 'electron';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { DictationStatus } from '@orbit/shared';
import { log } from '../log.js';
import { SpeechEngine, type SpeechResult } from './engine.js';
import type { WorkerReply, WorkerRequest } from './worker.js';

/** What `registerIpc` needs from speech; tests substitute a stub. */
export interface Speech {
  handle(message: Record<string, unknown>): boolean;
  onResult(listener: (result: SpeechResult) => void): void;
  /** Reflect the dictation state on screen. */
  show(status: DictationStatus): void;
  /** Destroy the overlay window (it is recreated on the next dictation). */
  closeOverlay(): void;
  dispose(): void;
}

const WIDTH = 460;
const HEIGHT = 170;
const HIDE_AFTER_MS = 2600;

export function createSpeech(): Speech {
  const here = dirname(fileURLToPath(import.meta.url));
  const assets = join(here, '../../preload/voice');
  let win: BrowserWindow | null = null;
  let ready: Promise<void> = Promise.resolve();
  let worker: UtilityProcess | null = null;
  let modelReady = false;
  let percent = 0;
  let state: DictationStatus['state'] = 'idle';
  let hideTimer: NodeJS.Timeout | null = null;
  let disposed = false;
  const waiting = new Map<number, (r: { text: string; error?: string }) => void>();
  const stopping = new Map<number, () => void>();

  const window = (): BrowserWindow => {
    if (win && !win.isDestroyed()) return win;
    win = new BrowserWindow({
      width: WIDTH,
      height: HEIGHT,
      frame: false,
      transparent: true,
      resizable: false,
      movable: false,
      minimizable: false,
      maximizable: false,
      skipTaskbar: true,
      // Never takes focus: the words must land in the field being dictated into.
      focusable: false,
      hasShadow: false,
      show: false,
      backgroundColor: '#00000000',
      webPreferences: {
        preload: join(assets, 'voice-preload.cjs'),
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
        backgroundThrottling: false,
        autoplayPolicy: 'no-user-gesture-required',
      },
    });
    win.setIgnoreMouseEvents(true);
    win.setAlwaysOnTop(true, 'screen-saver');
    ready = win.loadFile(join(assets, 'voice.html')).catch((error) => {
      log.error('speech', `Voice overlay failed to load: ${String(error)}`);
    });
    return win;
  };

  const send = (channel: string, value: unknown): void => {
    const target = window();
    void ready.then(() => {
      if (!target.isDestroyed()) target.webContents.send(`orbit:voice-${channel}`, value);
    });
  };

  const reveal = (): void => {
    const target = window();
    const { workArea } = screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
    target.setBounds({
      x: Math.round(workArea.x + (workArea.width - WIDTH) / 2),
      y: workArea.y + workArea.height - HEIGHT - 8,
      width: WIDTH,
      height: HEIGHT,
    });
    target.showInactive();
  };

  const loadingText = (): string => `Loading voice model (first run)… ${percent}%`;

  const startWorker = (): UtilityProcess => {
    if (worker) return worker;
    const child = utilityProcess.fork(join(here, 'worker.js'), [], {
      serviceName: 'orbit-speech',
      env: { ...process.env, ORBIT_MODEL_DIR: join(app.getPath('userData'), 'speech-models') } as Record<string, string>,
    });
    child.on('message', (message: WorkerReply) => {
      if (message.type === 'progress') {
        percent = message.percent;
        if (!modelReady && state === 'transcribing') send('state', { state: 'loading', message: loadingText() });
      } else if (message.type === 'ready') {
        modelReady = true;
        log.info('speech', 'Voice model ready.');
      } else if (message.type === 'load-error') {
        log.warn('speech', `Voice model did not load: ${message.message}`);
      } else {
        waiting.get(message.id)?.(message);
        waiting.delete(message.id);
      }
    });
    child.on('exit', (code) => {
      if (worker === child) worker = null;
      modelReady = false;
      if (!disposed) log.warn('speech', `Speech process exited (${code}).`);
      for (const resolve of waiting.values()) resolve({ text: '', error: 'The speech process stopped. Try again.' });
      waiting.clear();
    });
    worker = child;
    child.postMessage({ type: 'load' } satisfies WorkerRequest);
    return child;
  };

  const engine = new SpeechEngine(
    {
      start: (id) => send('start', id),
      stop: (id) =>
        new Promise<void>((resolve) => {
          const done = (): void => {
            clearTimeout(timer);
            stopping.delete(id);
            resolve();
          };
          const timer = setTimeout(done, 800);
          stopping.set(id, done);
          send('stop', id);
        }),
    },
    {
      transcribe: (id, audio) =>
        new Promise((resolve) => {
          waiting.set(id, resolve);
          startWorker().postMessage({ type: 'transcribe', id, audio } satisfies WorkerRequest);
        }),
    },
  );
  engine.onLevel = (value) => send('level', value);

  const fromOverlay = (sender: Electron.WebContents): boolean => !!win && !win.isDestroyed() && sender === win.webContents;
  ipcMain.on('orbit:voice-audio', (e, id: number, buffer: ArrayBuffer) => {
    if (fromOverlay(e.sender)) engine.audio(id, new Uint8Array(buffer));
  });
  ipcMain.on('orbit:voice-stopped', (e, id: number) => {
    if (fromOverlay(e.sender)) stopping.get(id)?.();
  });
  ipcMain.on('orbit:voice-error', (e, id: number, reason: string) => {
    if (fromOverlay(e.sender)) engine.microphoneError(id, String(reason));
  });

  // Ready the overlay and the model up front, so the first sentence is not slow.
  window();
  startWorker();

  return {
    handle: (message) => engine.handle(message),
    onResult: (listener) => {
      engine.onResult = listener;
    },
    show: (status) => {
      if (disposed) return;
      state = status.state;
      if (hideTimer) clearTimeout(hideTimer);
      hideTimer = null;
      if (status.state === 'idle') return void win?.hide();
      if (status.state === 'transcribing' && !modelReady) send('state', { state: 'loading', message: loadingText() });
      else send('state', status);
      reveal();
      if (status.state !== 'listening' && status.state !== 'transcribing') {
        hideTimer = setTimeout(() => win?.hide(), HIDE_AFTER_MS);
      }
    },
    closeOverlay: () => {
      if (win && !win.isDestroyed()) win.destroy();
      win = null;
    },
    dispose: () => {
      disposed = true;
      if (hideTimer) clearTimeout(hideTimer);
      worker?.kill();
      if (win && !win.isDestroyed()) win.destroy();
      win = null;
    },
  };
}
