"""Small window harness for the probe tools: spawn, activate, read, kill.

Used by `tools/cycle-probe.mjs`, which needs titled windows it can focus in a
known order so that "which window did the switcher activate" is a real question
with a different answer for each variant.

    py -3 tools/probe_windows.py spawn 5
    py -3 tools/probe_windows.py activate OSPROBE3
    py -3 tools/probe_windows.py foreground

Windows are titled OSPROBE1..N and close themselves after two minutes.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from ctypes import windll, wintypes

user32 = windll.user32
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

WINDOW_SCRIPT = r"""
import sys, tkinter as tk
title = sys.argv[1]
root = tk.Tk()
root.title(title)
root.geometry("260x120+120+%s" % sys.argv[2])
tk.Label(root, text=title, font=("Segoe UI", 28)).pack(expand=True)
root.after(120000, root.destroy)
root.mainloop()
"""


def title_of(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def find_window(title: str) -> int:
    found: list[int] = []

    def _cb(hwnd, _lparam):
        if title_of(hwnd) == title:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found[0] if found else 0


def spawn(count: int) -> None:
    for i in range(count):
        subprocess.Popen(
            [sys.executable, "-c", WINDOW_SCRIPT, f"OSPROBE{i + 1}", str(120 + 40 * i)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    time.sleep(2.5)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: probe_windows.py spawn N | activate TITLE | close TITLE | foreground")
        return 2
    if argv[1] == "spawn":
        spawn(int(argv[2]) if len(argv) > 2 else 5)
        print("ok")
        return 0
    if argv[1] == "activate":
        hwnd = find_window(argv[2])
        if not hwnd:
            print("not found")
            return 1
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.35)
        print(title_of(user32.GetForegroundWindow()))
        return 0
    if argv[1] == "hwnd":
        hwnd = find_window(argv[2])
        print(hwnd)
        return 0 if hwnd else 1
    if argv[1] == "close":
        # A window that disappears is how a real target behaves when the user
        # minimises or closes it mid-drag; the pointer helper must survive the
        # handle going away. WM_CLOSE is the same path Alt+F4 takes.
        hwnd = find_window(argv[2])
        if not hwnd:
            print("not found")
            return 1
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
        print("ok")
        return 0
    if argv[1] == "foreground":
        print(title_of(user32.GetForegroundWindow()))
        return 0
    print(f"unknown command {argv[1]}")
    return 2


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    raise SystemExit(main(sys.argv))
