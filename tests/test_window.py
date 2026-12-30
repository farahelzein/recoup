"""Recoup's own window: opened once, and not again when the old one is still there after a restart."""
import sys
from pathlib import Path

import pytest

from recoup import window


@pytest.fixture
def opened(monkeypatch):
    seen = []
    monkeypatch.setattr(window.subprocess, "Popen", lambda command: seen.append(command))
    monkeypatch.setattr(window.webbrowser, "open", seen.append)
    return seen


def test_a_window_without_tabs(opened, monkeypatch):
    monkeypatch.setattr(window, "browser", lambda: "chrome")
    window.show("http://127.0.0.1:8000", lambda: False, 0)
    assert opened[0][:2] == ["chrome", "--app=http://127.0.0.1:8000"]


def test_the_window_from_before_the_restart_is_kept(opened):
    window.show("http://127.0.0.1:8000", lambda: True)
    assert opened == []


def test_without_chrome_or_edge_the_usual_browser_opens(opened, monkeypatch):
    monkeypatch.setattr(window, "browser", lambda: None)
    window.show("http://127.0.0.1:8000", lambda: False, 0)
    assert opened == ["http://127.0.0.1:8000"]


@pytest.mark.skipif(sys.platform != "win32", reason="looks in the Windows registry")
def test_finds_the_browser_on_windows():
    assert Path(window.browser()).is_file()
