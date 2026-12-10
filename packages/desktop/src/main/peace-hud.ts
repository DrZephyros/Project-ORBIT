import { BrowserWindow, screen } from 'electron';
import { log } from './log.js';

/**
 * The peace-sign indicator.
 *
 * Requested: "if I make a peace sign with either hand, there should be an
 * indicator that goes on the top right of my screen and once I hold it for 5
 * seconds it should disable all gestures."
 *
 * The hold is the whole problem: before this, nothing on screen changed
 * while the pose was being held, so a hold that was recognised and a hold that
 * was not looked identical - the same "did it even see me?" gap the left-hand
 * overlay exists to close. The counter is per-frame, so it also shows *whether*
 * the pose is being recognised at all (no pill = the hand is not being read as
 * a peace sign, instead of "the timer must be broken").
 *
 * Positioned top-right of the primary display, away from the bottom-centre
 * left-hand pill and from the carried-window ring. Transparent, click-through
 * and never focused, like the other overlays: it must not take a click from the
 * window underneath it.
 */

const WIDTH = 320;
const HEIGHT = 96;
/** Distance from the top and right edges of the work area, in DIP. */
const MARGIN = 18;
/** How long a committed toggle stays on screen, so it cannot be missed. */
const FLASH_MS = 1600;
/** Linger after the pose is released, so a dropped frame does not blink it. */
const LINGER_MS = 420;

const PAGE = `<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  html, body {
    width: 100%; height: 100%; overflow: hidden; background: transparent;
    font-family: "Segoe UI Variable Display", "Segoe UI", system-ui, sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  #root {
    position: absolute; inset: 0; display: flex; align-items: center;
    justify-content: flex-end; opacity: 0; transition: opacity 120ms ease;
  }
  #root.on { opacity: 1; }
  .pill {
    display: flex; align-items: center; gap: 12px;
    width: 100%;
    padding: 12px 16px;
    border-radius: 16px;
    background: rgba(16, 17, 22, 0.86);
    border: 1px solid rgba(255, 255, 255, 0.12);
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.42);
    color: #f5f5f7;
    backdrop-filter: blur(14px);
  }
  .dot {
    width: 10px; height: 10px; border-radius: 50%; flex: none;
    background: #f5b85c;
    box-shadow: 0 0 12px rgba(245, 184, 92, 0.85);
  }
  .body { flex: 1; min-width: 0; }
  .label {
    font-size: 12px; font-weight: 600; letter-spacing: 0.08em;
    text-transform: uppercase; color: #fcd9a0;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .sub { font-size: 12px; color: rgba(245, 245, 247, 0.7); margin-top: 3px; }
  .track {
    position: relative; height: 4px; margin-top: 9px; border-radius: 999px;
    background: rgba(255, 255, 255, 0.12); overflow: hidden;
  }
  .fill {
    position: absolute; inset: 0 auto 0 0; width: 0%;
    background: linear-gradient(90deg, #f5b85c, #f97316);
    transition: width 90ms linear;
  }
  /* The toggle itself: the pill turns solid so "it worked" is unmistakable. */
  #root.flash .pill {
    background: rgba(16, 17, 22, 0.96);
    border-color: rgba(245, 184, 92, 0.75);
  }
  #root.flash .fill { width: 100% !important; }
  #root.off .dot { background: #6b7280; box-shadow: none; }
  #root.off .label { color: #cbd5e1; }
</style>
</head>
<body>
  <div id="root">
    <div class="pill">
      <div class="dot"></div>
      <div class="body">
        <div class="label" id="label">PEACE SIGN</div>
        <div class="sub" id="sub">hold to turn gestures off</div>
        <div class="track"><div class="fill" id="fill"></div></div>
      </div>
    </div>
  </div>
<script>
  var root = document.getElementById('root');
  var label = document.getElementById('label');
  var sub = document.getElementById('sub');
  var fill = document.getElementById('fill');
  var flashTimer = null;

  /* While the pose is held: how far through the hold we are. */
  function progress(pct, armed) {
    if (flashTimer) return;
    root.className = 'on' + (armed ? '' : ' off');
    label.textContent = armed ? 'PEACE SIGN - TURNING OFF' : 'PEACE SIGN - TURNING ON';
    sub.textContent = Math.round(pct) + '% \u00b7 keep holding, or drop your hand to cancel';
    fill.style.width = Math.max(0, Math.min(100, pct)) + '%';
  }

  function flash(title, detail, armed) {
    if (flashTimer) clearTimeout(flashTimer);
    root.className = 'on flash' + (armed ? '' : ' off');
    label.textContent = title;
    sub.textContent = detail;
    fill.style.width = '100%';
    flashTimer = setTimeout(function () {
      flashTimer = null;
      root.className = '';
    }, ${FLASH_MS});
  }

  function hide() {
    if (flashTimer) return;
    root.className = '';
  }

  window.hud = { progress: progress, flash: flash, hide: hide };
  hide();
</script>
</body>
</html>`;

