# Prove the real cursor reaches all four corners of the display when it is
# driven in the helper's coordinate space.
#
# This is the hardware half of the invisible-box fix. probe-dpi-parent.ps1 shows
# that the helper is in DIP; this shows that a DIP coordinate at the far edge is
# the far edge of the physical panel, not 80% of it.
#
# The cursor is moved to each corner in the virtualised space and read back from
# a per-monitor-v2 thread, which reports *physical* pixels. On this 1920x1080 /
# 1536x864 machine the bottom-right DIP coordinate must read back as 1919x1079.
#
# The cursor is put back where it was. Windows PowerShell only.
$ErrorActionPreference = 'Stop'
Add-Type -Namespace OrbitReach -Name Cursor -MemberDefinition @'
[DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
[DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT point);
[DllImport("user32.dll")] public static extern int GetSystemMetrics(int index);
[StructLayout(LayoutKind.Sequential)] public struct POINT { public int X; public int Y; }
'@

$UNAWARE = [IntPtr](-1)
$PMV2 = [IntPtr](-4)

function Cursor {
  $point = New-Object OrbitReach.Cursor+POINT
  if (-not [OrbitReach.Cursor]::GetCursorPos([ref]$point)) { throw 'GetCursorPos failed' }
  return [pscustomobject]@{ x = $point.X; y = $point.Y }
}

# What the desktop calls the screen (DIP), and what the panel really is.
[void][OrbitReach.Cursor]::SetThreadDpiAwarenessContext($UNAWARE)
$dipW = [OrbitReach.Cursor]::GetSystemMetrics(0)
$dipH = [OrbitReach.Cursor]::GetSystemMetrics(1)
$saved = Cursor
[void][OrbitReach.Cursor]::SetThreadDpiAwarenessContext($PMV2)
$physW = [OrbitReach.Cursor]::GetSystemMetrics(0)
$physH = [OrbitReach.Cursor]::GetSystemMetrics(1)
[void][OrbitReach.Cursor]::SetThreadDpiAwarenessContext($UNAWARE)
Write-Output ("DIP screen " + $dipW + "x" + $dipH + ", panel " + $physW + "x" + $physH +
  ", cursor starts at " + $saved.x + "," + $saved.y)

# Move in the virtualised space, exactly as the desktop's pointer stream does,
# then read the real position from a physical-pixel thread.
$corners = @(
  @{ name = 'top-left';     x = 0;          y = 0;          px = 0;          py = 0 },
  @{ name = 'top-right';    x = $dipW - 1;  y = 0;          px = $physW - 1; py = 0 },
  @{ name = 'bottom-left';  x = 0;          y = $dipH - 1;  px = 0;          py = $physH - 1 },
  @{ name = 'bottom-right'; x = $dipW - 1;  y = $dipH - 1;  px = $physW - 1; py = $physH - 1 }
)
$failed = $false
foreach ($corner in $corners) {
  if (-not [OrbitReach.Cursor]::SetCursorPos($corner.x, $corner.y)) {
    Write-Output ("FAIL: SetCursorPos(" + $corner.x + "," + $corner.y + ") was refused")
    $failed = $true
    continue
  }
  [void][OrbitReach.Cursor]::SetThreadDpiAwarenessContext($PMV2)
  $physical = Cursor
  [void][OrbitReach.Cursor]::SetThreadDpiAwarenessContext($UNAWARE)
  Write-Output ("{0,-13} DIP {1,4},{2,-4} -> physical {3,4},{4,-4}" -f $corner.name, $corner.x, $corner.y, $physical.x, $physical.y)
  if ($physical.x -ne $corner.px -or $physical.y -ne $corner.py) {
    Write-Output ("FAIL: expected physical " + $corner.px + "," + $corner.py)
    $failed = $true
  }
}

# Put the cursor back before reporting, even on failure.
[void][OrbitReach.Cursor]::SetCursorPos($saved.x, $saved.y)
if ($failed) { exit 1 }
Write-Output 'PASS: all four DIP corners are reachable on the physical panel'
