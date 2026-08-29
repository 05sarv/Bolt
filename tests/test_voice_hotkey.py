"""F2 hotkey focus detection (hybrid voice).

Regression: focus check used to require foreground == GetConsoleWindow(),
which is never true under Windows Terminal / VS Code (hidden conhost).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from bolt.voice import hybrid


class _FakeU32:
    def __init__(self, fg: int, fg_pid: int) -> None:
        self._fg = fg
        self._fg_pid = fg_pid

    def GetForegroundWindow(self) -> int:
        return self._fg

    def GetWindowThreadProcessId(self, hwnd, pid_ptr) -> int:
        ctypes.cast(pid_ptr, ctypes.POINTER(wintypes.DWORD)).contents.value = (
            self._fg_pid
        )
        return 1


class _FakeK32:
    def __init__(self, con: int) -> None:
        self._con = con

    def GetConsoleWindow(self) -> int:
        return self._con


def test_focus_classic_conhost_match():
    assert hybrid._console_focused(_FakeU32(fg=111, fg_pid=9), _FakeK32(con=111), frozenset({1})) is True


def test_focus_terminal_is_ancestor():
    # Windows Terminal / VS Code: console hwnd is hidden, fg is the host terminal
    assert hybrid._console_focused(_FakeU32(fg=222, fg_pid=42), _FakeK32(con=111), frozenset({42})) is True


def test_focus_other_app_ignored():
    assert hybrid._console_focused(_FakeU32(fg=222, fg_pid=42), _FakeK32(con=111), frozenset({7})) is False


def test_focus_no_foreground_window():
    assert hybrid._console_focused(_FakeU32(fg=0, fg_pid=42), _FakeK32(con=111), frozenset({42})) is False
