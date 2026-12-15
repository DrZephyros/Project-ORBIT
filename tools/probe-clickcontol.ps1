# Does Windows pair two synthetic clicks at all?
#
# This is the control for probe-clickpair.ps1: identical synthetic clicks, but
# the second one is aimed at a real window with a message queue that records
# everything it receives. If a zero-drift 200 ms pair is still not reported as a
# double-click here, the fault is in the injection, not in ORBIT's logic.
#
# Run it with the mouse left alone: the window is small and the test moves the
# real cursor onto it.

$ErrorActionPreference = 'Stop'

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Text;
using System.Windows.Forms;
using System.Runtime.InteropServices;

public static class Inject {
  [DllImport("user32.dll")]
  public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")]
  public static extern void mouse_event(uint flags, int dx, int dy, uint data, UIntPtr extra);
  [DllImport("user32.dll")]
  public static extern uint GetDoubleClickTime();
  [DllImport("user32.dll")]
  public static extern int GetSystemMetrics(int index);
  public const uint DOWN = 0x0002, UP = 0x0004;
}

public class ClickSink : Form {
  public List<string> Log = new List<string>();
  public ClickSink() {
    FormBorderStyle = FormBorderStyle.FixedToolWindow;
    StartPosition = FormStartPosition.Manual;
    Bounds = new System.Drawing.Rectangle(300, 300, 260, 80);
    TopMost = true;
    Text = "ORBIT click sink - leave the mouse alone";
  }
  protected override void WndProc(ref Message m) {
    string name = null;
    if (m.Msg == 0x0201) name = "LBUTTONDOWN";
    else if (m.Msg == 0x0202) name = "LBUTTONUP";
    else if (m.Msg == 0x0203) name = "LBUTTONDBLCLK";
    else if (m.Msg == 0x0084) name = null;  // WM_NCHITTEST, too noisy
    if (name != null && Log.Count < 200) {
      Log.Add(name);
      StringBuilder sb = new StringBuilder();
      foreach (string s in Log) sb.Append(s).Append(' ');
      Text = "ORBIT click sink | " + sb.ToString();
    }
    base.WndProc(ref m);
  }
}
"@ -ReferencedAssemblies System.Windows.Forms, System.Drawing

$sink = New-Object ClickSink
$sink.Show()
[System.Windows.Forms.Application]::DoEvents()
Start-Sleep -Milliseconds 400

# A point inside the sink's client area.
$x = $sink.Left + 120
$y = $sink.Top + 40

$time = [Inject]::GetDoubleClickTime()
$slop = [Inject]::GetSystemMetrics(36)
Write-Output "system: ${time} ms, ${slop} px"
Write-Output "sink client point: ($x,$y)  window handle: $($sink.Handle)"
Write-Output ''

function Try-Pair([string]$label, [int]$gapMs, [int]$ox, [int]$oy, [int]$pause) {
  $sink.Log.Clear()
  [Inject]::SetCursorPos($x, $y) | Out-Null
  [System.Windows.Forms.Application]::DoEvents()
  Start-Sleep -Milliseconds 250
  [Inject]::mouse_event([Inject]::DOWN, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 40
  [Inject]::mouse_event([Inject]::UP, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds $pause
  if ($ox -ne 0 -or $oy -ne 0) { [Inject]::SetCursorPos($x + $ox, $y + $oy) | Out-Null }
  Start-Sleep -Milliseconds $gapMs
  [Inject]::mouse_event([Inject]::DOWN, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 40
  [Inject]::mouse_event([Inject]::UP, 0, 0, 0, [UIntPtr]::Zero)
  # Pump until the queue is quiet so the sink has seen everything.
  $deadline = [Environment]::TickCount + 600
  while ([Environment]::TickCount -lt $deadline) {
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 10
  }
  $got = ($sink.Log -join ' ')
  $verdict = 'two singles'
  if ($got -match 'LBUTTONDBLCLK') { $verdict = 'PAIRED' }
  Write-Output ("{0,-24} gap={1,4} ms offset=({2},{3}) -> {4,-11} [{5}]" -f $label, $gapMs, $ox, $oy, $verdict, $got)
}

try {
  Try-Pair 'same point, 120 ms' 120 0 0 120
  Try-Pair 'same point, 250 ms' 250 0 0 120
  Try-Pair 'drift 3 px'         150 3 0 120
  Try-Pair 'drift 20 px'        150 20 0 120
  Try-Pair 'drift 35 px'        150 35 0 120
  Try-Pair 'beyond the time'    600 0 0 120
} finally {
  $sink.Close()
}
