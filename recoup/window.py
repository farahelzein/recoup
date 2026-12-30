"""Opens Recoup in a window of its own, without tabs or an address bar, so that it looks and feels like an app."""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
import webbrowser

BROWSERS = ("chrome", "msedge")  # both can show one page as an app, and one of them is on every Windows computer


def browser() -> str | None:
    if sys.platform != "win32":
        return next((p for n in ("google-chrome", "chromium", "microsoft-edge") if (p := shutil.which(n))), None)
    import winreg

    for name in BROWSERS:
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                return winreg.QueryValue(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}.exe").strip('"')
            except OSError:
                pass
    return None


def show(url: str, visited, patience: float = 3.5) -> None:
    """Open the window, unless one from before Recoup was closed is still there: that one connects again by itself."""
    until = time.monotonic() + patience
    while time.monotonic() < until:
        if visited():
            return
        time.sleep(0.1)
    program = browser()
    try:
        if program:
            subprocess.Popen([program, f"--app={url}", "--window-size=1500,900"])
            return
    except OSError:
        pass
    webbrowser.open(url)
