import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ApprovalRequest, InteractionMode, PanelRect, TaskState, TranscriptEvent } from '@orbit/shared';
import { useOrbitLink } from './lib/link.js';
import { useStreams } from './lib/streams.js';
import { useTabletTracking } from './lib/tablet-tracking.js';
import { PairingScreen } from './components/PairingScreen.js';
import { StandbyScreen } from './components/StandbyScreen.js';
import { Workspace, type LiveOverlays } from './components/Workspace.js';
import { TouchControl, TalkButton } from './components/TouchControl.js';
import { VoiceWave } from './components/VoiceWave.js';
import { useTalk } from './lib/useTalk.js';
import { unlockAudio } from './lib/talk.js';
import type { RemoteTouch } from './lib/useWindowTouch.js';
import { RemoteKeyboard } from './components/RemoteKeyboard.js';

/**
 * The visible viewport, not the layout viewport.
 *
 * On a phone the browser chrome slides and Safari's visual viewport is smaller
 * than `innerHeight`; using the layout size put the hand cursor and every
 * synthetic click below the point the user was actually touching or pointing at.
 */
function viewport(): { width: number; height: number; left: number; top: number } {
  const vv = window.visualViewport;
  return {
    width: vv?.width ?? window.innerWidth,
    height: vv?.height ?? window.innerHeight,
    left: vv?.offsetLeft ?? 0,
    top: vv?.offsetTop ?? 0,
  };
}

