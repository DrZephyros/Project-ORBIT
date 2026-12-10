/**
 * Windows system-pointer driver.
 *
 * Electron can move its own window's DOM cursor, but it has no API for the real
 * OS pointer. This module owns a small, persistent PowerShell helper that calls
 * `SetCursorPos` and `mouse_event` in user32.dll. One helper is spawned for the
 * life of the app: spawning PowerShell per frame would cost ~1 s and make the
 * cursor unusable.
 *
 * Everything here is deliberately dumb: the caller supplies physical screen
 * pixels. DPI and display selection stay in the Electron main process, where
 * `screen.dipToScreenPoint` knows the real layout.
 */

import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { mkdirSync, writeFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { holdWhilePressed } from './click-hold.js';
import { log } from './log.js';

/**
 * The helper compiled by PowerShell on startup. Keep it free of backticks and
 * `${...}`: it lives inside a TypeScript template literal and inside a
 * PowerShell here-string, so those sequences would be interpreted by one of the
 * layers instead of reaching user32.
 */
export const POINTER_AGENT_SOURCE = String.raw`
$ErrorActionPreference = 'Stop'
# UI Automation, used to tell whether a text field has focus. Loaded before the
# C# below so HasFocusedTextField can reference the AutomationElement types.
try { Add-Type -AssemblyName UIAutomationClient } catch { }
try { Add-Type -AssemblyName UIAutomationTypes } catch { }
# -ReferencedAssemblies matters: Add-Type does not pick up the UIAutomation
# assemblies from the types referenced in the source, so without this the
# HasFocusedTextField method fails to compile with "System.Windows.Automation
# does not exist" and the whole helper never reaches READY.
Add-Type -Language CSharp -ReferencedAssemblies 'UIAutomationClient','UIAutomationTypes','WindowsBase' @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class OrbitMouse {
  [StructLayout(LayoutKind.Sequential)]
  public struct RECT {
    public int Left;
    public int Top;
    public int Right;
    public int Bottom;
  }

  public class WindowInfo {
    public IntPtr Handle;
    public int Left;
    public int Top;
    public int Right;
    public int Bottom;
    public bool Zoomed;
  }

  [DllImport("user32.dll", SetLastError = true)]
  public static extern bool SetCursorPos(int X, int Y);

  [DllImport("user32.dll", SetLastError = true)]
  public static extern void mouse_event(uint dwFlags, int dx, int dy, uint dwData, UIntPtr dwExtraInfo);

  [StructLayout(LayoutKind.Sequential)]
  public struct POINT {
    public int X;
    public int Y;
  }

  [DllImport("user32.dll")]
  public static extern bool GetCursorPos(out POINT p);

  [DllImport("user32.dll")]
  public static extern IntPtr WindowFromPoint(POINT p);

  [DllImport("user32.dll")]
  public static extern IntPtr GetAncestor(IntPtr hWnd, uint flags);

  [DllImport("user32.dll", SetLastError = true)]
  public static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

  [DllImport("user32.dll", SetLastError = true)]
  public static extern IntPtr SendMessageTimeout(
    IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam, uint flags, uint timeout, out IntPtr result);

  [DllImport("user32.dll", SetLastError = true)]
  public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr dpiContext);

  [DllImport("user32.dll")]
  public static extern IntPtr GetForegroundWindow();

  [DllImport("user32.dll")]
  public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

  [DllImport("user32.dll")]
  public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

  [DllImport("user32.dll")]
  public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

  [DllImport("user32.dll")]
  public static extern bool IsZoomed(IntPtr hWnd);

  [DllImport("user32.dll")]
  public static extern bool IsIconic(IntPtr hWnd);

  [DllImport("user32.dll")]
  public static extern bool IsWindowVisible(IntPtr hWnd);

  [DllImport("user32.dll")]
  public static extern bool IsWindow(IntPtr hWnd);

  [DllImport("user32.dll")]
  public static extern int GetWindowTextLength(IntPtr hWnd);

  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

  [DllImport("user32.dll")]
  public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

  [DllImport("user32.dll")]
  public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

  [DllImport("user32.dll")]
  public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);

  [ComImport]
  [Guid("a5cd92ff-29be-454c-8d04-d82879fb3f1b")]
  [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IVirtualDesktopManager {
    [PreserveSig] int IsWindowOnCurrentVirtualDesktop(IntPtr topLevelWindow, out bool onCurrentDesktop);
    [PreserveSig] int GetWindowDesktopId(IntPtr topLevelWindow, out Guid desktopId);
    [PreserveSig] int MoveWindowToDesktop(IntPtr topLevelWindow, ref Guid desktopId);
  }

  [ComImport]
  [Guid("aa509086-5ca9-4c25-8f95-589d3c07b48a")]
  class VirtualDesktopManagerCom { }

  public static readonly Guid VIRTUAL_DESKTOP_MANAGER_CLSID =
    new Guid("aa509086-5ca9-4c25-8f95-589d3c07b48a");

  public const uint LEFTDOWN = 0x0002;
  public const uint LEFTUP = 0x0004;
  public const uint MOUSEEVENTF_WHEEL = 0x0800;
  public const uint KEYEVENTF_KEYUP = 0x0002;
  public const byte VK_LWIN = 0x5B;
  public const byte VK_MENU = 0x12;
  // VK_TAB and VK_SHIFT already exist further down the class (the named-key
  // block), and C# rejects a second definition - which made the whole helper
  // fail to compile, taking every pointer gesture with it.
  public const byte VK_CONTROL = 0x11;
  public const byte VK_LEFT = 0x25;
  public const byte VK_RIGHT = 0x27;
  public const byte VK_H = 0x48;
  public const byte VK_V = 0x56;
  public const byte VK_A = 0x41;
  public const uint SWP_NOSIZE = 0x0001;
  public const uint SWP_NOZORDER = 0x0004;
  public const uint SWP_NOACTIVATE = 0x0010;
  public const int SW_RESTORE = 9;

  /**
   * Switch virtual desktop, exactly like the four-finger trackpad swipe.
   *
   * Windows has no public API for the gesture itself; the trackpad driver sends
   * Win+Ctrl+Left/Right, and so do we. The modifiers are pressed around the
   * arrow and always released, even if the arrow send fails, so a stuck Windows
   * key cannot swallow the user's next shortcut.
   */
  // -- window switcher (Alt+Tab held open) ---------------------------------
  //
  // The shell's own switcher is used rather than an imitation of it: it already
  // lists every window in the order the user knows, it draws itself, and letting
  // go of Alt activates the highlighted window. All this has to do is hold Alt and
  // tap Tab, which is exactly what a person does.

  /** Open the switcher: Alt down, then one Tab. */
  public static void CycleBegin() {
    keybd_event(VK_MENU, 0, 0, UIntPtr.Zero);
    keybd_event(VK_TAB, 0, 0, UIntPtr.Zero);
    keybd_event(VK_TAB, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
  }

  /**
   * Move the highlight one step. Backward wraps a Tab in Shift.
   *
   * axis == 0 is the row the switcher opens on (Tab / Shift+Tab). Anything else is
   * a *row* move, Up or Down, because with five or more windows the shell draws
   * the switcher as a grid and Tab only walks along one row - the second row was
   * simply unreachable by the gesture:
   *
   *   "it works for the first row, I can scroll left and right, but it doesn't
   *    work on the rows below it. I should be able to move up and down as well."
   *
   * The arrows are only sent while Alt is held, so they move the switcher's
   * highlight rather than the focused window. Verified against the real shell by
   * tools/switcher-probe.py: with Alt held, Up, Down and Right each activate a
   * different window.
   */
  public static void CycleStep(int direction, int axis) {
    if (axis != 0) {
      // The grid grows downwards, so "next row" is Down.
      byte arrow = direction < 0 ? VK_UP : VK_DOWN;
      keybd_event(arrow, 0, 0, UIntPtr.Zero);
      keybd_event(arrow, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
      return;
    }
    bool back = direction < 0;
    if (back) keybd_event(VK_SHIFT, 0, 0, UIntPtr.Zero);
    keybd_event(VK_TAB, 0, 0, UIntPtr.Zero);
    keybd_event(VK_TAB, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    if (back) keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
  }

  /** Commit: release Alt, which activates the highlighted window. */
  public static void CycleEnd() {
    keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
  }

  public static void Desktop(int direction) {
    byte arrow = direction < 0 ? VK_LEFT : VK_RIGHT;
    keybd_event(VK_LWIN, 0, 0, UIntPtr.Zero);
    keybd_event(VK_CONTROL, 0, 0, UIntPtr.Zero);
    try {
      keybd_event(arrow, 0, 0, UIntPtr.Zero);
      keybd_event(arrow, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    } finally {
      keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
      keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    }
  }

  /**
   * Toggle Windows voice typing, the same thing Win+H does.
   *
   * Dictation used to be a gesture with nothing behind it: the service emitted
   * dictation.start and the desktop passed it to the renderer, which ignored
   * it. Tapping Win+H is the honest implementation — it uses the dictation
   * engine Windows already has, including its own microphone and language
   * settings, instead of inventing a second one.
   *
   * The key is tapped rather than held so it cannot stick.
   */
  /**
   * True when a control that accepts typing currently has keyboard focus.
   *
   * This is what makes dictation behave like WisprFlow rather than a raw Win+H
   * toggle: with a field focused the transcription should be *pasted into it*,
   * and with nothing focused it should go to the clipboard instead of being
   * typed into whatever window happens to be in front.
   *
   * Read through UI Automation, which reports the real focused element across
   * Win32, WinUI and Electron apps alike. Falls back to "no field" on any error
   * so a failure can never leave the user's text typed somewhere unexpected.
   */
  public static bool HasFocusedTextField() {
    try {
      var focused = System.Windows.Automation.AutomationElement.FocusedElement;
      if (focused == null) return false;
      var patterns = focused.GetSupportedPatterns();
      foreach (var p in patterns) {
        var name = p.ProgrammaticName ?? string.Empty;
        if (name.IndexOf("Value", StringComparison.OrdinalIgnoreCase) >= 0) return true;
        if (name.IndexOf("Text", StringComparison.OrdinalIgnoreCase) >= 0) return true;
      }
      var ct = focused.Current.ControlType;
      if (ct == System.Windows.Automation.ControlType.Edit) return true;
      if (ct == System.Windows.Automation.ControlType.Document) return true;
      return false;
    } catch {
      return false;
    }
  }

  /** Paste whatever is on the clipboard into the focused control (Ctrl+V). */
  public static void PasteKeys() {
    keybd_event(VK_CONTROL, 0, 0, UIntPtr.Zero);
    try {
      keybd_event(VK_V, 0, 0, UIntPtr.Zero);
      keybd_event(VK_V, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    } finally {
      keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    }
  }

  public static void Dictation() {
    keybd_event(VK_LWIN, 0, 0, UIntPtr.Zero);
    try {
      keybd_event(VK_H, 0, 0, UIntPtr.Zero);
      keybd_event(VK_H, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    } finally {
      keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    }
  }

  /**
   * Keep a window on whatever desktop is current, so switching desktops does
   * not strand it.
   *
   * ORBIT is a second screen for the machine: the user switches desktop to work
   * and expects ORBIT to still be there, still controlling things. Without this
   * the Win+Ctrl+Arrow that the left-hand swipe sends moved ORBIT away together
   * with everything else, so after one switch the app was on a desktop the user
   * was not looking at — "the app is running on this desktop so it doesn't work
   * anymore".
   *
   * Implemented by moving the window onto the *current* desktop id. Windows has
   * no public "always visible on all desktops" flag, so this is re-applied after
   * each switch rather than set once.
   */
  public static bool PinToCurrentDesktop(IntPtr hWnd) {
    if (hWnd == IntPtr.Zero) return false;
    try {
      var mgr = (IVirtualDesktopManager)Activator.CreateInstance(
        Type.GetTypeFromCLSID(VIRTUAL_DESKTOP_MANAGER_CLSID));
      bool onCurrent;
      int hr = mgr.IsWindowOnCurrentVirtualDesktop(hWnd, out onCurrent);
      if (hr != 0) return false;
      if (onCurrent) return true;
      // Map the foreground window's desktop and move our window onto it.
      IntPtr fg = GetForegroundWindow();
      if (fg == IntPtr.Zero) return false;
      Guid desktopId;
      hr = mgr.GetWindowDesktopId(fg, out desktopId);
      if (hr != 0) return false;
      hr = mgr.MoveWindowToDesktop(hWnd, ref desktopId);
      return hr == 0;
    } catch {
      return false;
    }
  }

  /** The window a grab is currently moving, or zero. */
  public static IntPtr Target = IntPtr.Zero;

  /**
   * Where a window is right now, in this helper's DPI-virtualised pixels.
   *
   * Used to turn a position on the iPad into a position on the real window. The
   * window can be moved by the laptop user at any moment, so this is read fresh
   * for every event rather than cached from the grab.
   */
  public static bool Bounds(IntPtr hWnd, out int left, out int top, out int right, out int bottom) {
    left = top = right = bottom = 0;
    if (hWnd == IntPtr.Zero || !IsWindow(hWnd)) return false;
    RECT r;
    if (!GetWindowRect(hWnd, out r)) return false;
    left = r.Left;
    top = r.Top;
    right = r.Right;
    bottom = r.Bottom;
    return true;
  }

  /**
   * Absolute cursor position, so the remote pointer can be placed exactly.
   *
   * SetCursorPos is what the hand-drawn cursor already uses; a remote pointer
   * from the iPad has to drive the same cursor, because the whole point is that
   * the window is being operated for real rather than by a drawing.
   */
  public static bool Place(int x, int y) {
    return SetCursorPos(x, y);
  }

  // -- keyboard ------------------------------------------------------------
  //
  // Typing is done with unicode SendInput rather than by pasting: the iPad's
  // keyboard should behave like a keyboard, including in apps that refuse
  // clipboard access, and the user's own clipboard must not be overwritten by
  // typing a letter.

  [StructLayout(LayoutKind.Sequential)]
  public struct KEYBDINPUT {
    public ushort wVk;
    public ushort wScan;
    public uint dwFlags;
    public uint time;
    public IntPtr dwExtraInfo;
  }

  // The native INPUT is a DWORD followed by a union that is as large as the
  // biggest member (MOUSEINPUT, 32 bytes on x64): 40 bytes in total, with the
  // union starting at offset 8. Declaring it sequentially with a manual padding
  // field gets the size wrong, and SendInput rejects a wrong cbSize.
  [StructLayout(LayoutKind.Explicit, Size = 40)]
  public struct INPUT {
    [FieldOffset(0)]
    public uint type;
    [FieldOffset(8)]
    public KEYBDINPUT ki;
  }

  [DllImport("user32.dll")]
  public static extern bool SetForegroundWindow(IntPtr hWnd);

  [DllImport("user32.dll", SetLastError = true)]
  public static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

  public const uint INPUT_KEYBOARD = 1;
  public const uint KEYEVENTF_UNICODE = 0x0004;
  public const uint KEYEVENTF_KEYUP_UNICODE = 0x0004 | 0x0002;

  /**
   * A whole string, in one SendInput call.
   *
   * One call rather than one per character: the helper reads commands from stdin
   * on the same thread that would be sleeping between characters, so typing a
   * sentence a letter at a time delayed every pointer move behind it.
   */
  public static uint TypeString(string text) {
    if (text == null || text.Length == 0) return 0;
    INPUT[] inputs = new INPUT[text.Length * 2];
    for (int i = 0; i < text.Length; i++) {
      char ch = text[i];
      inputs[i * 2].type = INPUT_KEYBOARD;
      inputs[i * 2].ki.wScan = (ushort)ch;
      inputs[i * 2].ki.dwFlags = KEYEVENTF_UNICODE;
      inputs[i * 2 + 1].type = INPUT_KEYBOARD;
      inputs[i * 2 + 1].ki.wScan = (ushort)ch;
      inputs[i * 2 + 1].ki.dwFlags = KEYEVENTF_KEYUP_UNICODE;
    }
    return SendInput((uint)inputs.Length, inputs, Marshal.SizeOf(typeof(INPUT)));
  }

  /**
   * Bring a window to the front without resizing or restoring it.
   *
   * Typing from the iPad has to land in the window on the iPad. If the laptop's
   * own focus went elsewhere (the user clicked something on the laptop while the
   * iPad keyboard was open) then keystrokes would go to that other window, which
   * is worse than not typing at all. SetForegroundWindow is refused when another
   * process called it last, so the shell may decline; the click that normally
   * precedes typing has already focused the window in that case.
   */
  public static bool FocusWindow(IntPtr hWnd) {
    if (hWnd == IntPtr.Zero || !IsWindow(hWnd)) return false;
    return SetForegroundWindow(hWnd);
  }

  /** A named key: virtual key code, down and up. */
  public static void PressKey(byte vk) {
    keybd_event(vk, 0, 0, UIntPtr.Zero);
    keybd_event(vk, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
  }

  public const byte VK_RETURN = 0x0D;
  public const byte VK_BACK = 0x08;
  public const byte VK_TAB = 0x09;
  public const byte VK_ESCAPE = 0x1B;
  public const byte VK_UP = 0x26;
  public const byte VK_DOWN = 0x28;
  public const byte VK_DELETE = 0x2E;
  public const byte VK_SHIFT = 0x10;

  // Deliberately NOT made DPI-aware.
  //
  // A DPI-unaware process accepts and reports cursor coordinates in the
  // virtualised logical space (1536x864 on a 1920x1080 display at 125%).
  // Electron's Display.bounds is in exactly that space, so the coordinates we
  // compute need no conversion and agree 1:1 with SetCursorPos and
  // GetWindowRect/SetWindowPos in this same helper.
  //
  // Calling SetThreadDpiAwarenessContext here was the bug: it succeeds, but then
  // the same numbers are interpreted as *physical* pixels, so every click landed
  // 1.25x further right and down than intended — usually off-screen, where it
  // clicked nothing. See toScreenPoint in ipc.ts for the matching half.
  public static bool MakeDpiAware() {
    return SetThreadDpiAwarenessContext(new IntPtr(-4)) != IntPtr.Zero;
  }

  // When the pointer last *changed* position, so the press below can tell a fresh
  // move (hover may not have registered yet) from a pointer that has been resting
  // on the target for a while.
  static int lastMoveTicks = 0;
  static int lastMoveX = -1;
  static int lastMoveY = -1;

  public static void Move(int x, int y) {
    SetCursorPos(x, y);
    if (x != lastMoveX || y != lastMoveY) {
      lastMoveX = x;
      lastMoveY = y;
      lastMoveTicks = Environment.TickCount;
    }
  }

  public static void Down() {
    // Let the shell finish processing the move before the button goes down.
    //
    // Reported: "Still when i try to click something on taskbar, it only worked
    // once with google chrome. Other times it doesn't work."
    //
    // The Windows 11 taskbar is not a Win32 control: it is a XAML surface hosted
    // in a Windows.UI.Composition.DesktopWindowContentBridge. That input stack
    // routes a press to whatever element it considers hovered, and hover is
    // established from the pointer *move* - which arrives in the same batch as
    // the press when they are sent back to back. The shell therefore saw the
    // press before it had registered the hover and discarded it, which is why
    // clicking worked only by luck.
    //
    // A short pause between the move and the press is enough for the hover to
    // land. It is invisible during a normal click and is the difference between
    // the taskbar responding every time and almost never.
    //
    // Only when the pointer has just moved, though. Reported: "when I use the
    // pinch to click, sometimes it just momentarily freezes." The cursor is held
    // still while the button is down - that is what keeps the click on the target
    // - so every millisecond spent in this helper is a millisecond of a frozen
    // pointer. A hand that has settled before pinching sends the same position it
    // was already at, the hover is long since registered, and the wait buys
    // nothing.
    if (Environment.TickCount - lastMoveTicks < 200) {
      System.Threading.Thread.Sleep(25);
    }
    mouse_event(LEFTDOWN, 0, 0, 0, UIntPtr.Zero);
  }

  public static void Up() {
    mouse_event(LEFTUP, 0, 0, 0, UIntPtr.Zero);
  }

  /**
   * A full click: press, hold briefly, release.
   *
   * Reported: "whenever i try clicking on the taskbar to open an app it doesn't
   * work. I can see it clicking but it doesn't open."
   *
   * Down and Up were sent back-to-back with no gap at all. The taskbar
   * (and a fair number of other controls) only commit a click when the button is
   * genuinely held for a moment - with a zero-length press it receives the down
   * and the up in the same message pump turn and treats it as a stray event, so
   * the button highlights but nothing opens. A human click is 60-120 ms; 40 ms
   * is below what anyone would notice as lag and above what the shell needs to
   * register the press as real.
   */
  public static void Click() {
    Down();
    System.Threading.Thread.Sleep(40);
    Up();
  }

  /**
   * Turn the wheel by delta Windows units. One detent is 120; a positive value
   * scrolls up (away from the user).
   *
   * Reported: "I tried scrolling on instagram website, it wasn't smooth at all."
   * Two things were wrong with the old implementation, and both are visible here.
   *
   * The delta was always a whole detent. notches * 120 meant the page could not
   * move by less than a detent - about 100 px in Chrome - however slowly the hand
   * travelled. Windows defines WHEEL_DELTA = 120 as one detent, but the message
   * carries a signed delta and applications scale the scroll by delta / 120, so a
   * smaller number is a smaller scroll. The service now sends the fractional
   * remainder, one message per frame, the way a trackpad does.
   *
   * The message was sent synchronously. SendMessageTimeout blocks the caller
   * until the target window has processed the message - and Chrome's wheel
   * handling includes a scroll animation, so on a page like Instagram's feed that
   * is tens of milliseconds per notch. The helper loop is serial, so while it
   * waited the cursor stopped: scrolling anywhere made the whole pointer stutter.
   * PostMessage queues the wheel and returns immediately; the wheel still
   * arrives, just after the helper has moved on.
   */
  public static void Wheel(int delta, uint ownPid) {
    if (delta == 0) return;

    // mouse_event delivers the wheel to the window with keyboard focus. While
    // the user watches the Gestures page that is ORBIT, so the wheel turned but
    // the page under the hand never moved. Send the message to the window that
    // is actually under the pointer instead: that is the page the gesture is
    // aimed at. Coordinates are in this process's DPI-virtualised space, the
    // same space the pointer frame and the window rect use.
    //
    // The method must NOT be named the same as a constant ignoring case:
    // PowerShell resolves members case-insensitively, so a method Wheel and a
    // const WHEEL collide and every call throws "does not contain a method
    // named Wheel" — which the caller's catch swallowed, so the wheel silently
    // never turned.
    POINT p;
    if (GetCursorPos(out p)) {
      IntPtr child = WindowFromPoint(p);
      IntPtr root = child == IntPtr.Zero ? IntPtr.Zero : GetAncestor(child, 2);
      // The pointer is frozen where the hand left it while the wheel turns, and
      // that spot is very often over ORBIT's own window - the preview panel where
      // the user watches their hand. Scrolling that is useless: the page they are
      // driving is whatever is in front. So a pointer over our own process sends
      // the wheel to the foreground window instead.
      if (root != IntPtr.Zero && ownPid != 0) {
        uint owner;
        GetWindowThreadProcessId(root, out owner);
        if (owner == ownPid) root = GetForegroundWindow();
      }
      if (root != IntPtr.Zero) {
        // HIWORD of wParam is the signed wheel delta; LOWORD is key state.
        IntPtr wParam = new IntPtr(unchecked((int)((uint)delta << 16)));
        IntPtr lParam = new IntPtr(unchecked((p.Y << 16) | (p.X & 0xFFFF)));
        // Posted, not sent: a page that is mid-animation must not hold up the
        // pointer helper. If the post itself fails - an elevated window, a
        // window belonging to another session, a handle that just died - fall
        // through to the synthetic wheel rather than dropping the scroll.
        if (PostMessage(root, 0x020A, wParam, lParam)) return;
      }
    }

    mouse_event(MOUSEEVENTF_WHEEL, 0, 0, unchecked((uint)delta), UIntPtr.Zero);
  }

  public static bool IsCandidate(IntPtr h, uint ownPid, IntPtr allow) {
    if (h == IntPtr.Zero || !IsWindowVisible(h) || IsIconic(h)) return false;
    // A titled, reasonably sized top-level window. This skips tooltips, the
    // desktop, and the invisible helper windows every app creates.
    if (GetWindowTextLength(h) == 0) return false;
    // Shell transient windows: the Alt+Tab / Task View surface is a visible,
    // titled, full-screen window, so it passed every other check and a grab
    // picked "Task Switching" instead of the window behind it. Moving that
    // overlay does nothing visible, which is exactly "the window will not move".
    var cls = new StringBuilder(256);
    if (GetClassName(h, cls, cls.Capacity) > 0) {
      var name = cls.ToString();
      if (name == "TaskSwitcherWnd" || name == "MultitaskingViewFrame" ||
          name == "XamlExplorerHostIslandWindow") return false;
    }
    uint pid;
    GetWindowThreadProcessId(h, out pid);
    // Our own windows are skipped, with one exception: the app's main window can
    // be picked up and moved like any other. Reported: "whenever I try to grab the
    // project orbit window with my right hand, it does nothing" - the exclusion was
    // there to keep the click-through overlays from being grabbed, and it took the
    // main window with them.
    if (pid == ownPid && h != allow) return false;
    RECT r;
    if (!GetWindowRect(h, out r)) return false;
    if ((r.Right - r.Left) < 120 || (r.Bottom - r.Top) < 80) return false;
    return true;
  }

  /** The topmost visible, titled window that is not one of our own. */
  public static IntPtr FindForeign(uint ownPid, IntPtr allow) {
    IntPtr found = IntPtr.Zero;
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (!IsCandidate(h, ownPid, allow)) return true;
      found = h;
      return false;
    }, IntPtr.Zero);
    return found;
  }

  /** How many real, visible top-level windows are open (ORBIT excluded). */
  public static int Count(uint ownPid, IntPtr allow) {
    int count = 0;
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (IsCandidate(h, ownPid, allow)) count++;
      return true;
    }, IntPtr.Zero);
    return count;
  }

  /**
   * Pick the window to move.
   *
   * The window **under the cursor** first, because the cursor is bound to the
   * user's right hand: pointing is how they choose, and a grab that ignored the
   * pointer picked whatever happened to be focused instead.
   *
   * Reported: "window grabbing is very buggy ... especially when multiple
   * windows are open." It was: this used to return GetForegroundWindow(), and
   * when ORBIT was focused - which it is while the user tests on the Gestures
   * page - it fell back to FindForeign, the *topmost* window in Z-order. So
   * with several windows open the fist picked the frontmost one rather than the
   * one being aimed at, and with ORBIT focused it always picked the same
   * arbitrary window. Two fall-backs remain for the cases where no window is
   * under the pointer: the desktop, the taskbar, and our own click-through
   * overlays.
   */
  public static WindowInfo Grab(uint ownPid, IntPtr allow, int cx, int cy) {
    IntPtr h = IntPtr.Zero;

    // 1. Whatever the hand is pointing at.
    //
    // The point is passed in, not read from the physical mouse. ORBIT already
    // knows where the hand is - it is driving the cursor - and the real mouse may
    // have been moved a moment ago, so reading GetCursorPos here would grab the
    // window the mouse is over rather than the one being aimed at.
    POINT p;
    bool havePoint = cx >= 0 && cy >= 0;
    if (!havePoint) {
      havePoint = GetCursorPos(out p);
    } else {
      p.X = cx;
      p.Y = cy;
    }
    if (havePoint) {
      IntPtr child = WindowFromPoint(p);
      IntPtr root = child == IntPtr.Zero ? IntPtr.Zero : GetAncestor(child, 2);
      if (IsCandidate(root, ownPid, allow)) h = root;
    }

    // 2. The focused window, 3. the topmost window of another app.
    if (h == IntPtr.Zero) {
      IntPtr fg = GetForegroundWindow();
      if (IsCandidate(fg, ownPid, allow)) h = fg;
    }
    if (h == IntPtr.Zero) h = FindForeign(ownPid, allow);
    if (h == IntPtr.Zero) return null;

    bool zoomed = IsZoomed(h);
    if (zoomed) ShowWindow(h, SW_RESTORE);

    RECT r;
    if (!GetWindowRect(h, out r)) return null;

    Target = h;
    WindowInfo info = new WindowInfo();
    info.Handle = h;
    info.Left = r.Left;
    info.Top = r.Top;
    info.Right = r.Right;
    info.Bottom = r.Bottom;
    info.Zoomed = zoomed;
    return info;
  }

  public static void MoveTarget(int x, int y) {
    if (Target == IntPtr.Zero) return;
    // Validate before touching it.
    //
    // Reported: "when I tried to click the minimize button on the app it always
    // crashes."
    //
    // Target is captured once when the window is grabbed and then reused for
    // every frame of the drag. Minimising or closing that window frees its
    // handle, and SetWindowPos against a freed handle is undefined behaviour
    // inside the shell - it takes the helper process down, which in turn kills
    // the pipe the app is writing to. IsWindow is the standard liveness check and
    // costs nothing; when it fails the grab is simply over.
    if (!IsWindow(Target)) {
      Target = IntPtr.Zero;
      return;
    }
    SetWindowPos(Target, IntPtr.Zero, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
  }

  public static void ReleaseTarget() {
    Target = IntPtr.Zero;
  }

  /** Put a window back to full screen by handle. Used after a hand-off. */
  public static void MaximizeById(IntPtr h) {
    if (IsWindow(h)) ShowWindow(h, 3);
  }

  /** Hide a window in the taskbar while the iPad is showing it. */
  public static void MinimizeById(IntPtr h) {
    if (IsWindow(h)) ShowWindow(h, 6);
  }
}
"@
# A wrong INPUT size means SendInput rejects every keystroke, silently. Checked
# once at startup so a mistake in the struct shows up as a log line rather than
# as "typing from the iPad does nothing".
try {
  $inputSize = [System.Runtime.InteropServices.Marshal]::SizeOf([type][OrbitMouse+INPUT])
  if ($inputSize -ne 40) {
    [Console]::Error.WriteLine('ORBIT pointer helper: INPUT is ' + $inputSize + ' bytes, expected 40; typing will not work')
  }
} catch {
  [Console]::Error.WriteLine('ORBIT pointer helper: could not measure INPUT: ' + $_)
}
[Console]::Out.WriteLine('READY')
[Console]::Out.Flush()
while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  $line = $line.Trim()
  if ($line.Length -eq 0) { continue }
  if ($line -eq 'Q') { break }
  if ($line -eq 'C') { [OrbitMouse]::Click(); continue }
  if ($line -eq 'D') { [OrbitMouse]::Down(); continue }
  if ($line -eq 'U') { [OrbitMouse]::Up(); continue }
  if ($line -eq 'E') { [OrbitMouse]::ReleaseTarget(); continue }
  if ($line -eq 'T') {
    try { [Console]::Out.WriteLine('TEXTFIELD ' + [OrbitMouse]::HasFocusedTextField()) }
    catch { [Console]::Out.WriteLine('TEXTFIELD False') }
    [Console]::Out.Flush()
    continue
  }
  if ($line -eq 'V') { [OrbitMouse]::PasteKeys(); continue }
  if ($line -eq 'H') {
    try {
      [OrbitMouse]::Dictation()
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: dictation failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('K ')) {
    try {
      [OrbitMouse]::Desktop([int]$line.Substring(2).Trim())
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: desktop switch failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('Z ')) {
    try {
      # Re-pinning is best effort and repeatable, so it answers with nothing.
      # A reply would need a parser on the other side for no benefit: a failure
      # simply leaves the window where it was.
      $hwnd = [IntPtr][int64]$line.Substring(2).Trim()
      [void][OrbitMouse]::PinToCurrentDesktop($hwnd)
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: pin failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('MAX ')) {
    try {
      [OrbitMouse]::MaximizeById([IntPtr][int64]$line.Substring(4).Trim())
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: maximize failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('MIN ')) {
    try {
      [OrbitMouse]::MinimizeById([IntPtr][int64]$line.Substring(4).Trim())
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: minimize failed: ' + $_)
    }
    continue
  }
  if ($line -eq 'A') {
    try {
      [OrbitMouse]::CycleBegin()
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: switcher open failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('J ')) {
    try {
      # "J <direction> [axis]": axis 1 steps a row with Up/Down instead of Tab.
      $parts = $line.Substring(2).Trim().Split()
      $step = [int]$parts[0]
      $axis = if ($parts.Length -gt 1) { [int]$parts[1] } else { 0 }
      [OrbitMouse]::CycleStep($step, $axis)
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: switcher step failed: ' + $_)
    }
    continue
  }
  if ($line -eq 'N') {
    try {
      [OrbitMouse]::CycleEnd()
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: switcher close failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('COUNT ')) {
    try {
      $own = [uint32]$line.Substring(6).Trim()
      $n = [OrbitMouse]::Count($own, [IntPtr]::Zero)
      [Console]::Out.WriteLine('COUNT ' + $n)
    } catch {
      [Console]::Out.WriteLine('COUNT 0')
    }
    [Console]::Out.Flush()
    continue
  }
  if ($line.StartsWith('B ')) {
    try {
      $hwnd = [IntPtr][int64]$line.Substring(2).Trim()
      $l = 0; $t = 0; $r = 0; $b = 0
      if ([OrbitMouse]::Bounds($hwnd, [ref]$l, [ref]$t, [ref]$r, [ref]$b)) {
        [Console]::Out.WriteLine('BOUNDS ' + $hwnd + ' ' + $l + ' ' + $t + ' ' + $r + ' ' + $b)
      } else {
        [Console]::Out.WriteLine('BOUNDS ' + $hwnd + ' NONE')
      }
      [Console]::Out.Flush()
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: bounds failed: ' + $_)
      [Console]::Out.WriteLine('BOUNDS 0 NONE')
      [Console]::Out.Flush()
    }
    continue
  }
  if ($line.StartsWith('X ')) {
    # Base64 so spaces, quotes and newlines survive the line protocol.
    try {
      $text = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line.Substring(2).Trim()))
      $sent = [OrbitMouse]::TypeString($text)
      # SendInput returns how many events it accepted. Fewer than asked for means
      # another process has the input queue blocked, which is worth saying out
      # loud rather than losing keystrokes in silence.
      if ($sent -ne ($text.Length * 2)) {
        [Console]::Error.WriteLine('ORBIT pointer helper: only ' + $sent + ' of ' + ($text.Length * 2) + ' key events were accepted')
      }
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: typing failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('Y ')) {
    try {
      $name = $line.Substring(2).Trim()
      $map = @{
        'Enter' = 0x0D; 'Backspace' = 0x08; 'Tab' = 0x09; 'Escape' = 0x1B;
        'ArrowLeft' = 0x25; 'ArrowRight' = 0x27; 'ArrowUp' = 0x26; 'ArrowDown' = 0x28;
        'Delete' = 0x2E;
      }
      if ($map.ContainsKey($name)) { [OrbitMouse]::PressKey([byte]$map[$name]) }
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: key failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('F ')) {
    try {
      $hwnd = [IntPtr][int64]$line.Substring(2).Trim()
      [void][OrbitMouse]::FocusWindow($hwnd)
    } catch {
      [Console]::Error.WriteLine('ORBIT pointer helper: focus failed: ' + $_)
    }
    continue
  }
  if ($line.StartsWith('M ')) {
    $parts = $line.Substring(2).Split(' ')
    if ($parts.Length -ge 2) {
      try {
        [OrbitMouse]::Move([int]$parts[0], [int]$parts[1])
      } catch {
        [Console]::Error.WriteLine('ORBIT pointer helper: move failed: ' + $_)
      }
    }
    continue
  }
  if ($line.StartsWith('S ')) {
    $parts = $line.Substring(2).Split(' ')
    if ($parts.Length -ge 1) {
      # The optional second field is our own pid, used to redirect a wheel aimed
      # at ORBIT's own window to the foreground one.
      $own = 0
      if ($parts.Length -ge 2) { [void][uint32]::TryParse($parts[1], [ref]$own) }
      try {
        [OrbitMouse]::Wheel([int]$parts[0], [uint32]$own)
      } catch {
        # Never swallow this silently: a missing method here once meant every
        # scroll command did nothing while the helper stayed healthy.
        [Console]::Error.WriteLine('ORBIT pointer helper: wheel failed: ' + $_)
      }
    }
    continue
  }
  if ($line.StartsWith('G ')) {
    $ownPid = [uint32]0
    $allow = [IntPtr]::Zero
    $cx = -1
    $cy = -1
    try {
      $parts = $line.Substring(2).Trim().Split(' ')
      $ownPid = [uint32]$parts[0]
      # The second argument is the one window of ours that may be grabbed.
      if ($parts.Length -ge 2 -and $parts[1].Length -gt 0) {
        $allow = [IntPtr][int64]$parts[1]
      }
      # Optional screen point the hand is pointing at; the grab prefers it over
      # wherever the physical mouse happens to be.
      if ($parts.Length -ge 4) {
        $cx = [int]$parts[2]
        $cy = [int]$parts[3]
      }
    } catch { }
    $info = [OrbitMouse]::Grab($ownPid, $allow, $cx, $cy)
    if ($null -eq $info) {
      [Console]::Out.WriteLine('NOWINDOW')
    } else {
      $zoomed = '0'
      if ($info.Zoomed) { $zoomed = '1' }
      [Console]::Out.WriteLine('W ' + $info.Handle.ToInt64().ToString() + ' ' + $info.Left + ' ' + $info.Top + ' ' + $info.Right + ' ' + $info.Bottom + ' ' + $zoomed)
    }
    [Console]::Out.Flush()
    continue
  }
  if ($line.StartsWith('P ')) {
    $parts = $line.Substring(2).Split(' ')
    if ($parts.Length -ge 2) {
      try {
        [OrbitMouse]::MoveTarget([int]$parts[0], [int]$parts[1])
      } catch { }
    }
  }
}
`;

const SPAWN_READY_TIMEOUT_MS = 4000;

/**
 * Which shell runs the pointer helper.
 *
 * `powershell.exe` used to be spawned by name, which relies on it being on the
 * PATH. On Windows 11 24H2 and later Windows PowerShell is an optional feature
 * that can be removed, and `pwsh` is a separate install; when neither resolves,
 * every pointer gesture silently did nothing. Resolve the absolute path first
 * and fall back to PowerShell 7.
 */
let shellPath: string | null = null;
function resolveShell(): string {
  if (shellPath) return shellPath;
  const systemRoot = process.env.SystemRoot ?? 'C:\\Windows';
  const candidates = [
    join(systemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
    'powershell.exe',
    'pwsh.exe',
  ];
  for (const candidate of candidates) {
    if (!candidate.includes('\\') || existsSync(candidate)) {
      shellPath = candidate;
      return candidate;
    }
  }
  shellPath = 'powershell.exe';
  return shellPath;
}

/**
 * How far the real cursor may travel while the left button is down before the
 * pinch is treated as a drag instead of a click.
 *
 * Reported: *"It also almost never works when I click any app icon in the
 * taskbar."* A pinch held to click also keeps sending pointer frames, and those
 * frames used to move the cursor between the press and the release. A taskbar
 * icon is about 40 px wide: a few pixels of landmark jitter was enough to slide
 * off the icon or start a drag, and Explorer then never fired the launch. The
 * cursor now stays exactly where the press happened until the movement is
 * deliberate.
 */
const DRAG_THRESHOLD_PX = 12;

/**
 * Longer grace right after the press.
 *
 * Pinching itself moves the palm slightly, and the smoothing catches up over a
 * couple of frames. During this window only a clearly deliberate movement
 * (four times the normal threshold) starts a drag, so the click lands where the
 * user aimed even if the hand shifts as the fingers close.
 */
const CLICK_SETTLE_MS = 150;
const CLICK_SETTLE_PX = DRAG_THRESHOLD_PX * 4;

/** Do not let an unresponsive helper grow an unbounded write queue. */
const MAX_STDIN_BACKLOG = 32 * 1024;

/** A real Windows window the helper is currently moving. */
export interface WindowRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface WindowTarget {
  /** Decimal HWND, kept as a string so it never loses precision in a double. */
  hwnd: string;
  left: number;
  top: number;
  right: number;
  bottom: number;
  /** True when the window was maximised and had to be restored to move it. */
  zoomed: boolean;
}

export class SystemPointer {
  private child: ChildProcessWithoutNullStreams | null = null;
  private ready = false;
  private disposed = false;
  private pending: string[] = [];
  private last = { x: Number.NaN, y: Number.NaN };
  /** True while we have sent a mouse-down that has not been matched by an up. */
  private pressed = false;
  /** True while the shell's window switcher is being held open with Alt. */
  private cycling = false;
  /** Where the cursor was when the current press started. */
  private pressPoint: { x: number; y: number } | null = null;
  private pressedAt = 0;
  /** Pending mouse-down, held back so Windows sees the hover first. */
  private pressTimer: NodeJS.Timeout | null = null;
  /**
   * A press that started on the taskbar.
   *
   * Dragging a taskbar button is not a normal window drag: the shell takes the
   * mouse capture and can leave the desktop in a jump-list/task-view state where
   * later synthetic presses appear to do nothing. Keep the pointer on the button
   * until release, so the gesture is a click even if the hand moves.
   */
  private taskbarPress = false;
  /** Set once a press has moved far enough to be a real drag. */
  private dragging = false;
  /** Throttle for the "helper backlog" warning. */
  private backlogLoggedAt = 0;
  /** The outstanding `G` window-grab request, if any. */
  private grabResolve: ((target: WindowTarget | null) => void) | null = null;
  /** Answers to `B` commands, in the order the helper was asked. */
  private boundsQueue: ((rect: WindowRect | null) => void)[] = [];
  private countResolve: ((count: number | null) => void) | null = null;
  private textFieldResolve: ((focused: boolean) => void) | null = null;

  constructor(private readonly scriptPath: string) {}

  get supported(): boolean {
    return process.platform === 'win32';
  }

  /**
   * Move the real pointer to physical pixel coordinates.
   *
   * Only a change of target is sent. Re-asserting the same position on a timer
   * would fight the physical mouse: a user who reaches for it while the hand is
   * still in view would find the cursor pulled back every quarter second. The
   * hand reclaims the pointer naturally on its next movement instead.
   */
  move(x: number, y: number): void {
    if (!this.supported || !Number.isFinite(x) || !Number.isFinite(y)) return;

    // While a press is held, the cursor is *kept* on the press point rather than
    // frozen there.
    //
    // Ignoring the movement entirely left a dead pointer for up to ~250 ms after
    // every click - "whenever I click, everything momentarily freezes". A click
    // stays a click as long as the button-up lands on the control the button-down
    // hit, so the cursor may follow the hand inside a tremor's distance of the
    // press point. Anything further is a drag and is sent unclamped.
    let px = Math.round(x);
    let py = Math.round(y);
    if (this.taskbarPress && this.pressPoint) {
      // A click, not a drag. See `taskbarPress`.
      px = this.pressPoint.x;
      py = this.pressPoint.y;
    } else if (this.pressed && !this.dragging && this.pressPoint) {
      const held = holdWhilePressed(
        { x: px, y: py },
        this.pressPoint,
        {
          settling: Date.now() - this.pressedAt < CLICK_SETTLE_MS,
          settleLimitPx: CLICK_SETTLE_PX,
          dragLimitPx: DRAG_THRESHOLD_PX,
        },
      );
      if (held.dragging) {
        this.dragging = true;
        log.debug('pointer', 'Press became a drag.', {
          from: this.pressPoint,
          to: { x: px, y: py },
        });
      }
      px = Math.round(held.x);
      py = Math.round(held.y);
    }

    if (px === this.last.x && py === this.last.y) return;

    this.last = { x: px, y: py };
    this.send(`M ${px} ${py}`);
  }

  /** Put the pointer at a physical pixel position and hold the left button. */
  press(x: number, y: number, lockToPoint = false): void {
    if (!this.supported) return;
    if (Number.isFinite(x) && Number.isFinite(y)) {
      const px = Math.round(x);
      const py = Math.round(y);
      this.last = { x: px, y: py };
      this.pressPoint = { x: px, y: py };
      this.taskbarPress = lockToPoint;
      this.send(`M ${px} ${py}`);
    }
    if (this.pressed) return;
    this.pressed = true;
    this.pressedAt = Date.now();
    this.dragging = false;
    // The taskbar (and several shell flyouts) only accepts a press after the
    // pointer has been seen hovering over the button. Sending `M` and `D` in
    // the same message turn meant the cursor moved and the button went down in
    // one frame: clicks worked on ordinary windows but a taskbar icon only lit
    // up and never opened. `C` has always held 25 ms for this reason; a held
    // press gets the same hover time.
    if (this.pressTimer) clearTimeout(this.pressTimer);
    this.pressTimer = setTimeout(() => {
      this.pressTimer = null;
      if (this.pressed) this.send('D');
    }, 24);
    this.pressTimer.unref?.();
  }

  /** Release the left button. Safe to call when it is already up. */
  release(): void {
    if (!this.pressed) return;
    if (this.pressTimer) {
      clearTimeout(this.pressTimer);
      this.pressTimer = null;
    }
    this.pressed = false;
    this.pressPoint = null;
    this.dragging = false;
    this.taskbarPress = false;
    this.send('U');
  }

  /**
   * Put the pointer at a physical pixel position and left-click there.
   *
   * The helper's `C` command is a press with a real hold (25 ms for the hover to
   * register, then 40 ms down). Sending `D` and `U` back to back is not a click:
   * the shell receives both in the same message turn and treats it as a stray
   * event, which is why the legacy one-shot path could highlight a taskbar icon
   * without opening it.
   */
  click(x: number, y: number): void {
    if (!this.supported) return;
    if (this.pressed) {
      this.release();
      return;
    }
    if (Number.isFinite(x) && Number.isFinite(y)) {
      const px = Math.round(x);
      const py = Math.round(y);
      this.last = { x: px, y: py };
      this.send(`M ${px} ${py}`);
    }
    this.send('C');
  }

  /**
   * Turn the real mouse wheel by `delta` Windows units (120 = one detent, which
   * is three lines). Positive scrolls up, matching Windows' convention. Smaller
   * values are deliberate: see `Wheel` in the helper for why smoothness needs
   * them.
   */
  wheel(delta: number): void {
    if (!this.supported) return;
    const d = Math.trunc(delta);
    if (!Number.isFinite(d) || d === 0) return;
    // The pid lets the helper notice that the pointer is sitting over ORBIT's own
    // window - where it is frozen during a scroll - and aim the wheel at the
    // foreground window instead.
    this.send(`S ${d} ${process.pid}`);
  }

  /**
   * Switch virtual desktop by one step. `1` is the next desktop to the right,
   * `-1` the previous one, the same direction the four-finger swipe moves.
   */
  switchDesktop(direction: 1 | -1): void {
    if (!this.supported) return;
    this.send(`K ${direction}`);
  }

  /**
   * Open the shell's window switcher, step through it, and commit.
   *
   * Sent as three separate commands because the Alt key has to stay down while the
   * user decides - the whole point is that the switcher holds still and follows
   * the hand, which cannot be done with a single keystroke.
   */
  cycleBegin(): void {
    if (!this.supported) return;
    // Re-opening a switcher that is already open would press Alt twice and
    // make the single matching release ambiguous.
    if (this.cycling) return;
    this.cycling = true;
    this.send('A');
  }

  /**
   * Move the switcher's highlight one step; -1 is backwards.
   *
   * `axis` 'vertical' steps a *row* (Up/Down). The shell's switcher is a grid as
   * soon as a few windows are open, and Tab never leaves the top row.
   */
  cycleStep(direction: 1 | -1, axis: 'horizontal' | 'vertical' = 'horizontal'): void {
    if (!this.supported) return;
    if (!this.cycling) return;
    this.send(`J ${direction} ${axis === 'vertical' ? 1 : 0}`);
  }

  /** Release Alt, activating whatever the switcher has highlighted. */
  cycleEnd(): void {
    if (!this.supported) return;
    if (!this.cycling) return;
    this.cycling = false;
    this.send('N');
  }

  /** Toggle Windows voice typing (Win+H) for the dictation gesture. */
  toggleDictation(): void {
    if (!this.supported) return;
    this.send('H');
  }

  /**
   * Ask whether a text field has keyboard focus, so dictation can decide
   * between pasting into it and copying instead.
   *
   * Resolves `false` on any failure or timeout: the safe default is the
   * clipboard, because pasting into the wrong window would type the user's
   * speech somewhere they did not ask for.
   */
  hasFocusedTextField(): Promise<boolean> {
    if (!this.supported) return Promise.resolve(false);
    return new Promise((resolve) => {
      let settled = false;
      const finish = (value: boolean): void => {
        if (settled) return;
        settled = true;
        if (this.textFieldResolve === finish) this.textFieldResolve = null;
        resolve(value);
      };
      this.textFieldResolve = finish;
      this.send('T');
      const timer = setTimeout(() => finish(false), 800);
      timer.unref?.();
    });
  }

  /** Paste the clipboard into the focused control (Ctrl+V). */
  paste(): void {
    if (!this.supported) return;
    this.send('V');
  }

  /**
   * Bring a window onto the desktop the user is looking at.
   *
   * `hwnd` is Windows' `BrowserWindow.getNativeWindowHandle()` read as a
   * little-endian integer. Returns `false` when the helper could not do it, so
   * the caller can stay quiet instead of claiming a pin that did not happen.
   */
  pinToCurrentDesktop(hwnd: bigint): void {
    if (!this.supported || hwnd === 0n) return;
    this.send(`Z ${hwnd.toString()}`);
  }

  /**
   * Ask the helper which window a fist should move.
   *
   * Resolves to the foreground window, or the topmost other window when ORBIT
   * itself is focused. `ownerPid` is skipped so a grab never drags ORBIT's own
   * window as a side effect of testing the gesture on the Gestures page.
   */
  grabWindow(
    ownerPid: number,
    allowHwnd?: string,
    at?: { x: number; y: number },
  ): Promise<WindowTarget | null> {
    if (!this.supported) return Promise.resolve(null);
    // Only one grab can be outstanding; a newer one supersedes it.
    const previous = this.grabResolve;
    this.grabResolve = null;
    previous?.(null);

    return new Promise((resolve) => {
      let settled = false;
      const finish = (target: WindowTarget | null): void => {
        if (settled) return;
        settled = true;
        if (this.grabResolve === finish) this.grabResolve = null;
        resolve(target);
      };
      this.grabResolve = finish;
      // The second argument is the one window of ours that may be grabbed: the
      // app's own main window, which the user should be able to drag like any
      // other. Everything else of ours (the overlays) stays excluded.
      // The point the hand is pointing at, so the grab does not depend on where
      // the physical mouse was last left.
      const point = at ? ` ${Math.round(at.x)} ${Math.round(at.y)}` : '';
      // The handle slot is always present. Omitting it shifted the point into
      // the handle position, so the helper set a bogus allowed window and
      // ignored where the hand was pointing.
      this.send(`G ${Math.round(ownerPid)} ${allowHwnd ?? 0}${point}`);
      const timer = setTimeout(() => finish(null), 1500);
      timer.unref?.();
    });
  }

  /** Move the grabbed window's top-left corner, in DIP screen pixels. */
  moveWindow(x: number, y: number): void {
    if (!this.supported) return;
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    this.send(`P ${Math.round(x)} ${Math.round(y)}`);
  }

  /** Stop moving the grabbed window. Safe to call when nothing is grabbed. */
  endWindowMove(): void {
    if (!this.supported) return;
    this.send('E');
  }

  /** Restore a window to full screen, by handle. */
  maximizeWindow(hwnd: string): void {
    if (!this.supported || !/^\d+$/.test(hwnd)) return;
    this.send(`MAX ${hwnd}`);
  }

  /** Minimize a window, by handle, once the iPad is showing it. */
  minimizeWindow(hwnd: string): void {
    if (!this.supported || !/^\d+$/.test(hwnd)) return;
    this.send(`MIN ${hwnd}`);
  }

  /**
   * Where a window is now, in the helper's coordinate space.
   *
   * Resolves `null` on any failure, so a caller never moves the pointer to a
   * guess: a wrong position would click whatever is under it.
   */
  bounds(hwnd: string): Promise<WindowRect | null> {
    if (!this.supported) return Promise.resolve(null);
    return new Promise((resolve) => {
      let settled = false;
      const finish = (rect: WindowRect | null): void => {
        if (settled) return;
        settled = true;
        resolve(rect);
      };
      this.boundsQueue.push(finish);
      this.send(`B ${hwnd}`);
      const timer = setTimeout(() => {
        // Drop this resolver from the queue: the helper is serial, so a late
        // answer belongs to a request that has already given up, and keeping it
        // would pair every later answer with the wrong caller.
        this.boundsQueue = this.boundsQueue.filter((entry) => entry !== finish);
        finish(null);
      }, 700);
      timer.unref?.();
    });
  }

  /**
   * How many windows the shell's Alt+Tab switcher will show.
   *
   * The gesture maps hand travel to Tab presses. A fixed step that is fine for
   * four windows needs more hand travel than an arm has for twelve, so the
   * service scales its step once it knows the count. ORBIT itself is a window in
   * that switcher and is excluded by `IsCandidate`, hence the +1 here.
   */
  windowCount(): Promise<number | null> {
    if (!this.supported) return Promise.resolve(null);
    return new Promise<number | null>((resolve) => {
      let settled = false;
      const finish = (count: number | null): void => {
        if (settled) return;
        settled = true;
        if (this.countResolve === finish) this.countResolve = null;
        resolve(count);
      };
      this.countResolve = finish;
      this.send(`COUNT ${process.pid}`);
      const timer = setTimeout(() => finish(null), 500);
      timer.unref?.();
    }).then((count) => (count === null ? null : count + 1));
  }

  /** Type literal text into whatever has keyboard focus. */
  typeText(text: string): void {
    if (!this.supported || !text) return;
    // Base64 keeps the line protocol intact: text may contain spaces, quotes or
    // newlines, and the helper reads one line at a time.
    const payload = Buffer.from(text, 'utf8').toString('base64');
    this.send(`X ${payload}`);
  }

  /** Press a named key that a soft keyboard sends instead of text. */
  pressKey(name: string): void {
    if (!this.supported || !name) return;
    this.send(`Y ${name}`);
  }

  /** Bring a window to the front, so typing lands in it. */
  focus(hwnd: string): void {
    if (!this.supported || !hwnd) return;
    this.send(`F ${hwnd}`);
  }

  /** Put the pointer exactly where a remote pointer asked, and click there. */
  place(x: number, y: number): void {
    if (!this.supported) return;
    this.send(`M ${Math.round(x)} ${Math.round(y)}`);
  }

  /** Stop the helper. Safe to call more than once. */
  dispose(): void {
    this.disposed = true;
    const child = this.child;
    this.child = null;
    this.ready = false;
    this.pressed = false;
    this.pressPoint = null;
    this.dragging = false;
    this.taskbarPress = false;
    if (this.pressTimer) {
      clearTimeout(this.pressTimer);
      this.pressTimer = null;
    }
    const cycling = this.cycling;
    this.cycling = false;
    this.pending = [];
    const grab = this.grabResolve;
    this.grabResolve = null;
    grab?.(null);
    const bounds = this.boundsQueue;
    this.boundsQueue = [];
    for (const resolve of bounds) resolve(null);
    const countResolve = this.countResolve;
    this.countResolve = null;
    countResolve?.(null);
    if (!child) return;
    log.info('pointer', 'Stopping the pointer helper.', { pid: child.pid });
    try {
      // Always send an up before quitting: a helper that exits mid-drag would
      // leave the left button logically down across the whole desktop. The same
      // is true of the Alt the window switcher holds - quitting with it down
      // would leave every later keystroke opening menus.
      child.stdin.write(`${cycling ? 'N\n' : ''}U\nE\nQ\n`);
    } catch {
      /* already gone */
    }
    // A wedged helper must not outlive the app; killing after a short grace is
    // better than leaving a process that can move the user's pointer.
    const timer = setTimeout(() => {
      try {
        child.kill();
      } catch {
        /* already gone */
      }
    }, 500);
    timer.unref?.();
  }

  /**
   * Parse a line the helper wrote after READY. The only unsolicited reply is
   * the answer to `G`, which is either `NOWINDOW` or
   * `W <hwnd> <left> <top> <right> <bottom> <zoomed>`.
   */
  private handleLine(line: string): void {
    if (line.startsWith('COUNT ')) {
      const resolve = this.countResolve;
      this.countResolve = null;
      const count = Number.parseInt(line.slice('COUNT '.length).trim(), 10);
      resolve?.(Number.isFinite(count) ? count : null);
      return;
    }
    if (line.startsWith('TEXTFIELD ')) {
      const resolve = this.textFieldResolve;
      this.textFieldResolve = null;
      resolve?.(line.slice('TEXTFIELD '.length).trim() === 'True');
      return;
    }
    if (line.startsWith('BOUNDS ')) {
      const resolve = this.boundsQueue.shift();
      const parts = line.slice('BOUNDS '.length).trim().split(/\s+/);
      if (!resolve) return;
      if (parts.length < 5 || parts[1] === 'NONE') {
        resolve(null);
        return;
      }
      const nums = parts.slice(1, 5).map(Number);
      if (nums.some((n) => !Number.isFinite(n))) {
        resolve(null);
        return;
      }
      const [left, top, right, bottom] = nums as [number, number, number, number];
      resolve({ left, top, right, bottom });
      return;
    }
    if (line === 'NOWINDOW') {
      const resolve = this.grabResolve;
      this.grabResolve = null;
      resolve?.(null);
      return;
    }
    if (!line.startsWith('W ')) {
      // Anything else is unexpected. Log it: a helper that starts answering a
      // command with a new string would otherwise fail silently for ever.
      log.debug('pointer', `Helper said: ${line.slice(0, 400)}`);
      return;
    }
    const parts = line.slice(2).trim().split(/\s+/);
    if (parts.length < 6) return;
    const hwnd = parts[0]!;
    const nums = parts.slice(1, 6).map((part) => Number(part));
    if (nums.some((n) => !Number.isFinite(n))) return;
    const [left, top, right, bottom, zoomed] = nums as [
      number,
      number,
      number,
      number,
      number,
    ];
    const resolve = this.grabResolve;
    this.grabResolve = null;
    resolve?.({ hwnd, left, top, right, bottom, zoomed: zoomed !== 0 });
  }

  private send(line: string): void {
    if (this.disposed) return;
    this.ensure();
    if (!this.child) return;
    if (!this.ready) {
      // Keep only the newest movement so a slow first start does not replay a
      // second of old positions before the latest one. Button transitions are
      // kept in order: dropping a press or its release would leave a drag open.
      if (line.startsWith('M ') || line.startsWith('P ')) {
        const last = this.pending.length - 1;
        if (last >= 0 && this.pending[last]!.startsWith(line.slice(0, 2))) this.pending[last] = line;
        else this.pending.push(line);
      } else {
        this.pending.push(line);
        // Bound the queue. Drop the oldest movement first; button events are
        // what keep the desktop consistent.
        if (this.pending.length > 24) {
          const move = this.pending.findIndex((l) => l.startsWith('M '));
          if (move >= 0) this.pending.splice(move, 1);
          else this.pending.shift();
        }
      }
      return;
    }

    // A helper that is stuck in a user32 call cannot read its pipe. Node then
    // buffers every write in memory, and because the cursor moves on almost
    // every frame the queue grows without bound until the app runs out of
    // memory - one of the ways this app used to freeze after a long session.
    // Movement is disposable: drop it and let the next frame carry the current
    // position. Button transitions are never dropped.
    const backlog = this.child.stdin.writableLength;
    if (backlog > MAX_STDIN_BACKLOG && (line.startsWith('M ') || line.startsWith('P '))) {
      const now = Date.now();
      if (now - this.backlogLoggedAt > 5_000) {
        this.backlogLoggedAt = now;
        log.warn('pointer', 'Pointer helper is not reading its input; dropping movement.', {
          backlog_bytes: backlog,
        });
      }
      return;
    }

    this.write(line);
  }

  private write(line: string): void {
    const child = this.child;
    // `destroyed` and `writableEnded` are the only reliable signals that the
    // pipe is closed before the 'error' event has been delivered. Checking them
    // keeps a pinch after a helper restart from writing at all, instead of
    // relying on the error handler to clean up afterwards.
    if (!child || child.stdin.destroyed || child.stdin.writableEnded) {
      this.child = null;
      this.ready = false;
      return;
    }
    try {
      child.stdin.write(`${line}\n`);
    } catch {
      this.child = null;
      this.ready = false;
    }
  }

  private ensure(): void {
    if (!this.supported || this.disposed) return;
    if (this.child && this.child.exitCode === null && !this.child.killed) return;

    try {
      mkdirSync(dirname(this.scriptPath), { recursive: true, mode: 0o700 });
      writeFileSync(this.scriptPath, POINTER_AGENT_SOURCE, { mode: 0o600 });
    } catch {
      return;
    }

    let child: ChildProcessWithoutNullStreams;
    try {
      child = spawn(
        resolveShell(),
        [
          '-NoLogo',
          '-NoProfile',
          '-NonInteractive',
          '-WindowStyle',
          'Hidden',
          '-ExecutionPolicy',
          'Bypass',
          '-File',
          this.scriptPath,
        ],
        { windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] },
      );
    } catch {
      return;
    }

    this.child = child;
    this.ready = false;

    let readyTimer: NodeJS.Timeout | null = setTimeout(() => {
      readyTimer = null;
      // No READY line: the helper is not safe to use. Kill it and let the next
      // move retry from scratch instead of queueing forever.
      if (!this.ready) {
        try {
          child.kill();
        } catch {
          /* already gone */
        }
      }
    }, SPAWN_READY_TIMEOUT_MS);
    readyTimer.unref?.();

    child.stdout.setEncoding('utf8');
    let output = '';
    child.stdout.on('data', (chunk: string) => {
      // An old child can outlive a replacement for a moment; only the current
      // one may flip readiness or answer a grab.
      if (this.child !== child) return;
      output += chunk;
      let newline: number;
      while ((newline = output.indexOf('\n')) >= 0) {
        const line = output.slice(0, newline).replace(/\r$/, '').trim();
        output = output.slice(newline + 1);
        if (!line) continue;
        if (!this.ready && line === 'READY') {
          this.ready = true;
          if (readyTimer) {
            clearTimeout(readyTimer);
            readyTimer = null;
          }
          for (const queued of this.pending) this.write(queued);
          this.pending = [];
          continue;
        }
        this.handleLine(line);
      }
      // Do not grow unbounded if the helper ever writes noise before READY.
      if (!this.ready && output.length > 4096) output = output.slice(-64);
    });
    // Nothing useful goes to stderr; draining it prevents a full pipe from
    // blocking the helper.
    child.stderr.resume();
    child.on('error', () => {
      if (this.child === child) {
        this.child = null;
        this.ready = false;
      }
    });
    child.on('exit', () => {
      if (this.child === child) {
        this.child = null;
        this.ready = false;
      }
      // The helper owned the Alt key. A helper that dies with the switcher open
      // would otherwise leave Alt down for the rest of the Windows session, long
      // after ORBIT is gone, and every later click and keystroke would be
      // Alt-modified. Re-spawn one just to release it.
      if (this.cycling) {
        this.cycling = false;
        log.warn('pointer', 'Pointer helper exited with the switcher open; releasing Alt.', {});
        this.send('N');
      }
    });

    // A dead pipe must never take the app down.
    //
    // Reported: "when I disable control of mouse pointer with hand to recenter
    // cursor and then enable it back, and then pinch, the app just crashes.
    // Everything just freezes and I have to close and reopen it."
    //
    // Disabling and re-enabling replaces the helper. The replacement takes a
    // moment to print READY, and a pinch in that window writes to the *old*
    // child's stdin — which is already gone. `stdin.write` to a closed pipe
    // emits `EPIPE` as an error *event on the stream*, not as a thrown error, so
    // the try/catch around the write never saw it. An unhandled 'error' event on
    // a stream is fatal in Node, and in Electron it takes the whole main process
    // with it: the window stops responding and the app has to be restarted.
    //
    // Handled here, on every stream, so any broken pipe is treated as "the
    // helper is gone" and the next send simply respawns it.
    const forgetChild = (): void => {
      if (this.child !== child) return;
      this.child = null;
      this.ready = false;
    };
    child.stdin.on('error', forgetChild);
    child.stdout.on('error', forgetChild);

    // Writing to a pipe nobody is reading fills it and blocks the event loop.
    // Ignore backpressure rather than waiting: a missed pointer move is
    // harmless, and the next frame carries the current position anyway.
    child.stdin.on('drain', () => {});
  }
}
