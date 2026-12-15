# Extract the pointer helper from the compiled bundle, then talk to it over its
# own line protocol. Windows PowerShell only; nothing here moves the pointer.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools/check-helper.ps1
#
# It answers four questions about the built code that no unit test can:
#   1. does the embedded C# still compile (a signature typo kills every gesture),
#   2. does the PowerShell still parse,
#   3. do `DQ` (double-click rules) and `U` (target size) answer at all,
#   4. does the helper pin itself to the display's DIP space when it inherits a
#      per-monitor-v2 parent, as it does from Electron? (probe-dpi-parent.ps1)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
  node tools/extract-helper.cjs
  if ($LASTEXITCODE -ne 0) { throw 'could not extract the helper' }

  $script = Join-Path $env:TEMP 'orbit-helper.ps1'
  $errors = $null
  [void][System.Management.Automation.Language.Parser]::ParseFile($script, [ref]$null, [ref]$errors)
  if ($errors.Count) {
    $errors | ForEach-Object { Write-Output "PARSE ERROR: $($_.Message) (line $($_.Extent.StartLineNumber))" }
    throw 'the helper does not parse'
  }
  Write-Output 'parse: OK'

  node tools/probe-helper.cjs
  if ($LASTEXITCODE -ne 0) { throw 'the helper did not answer its queries' }

  # The cursor's reach depends on this: the helper must be in the same pixel
  # space as Electron even when spawned by a per-monitor-v2 process.
  & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'probe-dpi-parent.ps1')
  if ($LASTEXITCODE -ne 0) { throw 'the helper is not in the display coordinate space' }
} finally {
  Pop-Location
}
