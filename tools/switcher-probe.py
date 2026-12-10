"""Does the Windows task switcher move between *rows* with the arrow keys?

The left-hand three-finger pinch steps the shell's Alt+Tab switcher with Tab and
Shift+Tab, which walks one row. With five or more windows the shell draws the
switcher as a grid, so the second row is unreachable and the gesture appears to
work "only on the first row" - the report:

    "when I use the three finger pinch gesture with my left hand it works for the
     first row ... but it doesn't work on the rows below it. I should be able to
     move up and down as well."

Whether a vertical step is possible at all is a question about the shell, not
about this code, so it is answered by driving the real switcher: five titled
windows, a real Alt hold, and the foreground window read back afterwards.

Run from the repo root:

    py -3 tools/switcher-probe.py

Writes tools/out/switcher-probe.json. Opens five windows for the duration.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import ctypes
from ctypes import windll, wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tools" / "out"

user32 = windll.user32
VK_MENU, VK_TAB, VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT = 0x12, 0x09, 0x26, 0x28, 0x25, 0x27
KEYEVENTF_KEYUP = 0x0002

WINDOW_SCRIPT = r"""
import sys, tkinter as tk
title = sys.argv[1]
root = tk.Tk()
root.title(title)
root.geometry("260x120+120+%s" % sys.argv[2])
tk.Label(root, text=title, font=("Segoe UI", 28)).pack(expand=True)
root.after(150000, root.destroy)
root.mainloop()
"""


def key(vk: int, up: bool = False) -> None:
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP if up else 0, 0)


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def title_of(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def foreground_title() -> str:
    return title_of(user32.GetForegroundWindow())


def find_window(title: str) -> int:
    found: list[int] = []

    def _cb(hwnd, _lparam):
        if title_of(hwnd) == title:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found[0] if found else 0


def activate(title: str, settle: float = 0.35) -> bool:
    hwnd = find_window(title)
    if not hwnd:
        return False
    # Restore + raise, then give the shell a moment to update its z-order.
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    time.sleep(settle)
    return True


def run_switcher(steps: list[int]) -> str:
    """Hold Alt, press Tab once, then the extra keys, and read what won."""
    key(VK_MENU)
    time.sleep(0.05)
    key(VK_TAB)
    key(VK_TAB, up=True)
    time.sleep(0.25)
    for vk in steps:
        key(vk)
        key(vk, up=True)
        time.sleep(0.20)
    key(VK_MENU, up=True)
    time.sleep(0.60)
    return foreground_title()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    titles = [f"OSPROBE{i}" for i in range(1, 6)]
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", WINDOW_SCRIPT, t, str(120 + 40 * i)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for i, t in enumerate(titles)
    ]
    try:
        time.sleep(2.5)
        for t in titles:
            if not activate(t):
                print(f"could not open {t}")
                return 2

        checks: list[tuple[str, bool, str]] = []

        # The baseline: one Tab with Alt held moves the highlight off the window
        # that was already in front. Which window it lands on depends on the
        # shell's MRU order, which is not this probe's business - only that it
        # *moved*.
        # The baseline is what a plain Alt+Tab does. Which window that is depends
        # on the shell's MRU order, so nothing is asserted about the window
        # itself - only that each arrow lands somewhere *else*, which cannot
        # happen unless the switcher is open and the arrow moved it.
        activate("OSPROBE5")
        baseline = run_switcher([])

        activate("OSPROBE5")
        down = run_switcher([VK_DOWN])
        activate("OSPROBE5")
        up = run_switcher([VK_UP])
        activate("OSPROBE5")
        right = run_switcher([VK_RIGHT])

        # An arrow that the switcher honours changes *which* window is activated,
        # so each one is compared against the no-arrow baseline.
        checks.append(("the switcher picks some window", baseline != "", baseline))
        checks.append(
            ("the down arrow moves the highlight", down != baseline, f"down={down} baseline={baseline}")
        )
        checks.append(
            ("the up arrow moves the highlight", up != baseline, f"up={up} baseline={baseline}")
        )
        checks.append(
            ("the right arrow moves the highlight", right != baseline, f"right={right} baseline={baseline}")
        )

        report = {
            "baseline": baseline,
            "down": down,
            "up": up,
            "right": right,
            "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks],
        }
        (OUT / "switcher-probe.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        for name, ok, detail in checks:
            print(f"  {'PASS' if ok else 'FAIL'}  {name}  ({detail})")
        failed = [c for c in checks if not c[1]]
        print(f"\n{len(checks) - len(failed)} passed, {len(failed)} failed")
        return 0 if not failed else 1
    finally:
        for p in procs:
            p.terminate()


if __name__ == "__main__":
    # Window titles contain zero-width and non-ASCII characters (a Chinese
    # IME's space in "Room_OS - File Explorer" broke a cp1252 console).
    try:
        sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    raise SystemExit(main())
