# Start the extracted pointer helper, send it the read-only queries, and print
# its answers. Nothing here moves the pointer or clicks.
$ErrorActionPreference = 'Stop'
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = 'powershell.exe'
$psi.Arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + (Join-Path $env:TEMP 'orbit-helper.ps1') + '"'
$psi.RedirectStandardInput = $true
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.UseShellExecute = $false
$proc = [System.Diagnostics.Process]::Start($psi)

# Keep draining stderr in the background: a redirected pipe that fills up blocks
# the child, which is what made every answer look empty on the first attempt.
$errors = New-Object System.Collections.Concurrent.ConcurrentQueue[string]
$sink = {
  param($reader, $queue)
  while ($null -ne ($line = $reader.ReadLine())) { $queue.Enqueue($line) }
}
$drain = [System.Threading.Tasks.Task]::Run([Action] { & $sink $proc.StandardError $errors })

# Read one answer line, or give up after a few seconds.
function Ask($line) {
  $proc.StandardInput.WriteLine($line)
  $proc.StandardInput.Flush()
  $task = $proc.StandardOutput.ReadLineAsync()
  if ($task.Wait(4000)) { return $task.Result }
  return '<timeout>'
}

$ready = Ask ''
Write-Output "first line: $ready"
if ($ready -ne 'READY') {
  $proc.Kill()
  Write-Output 'STDERR:'
  Write-Output ($errors.ToArray() -join "`n")
  exit 1
}

Write-Output ("Q   -> " + (Ask 'Q'))
# The taskbar corner, then the middle of the screen: two very different targets.
Write-Output ("U 5 5 -> " + (Ask 'U 5 5'))
$w = (Get-CimInstance Win32_VideoController | Select-Object -First 1).CurrentHorizontalResolution
$h = (Get-CimInstance Win32_VideoController | Select-Object -First 1).CurrentVerticalResolution
Write-Output ("U mid -> " + (Ask ("U {0} {1}" -f [int]($w/2), [int]($h/2))))
Write-Output ("Q 2nd -> " + (Ask 'Q'))
Write-Output ("Q quit-> " + (Ask 'Q'))

$proc.StandardInput.Close()
if (-not $proc.WaitForExit(6000)) { $proc.Kill(); Write-Output 'helper did not exit on stdin close' }
[void]$drain.Wait(2000)
$err = $errors.ToArray()
if ($err.Count) { Write-Output ("STDERR:`n" + ($err -join "`n")) } else { Write-Output 'stderr: clean' }
Write-Output ("exit code: " + $proc.ExitCode)
