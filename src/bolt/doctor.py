"""Self-check: verify Bolt can run on this Windows PC."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def run_checks(*, probe_launch: bool = False) -> list[Check]:
    checks: list[Check] = []

    # Python
    ver = sys.version_info
    py_ok = ver >= (3, 10)
    checks.append(
        Check(
            "Python 3.10+",
            py_ok,
            f"{ver.major}.{ver.minor}.{ver.micro} ({sys.executable})",
        )
    )

    for mod, label in (("pydantic", "pydantic"),):
        spec = importlib.util.find_spec(mod)
        checks.append(
            Check(
                label,
                spec is not None,
                "installed" if spec else "missing — run setup.ps1 or: pip install -e .",
            )
        )

    for mod, label, required in (
        ("psutil", "psutil (process/battery tools)", False),
        ("win32api", "pywin32 (optional, faster Start Menu)", False),
    ):
        spec = importlib.util.find_spec(mod)
        checks.append(
            Check(
                label,
                spec is not None,
                "installed" if spec else "optional — pip install -e \".[windows]\"",
                required=required,
            )
        )

    is_win = sys.platform == "win32"
    checks.append(Check("Windows OS", is_win, sys.platform if not is_win else "win32"))

    if is_win:
        from bolt.discover import resolve_executable
        from bolt.paths import known_paths

        for name, target, required in (
            ("notepad", "notepad.exe", True),
            ("calc", "calc.exe", False),
            ("edge", "msedge.exe", False),
            ("explorer", "explorer.exe", True),
            ("chrome", "chrome.exe", False),
            ("opera", "opera.exe", False),
            ("firefox", "firefox.exe", False),
            ("code", "Code.exe", False),
        ):
            path = resolve_executable(name, target)
            checks.append(
                Check(
                    f"Resolve {name}",
                    path is not None if required else True,
                    path or ("not installed (OK)" if not required else "not found"),
                    required=required,
                )
            )
            # Soft fail display for optional missing
            if path is None and not required:
                checks[-1] = Check(
                    f"Resolve {name}",
                    True,
                    "not installed (OK on a stock PC)",
                    required=False,
                )

        kp = known_paths()
        for folder in ("downloads", "documents", "desktop"):
            p = kp.get(folder)
            checks.append(
                Check(
                    f"Folder {folder}",
                    p is not None and p.is_dir(),
                    str(p) if p and p.is_dir() else f"{p} missing",
                    required=folder in ("downloads", "desktop"),
                )
            )

        from bolt.discover import discovery_status

        st = discovery_status()
        checks.append(
            Check(
                "Start Menu index",
                st["start_menu_shortcuts"] > 0,
                f"{st['start_menu_shortcuts']} shortcuts indexed",
                required=False,
            )
        )
        checks.append(
            Check(
                "User app overrides",
                True,
                f"{st['user_map_entries']} entries "
                f"(optional: %LOCALAPPDATA%\\Bolt\\apps.json)",
                required=False,
            )
        )

        if probe_launch:
            checks.extend(_probe_launches())

    ollama = shutil.which("ollama")
    if not ollama:
        cand = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
        if os.path.isfile(cand):
            ollama = cand
    checks.append(
        Check(
            "Ollama (natural language)",
            ollama is not None,
            ollama or "not installed — rules still work; https://ollama.com",
            required=False,
        )
    )

    # Voice (optional)
    try:
        from bolt.voice.models import voice_ready_report

        for name, ok, detail in voice_ready_report():
            checks.append(Check(f"Voice: {name}", ok, detail, required=False))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            Check(
                "Voice stack",
                True,
                f"not loaded ({exc}) — optional: pip install -e \".[voice]\"",
                required=False,
            )
        )

    return checks


def _probe_launches() -> list[Check]:
    """Actually launch safe built-ins (notepad) — optional deep check."""
    from bolt.assistant import Bolt

    out: list[Check] = []
    b = Bolt(use_llm=False)
    try:
        for cmd in ("time", "open notepad", "open downloads"):
            try:
                r = b.handle(cmd)
                out.append(
                    Check(
                        f"Live: {cmd}",
                        r.success,
                        (r.response or "")[:120],
                        required=cmd == "time",
                    )
                )
            except Exception as exc:  # noqa: BLE001
                out.append(Check(f"Live: {cmd}", False, str(exc), required=False))
    finally:
        b.shutdown()
    return out


def format_report(checks: list[Check] | None = None, *, probe_launch: bool = False) -> str:
    if checks is None:
        checks = run_checks(probe_launch=probe_launch)
    lines = ["Bolt doctor — portable readiness check", ""]
    failed_req = 0
    for c in checks:
        mark = "OK" if c.ok else ("!!" if c.required else "--")
        req = "" if c.required else " (optional)"
        lines.append(f"  [{mark}] {c.name}{req}: {c.detail}")
        if c.required and not c.ok:
            failed_req += 1
    lines.append("")
    if failed_req:
        lines.append(
            f"Result: {failed_req} required check(s) failed. "
            "On a new PC run:  .\\setup.ps1   then  .\\Bolt.cmd"
        )
    else:
        lines.append(
            "Result: ready on this PC. Built-ins work without Chrome/Opera. "
            "Custom paths → %LOCALAPPDATA%\\Bolt\\apps.json  (see bolt-apps.example.json)."
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    probe = False
    if argv:
        probe = any(a in ("--probe", "-p") for a in argv)
    checks = run_checks(probe_launch=probe)
    print(format_report(checks))
    return 1 if any(c.required and not c.ok for c in checks) else 0
