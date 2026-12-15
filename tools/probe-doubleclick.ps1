# Does the real pointer helper's double-click actually double-click?
#
# This drives the helper that ORBIT ships (extracted from dist, not a copy) and
# asks Windows itself whether a double-click came out: a small window counts the
# WM_LBUTTONDBLCLK it receives.
#
# The comparison that matters is `D`/`U` twice - what the app used to do - against
# `DD`, which is what it does now. Run with the mouse left alone: this moves the
# real cursor onto the test window.

$ErrorActionPreference = 'Stop'

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Text;
using System.Windows.Forms;
using System.Runtime.InteropServices;

public class DblSink : Form {
  public List<string> Log = new List<string>();
  public DblSink() {
    FormBorderStyle = FormBorderStyle.FixedToolWindow;
    StartPosition = FormStartPosition.Manual;
    Bounds = new System.Drawing.Rectangle(300, 300, 300, 90);
    TopMost = true;
    Text = "ORBIT double-click sink - leave the mouse alone";
  }
  protected override void WndProc(ref Message m) {
    string name = null;
    if (m.Msg == 0x0201) name = "DOWN";
    else if (m.Msg == 0x0202) name = "UP";
    else if (m.Msg == 0x0203) name = "DBLCLK";
    if (name != null && Log.Count < 100) {
      Log.Add(name);
      Text = "ORBIT sink | " + string.Join(" ", Log.ToArray());
    }
    base.WndProc(ref m);
  }
}
"@ -ReferencedAssemblies System.Windows.Forms, System.Drawing

$sink = New-Object DblSink
$sink.Show()
[System.Windows.Forms.Application]::DoEvents()
Start-Sleep -Milliseconds 400

$x = $sink.Left + 150
$y = $sink.Top + 45

# The helper the app actually runs: extracted from the built main process.
$script = Join-Path $env:TEMP 'orbit-helper.ps1'
node (Join-Path $PSScriptRoot 'extract-helper.cjs') $script | Out-Null

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = 'powershell.exe'
$psi.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`""
$psi.RedirectStandardInput = $true
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.UseShellExecute = $false
$helper = [System.Diagnostics.Process]::Start($psi)

# The helper echoes its PowerShell version banner before READY.
$ready = ''
while ($true) {
  $line = $helper.StandardOutput.ReadLine()
  if ($null -eq $line) { break }
  $ready = $line
  if ($line -eq 'READY') { break }
}
Write-Output "helper: $ready"
if ($ready -ne 'READY') {
  Write-Output "helper failed to start: $($helper.StandardError.ReadToEnd())"
  exit 1
}

function Pump([int]$ms) {
  $deadline = [Environment]::TickCount + $ms
  while ([Environment]::TickCount -lt $deadline) {
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 10
  }
}

function Run-Case([string]$label, [string[]]$commands, [int]$pumpMs = 120) {
  $sink.Log.Clear()
  Pump 300
  foreach ($c in $commands) {
    $helper.StandardInput.WriteLine($c)
    Pump $pumpMs
  }
  Pump 400
  $got = ($sink.Log -join ' ')
  $verdict = 'NOT a double-click'
  if ($got -match 'DBLCLK') { $verdict = 'DOUBLE-CLICK' }
  Write-Output ("{0,-34} {1,-18} [{2}]" -f $label, $verdict, $got)
}

try {
  # What the app used to do: two ordinary clicks, each pinning the cursor first.
  # The second one is aimed a hand's drift away from the first, as a real hand is.
  Run-Case 'two clicks, 7 px apart (old)' @(
    "M $x $y", 'D', 'U',
    "M $($x + 7) $($y + 3)", 'D', 'U'
  )
  Run-Case 'two clicks, 15 px apart (old)' @(
    "M $x $y", 'D', 'U',
    "M $($x + 15) $($y + 5)", 'D', 'U'
  )
  # What the app does now.
  Run-Case 'DD at the first point (new)' @("DD $x $y")
  Run-Case 'DD again, other drift' @("DD $x $y")

  # A real click followed by the second half only, inside Windows' window: the
  # app sends `DC` here. Two clicks at one pixel must come out as one pair.
  Run-Case 'click, then DC inside 500 ms' @(
    "M $x $y", 'D', 'U', "DC $x $y"
  )
  # 300 ms per command puts the second click ~600 ms after the first: Windows has
  # given up, so a single second click stays two singles - which is why the app
  # falls back to `DD` there.
  Run-Case 'click, then DC after 500 ms' @(
    "M $x $y", 'D', 'U', "DC $x $y"
  ) 300
  # ...and the self-contained pair still opens, however late it arrives.
  Run-Case 'click, then DD after 500 ms' @(
    "M $x $y", 'D', 'U', "DD $x $y"
  ) 300
} finally {
  $helper.StandardInput.WriteLine('Q')
  $helper.StandardInput.Close()
  if (-not $helper.WaitForExit(3000)) { $helper.Kill() }
  $err = $helper.StandardError.ReadToEnd()
  if ($err.Trim() -ne '') { Write-Output "helper stderr: $err" }
  $sink.Close()
}