export function App() {
  const link = useOrbitLink();
  const { streams, handleOffer, addIce, closePanel } = useStreams(link.send);

  const [voiceState, setVoiceState] = useState<'idle' | 'listening' | 'transcribing'>('idle');
  const [transcript, setTranscript] = useState<TranscriptEvent | null>(null);
  const [task, setTask] = useState<TaskState | null>(null);
  const [approval, setApproval] = useState<ApprovalRequest | null>(null);
  /**
   * The hand cursor, positioned directly in the DOM.
   *
   * Not React state: this is written at camera frame rate (about 24 times a
   * second), and re-rendering the workspace that often on an iPad is exactly
   * the main-thread work that made the cursor lag behind the hand. Two writers
   * share it — the iPad's own tracker, and the laptop's relayed pointer when
   * local tracking has no opinion — and they agree because each checks whether
   * the other owns the screen before writing.
   */
  const cursorEl = useRef<HTMLDivElement | null>(null);
  const setCursor = useCallback((x: number | null, y?: number) => {
    const el = cursorEl.current;
    if (!el) return;
    if (x === null || y === undefined) {
      el.style.opacity = '0';
      return;
    }
    // `translate3d` keeps this on the compositor; the trailing translate centres
    // the dot on the point rather than putting its top-left corner there.
    el.style.opacity = '1';
    const v = viewport();
    el.style.transform = `translate3d(${(v.left + x * v.width).toFixed(1)}px, ${(v.top + y * v.height).toFixed(1)}px, 0) translate(-50%, -50%)`;
  }, []);
  /** Element the relayed pinch pressed, so the up finishes on the same target. */
  const downTarget = useRef<Element | null>(null);
  /**
   * The panel filling this screen, if the user is looking at a transferred
   * window rather than at ORBIT's own iPad UI.
   *
   * Reported: "all controls to that window must be available on the iPad... my
   * hand movements should not control a dummy cursor. It should control a
   * working one." So while a panel is showing, the hand stops poking at the DOM
   * underneath it and sends its position to the laptop instead, where the real
   * cursor is moved to the real window.
   */
  const remotePanelRef = useRef<string | null>(null);
  /** True while a transferred window owns this screen. */
  const [remoteWindow, setRemoteWindow] = useState<string | null>(null);

  const [controlOpen, setControlOpen] = useState(false);
  const controlOpenRef = useRef(false);
  controlOpenRef.current = controlOpen;
  const sendRef = useRef(link.send);
  sendRef.current = link.send;
  const talk = useTalk(
    useCallback((msg) => sendRef.current(msg), []),
    useCallback(() => (controlOpenRef.current ? null : remotePanelRef.current), []),
  );
  const talkRef = useRef(talk);
  talkRef.current = talk;
  // Safari only starts audio from a finished tap (not a `pointerdown`).
  useEffect(() => {
    window.addEventListener('pointerup', unlockAudio);
    return () => window.removeEventListener('pointerup', unlockAudio);
  }, []);
  const onTouch = useCallback((msg: RemoteTouch) => {
    void sendRef.current(
      msg.t === 'pointer'
        ? { t: 'receiver.remote.pointer', panelId: msg.panelId, x: msg.x, y: msg.y, kind: msg.kind, at: Date.now() }
        : { t: 'receiver.control', action: msg.action, at: Date.now() },
    );
  }, []);

  /**
   * Send a pointer event to the window on this screen.
   *
   * Returns false when there is no window to send it to, so the caller can fall
   * back to the local DOM - that is the behaviour for ORBIT's own UI, which must
   * keep working exactly as before.
   */
  const sendRemotePointer = useCallback(
    (kind: 'move' | 'down' | 'up', x: number, y: number): boolean => {
      const panelId = remotePanelRef.current;
      // While the trackpad is open the finger owns the laptop's cursor.
      if (controlOpenRef.current) return true;
      if (!panelId) return false;
      void link.send({ t: 'receiver.remote.pointer', panelId, x, y, kind, at: Date.now() });
      return true;
    },
    [link],
  );

  const activate = useCallback(
    (x: number, y: number) => {
      const v = viewport();
      const target = document.elementFromPoint(v.left + x * v.width, v.top + y * v.height);
      if (!target) return;
      const panelId = target.closest('[data-panel-id]')?.getAttribute('data-panel-id');
      if (panelId) {
        void link.send({ t: 'receiver.panel.select', panelId });
        return;
      }
      const actionable = target.closest('button, a, [role="button"], input, select, textarea');
      if (actionable instanceof HTMLElement) {
        actionable.focus();
        actionable.click();
      }
    },
    [link],
  );

  /**
   * Local camera tracking. This is the iPad's own hand and face detection, not
   * a relay of the laptop's: it is what lets the iPad keep working when the
   * user turns away from the laptop's webcam.
   */
  const localDownTarget = useRef<Element | null>(null);
  const localDown = useCallback((x: number, y: number) => {
    // A transferred window is not a picture of one: pressing the hand over it
    // presses the real button underneath, in the real application.
    if (sendRemotePointer('down', x, y)) return;
    const v = viewport();
    const el = document.elementFromPoint(v.left + x * v.width, v.top + y * v.height);
    localDownTarget.current = el;
    if (!el) return;
    const clientX = v.left + x * v.width;
    const clientY = v.top + y * v.height;
    el.dispatchEvent(
      new PointerEvent('pointerdown', {
        bubbles: true,
        clientX,
        clientY,
        button: 0,
        buttons: 1,
        pointerId: 1,
        pointerType: 'mouse',
        isPrimary: true,
      }),
    );
    el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, clientX, clientY, button: 0, buttons: 1 }));
  }, [sendRemotePointer]);
  const localUp = useCallback(
    (x: number, y: number) => {
      if (sendRemotePointer('up', x, y)) return;
      const pressedEl = localDownTarget.current;
      localDownTarget.current = null;
      const v = viewport();
      const clientX = v.left + x * v.width;
      const clientY = v.top + y * v.height;
      if (pressedEl) {
        pressedEl.dispatchEvent(
          new PointerEvent('pointerup', {
            bubbles: true,
            clientX,
            clientY,
            button: 0,
            buttons: 0,
            pointerId: 1,
            pointerType: 'mouse',
            isPrimary: true,
          }),
        );
        pressedEl.dispatchEvent(
          new MouseEvent('mouseup', { bubbles: true, clientX, clientY, button: 0, buttons: 0 }),
        );
      }
      const el = document.elementFromPoint(clientX, clientY);
      const sameTarget = !pressedEl || !el || pressedEl === el || pressedEl.contains(el) || el.contains(pressedEl);
      if (sameTarget) activate(x, y);
    },
    [activate, sendRemotePointer],
  );
  /**
   * Page through the windows on this iPad, one step at a time.
   *
   * Held in a ref because the tracker's options are installed once, while the
   * panel list and the select callback are recreated as state changes.
   */
  const pageByRef = useRef<((step: number) => void) | null>(null);

  const tracker = useTabletTracking({
    onDown: localDown,
    onUp: localUp,
    onPointer: (position) => {
      // The position drives the real cursor on the laptop. The dot is only the
      // low-latency copy for ORBIT's own UI; `.is-remote-window` hides it once a
      // transferred window is on screen, because that window already shows the
      // real Windows pointer and two pointers read as a glitch.
      if (position) sendRemotePointer('move', position.x, position.y);
      setCursor(position ? position.x : null, position?.y);
    },
    onGaze: (looking, yaw) => {
      // Only a small opinion crosses the wire; the camera frames never do.
      void link.send({ t: 'receiver.gaze', looking, yaw, at: Date.now() });
    },
    onFist: (fist) => {
      // The laptop cannot see the hand once the head has turned to this iPad, so
      // this is its only report of the moment the carry gesture finishes.
      void link.send({ t: 'receiver.fist', fist, at: Date.now() });
    },
    onTalk: (holding) => {
      if (holding) talkRef.current.begin();
      else talkRef.current.end();
    },
    onSwipe: (direction) => {
      // A closed hand slid sideways over this screen: the same "slide to the next
      // screen" as the laptop's desktop swipe, but here the screens are the
      // windows that have been sent over.
      pageByRef.current?.(direction === 'left' ? -1 : 1);
    },
  });

  /**
   * True while the iPad is doing its own tracking.
   *
   * Both cameras can see the same hand when the user is between screens. In the
   * moment the local tracker owns the screen, the relayed laptop pointer must be
   * ignored: acting on both would press, drag and click twice for one pinch.
   * The ref is updated every render so the link handlers, which are installed
   * once, see the current value.
   */
  const localTrackingRef = useRef(false);
  localTrackingRef.current = tracker.state === 'running';

  // A camera must never stay on for an iPad that is no longer paired: this
  // screen may be left on a desk, and the local tracker's only purpose is
  // driving a session that has gone away. The stop callback is recreated each
  // render, so keep it in a ref and only react to the link state.
  const trackerStopRef = useRef(tracker.stop);
  trackerStopRef.current = tracker.stop;
  const linked =
    link.state === 'paired' || link.state === 'reconnecting' || Boolean(link.session);
  useEffect(() => {
    if (!linked && tracker.state !== 'off') trackerStopRef.current();
  }, [linked, tracker.state]);

  // Wire signalling callbacks once; the hook stores them in a ref internally.
  const offerRef = useRef(handleOffer);
  offerRef.current = handleOffer;
  const iceRef = useRef(addIce);
  iceRef.current = addIce;
  const closeRef = useRef(closePanel);
  closeRef.current = closePanel;

  useEffect(() => {
    link.setHandlers({
      onOffer: (msg) => void offerRef.current(msg.panelId, msg.offer.sdp),
      onIce: (msg) => void iceRef.current(msg.panelId, msg.candidate),
      onStreamStop: (panelId) => closeRef.current(panelId),
      onTask: (msg) => setTask(msg.task),
      onApproval: (msg) => setApproval(msg.approval),
      onTranscript: (msg) => setTranscript(msg.transcript),
      onVoiceState: (state) => setVoiceState(state),
      onDictation: (status) => talkRef.current.report(status),
      onPointer: (next) => {
        if (localTrackingRef.current) return;
        setCursor(next.visible ? next.x : null, next.visible ? next.y : undefined);
      },
      onPointerClick: (next) => {
        if (localTrackingRef.current) return;
        if (!next.visible) return;
        // The cursor is drawn at these viewport coordinates, so selecting the
        // element under them is exactly "pinch what the cursor is over". Panels
        // are selected through the shared workspace; buttons and controls are
        // activated directly so the iPad cursor is not limited to panels.
        activate(next.x, next.y);
      },
      onPointerDown: (next) => {
        if (localTrackingRef.current) return;
        setCursor(next.visible ? next.x : null, next.visible ? next.y : undefined);
        if (!next.visible) return;
        const v = viewport();
        const el = document.elementFromPoint(v.left + next.x * v.width, v.top + next.y * v.height);
        downTarget.current = el;
        if (!el) return;
        const clientX = v.left + next.x * v.width;
        const clientY = v.top + next.y * v.height;
        el.dispatchEvent(
          new PointerEvent('pointerdown', {
            bubbles: true,
            clientX,
            clientY,
            button: 0,
            buttons: 1,
            pointerId: 1,
            pointerType: 'mouse',
            isPrimary: true,
          }),
        );
        el.dispatchEvent(
          new MouseEvent('mousedown', { bubbles: true, clientX, clientY, button: 0, buttons: 1 }),
        );
      },
      onPointerUp: (next) => {
        // Finish a relayed drag that was already down, but ignore an up for a
        // down this iPad never accepted because local tracking owned it.
        if (localTrackingRef.current && !downTarget.current) return;
        setCursor(next.visible ? next.x : null, next.visible ? next.y : undefined);
        const pressedEl = downTarget.current;
        downTarget.current = null;
        const v = viewport();
        const clientX = v.left + next.x * v.width;
        const clientY = v.top + next.y * v.height;
        if (pressedEl) {
          pressedEl.dispatchEvent(
            new PointerEvent('pointerup', {
              bubbles: true,
              clientX,
              clientY,
              button: 0,
              buttons: 0,
              pointerId: 1,
              pointerType: 'mouse',
              isPrimary: true,
            }),
          );
          pressedEl.dispatchEvent(
            new MouseEvent('mouseup', { bubbles: true, clientX, clientY, button: 0, buttons: 0 }),
          );
        }
        if (!next.visible) return;
        const el = document.elementFromPoint(clientX, clientY);
        const sameTarget = !pressedEl || !el || pressedEl === el || pressedEl.contains(el) || el.contains(pressedEl);
        if (sameTarget) activate(next.x, next.y);
      },
      onSession: (session) => {
        if (session.phase === 'ended') {
          setTask(null);
          setApproval(null);
          setTranscript(null);
          setVoiceState('idle');
          setCursor(null);
        }
      },
    });
  }, [link]);

  // A dropped link must not leave the hand cursor frozen on screen.
  useEffect(() => {
    if (link.state !== 'paired') setCursor(null);
  }, [link.state, setCursor]);

  // Approvals expire; never leave a stale Accept button on screen.
  useEffect(() => {
    if (!approval) return;
    const remaining = approval.expiresAt - Date.now();
    if (remaining <= 0) {
      setApproval(null);
      return;
    }
    const timer = window.setTimeout(() => setApproval(null), remaining);
    return () => window.clearTimeout(timer);
  }, [approval]);

  const overlays: LiveOverlays = useMemo(
    () => ({ voiceState, transcript, task, approval }),
    [voiceState, transcript, task, approval],
  );

  const send = link.send;
  const join = link.join;

  // Stable identity so the pairing screen's submit handler (which is a prop of
  // a memoised-free subtree) does not get a fresh function on every render.
  const onJoin = useCallback((code: string) => void join(code), [join]);

  const onMove = useCallback(
    (panelId: string, rect: PanelRect) => send({ t: 'receiver.panel.move', panelId, rect }),
    [send],
  );
  const onSelect = useCallback(
    (panelId: string) => send({ t: 'receiver.panel.select', panelId }),
    [send],
  );
  const onClose = useCallback(
    (panelId: string) => {
      send({ t: 'receiver.panel.close', panelId });
      closePanel(panelId);
    },
    [closePanel, send],
  );
  const onReturn = useCallback(
    (panelId: string) => {
      send({ t: 'receiver.panel.return', panelId });
      closePanel(panelId);
    },
    [closePanel, send],
  );
  const onMode = useCallback(
    (mode: InteractionMode) => send({ t: 'receiver.mode.set', mode }),
    [send],
  );

  const onStop = useCallback(() => {
    send({ t: 'receiver.stop' });
    setTask(null);
    setApproval(null);
    setTranscript(null);
    setVoiceState('idle');
  }, [send]);
  // The only command that is still reachable from this screen is the local
  // "stop the current task" action. There is no manual broadcast or free-text
  // command entry any more.
  const onCommand = useCallback(
    (text: string) => {
      if (text === '__dismiss') {
        setTask(null);
        return;
      }
      send({ t: 'receiver.stop' });
    },
    [send],
  );
  const onApproval = useCallback(
    (approvalId: string, accept: boolean) => {
      send({ t: 'receiver.approval', approvalId, accept });
      setApproval(null);
    },
    [send],
  );
  const onDismissApproval = useCallback(() => setApproval(null), []);

  // Keyboard/pointer affordance for the command sheet, so the fallback exists
  // even before gesture control ships.
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') setApproval(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // Desktop-owned panels (no ownerDeviceId) live on the laptop and must not
  // appear here. This is what lets a grab stay local until the head turns.
  const myPanels = useMemo(
    () => (link.workspace?.panels ?? []).filter((panel) => panel.ownerDeviceId === link.device.id),
    [link.workspace, link.device.id],
  );
  const deviceWorkspace = useMemo(
    () => (link.workspace ? { ...link.workspace, panels: myPanels } : null),
    [link.workspace, myPanels],
  );

  /**
   * The window on this screen, if any.
   *
   * Solo mode shows one panel full-bleed, so "the window the user is operating"
   * is simply the selected panel. Anything the hand does goes to it; when there
   * is no panel, everything behaves as it did before and the hand drives this
   * page's own controls.
   */
  const shownPanel = myPanels.find((panel) => panel.selected) ?? myPanels[0] ?? null;
  const shownPanelId = shownPanel?.id ?? null;
  remotePanelRef.current = shownPanelId;
  if (remoteWindow !== shownPanelId) setRemoteWindow(shownPanelId);

  // Assigned during render, like the stream callbacks above: the tracker reads
  // it through a ref so it never holds a stale panel list.
  pageByRef.current = (step: number) => {
    if (myPanels.length < 2) return;
    const index = myPanels.findIndex((panel) => panel.selected);
    const base = index === -1 ? 0 : index;
    const next = myPanels[(base + step + myPanels.length) % myPanels.length];
    if (next) onSelect(next.id);
  };

  if (
    link.state === 'unpaired' ||
    link.state === 'pairing' ||
    (link.state !== 'paired' && link.state !== 'reconnecting' && !link.session)
  ) {
    return (
      <PairingScreen
        state={link.state}
        error={link.lastError}
        rejections={link.pairingRejections}
        onSubmit={onJoin}
        initialCode={link.bootCode}
        onReconnect={link.reconnect}
      />
    );
  }

  // 'reconnecting' on a cold start means the stored device id is being offered
  // to the laptop without a code. Show the clock (with a reconnecting status)
  // instead of a six-digit screen the user has no code for.

  // A paired iPad with nothing to show is the resting state, not an error: a
  // clock reads as "alive and waiting" where an empty canvas read as a hang.
  // Task and approval overlays still take priority — they are the reason the
  // user is looking at the iPad in the first place.
  const idle = myPanels.length === 0 && !task && !approval && voiceState === 'idle';

  // A window being carried toward this iPad, shown while the user looks here.
  //
  // Reported: "when i look over at my iPad with something in my hand, it should
  // show a preview of the window I have and if i look away it should disappear."
  // The desktop publishes this only while the head is on this screen and a grab
  // is held, so it vanishes by itself when the user looks away - no timer, and no
  // chance of a stale card suggesting a transfer is still pending.
  const carried = link.workspace?.preview ?? null;

  return (
    <>
      {idle ? (
        <StandbyScreen state={link.state} session={link.session} />
      ) : (
        <Workspace
          state={link.state}
          session={link.session}
          sources={link.sources}
          workspace={deviceWorkspace}
          streams={streams}
          overlays={overlays}
          onMove={onMove}
          onSelect={onSelect}
          onClose={onClose}
          onReturn={onReturn}
          onMode={onMode}
          onStop={onStop}
          onCommand={onCommand}
          onApproval={onApproval}
          onDismissApproval={onDismissApproval}
          onTouch={onTouch}
        />
      )}

      {/* The carry prompt belongs above either surface: the first window is
          carried into the idle screen, later ones over an existing workspace. */}
      {carried ? (
        <div className="carried-preview" role="status" aria-live="assertive">
          <div className="carried-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5"
              strokeLinecap="round" strokeLinejoin="round">
              <path d="M9 11V5.6a1.5 1.5 0 0 1 3 0V11" />
              <path d="M12 11V4.6a1.5 1.5 0 0 1 3 0V11" />
              <path d="M15 11V6.6a1.5 1.5 0 0 1 3 0V13" />
              <path d="M9 11V8.6a1.5 1.5 0 0 0-3 0V14a6 6 0 0 0 6 6h1a6 6 0 0 0 6-6v-1" />
            </svg>
          </div>
          <div className="carried-copy">
            <span className="carried-kicker">Ready to transfer</span>
            <span className="carried-title" title={carried.title}>
              {carried.title}
            </span>
            <span className="carried-hint">
              Open your hand while looking here to send this window to this device
            </span>
          </div>
          <span className="carried-scan" aria-hidden="true" />
        </div>
      ) : null}

      {/* Always mounted: its transform is written from the tracking loop. Hidden
          while a real transferred window is on screen - that window already has
          the real Windows pointer over it, and the extra blue dot is noise. */}
      <div
        ref={cursorEl}
        className={`hand-cursor${remoteWindow ? ' is-remote-window' : ''}`}
        aria-hidden="true"
      />

      {controlOpen ? (
        <TouchControl send={link.send} talk={talk} onClose={() => setControlOpen(false)} />
      ) : (
        <>
          <RemoteKeyboard panelId={remoteWindow} link={link} />
          <div className="quick-bar">
            <button type="button" onClick={() => setControlOpen(true)}>Control laptop</button>
            <TalkButton {...talk} />
          </div>
        </>
      )}
      {talk.status.state !== 'idle' ? (
        <div className={`talk-status talk-${talk.status.state}`} role="status">
          {talk.status.state === 'listening'
            ? 'Listening… release to type'
            : talk.status.state === 'transcribing'
              ? 'Transcribing…'
              : talk.status.state === 'typed'
                ? `Typed: ${talk.status.message ?? ''}`
                : talk.status.state === 'copied'
                  ? `Copied on the laptop: ${talk.status.message ?? ''}`
                  : talk.status.message}
        </div>
      ) : null}

      {/*
        The camera only starts from a real tap: Safari refuses getUserMedia from
        anything that is not a user gesture, and the model load is too slow to
        follow one automatically. The chip doubles as the explanation of why the
        hand cursor is or is not moving.
      */}
      {/*
        No button.
        
        Reported: "Why is there still a separate enable hand tracking button",
        and the same chip was showing up on the standby screen beside the clock.

        Tracking now starts by itself: automatically on mount when camera
        permission is already granted, and otherwise on the first touch anywhere
        on this screen. A button was left over from the old opt-in flow and only
        added friction — the user is about to control this screen with their
        hand, so making them aim at a small target first defeats the point.

        The chip is now purely informational: it says what the tracker is doing
        and, when Safari has refused the camera, what to tap. The tap itself is
        handled by the global listener in tablet-tracking, so it does not need a
        dedicated control.
      */}
      <div className={`tracking-chip tracking-${tracker.state}`} role="status">
        {tracker.state === 'off' ? (
          <span className="tracking-note">Tap anywhere to start hand tracking</span>
        ) : tracker.state === 'starting' ? (
          <span className="tracking-note">Starting camera…</span>
        ) : tracker.state === 'failed' ? (
          <span className="tracking-note">
            {tracker.error ?? 'Camera failed.'} Tap anywhere to try again.
          </span>
        ) : (
          <>
            <span
              className={`tracking-dot ${tracker.looking === true ? 'is-looking' : ''}`}
              aria-hidden="true"
            />
            <span className="tracking-note">
              {tracker.looking === true
                ? 'Tracking your hand'
                : tracker.looking === false
                  ? 'Turned away — look here to control'
                  : 'Show your face to take over'}
            </span>
          </>
        )}
      </div>
      <VoiceWave state={talk.status.state} level={talk.level} />
    </>
  );
}
