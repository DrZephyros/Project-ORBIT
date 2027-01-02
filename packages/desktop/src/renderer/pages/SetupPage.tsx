import { useCallback, useEffect, useRef, useState } from 'react';
import type { SharedProps } from '../App.js';
import { BootOrbit } from '../components/BootOrbit.js';
import { api } from '../env.js';

/**
 * Setup / pairing — the only thing the user has to do.
 *
 * The QR code is drawn locally from the pairing URL — no third-party QR service
 * sees the address or the code. The camera starts with the app; a window only
 * reaches the iPad when a grab is released while looking at it, so connecting
 * lands the iPad on its standby clock rather than pushing content at it.
 */
export function SetupPage({ state, setActiveReceiver, revokeReceiver }: SharedProps) {
  const [countdown, setCountdown] = useState(0);
  const [qr, setQr] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [touchControl, setTouchControl] = useState(true);
  useEffect(() => {
    void api().getPrefs().then((prefs: { touchControl: boolean }) => setTouchControl(prefs.touchControl));
  }, []);
  /** Which kind of device the user is pairing right now. */
  const [deviceKind, setDeviceKind] = useState<'ipad' | 'laptop'>('ipad');
  /**
   * The `expiresAt` we have already auto-refreshed, so one dead code is fetched
   * once. Without this the countdown re-renders every second and fires a request
   * per tick.
   */
  const refreshedFor = useRef<number | null>(null);
  /** One fallback pairing request if the welcome frame never arrives. */
  const askedForCode = useRef(false);

  useEffect(() => {
    if (!state.pairing) {
      setCountdown(0);
      return;
    }
    const tick = (): void => setCountdown(Math.max(0, Math.round((state.pairing!.expiresAt - Date.now()) / 1000)));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [state.pairing]);

  // Local QR rendering. The payload is the receiver URL with the code in the
  // fragment, so the iPad can prefill it without an extra round trip. QR
  // encoding happens in the main process: no third-party service ever sees the
  // address or the pairing code.
  useEffect(() => {
    if (!state.pairing) {
      setQr(null);
      return;
    }
    let cancelled = false;
    void api()
      .renderQr(state.pairing.qrPayload)
      .then((dataUrl: string) => {
        if (!cancelled) setQr(dataUrl);
      })
      .catch(() => {
        if (!cancelled) setQr(null);
      });
    return () => {
      cancelled = true;
    };
  }, [state.pairing]);

  const receivers = state.session?.receivers ?? [];
  const connected = receivers.length > 0;
  const isLaptop = deviceKind === 'laptop';
  // A second laptop needs HTTPS too: browsers block the camera on a plain LAN
  // address, and without its camera there is no gaze handoff or window drop.
  const laptopUrl = state.pairing?.url.split('#')[0];
  const certUrl = pairingCertUrl(state.pairing?.url);
  // Derived from the clock, not from `countdown`, which starts at 0 for one
  // render before the first tick and would look like an expired code on mount.
  const expired = state.pairing !== null && state.pairing.expiresAt <= Date.now();

  /**
   * Ask the server for a replacement code.
   *
   * Reported: "when a code expires there is no way to get a new one." A code is
   * valid for five minutes and is single use, and the server only ever pushed
   * codes on its own initiative - so once the countdown reached 0:00 the page sat
   * there for good and the only way to pair was to restart the app.
   */
  const requestNewCode = useCallback(async (): Promise<void> => {
    setBusy(true);
    try {
      const result = await api().newPairingCode();
      setNote(result.ok ? null : result.message);
    } catch {
      setNote('Could not reach the local server. Is ORBIT still running?');
    } finally {
      setBusy(false);
    }
  }, []);

  // Fetch a replacement the moment the code runs out, so the page is never a
  // dead end. The button below does the same thing on demand, which also covers
  // the case where the user has the QR open on the iPad and wants a new one
  // before it expires.
  useEffect(() => {
    if (!expired || !state.pairing) return;
    if (refreshedFor.current === state.pairing.expiresAt) return;
    refreshedFor.current = state.pairing.expiresAt;
    void requestNewCode();
  }, [expired, state.pairing, requestNewCode]);

  /**
   * Recover from a missed welcome frame.
   *
   * The server pushes a pairing offer on `desktop.hello`, but a reconnect can
   * land in the narrow window between the socket opening and the welcome being
   * written. The page then sat on "Code unavailable" forever with a live
   * server. Ask once when the link is genuinely online and no offer exists.
   */
  useEffect(() => {
    if (state.link !== 'online' || state.pairing || askedForCode.current) return;
    askedForCode.current = true;
    const timer = window.setTimeout(() => {
      void requestNewCode();
    }, 1200);
    return () => window.clearTimeout(timer);
  }, [state.link, state.pairing, requestNewCode]);

  useEffect(() => {
    if (state.pairing) askedForCode.current = false;
  }, [state.pairing]);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{isLaptop ? 'Connect a laptop' : 'Connect a mobile device'}</h1>
          <p>
            {isLaptop
              ? 'Open the address below in a browser on the other laptop, then enter the six-digit code. That tab becomes a second display — no QR scanner needed.'
              : 'Scan the QR code or open the address on a phone or tablet. It carries the code, so pairing starts on its own. The device then shows a standby clock until you grab a window and open your hand while looking at it.'}
          </p>
        </div>
        <div className="actions">
          <span className={`badge ${connected ? 'accent' : ''}`}>
            {connected ? '1 second device connected' : 'Waiting'}
          </span>
        </div>
      </div>

      <div className="device-switch" role="tablist" aria-label="Device to connect">
        <button
          role="tab"
          aria-selected={deviceKind === 'ipad'}
          className={deviceKind === 'ipad' ? 'is-active' : ''}
          onClick={() => setDeviceKind('ipad')}
        >
          Mobile
        </button>
        <button
          role="tab"
          aria-selected={deviceKind === 'laptop'}
          className={deviceKind === 'laptop' ? 'is-active' : ''}
          onClick={() => setDeviceKind('laptop')}
        >
          Laptop
        </button>
      </div>

      {state.link !== 'online' ? (
        <div className="banner" style={{ marginBottom: 14 }}>
          <BootOrbit label="Connecting to the ORBIT server" />
          <span style={{ marginLeft: 12 }}>
            Starting the local ORBIT server and opening the desktop signalling socket…
          </span>
        </div>
      ) : null}

      <div className="card">
        <h2>
          {isLaptop ? 'Laptop pairing' : 'Mobile pairing'}
          <span className="sub">
            {connected ? 'Disconnect it to pair a different one' : 'One phone, tablet or laptop'}
          </span>
        </h2>
        <div className={`pair-grid${isLaptop ? ' laptop' : ''}`}>
          {isLaptop ? null : (
          <div className="qr" aria-label="Pairing QR code">
            {qr ? (
              <img src={qr} alt="Scan to open the ORBIT receiver" />
            ) : !state.pairing ? (
              <div className="setup-boot">
                <BootOrbit label="Getting the pairing code" />
                <span>
                  {state.link === 'online' ? 'Getting a pairing code…' : 'Starting the local server…'}
                </span>
              </div>
            ) : (
              <span style={{ color: '#666', fontSize: 12 }}>Code unavailable</span>
            )}
          </div>
          )}

          <div>
            <div className="code" aria-live="polite">
              {state.pairing?.code ?? '——————'}
            </div>
            <div className="code-meta">
              {!state.pairing
                ? 'Waiting for the local server to offer a code.'
                : expired
                  ? 'This code has expired. A new one is being issued — or press “New code”.'
                  : `Expires in ${Math.floor(countdown / 60)}:${String(countdown % 60).padStart(2, '0')} · changes after each pairing`}
            </div>

            <div className="url-row" style={{ marginTop: 14 }}>
              <span className="val">
                {isLaptop
                  ? laptopUrl ?? (state.link === 'online' ? 'Getting the local address…' : 'Starting the local server…')
                  : state.pairing?.url ??
                    (state.link === 'online' ? 'Getting the local address…' : 'Starting the local server…')}
              </span>
              <button
                className="btn btn-sm btn-ghost"
                onClick={async () => {
                  if (!state.pairing) return;
                  await navigator.clipboard.writeText(
                    isLaptop
                      ? `${laptopUrl ?? state.pairing.plainUrl ?? state.pairing.url}#c=${state.pairing.code}`
                      : state.pairing.url,
                  );
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1600);
                }}
                disabled={!state.pairing}
              >
                {copied ? 'Copied' : isLaptop ? 'Copy link' : 'Copy'}
              </button>
              <button
                className="btn btn-sm btn-ghost"
                onClick={() => void api().openReceiverPage(isLaptop ? laptopUrl : undefined)}
                disabled={!state.pairing}
              >
                Open
              </button>
              <button
                className="btn btn-sm btn-ghost"
                onClick={() => void requestNewCode()}
                disabled={busy || state.link !== 'online'}
                title="Replace this code with a fresh five minute one"
              >
                {busy ? 'Issuing…' : 'New code'}
              </button>
            </div>

            {note && (
              <p className="note" style={{ marginTop: 10 }}>
                {note}
              </p>
            )}

            <ol className="steps" style={{ marginTop: 18 }}>
              <li className="done">ORBIT is running on this laptop.</li>
              {isLaptop ? (
                <>
                  <li>On the other laptop, open the address above in Chrome, Edge or Safari. Accept the
                    certificate warning once (Advanced → Proceed), then allow the camera and microphone.</li>
                  <li>Type the six-digit code, or paste the copied link — it carries the code.</li>
                  <li>
                    That tab becomes your second display. Drag windows to it with a fist, and
                    switch between its windows from the device strip.
                  </li>
                </>
              ) : (
                <>
                  <li>On your phone or tablet, open the address above.</li>
                  <li>Scan the QR code — it carries the code, so pairing starts by itself.</li>
                  <li>
                    That is it — the device shows a standby clock, and its camera starts for
                    gestures.
                  </li>
                </>
              )}
            </ol>

            {!isLaptop && (
              <p className="note" style={{ marginTop: 12 }}>
                First visit on a phone or tablet? The browser may warn that the ORBIT
                certificate is not trusted. That warning is expected for a local device — tap
                Advanced → Proceed once, or install the certificate below to stop it appearing.
              </p>
            )}

            {certUrl && (
              <p className="note" style={{ marginTop: 12 }}>
                Phones and tablets use HTTPS for camera access, so the first visit may show a
                certificate warning once. Tap <strong>Advanced → Proceed</strong>, or install the
                ORBIT certificate here: <span className="val">{certUrl}</span> (iOS: Settings →
                General → About → Certificate Trust Settings → turn on “ORBIT Local CA”). A
                second laptop uses HTTPS as well, so that its camera can take part in handoff.
              </p>
            )}
          </div>
        </div>
      </div>

      <div className="card">
        <h2>
          Connected devices
          <span className="sub">One secondary device</span>
        </h2>
        {receivers.length === 0 ? (
          <p className="note">No devices connected yet.</p>
        ) : (
          <ul className="list-plain">
            {receivers.map((receiver) => {
              const active = state.activeReceiverId === receiver.id;
              return (
                <li key={receiver.id} className={active ? 'device-row is-active' : 'device-row'}>
                  <span>
                    <strong>{receiver.kind === 'ipad' ? 'Mobile' : 'Laptop'}</strong>
                    {' · '}
                    {receiver.name}
                    {' · '}
                    <span className="val">{receiver.origin}</span>
                  </span>
                  <button
                    className={`btn btn-sm ${active ? 'btn-primary' : 'btn-ghost'}`}
                    onClick={() => setActiveReceiver(receiver.id)}
                    title="Send the next window you grab to this device."
                  >
                    {active ? 'Receiving' : 'Send here'}
                  </button>
                  <button
                    className="btn btn-sm btn-danger"
                    onClick={() => void revokeReceiver(receiver.id)}
                    title="Revoke this device. It needs a new code to connect again."
                  >
                    Disconnect
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        <p className="note" style={{ marginTop: 10 }}>
          ORBIT pairs with one secondary device, so a look or a carried window always has
          exactly one place to go.
        </p>
      </div>

      <div className="card">
        <h2>iPad touch control</h2>
        <label>
          <input
            type="checkbox"
            checked={touchControl}
            onChange={(e) => {
              setTouchControl(e.target.checked);
              void api().setPrefs({ touchControl: e.target.checked });
            }}
          />{' '}
          Let a paired iPad move the mouse, click, scroll and type on this laptop
        </label>
      </div>

      <div className="card">
        <h2>What happens, and what does not</h2>
        <ul className="list-plain">
          <li>Connecting starts the camera and puts the iPad on a standby clock. Nothing is pushed to it yet.</li>
          <li>Pick a window on the Workspace tab, grab it with a fist, then open your hand while looking at the iPad to send it over.</li>
          <li>Open your hand while looking at the laptop and nothing moves — the window stays where it is.</li>
          <li>Closing a panel stops sharing that window — it never closes the application.</li>
          <li>No file deletion, and no access to passwords, banking, private mail or credentials.</li>
        </ul>
      </div>
    </>
  );
}

/**
 * Plain-HTTP URL that serves the local CA, derived from the receiver URL.
 *
 * It must be HTTP: the HTTPS side is exactly what Safari may be refusing to
 * trust. The port matches the server's default plain-HTTP helper port.
 */
function pairingCertUrl(receiverUrl: string | undefined): string | null {
  if (!receiverUrl) return null;
  try {
    const url = new URL(receiverUrl);
    return `http://${url.hostname}:8788/cert`;
  } catch {
    return null;
  }
}