class PeaceHud {
  private win: BrowserWindow | null = null;
  private loaded = false;
  /** The last percent drawn, so identical frames are not re-sent at 12 Hz. */
  private lastPct = -1;
  private lastArmed: boolean | null = null;
  private visible = false;
  private hideTimer: NodeJS.Timeout | null = null;
  private pendingScript: string | null = null;

  /**
   * Draw the hold counter. `progress` is 0..1; 0 hides it (after a short
   * linger) unless a toggle flash is still on screen.
   */
  peace(progress: number, armed: boolean): void {
    const p = Math.max(0, Math.min(1, progress));
    if (p <= 0) {
      if (!this.visible) return;
      this.visible = false;
      this.lastPct = -1;
      this.lastArmed = null;
      if (this.hideTimer) clearTimeout(this.hideTimer);
      this.hideTimer = setTimeout(() => {
        this.hideTimer = null;
        if (!this.visible) this.run('window.hud && hud.hide()');
      }, LINGER_MS);
      this.hideTimer.unref?.();
      return;
    }
    if (this.hideTimer) {
      clearTimeout(this.hideTimer);
      this.hideTimer = null;
    }
    const pct = Math.round(p * 100);
    if (this.visible && pct === this.lastPct && armed === this.lastArmed) return;
    this.visible = true;
    this.lastPct = pct;
    this.lastArmed = armed;
    this.run(`window.hud && hud.progress(${pct}, ${armed ? 'true' : 'false'})`);
  }

  /** Announce a committed toggle: the hold completed. */
  flash(armed: boolean): void {
    this.visible = false;
    this.lastPct = -1;
    this.lastArmed = null;
    if (this.hideTimer) {
      clearTimeout(this.hideTimer);
      this.hideTimer = null;
    }
    const title = armed ? 'GESTURES ON' : 'GESTURES OFF';
    const detail = armed ? 'hand control is back' : 'still tracking - the hand does nothing';
    this.run(`window.hud && hud.flash(${JSON.stringify(title)}, ${JSON.stringify(detail)}, ${armed ? 'true' : 'false'})`);
  }

  destroy(): void {
    if (this.hideTimer) {
      clearTimeout(this.hideTimer);
      this.hideTimer = null;
    }
    const win = this.win;
    this.win = null;
    this.loaded = false;
    this.visible = false;
    this.pendingScript = null;
    if (win && !win.isDestroyed()) win.destroy();
  }

  private run(script: string): void {
    const win = this.ensure();
    if (!win) return;
    if (!this.loaded) {
      this.pendingScript = script;
      return;
    }
    win.webContents.executeJavaScript(script, true).catch(() => undefined);
  }

  private ensure(): BrowserWindow | null {
    if (this.win && !this.win.isDestroyed()) return this.win;
    const display = screen.getPrimaryDisplay();
    const x = Math.round(display.workArea.x + display.workArea.width - WIDTH - MARGIN);
    const y = Math.round(display.workArea.y + MARGIN);
    try {
      const win = new BrowserWindow({
        x,
        y,
        width: WIDTH,
        height: HEIGHT,
        frame: false,
        transparent: true,
        resizable: false,
        movable: false,
        minimizable: false,
        maximizable: false,
        skipTaskbar: true,
        focusable: false,
        hasShadow: false,
        show: false,
        backgroundColor: '#00000000',
        webPreferences: { contextIsolation: true, nodeIntegration: false },
      });
      win.setIgnoreMouseEvents(true, { forward: false });
      win.setAlwaysOnTop(true, 'screen-saver');
      win.setVisibleOnAllWorkspaces(true);
      this.win = win;
      this.loaded = false;
      void win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(PAGE)}`);
      win.webContents.once('did-finish-load', () => {
        this.loaded = true;
        const pending = this.pendingScript;
        this.pendingScript = null;
        if (pending) this.run(pending);
      });
      win.once('ready-to-show', () => win.showInactive());
      win.on('closed', () => {
        this.win = null;
        this.loaded = false;
      });
      log.info('hud', 'Peace-sign overlay created.');
      return win;
    } catch (error) {
      log.warn('hud', 'Could not create the peace-sign overlay.', error);
      return null;
    }
  }
}

let instance: PeaceHud | null = null;

/** The peace-sign overlay, created on first use. */
export function peaceHud(): PeaceHud {
  if (!instance) instance = new PeaceHud();
  return instance;
}

export type { PeaceHud };
