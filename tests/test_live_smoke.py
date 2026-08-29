"""
Live smoke tests against the real OS (Windows).
Portable: optional apps (Chrome/Opera) must not fail the suite on a stock PC.
Non-destructive only — no kill/shutdown/restart.
"""

from __future__ import annotations

import sys

import pytest

from bolt.assistant import Bolt
from bolt.discover import resolve_executable
from bolt.tools.apps import _resolve_target


def _bolt() -> Bolt:
    return Bolt(use_llm=False)


def _can_resolve(name: str) -> bool:
    key, target = _resolve_target(name)
    return resolve_executable(key, target) is not None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_system_queries():
    b = _bolt()
    try:
        for cmd in ("time", "system info", "battery", "disk space", "my ip"):
            r = b.handle(cmd)
            assert r.success, f"{cmd}: {r.response}"
            assert r.response, cmd
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_clipboard_roundtrip():
    b = _bolt()
    try:
        r = b.handle("copy Bolt live smoke test")
        assert r.success, r.response
        r2 = b.handle("what's on my clipboard")
        assert r2.success, r2.response
        assert "Bolt live smoke" in r2.response or "bolt live smoke" in r2.response.lower()
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_launch_builtins():
    """Stock Windows apps — must work on any PC."""
    b = _bolt()
    try:
        for cmd in ("open notepad", "open calculator", "open edge"):
            r = b.handle(cmd)
            assert r.success, f"{cmd}: {r.response}"
            assert "launch" in r.response.lower() or "opened" in r.response.lower()
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_launch_optional_browsers():
    """Chrome/Opera only required if installed on this PC."""
    b = _bolt()
    try:
        for name, cmd in (
            ("chrome", "open chrome"),
            ("opera", "open opera"),
            ("operagx", "open operagx"),
            ("firefox", "open firefox"),
        ):
            if not _can_resolve(name):
                continue
            r = b.handle(cmd)
            assert r.success, f"{cmd}: {r.response}"
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_youtube_search():
    b = _bolt()
    try:
        r = b.handle("search abcd in youtube")
        assert r.success, r.response
        assert "youtube" in r.response.lower() or "abcd" in r.response.lower()
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_folders_and_list():
    b = _bolt()
    try:
        r = b.handle("open downloads")
        assert r.success, r.response
        r2 = b.handle("list downloads")
        assert r2.success, r2.response
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_list_windows_and_select_parse():
    b = _bolt()
    try:
        r = b.handle("list windows")
        assert r.success, r.response
        if b.state.conversation.last_list:
            intent = b.understanding.understand("1", b.state)
            assert intent.capability is not None
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_unknown_and_ambiguous():
    b = _bolt()
    try:
        r = b.handle("bake me a cake")
        assert r.success
        assert "help" in r.response.lower() or "didn't understand" in r.response.lower()
        r2 = b.handle("open it")
        assert r2.success
        assert "list" in r2.response.lower() or "which" in r2.response.lower()
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_recovery_missing_path():
    b = _bolt()
    try:
        r = b.handle(r"open C:\Definitely\Not\A\Real\Path123")
        assert not r.success
        assert "exist" in r.response.lower() or "couldn" in r.response.lower()
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_code_if_installed():
    b = _bolt()
    try:
        r = b.handle("open code")
        assert r.success or "not found" in r.response.lower()
    finally:
        b.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_missing_app_message_portable():
    """Uninstalled app → clear message, not a crash (any PC)."""
    b = _bolt()
    try:
        r = b.handle("open definitely_not_installed_app_xyz_999")
        assert not r.success
        assert "not found" in r.response.lower() or "couldn" in r.response.lower()
    finally:
        b.shutdown()
