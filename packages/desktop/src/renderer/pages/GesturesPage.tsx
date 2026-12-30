import { useEffect, useRef, useState } from 'react';
import type { SharedProps } from '../App.js';
import { BootOrbit, CameraBoot } from '../components/BootOrbit.js';
import { api, on, type GazeTarget, type GestureStatus } from '../env.js';

/**
 * Gestures page — camera preview with joint mapping and gesture identification.
 *
 * This is a *visualisation*, not a video feed. The Python service never sends
 * frames: it sends the MediaPipe landmark coordinates over the local socket, and
 * the canvas below draws the joint skeleton from those numbers. Nothing visual
 * leaves the machine, and the preview keeps working even if the camera image
 * itself is never retained anywhere.
 *
 * The preview matches what the user sees in a mirror because the camera service
 * mirrors the frame with `cv2.flip` *before* MediaPipe reads it. The landmark x
 * values are therefore already in the user's left/right frame, and the canvas
 * must NOT flip them again — doing so drew the skeleton one way and the pointer
 * dot the other, which felt like an inverted cursor.
 */

/** MediaPipe hand connections (index-pairs into the 21-point hand landmark list). */
const HAND_BONES: Array<[number, number]> = [
  [0, 1], [1, 2], [2, 3], [3, 4],
  [0, 5], [5, 6], [6, 7], [7, 8],
  [5, 9], [9, 10], [10, 11], [11, 12],
  [9, 13], [13, 14], [14, 15], [15, 16],
  [13, 17], [17, 18], [18, 19], [19, 20],
  [0, 17],
];

/** Face oval + brows + eyes + lips, enough to read as a face without closing it. */
const FACE_OVAL = [
  10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365, 379, 378, 400, 377, 152, 148,
  176, 149, 150, 136, 172, 58, 132, 93, 234, 127, 162, 21, 54, 103, 67, 109,
];
const FACE_BROWS = [70, 63, 105, 66, 107, 336, 296, 334, 293, 300];
const FACE_EYES = [33, 160, 158, 133, 153, 144, 362, 385, 387, 263, 373, 380];
const FACE_LIPS = [61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269, 267, 0, 37, 39, 40, 185];

/** Fingertip landmark indexes, highlighted so a pinch is easy to read. */
const FINGERTIPS = new Set([4, 8, 12, 16, 20]);

interface Label {
  text: string;
  tone: 'accent' | 'warn' | 'danger' | 'plain';
}

/**
 * Turn the raw status into one plain-language gesture name. The status carries
 * several overlapping booleans (curl, pinch, at-mouth, in-front), so the order
 * here is the priority order: the most deliberate gesture wins.
 */
function identify(status: GestureStatus): Label[] {
  const labels: Label[] = [];

  // The pause toggle is a gesture in its own right, so it is reported before the
  // hand/face checks: a paused service must still say why nothing is happening.
  const peaceProgress = status.peaceProgress ?? 0;
  if (status.paused) {
    labels.push({
      text: 'GESTURES OFF — still tracking; hold the peace sign again to re-enable',
      tone: 'danger',
    });
  }
  if (peaceProgress > 0) {
    const pct = Math.round(peaceProgress * 100);
    labels.push({
      text: `Peace sign ${pct}% — turning gestures ${status.paused ? 'on' : 'off'}`,
      tone: 'warn',
    });
  }

  // The left hand's own gestures, reported before the right-hand checks: they
  // work with no right hand in frame at all, and until now nothing on this page
  // said whether the pose had been recognised.
  if (status.leftThreePinch) {
    labels.push({
      // The shell draws the switcher as a grid once five or more windows are
      // open, so the gesture has both axes now.
      text: 'Window switcher — slide to move, up/down for rows, release to switch',
      tone: 'accent',
    });
  } else if (status.leftFist) {
    labels.push({ text: 'Left fist — slide sideways to change desktop', tone: 'accent' });
  }

  if (!status.handVisible && !status.faceVisible) {
    labels.push({ text: 'No hand or face', tone: 'plain' });
    return labels;
  }
  if (!status.handVisible) {
    // A hand is in view but it is not the right hand the cursor follows. That is
    // not an error: the left hand drives the desktop swipe on its own. Saying
    // "use your right" made a perfectly usable frame look broken.
    labels.push(
      status.handDetected
        ? { text: 'Left hand — desktop swipe; raise right to point', tone: 'plain' }
        : { text: 'Face only', tone: 'plain' },
    );
    return labels;
  }

  if (status.scrolling) {
    labels.push({ text: 'Scroll — move your hand up or down', tone: 'accent' });
  } else if (status.pinch) {
    const d = status.pinchDistance;
    labels.push({ text: d === null ? 'Pinch' : `Pinch (${d.toFixed(2)})`, tone: 'accent' });
  }
  if (status.atMouth) labels.push({ text: 'Cupped at mouth', tone: 'accent' });
  else if (status.inFront) labels.push({ text: 'Fist in front', tone: 'accent' });
  else if (status.curled) {
    // Closed, but not in either action band: the user needs to know where to
    // move it, otherwise a correct fist reads as "nothing happened".
    labels.push({ text: 'Fist — hold it in front of your chest', tone: 'warn' });
  } else labels.push({ text: 'Open hand', tone: 'plain' });

  if (status.atMouth && status.armed) labels.push({ text: 'Dictation', tone: 'accent' });

  const gaze = status.gaze;
  if (gaze?.target) {
    // Works with or without calibration: the default split already decides
    // which screen the head is turned to.
    labels.push({
      text: gaze.target === 'tablet' ? 'Looking at mobile device' : 'Looking at laptop',
      tone: 'accent',
    });
  } else if (gaze?.mode === 'default' && gaze.yaw != null) {
    labels.push({ text: 'Head between screens', tone: 'plain' });
  }

  return labels;
}

