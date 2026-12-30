import { useCallback, useEffect, useRef, useState } from 'react';
import type { ClientMessage, ControlAction, DictationStatus, RemoteKeyName } from '@orbit/shared';
import { HOLD_MS, Trackpad } from '../lib/trackpad.js';
import { RemoteKeyboard, LAPTOP_TARGET } from './RemoteKeyboard.js';

const KEYS: [RemoteKeyName, string][] = [
  ['Escape', 'Esc'], ['Tab', 'Tab'], ['ArrowLeft', '←'], ['ArrowUp', '↑'], ['ArrowDown', '↓'],
  ['ArrowRight', '→'], ['Enter', 'Enter'], ['Backspace', '⌫'], ['Delete', 'Del'], ['Home', 'Home'],
  ['End', 'End'], ['PageUp', 'PgUp'], ['PageDown', 'PgDn'], ['Ctrl+A', 'Select all'],
  ['Ctrl+C', 'Copy'], ['Ctrl+X', 'Cut'], ['Ctrl+V', 'Paste'], ['Ctrl+Z', 'Undo'],
  ['Alt+Tab', 'Switch app'], ['Win', '⊞ Start'],
];

/** Press and hold to talk. Releasing anywhere, or losing the touch, ends it. */
export function TalkButton({ status, begin, end }: { status: DictationStatus; begin: () => void; end: () => void }) {
  return (
    <button
      type="button"
      className={`talk-button${status.state === 'listening' ? ' is-live' : ''}`}
      onPointerDown={(e) => {
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId);
        begin();
      }}
      onPointerUp={end}
      onPointerCancel={end}
      onContextMenu={(e) => e.preventDefault()}
    >
      {status.state === 'listening' ? 'Listening…' : 'Hold to talk'}
    </button>
  );
}

interface Props {
  send: (msg: ClientMessage) => boolean;
  onClose: () => void;
  talk: { status: DictationStatus; begin: () => void; end: () => void };
}

/** The whole iPad as the laptop's trackpad and keyboard. */
export function TouchControl({ send, onClose, talk }: Props) {
  const sendRef = useRef(send);
  sendRef.current = send;
  const pad = useRef<Trackpad | null>(null);
  // Movement is gathered and sent once per screen frame: smooth, and no backlog.
  const pending = useRef({ dx: 0, dy: 0, frame: 0 });
  const holdTimer = useRef(0);
  const [dragging, setDragging] = useState(false);
  const [sensitivity, setSensitivity] = useState(1.4);

  const post = useCallback((action: ControlAction) => {
    sendRef.current({ t: 'receiver.control', action, at: Date.now() });
  }, []);
  const flush = useCallback(() => {
    const p = pending.current;
    cancelAnimationFrame(p.frame);
    p.frame = 0;
    if (p.dx === 0 && p.dy === 0) return;
    post({ kind: 'move', dx: p.dx, dy: p.dy });
    p.dx = 0;
    p.dy = 0;
  }, [post]);

  pad.current ??= new Trackpad((action) => {
    if (action.kind === 'move') {
      pending.current.dx += action.dx;
      pending.current.dy += action.dy;
      pending.current.frame ||= requestAnimationFrame(flush);
      return;
    }
    flush();
    post(action);
  });
  pad.current.sensitivity = sensitivity;

  // The iPad keyboard covers the page without resizing it, so follow the part
  // that is still visible: keys and buttons stay above the keyboard.
  const [visible, setVisible] = useState<{ top: number; height: number } | null>(null);
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const update = (): void => setVisible({ top: viewport.offsetTop, height: viewport.height });
    update();
    viewport.addEventListener('resize', update);
    viewport.addEventListener('scroll', update);
    return () => {
      viewport.removeEventListener('resize', update);
      viewport.removeEventListener('scroll', update);
    };
  }, []);

  // Closing the surface must never leave a button held on the laptop.
  useEffect(
    () => () => {
      window.clearTimeout(holdTimer.current);
      pad.current?.cancel();
      post({ kind: 'up' });
    },
    [post],
  );

  const finish = (e: React.PointerEvent): void => {
    pad.current!.up(e.pointerId, e.timeStamp);
    setDragging(pad.current!.dragging);
  };

  return (
    <div
      className="control"
      role="dialog"
      aria-label="Laptop control"
      style={visible ? { top: visible.top, height: visible.height, bottom: 'auto' } : undefined}
    >
      <div className="control-top">
        <label className="control-speed">
          Speed
          <input type="range" min="0.6" max="3" step="0.1" value={sensitivity} onChange={(e) => setSensitivity(Number(e.target.value))} />
        </label>
        <button type="button" onClick={onClose}>Done</button>
      </div>
      <div
        className={`control-pad${dragging ? ' is-dragging' : ''}`}
        onPointerDown={(e) => {
          e.preventDefault();
          e.currentTarget.setPointerCapture(e.pointerId);
          pad.current!.down(e.pointerId, e.clientX, e.clientY, e.timeStamp);
          const started = e.timeStamp;
          window.clearTimeout(holdTimer.current);
          holdTimer.current = window.setTimeout(() => {
            if (pad.current!.tick(started + HOLD_MS)) setDragging(true);
          }, HOLD_MS);
        }}
        onPointerMove={(e) => pad.current!.move(e.pointerId, e.clientX, e.clientY, e.timeStamp)}
        onPointerUp={finish}
        onPointerCancel={() => {
          pad.current!.cancel();
          setDragging(false);
        }}
        onContextMenu={(e) => e.preventDefault()}
      >
        <span>
          {dragging
            ? 'Dragging — lift to drop'
            : 'Slide to move · tap to click · two fingers to scroll or right-click · hold to drag'}
        </span>
      </div>
      <div className="control-keys">
        {KEYS.map(([key, label]) => (
          <button key={key} type="button" onPointerDown={(e) => e.preventDefault()} onClick={() => post({ kind: 'key', key })}>
            {label}
          </button>
        ))}
      </div>
      <div className="control-actions">
        <button type="button" onClick={() => post({ kind: 'click', button: 'left' })}>Click</button>
        <button type="button" onClick={() => post({ kind: 'click', button: 'right' })}>Right click</button>
        <TalkButton {...talk} />
        <RemoteKeyboard panelId={LAPTOP_TARGET} link={{ send: (msg) => sendRef.current(msg) }} />
      </div>
    </div>
  );
}
