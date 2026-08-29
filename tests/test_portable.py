"""Portability: discovery + doctor must not assume one machine's paths."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from bolt.discover import (
    clear_discovery_caches,
    known_install_candidates,
    load_user_app_map,
    resolve_executable,
    resolve_user_map,
    user_config_paths,
)
from bolt.doctor import format_report, run_checks
from bolt.tools.apps import _resolve_target


def test_user_config_paths_include_localappdata():
    paths = user_config_paths()
    assert any("Bolt" in str(p) and "apps.json" in str(p) for p in paths)


def test_known_install_uses_env_not_fixed_drive(monkeypatch):
    monkeypatch.setenv("PROGRAMFILES", r"X:\Program Files")
    monkeypatch.setenv("PROGRAMFILES(X86)", r"X:\Program Files (x86)")
    monkeypatch.setenv("LOCALAPPDATA", r"X:\Users\test\AppData\Local")
    monkeypatch.setenv("USERPROFILE", r"X:\Users\test")
    cands = known_install_candidates("chrome")
    assert cands
    assert all(str(c).startswith("X:") for c in cands), cands
    assert any("Chrome" in str(c) for c in cands)


def test_user_map_override(tmp_path, monkeypatch):
    clear_discovery_caches()
    fake_exe = tmp_path / "mybrowser.exe"
    fake_exe.write_bytes(b"MZ")
    cfg = tmp_path / "bolt-apps.json"
    cfg.write_text(json.dumps({"chrome": str(fake_exe)}), encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    # force only cwd map by pointing LOCALAPPDATA elsewhere without apps.json
    empty = tmp_path / "empty_local"
    empty.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(empty))

    clear_discovery_caches()
    got = resolve_user_map("chrome")
    assert got is not None
    assert got == fake_exe

    resolved = resolve_executable("chrome", "chrome.exe")
    assert resolved == str(fake_exe)
    clear_discovery_caches()


def test_resolve_builtin_notepad_or_skip():
    if sys.platform != "win32":
        pytest.skip("Windows only")
    path = resolve_executable("notepad", "notepad.exe")
    # notepad is on every real Windows install
    assert path is not None
    assert "notepad" in path.lower()


def test_resolve_missing_app_returns_none():
    path = resolve_executable(
        "definitely_not_an_app_xyz_999",
        "definitely_not_an_app_xyz_999.exe",
    )
    assert path is None


def test_optional_apps_do_not_hard_fail():
    """Chrome/Opera may be absent on a random PC — resolution may be None."""
    if sys.platform != "win32":
        pytest.skip("Windows only")
    for name in ("chrome", "opera", "operagx", "firefox", "brave"):
        key, target = _resolve_target(name)
        path = resolve_executable(key, target)
        # Either found or cleanly missing — never raises
        assert path is None or Path(path).exists() or path.startswith("ms-")


def test_doctor_runs():
    checks = run_checks()
    assert checks
    report = format_report(checks)
    assert "Bolt doctor" in report
    assert "Result:" in report
    # Python check always present
    assert any(c.name.startswith("Python") for c in checks)


def test_doctor_cli():
    from bolt.cli import main

    # Should exit 0 on a healthy dev machine
    code = main(["doctor"])
    assert code in (0, 1)  # 1 only if required checks fail


def test_shell_known_folders_exist():
    if sys.platform != "win32":
        pytest.skip("Windows only")
    from bolt.paths import known_paths

    kp = known_paths()
    assert kp["downloads"].is_dir() or kp["desktop"].is_dir()
    assert kp["home"].is_dir()
    # Paths should be absolute and real (may be D: OneDrive redirect)
    assert kp["downloads"].is_absolute()


def test_known_paths_used_by_folders_tool():
    from bolt.paths import known_paths
    from bolt.tools.folders import known_paths as folder_paths

    assert known_paths is folder_paths or known_paths()["downloads"] == folder_paths()["downloads"]


def test_load_user_map_skips_missing_paths(tmp_path, monkeypatch):
    clear_discovery_caches()
    cfg = tmp_path / "bolt-apps.json"
    cfg.write_text(
        json.dumps({"ghost": r"Z:\no\such\app.exe", "ok": str(tmp_path / "x.exe")}),
        encoding="utf-8",
    )
    (tmp_path / "x.exe").write_bytes(b"MZ")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "nolocal"))
    clear_discovery_caches()
    m = load_user_app_map()
    assert "ghost" not in m
    assert "ok" in m
    clear_discovery_caches()