export function GesturesPage({ camera, state, setState }: SharedProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [status, setStatus] = useState<GestureStatus | null>(null);
  const [lastEvent, setLastEvent] = useState<{ kind: string; message: string } | null>(null);
  const [restarting, setRestarting] = useState(false);
  const [restartNote, setRestartNote] = useState<string | null>(null);
  const [gazeNote, setGazeNote] = useState<string | null>(null);

  /**
   * Start or stop the camera service itself.
   *
   * "Enable tracking" is the outer switch: with it off the Python service is not
   * running at all, so the webcam is released and nothing is detected. Gestures
   * are the inner switch (`armed`), which is what a held peace sign flips.
   * Keeping them separate is what lets "it still tracks but the hand does
   * nothing" be a real state rather than a description.
   */
  const tracking = state.gestureTrackingEnabled;
  const [togglingTracking, setTogglingTracking] = useState(false);
  const setTracking = async (next: boolean): Promise<void> => {
    setTogglingTracking(true);
    setGazeNote(null);
    // Optimistic, so the box answers the click before the service has started.
    setState((s) => ({ ...s, gestureTrackingEnabled: next }));
    try {
      await api().setPrefs({ gestureTrackingEnabled: next });
      if (next) {
        const result = await api().gestureStart();
        if (!result.ok) {
          // Keep the preference on. Turning it off here wrote a permanent
          // `false` to disk on a transient failure (camera held by another app,
          // port not released yet), so the next launch skipped the camera and
          // the switch could not recover while the old process still held it.
          // The service has its own busy retries; the error is shown and the
          // user can press Retry camera.
          setGazeNote(result.message);
        }
      } else {
        await api().gestureStop();
      }
    } catch {
      setState((s) => ({ ...s, gestureTrackingEnabled: !next }));
      setGazeNote('Could not change tracking.');
    } finally {
      setTogglingTracking(false);
    }
  };

  /**
   * Arm or disarm hand control.
   *
   * This is the master switch for the hand mouse: when it is off the main
   * process stops moving the real cursor as well as discarding pinch-clicks and
   * fist-grabs. Without a visible switch the app could look alive ("the pointer
   * moves") while every action was silently dropped — which is exactly how the
   * unarmed state was reported. The choice is persisted with the arm/disarm
   * command, and is deliberately independent of whether an iPad is connected.
   */
  const armed = status?.armed ?? false;
  const [arming, setArming] = useState(false);
  const setArmed = async (next: boolean): Promise<void> => {
    setArming(true);
    setGazeNote(null);
    // Optimistic: the Calibrate dialog closes straight after a disarm, and the
    // next click must not still see the old `armed: true` status and refuse.
    setStatus((s) => (s ? { ...s, armed: next } : s));
    try {
      const result = next ? await api().gestureArm() : await api().gestureDisarm();
      if (!result.ok) {
        setStatus((s) => (s ? { ...s, armed: !next } : s));
        setGazeNote(result.message);
        return;
      }
      // The main process persists the preference alongside the arm/disarm, so
      // there is nothing else to write here.
    } catch {
      setStatus((s) => (s ? { ...s, armed: !next } : s));
      setGazeNote('Could not change hand-control arming.');
    } finally {
      setArming(false);
    }
  };

  // Live status arrives at ~12 Hz. Keeping it in state is fine (React batches)
  // but we also mirror it into a ref so the draw loop always paints the newest
  // frame without re-subscribing the animation.
  const statusRef = useRef<GestureStatus | null>(null);
  const lastScrollEventAt = useRef(0);

  useEffect(() => {
    const offs = [
      on('orbit:ev-gesture-status', (next) => {
        statusRef.current = next;
        setStatus(next);
      }),
      on('orbit:ev-gesture-event', (event) => {
        if (event.kind === 'pointer.scroll') {
          const now = performance.now();
          if (now - lastScrollEventAt.current < 100) return;
          lastScrollEventAt.current = now;
        }
        setLastEvent({ kind: event.kind, message: event.message });
      }),
    ];
    return () => offs.forEach((off) => off());
  }, []);

  // Drop the stale frame while a restart is in flight, so the preview cannot
  // keep showing a frozen skeleton from a service that no longer exists.
  useEffect(() => {
    if (camera === 'starting' || camera === 'off' || camera === 'failed') {
      statusRef.current = null;
      setStatus(null);
    }
  }, [camera]);

  const restartCamera = async (): Promise<void> => {
    setRestarting(true);
    setRestartNote(null);
    try {
      const result = await api().gestureRestart();
      setRestartNote(result.ok ? null : result.message);
      if (!result.ok) setRestarting(false);
    } catch {
      setRestartNote('Could not restart the camera.');
      setRestarting(false);
    }
  };

  /**
   * Open the folder holding the persistent log.
   *
   * The app used to keep every diagnostic in the terminal that launched it, so a
   * freeze after that window was closed left no evidence at all. The file is
   * written continuously and rotated, and this is how the user can hand it over.
   */
  const openLogs = async (): Promise<void> => {
    try {
      const result = await api().openLogFolder();
      if (!result.ok) setRestartNote(result.error ?? 'Could not open the log folder.');
    } catch {
      setRestartNote('Could not open the log folder.');
    }
  };

  // The service reports back through the camera state; clear the busy flag once
  // it is no longer starting.
  useEffect(() => {
    if (restarting && camera !== 'starting') setRestarting(false);
  }, [camera, restarting]);

  const calibrateGaze = async (target: GazeTarget): Promise<void> => {
    setGazeNote(null);
    try {
      const result = await api().gestureGazeCalibrate(target);
      setGazeNote(result.ok ? null : result.message);
    } catch {
      setGazeNote('Could not send the gaze calibration request.');
    }
  };

  // ---------------------------------------------------------------------
  // Canvas: draw the landmark skeleton from the coordinate stream.
  // ---------------------------------------------------------------------
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    let raf = 0;
    // What is on the canvas now. Status arrives at about 12 Hz while this loop
    // runs at the display rate, so most frames have nothing new to draw.
    let drawn_status: unknown;
    // Kept by an observer: measuring the element every frame forces layout.
    let cssWidth = 0;
    let cssHeight = 0;
    const observer = new ResizeObserver(([entry]) => {
      cssWidth = entry?.contentRect.width ?? 0;
      cssHeight = entry?.contentRect.height ?? 0;
    });
    observer.observe(canvas);

    const draw = (): void => {
      raf = requestAnimationFrame(draw);
      const dpr = window.devicePixelRatio || 1;
      const w = Math.round(cssWidth * dpr);
      const h = Math.round(cssHeight * dpr);
      if (w === 0 || h === 0) return;
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      } else if (statusRef.current === drawn_status) {
        return;
      }
      drawn_status = statusRef.current;

      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, w, h);

      const current = statusRef.current;
      const [rw, rh] = current?.resolution ?? [0, 0];
      if (!current || !rw || !rh) return;

      // Letterbox the camera aspect ratio inside the canvas box.
      const scale = Math.min(w / rw, h / rh);
      const ox = (w - rw * scale) / 2;
      const oy = (h - rh * scale) / 2;

      // Landmarks are normalised [0,1] against the frame. `tracker.py` already
      // mirrors the frame with `cv2.flip` before MediaPipe sees it, so x is
      // *already* in the user's left/right frame. Flipping again here put the
      // skeleton one way and the pointer dot the other, which read as an
      // inverted cursor: drag left and the dot went right.
      const px = (x: number): number => ox + x * rw * scale;
      const py = (y: number): number => oy + y * rh * scale;

      // `noUncheckedIndexedAccess` is on, so a landmark is `number[]` and its
      // entries may be `undefined`. A point is only usable when both are real.
      type Point = { x: number; y: number };
      const point = (p: number[] | undefined): Point | null => {
        if (!p) return null;
        const [x, y] = p;
        if (typeof x !== 'number' || typeof y !== 'number') return null;
        return { x: px(x), y: py(y) };
      };

      const face = current.landmarks.face;
      const hand = current.landmarks.hand;

      // Face: thin, low-contrast lines. It is context, not the subject.
      if (face.length > 0) {
        ctx.strokeStyle = 'rgba(147, 160, 180, 0.38)';
        ctx.lineWidth = 1 * dpr;
        const polyline = (indexes: number[], close = false): void => {
          ctx.beginPath();
          indexes.forEach((i, n) => {
            const p = point(face[i]);
            if (!p) return;
            if (n === 0) ctx.moveTo(p.x, p.y);
            else ctx.lineTo(p.x, p.y);
          });
          if (close) ctx.closePath();
          ctx.stroke();
        };
        polyline(FACE_OVAL, true);
        polyline(FACE_BROWS);
        polyline(FACE_EYES);
        polyline(FACE_LIPS);
      }

      // Hands: bright accent bones, the subject of the preview.
      //
      // Both hands are drawn. The tracker follows two, and the left one drives
      // the desktop swipe, so hiding it made it look as though only the right
      // hand was ever seen. The driving hand keeps the brighter treatment.
      const drawn = current.landmarks.hands?.length
        ? current.landmarks.hands
        : [{ label: 'Right', points: hand }];

      const drawHand = (points: number[][], driving: boolean): void => {
        if (points.length === 0) return;
        const curling = driving && current.curled;
        const alpha = driving ? 0.9 : 0.5;
        ctx.strokeStyle = driving && current.pinch
          ? 'rgba(92, 225, 196, 0.95)'
          : `rgba(92, 225, 196, ${alpha})`;
        ctx.lineWidth = (driving ? 2 : 1.5) * dpr;
        ctx.lineCap = 'round';
        ctx.beginPath();
        for (const [a, b] of HAND_BONES) {
          const pa = point(points[a]);
          const pb = point(points[b]);
          if (!pa || !pb) continue;
          ctx.moveTo(pa.x, pa.y);
          ctx.lineTo(pb.x, pb.y);
        }
        ctx.stroke();

        for (let i = 0; i < points.length; i += 1) {
          const p = point(points[i]);
          if (!p) continue;
          const tip = FINGERTIPS.has(i);
          ctx.beginPath();
          ctx.arc(p.x, p.y, (tip ? 3.4 : 2.1) * dpr, 0, Math.PI * 2);
          ctx.fillStyle = tip
            ? driving
              ? '#5ce1c4'
              : 'rgba(92, 225, 196, 0.6)'
            : 'rgba(238, 241, 246, 0.85)';
          ctx.fill();
        }

        // Palm-centre marker: the anchor the curl measurement is taken around.
        const palm = point(points[9]);
        if (palm) {
          ctx.beginPath();
          ctx.arc(palm.x, palm.y, 5.5 * dpr, 0, Math.PI * 2);
          ctx.strokeStyle = curling ? 'rgba(245, 184, 92, 0.85)' : 'rgba(92, 225, 196, 0.55)';
          ctx.lineWidth = 1.5 * dpr;
          ctx.stroke();
        }
      };

      // Non-driving hands first, so the cursor hand is never hidden behind one.
      for (const entry of drawn) {
        if (entry.label.toLowerCase() !== 'right') drawHand(entry.points, false);
      }
      for (const entry of drawn) {
        if (entry.label.toLowerCase() === 'right') drawHand(entry.points, true);
      }
      // If no hand carried a usable label, still draw what was detected.
      if (!drawn.some((entry) => entry.label.toLowerCase() === 'right')) {
        drawHand(drawn[0]?.points ?? hand, true);
      }

      // The follow line: palm to cursor. It ends *exactly* at the pointer,
      // because both are drawn from the same value — the line is the
      // explanation of the dot, not a separate estimate.
      if (current.pointer) {
        const [x, y] = current.pointer;
        const cursorX = ox + x * rw * scale;
        const cursorY = oy + y * rh * scale;
        const palm = point(hand[9]);

        if (palm) {
          ctx.save();
          ctx.setLineDash([6 * dpr, 5 * dpr]);
          ctx.strokeStyle = 'rgba(245, 184, 92, 0.7)';
          ctx.lineWidth = 1.5 * dpr;
          ctx.beginPath();
          ctx.moveTo(palm.x, palm.y);
          ctx.lineTo(cursorX, cursorY);
          ctx.stroke();
          ctx.restore();
        }

        // The cursor itself. One dot, drawn once, at the end of the line.
        ctx.beginPath();
        ctx.arc(cursorX, cursorY, 6 * dpr, 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(245, 184, 92, 0.95)';
        ctx.fill();
        ctx.strokeStyle = 'rgba(8, 9, 12, 0.9)';
        ctx.lineWidth = 1.5 * dpr;
        ctx.stroke();
      }
    };

    raf = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, []);

  const labels = status ? identify(status) : [];

  const ready = status !== null;
  // The camera no longer waits for an iPad: it starts with the app. `camera` is
  // the real service state, so the empty preview explains itself honestly.
  const cameraLive = camera === 'live';
  const cameraBooting = camera === 'starting';

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Gestures</h1>
          <p>Live skeleton preview · computed on this laptop · video never leaves this machine.</p>
        </div>
        <div className="actions">
          <span className={`badge ${ready ? 'accent' : 'warn'}`}>
            {ready
              ? status?.armed
                ? 'Tracking · gestures on'
                : 'Tracking · gestures off'
              : camera === 'starting'
                ? 'Camera starting…'
                : 'No data'}
          </span>
          {status?.gaze?.target ? (
            <span className="badge accent" title="Which screen the head is turned to.">
              {status.gaze.target === 'tablet' ? 'Eyes: mobile' : 'Eyes: laptop'}
            </span>
          ) : null}
          <button
            className="btn btn-ghost"
            onClick={() => void calibrateGaze('laptop')}
            disabled={!ready || !status?.faceVisible}
            title="Optional refinement: look at the laptop, then press this. Without it, facing the camera already counts as the laptop."
          >
            Look at laptop
          </button>
          <button
            className="btn btn-ghost"
            onClick={() => void calibrateGaze('tablet')}
            disabled={!ready || !status?.faceVisible}
            title="Optional refinement: turn to the mobile device, then press this. Without it, a large turn either way already counts as the mobile device."
          >
            Look at mobile
          </button>
          <button
            className="btn btn-ghost"
            onClick={() => void restartCamera()}
            disabled={restarting || cameraBooting}
            title="Stop and start the camera service again — use this after a failed start or if another app was holding the webcam"
          >
            {restarting || cameraBooting ? (
              <>
                <BootOrbit label="Starting the camera" /> Starting…
              </>
            ) : (
              'Restart camera'
            )}
          </button>
          <button
            className="btn btn-ghost"
            onClick={() => void openLogs()}
            title="Open the folder with ORBIT's persistent log (orbit.log). Useful if the app ever freezes or a gesture stops responding."
          >
            Open logs
          </button>
        </div>
      </div>

      {/*
        Two switches, in the order they matter: does the camera run at all, and
        does the hand act on what it sees. Holding a peace sign for three seconds
        unticks the second one from the service side, which is what "disable all
        gestures but keep tracking" actually is.
      */}
      <label className="toggle" style={{ marginBottom: 6 }}>
        <input
          type="checkbox"
          checked={tracking}
          disabled={togglingTracking}
          onChange={(e) => void setTracking(e.target.checked)}
        />
        Enable tracking — run the camera and draw the skeleton.
      </label>
      <p style={{ color: 'var(--text-faint)', fontSize: 12, margin: '0 0 14px' }}>
        {tracking
          ? 'The camera service is running. Turning this off releases the webcam completely, so no hand is seen at all.'
          : 'Tracking is off: no camera, no skeleton, no gestures. Turn it on to see your hand in the preview again.'}
      </p>

      <label className="toggle" style={{ marginBottom: 6 }}>
        <input
          type="checkbox"
          checked={armed}
          disabled={!cameraLive || arming}
          onChange={(e) => void setArmed(e.target.checked)}
        />
        Enable gestures — pinch to left-click (hold to drag), raised fist to grab, a peace sign
        (palm at the camera) held three seconds to turn this off.
      </label>
      <p style={{ color: 'var(--text-faint)', fontSize: 12, margin: '0 0 14px' }}>
        {armed
          ? 'Gestures are on. Pinching presses and holds the left mouse button; a fist in front grabs the active window; the left fist slides between desktops. Works with or without a mobile device.'
          : 'Gestures are off. Tracking still runs, so the preview and the diagnostics below keep updating, but no pinch, grab or swipe does anything. Hold a peace sign for three seconds to turn them back on.'}
      </p>

      {restartNote ? (
        <div className="banner bad" style={{ marginBottom: 14 }}>
          <span>{restartNote}</span>
        </div>
      ) : null}

      {status?.cameraDark ? (
        <div className="banner bad" style={{ marginBottom: 14 }}>
          <span>
            The camera is sending black frames (brightness {status.cameraMean.toFixed(0)}/255), so
            no hand can be detected — this is not an empty room. Another app may still hold the
            webcam, or the privacy shutter or lens cover is closed. ORBIT reopens the device
            automatically; if this stays, press Restart camera.
          </span>
          <button
            className="btn btn-sm btn-ghost"
            style={{ marginLeft: 'auto' }}
            onClick={() => void restartCamera()}
            disabled={restarting}
          >
            Restart camera
          </button>
        </div>
      ) : null}

      {gazeNote ? (
        <div className="banner" style={{ marginBottom: 14 }}>
          <span>{gazeNote}</span>
          <button
            className="btn btn-sm btn-ghost"
            style={{ marginLeft: 'auto' }}
            onClick={() => setGazeNote(null)}
          >
            Dismiss
          </button>
        </div>
      ) : null}

      {status && (status.peaceProgress ?? 0) > 0 ? (
        <div className="banner" style={{ marginBottom: 14, display: 'block' }}>
          <span>
            Peace sign held — turning gestures {status.paused ? 'on' : 'off'},{' '}
            {Math.round((status.peaceProgress ?? 0) * 100)}%
          </span>
          <div
            style={{
              height: 4,
              width: '100%',
              background: 'rgba(255,255,255,0.16)',
              marginTop: 8,
              borderRadius: 2,
              overflow: 'hidden',
            }}
            role="progressbar"
            aria-valuenow={Math.round((status.peaceProgress ?? 0) * 100)}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div
              style={{
                height: '100%',
                width: `${Math.min(100, Math.max(0, (status.peaceProgress ?? 0) * 100))}%`,
                background: 'var(--accent)',
                transition: 'width 80ms linear',
              }}
            />
          </div>
        </div>
      ) : null}

      {status?.paused && !status.peaceProgress ? (
        <div className="banner bad" style={{ marginBottom: 14 }}>
          <span>
            Gestures are <strong>paused</strong>: the hand still tracks, but no clicks, drags or
            wheel events are sent. Hold the peace sign for 3 seconds to resume: index and
            middle up, ring and pinky down, palm towards the camera.
          </span>
        </div>
      ) : null}

      <div className="grid-2 gesture-grid">
        <div className="card">
          <h2>
            Camera preview
            <span className="sub">
              {ready
                ? `${status!.resolution[0]}×${status!.resolution[1]} · ${status!.fps} fps`
                : camera === 'failed'
                  ? 'Camera unavailable'
                  : cameraLive
                    ? 'Waiting for the first frame'
                    : 'Starting the camera…'}
            </span>
          </h2>

          <div className="gesture-stage">
            <canvas ref={canvasRef} className="gesture-canvas" aria-label="Camera landmark preview" />
            {!ready ? (
              camera === 'starting' || camera === 'off' ? (
                <div className="gesture-stage-empty is-booting">
                  <CameraBoot />
                </div>
              ) : (
                <div className="gesture-stage-empty">
                  {camera === 'failed'
                    ? state.error?.message ??
                      'The camera could not start. Press Restart camera; the reason will be shown here.'
                    : 'Camera is running. Put a hand in view.'}
                </div>
              )
            ) : null}
          </div>

          <div className="gesture-legend">
            <span>
              <i className="swatch hand" /> Hand
            </span>
            <span>
              <i className="swatch face" /> Face
            </span>
            <span>
              <i className="swatch pointer" /> Pointer
            </span>
            {status?.handVisible ? (
              <span className="mono" style={{ marginLeft: 'auto', color: 'var(--text-faint)' }}>
                conf {status.confidence.toFixed(2)}
              </span>
            ) : null}
          </div>
        </div>

        <div className="card">
          <h2>
            Gesture identification
            <span className="sub">
              {status ? (status.armed ? 'Armed' : 'Not armed') : 'No reading'}
            </span>
          </h2>

          <div className="gesture-labels" aria-live="polite">
            {labels.length > 0 ? (
              labels.map((label) => (
                <span key={label.text} className={`badge ${label.tone === 'plain' ? '' : label.tone}`}>
                  {label.text}
                </span>
              ))
            ) : (
              <span className="badge">—</span>
            )}
          </div>

          <table className="simple" style={{ marginTop: 14 }}>
            <tbody>
              <tr>
                <td>Phase</td>
                <td className="mono">{status?.phase ?? '—'}</td>
              </tr>
              <tr>
                <td>Reason</td>
                <td className="mono">{status?.reason || '—'}</td>
              </tr>
              <tr>
                <td>Finger curl</td>
                <td className="mono">{status ? status.curl.toFixed(2) : '—'}</td>
              </tr>
              <tr>
                <td>Finger curls (2D)</td>
                <td className="mono">
                  {status?.fingerCurls?.length
                    ? status.fingerCurls.map((c) => c.toFixed(2)).join(' / ')
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Finger curls (3D)</td>
                <td className="mono">
                  {status?.fingerCurls3d?.length
                    ? status.fingerCurls3d.map((c) => c.toFixed(2)).join(' / ')
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Hand → mouth</td>
                <td className="mono">{status?.distance != null ? status.distance.toFixed(2) : '—'}</td>
              </tr>
              <tr>
                <td>Pinch distance</td>
                <td className="mono">{status?.pinchDistance != null ? status.pinchDistance.toFixed(2) : '—'}</td>
              </tr>
              {/* The two rows that explain a peace sign that will not fire:
                  no hand showing a V shape, or the pose seen but not held. */}
              <tr>
                <td>Peace pose</td>
                <td className="mono">
                  {status
                    ? status.peaceHand
                      ? `V sign · ${status.peaceHand.toLowerCase()} hand`
                      : status.peacePoseOk
                        ? 'V sign · hand not identified'
                        : 'no V sign'
                    : '—'}
                </td>
              </tr>
              {/* Reach is the one number that says *why* a V sign is not being
                  read: index, middle, ring and pinky, tip-to-wrist in palm
                  lengths. Two near 1.9 and two near 1.0 is a V sign; anything
                  else names the finger that disagrees. */}
              <tr>
                <td>Peace reach</td>
                <td className="mono" title="index · middle · ring · pinky, tip-to-wrist in palm lengths">
                  {status?.peaceReach ? status.peaceReach : '—'}
                </td>
              </tr>
              {/* Orientation is the other half of the pose: the shape alone is
                  the same from behind and sideways, so a sign has to be presented
                  with the palm at the camera and the fingers up. */}
              <tr>
                <td>Peace facing</td>
                <td className="mono">
                  {status && status.peacePalm != null
                    ? `${Math.abs(status.peacePalm).toFixed(2)} ${Math.abs(status.peacePalm) >= 0.35 ? 'palm at camera' : 'edge-on'}${
                        status.peaceTilt != null ? ` · ${Math.round(status.peaceTilt)}° from upright` : ''
                      }`
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Peace hold</td>
                <td className="mono">
                  {status
                    ? `${Math.round((status.peaceProgress ?? 0) * 100)}% · ${status.paused ? 'gestures off' : 'gestures on'}`
                    : '—'}
                </td>
              </tr>
              {/* A refused sign has two very different causes: the shape (index
                  and middle up, ring and pinky down) or the presentation (palm at
                  the camera, upright). The rows above show the numbers; this row
                  states which gate is refusing, in words. */}
              <tr>
                <td>Peace check</td>
                <td className="mono">
                  {status?.peaceShapeOk
                    ? status.peaceBlocked
                      ? `shape ok, refused: ${status.peaceBlocked}`
                      : 'shape ok, presented'
                    : status?.peaceReach
                      ? 'no V shape in frame'
                      : '—'}
                </td>
              </tr>
              {/* The left hand drives the desktop swipe and the switcher, and
                  has no cursor of its own: these rows are its only feedback. */}
              <tr>
                <td>Left hand</td>
                <td className="mono">
                  {status
                    ? status.leftThreePinch
                      ? 'three-finger pinch · switcher open'
                      : status.leftFist
                        ? 'fist · desktop swipe'
                        : 'open'
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Left palm</td>
                <td className="mono">
                  {status?.leftPalmDot != null
                    ? `${status.leftPalmDot.toFixed(2)} · ${status.leftPalmDot < 0 ? 'facing the camera' : 'back towards the camera'}`
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Left → mouth</td>
                <td className="mono">
                  {status?.leftDistance != null
                    ? `${status.leftDistance.toFixed(2)} · ${status.leftInFront ? 'in front' : 'too close to the face'}`
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Pointer</td>
                <td className="mono">
                  {status?.pointer
                    ? `${status.pointer[0].toFixed(2)}, ${status.pointer[1].toFixed(2)}`
                    : '—'}
                  {status?.pointerReason ? ` · ${status.pointerReason}` : ''}
                </td>
              </tr>
              <tr>
                <td>Gestures</td>
                <td className="mono">
                  {status ? (status.armed ? 'on · acting on the hand' : 'off · tracking only') : '—'}
                </td>
              </tr>
              <tr>
                <td>Tracking hand</td>
                <td className="mono">
                  {status?.handLabel
                    ? `${status.handLabel.toLowerCase()}${status.rightHand ? ' · pointer' : ''}`
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Palm position</td>
                <td className="mono">
                  {status?.palm
                    ? `${status.palm[0].toFixed(2)}, ${status.palm[1].toFixed(2)}`
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Palm facing</td>
                <td className="mono">
                  {status?.ray
                    ? `${status.ray.normal[0].toFixed(2)}, ${status.ray.normal[1].toFixed(2)}, ${status.ray.normal[2].toFixed(2)}`
                    : '—'}
                </td>
              </tr>
              <tr>
                <td>Gaze target</td>
                <td className="mono">
                  {status?.gaze?.target === 'tablet'
                    ? 'Mobile'
                    : status?.gaze?.target === 'laptop'
                      ? 'laptop'
                      : status?.gaze?.yaw != null
                        ? 'between (holding last)'
                        : '—'}
                  {status?.gaze?.yaw != null ? ` · ${status.gaze.yaw.toFixed(1)}°` : ''}
                </td>
              </tr>
              <tr>
                <td>Gaze routing</td>
                <td className="mono">
                  {status?.gaze?.mode === 'calibrated'
                    ? status.gaze.laptopYaw != null && status.gaze.tabletYaw != null
                      ? `calibrated · laptop ${status.gaze.laptopYaw.toFixed(0)}° / mobile ${status.gaze.tabletYaw.toFixed(0)}°`
                      : 'calibrated'
                    : status?.gaze?.mode === 'invalid'
                      ? 'invalid anchors — look at each screen again'
                      : status?.gaze
                        ? 'default · face the laptop, or turn away for the mobile device'
                        : '—'}
                </td>
              </tr>
              <tr>
                <td>Hand / face</td>
                <td className="mono">
                  {status ? `${status.handVisible ? 'yes' : 'no'} / ${status.faceVisible ? 'yes' : 'no'}` : '—'}
                </td>
              </tr>
              <tr>
                <td>Frames</td>
                <td className="mono">{status?.frames ?? 0}</td>
              </tr>
              <tr>
                <td>Camera brightness</td>
                <td className="mono">
                  {status && status.cameraMean >= 0
                    ? `${status.cameraMean.toFixed(0)}/255${status.cameraDark ? ' — black' : ''}`
                    : '—'}
                </td>
              </tr>
            </tbody>
          </table>

          <h2 style={{ marginTop: 18 }}>Last gesture</h2>
          {lastEvent ? (
            <div className="mono" style={{ color: 'var(--text-dim)' }}>
              <span className="badge accent">{lastEvent.kind}</span> {lastEvent.message}
            </div>
          ) : (
            <div className="empty" style={{ padding: '10px 0' }}>
              No gesture detected yet.
            </div>
          )}

          {status?.error ? <div className="banner bad" style={{ marginTop: 14 }}>{status.error}</div> : null}
        </div>
      </div>

    </>
  );
}
