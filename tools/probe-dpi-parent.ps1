# Prove the pointer helper works in the display's DIP space even when its parent
# is per-monitor DPI-aware - which is exactly how Electron spawns it.
#
# This is the regression that produced "the bottom part and the right side are
# boxed up, my mouse pointer cannot move there": the helper inherited Electron's
# per-monitor-v2 context, so SetCursorPos took physical pixels (1920x1080) while
# the desktop mapped the hand onto Display.bounds (1536x864 of DIP at 125%). The
# cursor could only reach the top-left 80% of the screen.
#
# The probe:
#   1. puts its own thread into per-monitor-v2 and reports GetSystemMetrics,
#   2. starts the helper from that thread, so the helper inherits PMv2,
#   3. asks the helper (`SP`) what space it is in,
#   4. puts its own thread into the virtualised space and reports that too,
#   5. requires the helper's answer to equal the virtualised one.
#
# Windows PowerShell only. Nothing here moves the pointer or clicks.
$ErrorActionPreference = 'Stop'
Add-Type -Namespace OrbitProbe -Name Dpi -MemberDefinition @'
[DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
[DllImport("user32.dll")] public static extern int GetSystemMetrics(int index);
'@

# -4 = DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, -1 = UNAWARE.
$PMV2 = [IntPtr](-4)
$UNAWARE = [IntPtr](-1)

[void][OrbitProbe.Dpi]::SetThreadDpiAwarenessContext($PMV2)
$physicalW = [OrbitProbe.Dpi]::GetSystemMetrics(0)
$physicalH = [OrbitProbe.Dpi]::GetSystemMetrics(1)
Write-Output ("parent (per-monitor v2) sees: " + $physicalW + "x" + $physicalH)

$helper = Join-Path $env:TEMP 'orbit-helper.ps1'
if (-not (Test-Path $helper)) { throw "the helper has not been extracted: $helper" }

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = 'powershell.exe'
$psi.Arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $helper + '"'
$psi.RedirectStandardInput = $true
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.UseShellExecute = $false
# Started from this thread, which is per-monitor-v2 right now, so the helper
# inherits PMv2 exactly as it does from Electron's main process.
$proc = [System.Diagnostics.Process]::Start($psi)
if ($null -eq $proc) { throw 'could not start the helper' }

$errors = New-Object System.Collections.Concurrent.ConcurrentQueue[string]
$sink = {
  param($reader, $queue)
  while ($null -ne ($line = $reader.ReadLine())) { $queue.Enqueue($line) }
}
$drain = [System.Threading.Tasks.Task]::Run([Action] { & $sink $proc.StandardError $errors })

function Ask($line) {
  $proc.StandardInput.WriteLine($line)
  $proc.StandardInput.Flush()
  $task = $proc.StandardOutput.ReadLineAsync()
  if ($task.Wait(5000)) { return $task.Result }
  return '<timeout>'
}

# The helper pins its own thread to the virtualised space before printing READY.
$ready = Ask ''
Write-Output ("helper READY: " + $ready)
if ($ready -ne 'READY') {
  try { $proc.Kill() } catch { }
  throw ("the helper never reached READY; stderr: " + (($errors.ToArray()) -join ' '))
}

$screen = Ask 'SP'
Write-Output ("helper SP: " + $screen)
$proc.StandardInput.Close()
[void]$proc.WaitForExit(6000)
# The stderr reader can throw once the child's pipe is torn down; the answers
# are already in hand, so that is not a failure of the probe.
try { [void]$drain.Wait(2000) } catch { }

$parsed = [regex]::Match($screen, '^SCREEN (\d+) (\d+)$')
if (-not $parsed.Success) { throw "SP did not answer with SCREEN w h, got: $screen" }
$helperW = [int]$parsed.Groups[1].Value
$helperH = [int]$parsed.Groups[2].Value

# What this thread sees once virtualised: the size Electron calls Display.bounds.
[void][OrbitProbe.Dpi]::SetThreadDpiAwarenessContext($UNAWARE)
$dipW = [OrbitProbe.Dpi]::GetSystemMetrics(0)
$dipH = [OrbitProbe.Dpi]::GetSystemMetrics(1)
Write-Output ("virtualised space: " + $dipW + "x" + $dipH)

if ($helperW -ne $dipW -or $helperH -ne $dipH) {
  throw ("REGRESSION: the helper is in " + $helperW + "x" + $helperH +
    " but the desktop is in " + $dipW + "x" + $dipH +
    "; the cursor cannot reach the right or bottom of the screen")
}
if ($physicalW -ne $dipW -or $physicalH -ne $dipH) {
  Write-Output ("PASS (this display is scaled: physical " + $physicalW + "x" + $physicalH +
    " vs DIP " + $dipW + "x" + $dipH + ", so the pin was doing real work)")
} else {
  Write-Output 'PASS (display is at 100%; the pin is a no-op here and the spaces agree)'
}
