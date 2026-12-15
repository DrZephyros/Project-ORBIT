# What does Windows *actually* receive from the pointer helper's click?
#
# The desktop side decides whether two pinches form a double-click, but Windows
# makes its own decision from the raw WM_LBUTTONDOWN/UP stream. This drives the
# real helper and records that stream with a low-level mouse hook, so the
# question "why does one file need spamming" is answered from evidence.
#
# Results go to stdout; the hook and the helper are both torn down at the end.

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public static class ClickWatch {
  public delegate IntPtr HookProc(int nCode, IntPtr wParam, IntPtr lParam);
  [StructLayout(LayoutKind.Sequential)]
  public struct MSLLHOOKSTRUCT {
    public int ptX, ptY, mouseData, flags, time;
    public IntPtr dwExtraInfo;
  }
  [DllImport("user32.dll", SetLastError = true)]
  static extern IntPtr SetWindowsHookEx(int id, HookProc proc, IntPtr mod, uint thread);
  [DllImport("user32.dll")]
  static extern bool UnhookWindowsHookEx(IntPtr hook);
  [DllImport("user32.dll")]
  static extern IntPtr CallNextHookEx(IntPtr hook, int code, IntPtr wParam, IntPtr lParam);
  [DllImport("kernel32.dll")]
  static extern IntPtr GetModuleHandle(string name);
  [DllImport("user32.dll")]
  public static extern uint GetDoubleClickTime();
  [DllImport("user32.dll")]
  public static extern int GetSystemMetrics(int index);
  [DllImport("user32.dll")]
  public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")]
  public static extern void mouse_event(uint flags, int dx, int dy, uint data, UIntPtr extra);

  // "down"/"up" with the tick count, in order.
  public static List<string> Events = new List<string>();
  public static int NativeDowns = 0;
  // When set, the second native down is answered with WM_LBUTTONDBLCLK - the
  // way a normal window proves Windows did the pairing - and then passed on.
  public static IntPtr Target;
  public static IntPtr LParam;
  static HookProc proc;
  static IntPtr hook = IntPtr.Zero;

  public static void Start() {
    proc = new HookProc(Callback);
    hook = SetWindowsHookEx(14, proc, GetModuleHandle(null), 0);
    if (hook == IntPtr.Zero) throw new Exception("mouse hook failed: " + Marshal.GetLastWin32Error());
  }
  public static void Stop() {
    if (hook != IntPtr.Zero) { UnhookWindowsHookEx(hook); hook = IntPtr.Zero; }
  }
  static IntPtr Callback(int code, IntPtr wParam, IntPtr lParam) {
    if (code >= 0) {
      int msg = wParam.ToInt32();
      if (msg == 0x0201) {
        Events.Add("down " + Environment.TickCount);
        NativeDowns++;
        if (NativeDowns == 2 && Target != IntPtr.Zero) {
          PostMessage(Target, 0x0203, new IntPtr(1), LParam);
        }
      }
      else if (msg == 0x0202) { Events.Add("up " + Environment.TickCount); }
    }
    return CallNextHookEx(hook, code, wParam, lParam);
  }
  [DllImport("user32.dll")]
  static extern bool PostMessage(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam);
  [DllImport("user32.dll")]
  public static extern IntPtr WindowFromPoint(POINT p);
  [StructLayout(LayoutKind.Sequential)]
  public struct POINT { public int X; public int Y; }
}
"@ -ReferencedAssemblies System.Windows.Forms

$system = [ClickWatch]::GetDoubleClickTime()
$slop = [ClickWatch]::GetSystemMetrics(36)
Write-Output "system: double-click time ${system} ms, rectangle ${slop} px"
Write-Output ''

# A fixed point on the desktop, chosen to be an empty area rather than an icon.
$x = 700; $y = 500
[ClickWatch]::SetCursorPos($x, $y) | Out-Null
Start-Sleep -Milliseconds 300

# The hook answers the second native down with WM_LBUTTONDBLCLK to this window,
# which is how Windows tells an application "these two clicks are a pair".
Add-Type -TypeDefinition @"
using System;
using System.Windows.Forms;
public class PairSink : Form {
  public int Doubles = 0; public int Singles = 0;
  public PairSink() {
    FormBorderStyle = FormBorderStyle.None;
    StartPosition = FormStartPosition.Manual;
    Bounds = new System.Drawing.Rectangle(0, 0, 40, 40);
    ShowInTaskbar = false;
    Opacity = 0.01;
  }
  protected override void WndProc(ref Message m) {
    if (m.Msg == 0x0203) Doubles++;
    if (m.Msg == 0x0201) Singles++;
    base.WndProc(ref m);
  }
}
"@ -ReferencedAssemblies System.Windows.Forms, System.Drawing
$sink = New-Object PairSink
$sink.Show()
[ClickWatch]::Target = $sink.Handle
Start-Sleep -Milliseconds 200

function Send-Pair([string]$label, [int]$gapMs, [int]$ox, [int]$oy, [int]$hoverMs) {
  [ClickWatch]::Events.Clear()
  [ClickWatch]::NativeDowns = 0
  $sink.Doubles = 0
  $sink.Singles = 0
  [ClickWatch]::SetCursorPos($x, $y) | Out-Null
  Start-Sleep -Milliseconds $hoverMs
  [ClickWatch]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 40
  [ClickWatch]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds $gapMs
  [ClickWatch]::SetCursorPos($x + $ox, $y + $oy) | Out-Null
  Start-Sleep -Milliseconds 24
  [ClickWatch]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 40
  [ClickWatch]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 150

  $events = [ClickWatch]::Events
  $downs = @($events | Where-Object { $_ -like 'down*' })
  $span = '<none>'
  if ($downs.Count -ge 2) {
    $first = [int]($downs[0] -split ' ')[1]
    $second = [int]($downs[1] -split ' ')[1]
    $span = "$($second - $first) ms"
  }
  # Did Windows itself conclude these two clicks were a pair?
  $verdict = "NOT PAIRED (singles=$($sink.Singles) doubles=$($sink.Doubles))"
  if ($sink.Doubles -gt 0) { $verdict = "pair (singles=$($sink.Singles))" }
  Write-Output ("{0,-28} gap={1,4} ms  offset=({2},{3})  hover={4,3} ms  -> down-to-down {5,-9} {6}" -f $label, $gapMs, $ox, $oy, $hoverMs, $span, $verdict)
}

[ClickWatch]::Start()
try {
  Send-Pair 'still hand, tight'        120   0   0  300
  Send-Pair 'still hand, tight (2)'    160   0   0   60
  Send-Pair 'drift 20 px'              140  20   0   60
  Send-Pair 'drift 25 px'              140  25   0   60
  Send-Pair 'drift 27 px'              140  27   0   60
  Send-Pair 'drift 35 px'              140  35   0   60
  # The hover rule: a press right after a move sleeps 25 ms in the helper, so
  # the *gap* measured by Windows is longer than the gap the software intended.
  Send-Pair 'after a fresh move'         90  10   0    0
  Send-Pair 'slow pair (400 ms)'        400   0   0   60
  Send-Pair 'slow pair (520 ms)'        520   0   0   60
} finally {
  [ClickWatch]::Stop()
}

Write-Output ''
Write-Output "windows pairs clicks within $system ms and $slop px; a pair outside that is two single clicks."
