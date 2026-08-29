"""Application / path launch tools — portable resolution via bolt.discover."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any

from bolt.discover import is_protocol_target
from bolt.discover import resolve_executable as _resolve_executable
from bolt.tool import Tool
from bolt.types import Capability, ToolRequirements, ToolResult, VerificationResult

# Common Windows aliases → executable name (resolved portably on any PC)
_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "msedge": "msedge.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "firefox": "firefox.exe",
    "mozilla firefox": "firefox.exe",
    "opera": "opera.exe",
    "operagx": "opera.exe",
    "opera gx": "opera.exe",
    "opera-gx": "opera.exe",
    "brave": "brave.exe",
    "brave browser": "brave.exe",
    "vivaldi": "vivaldi.exe",
    "code": "Code.exe",
    "vscode": "Code.exe",
    "vs code": "Code.exe",
    "visual studio code": "Code.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "wt": "wt.exe",
    "settings": "ms-settings:",
    "taskmgr": "taskmgr.exe",
    "task manager": "taskmgr.exe",
    "spotify": "Spotify.exe",
    "discord": "Discord.exe",
    "slack": "slack.exe",
    "steam": "steam.exe",
    "word": "WINWORD.EXE",
    "excel": "EXCEL.EXE",
    "powerpoint": "POWERPNT.EXE",
    "outlook": "OUTLOOK.EXE",
    "onenote": "ONENOTE.EXE",
    "teams": "ms-teams.exe",
    "microsoft teams": "ms-teams.exe",
    "snipping tool": "SnippingTool.exe",
    "snip": "SnippingTool.exe",
    "control panel": "control.exe",
    "control": "control.exe",
    "wordpad": "wordpad.exe",
    "characters": "charmap.exe",
    "character map": "charmap.exe",
    "magnifier": "magnify.exe",
    "narrator": "Narrator.exe",
    "photos": "ms-photos:",
    "camera": "microsoft.windows.camera:",
    "store": "ms-windows-store:",
    "microsoft store": "ms-windows-store:",
    # UWP / protocol apps (no .exe on PATH — portable URI on any PC)
    "clock": "ms-clock:",
    "alarms": "ms-clock:",
    "alarm": "ms-clock:",
    "timer": "ms-clock:",
    "stopwatch": "ms-clock:",
    "windows clock": "ms-clock:",
    "alarms & clock": "ms-clock:",
    "alarms and clock": "ms-clock:",
    "weather": "msnweather:",
    "maps": "bingmaps:",
    "map": "bingmaps:",
    "mail": "mailto:",
    "email": "mailto:",
    "calendar": "outlookcal:",
    "cal": "outlookcal:",
}

# Friendly recovery hints when an app is missing (same on any PC)
_APP_HINTS: dict[str, str] = {
    "chrome": "Install Google Chrome, or try: open edge / open firefox / open opera",
    "google chrome": "Install Google Chrome, or try: open edge / open opera",
    "firefox": "Install Firefox, or try: open edge / open chrome",
    "edge": "Microsoft Edge is usually built-in; try: open edge",
    "opera": "Install Opera / Opera GX, or try: open edge / open chrome",
    "operagx": "Install Opera GX, or try: open opera / open edge / open chrome",
    "opera gx": "Install Opera GX, or try: open opera / open edge / open chrome",
    "brave": "Install Brave, or try: open chrome / open edge",
    "spotify": "Install Spotify from the Microsoft Store",
    "discord": "Install Discord from discord.com",
    "photoshop": "Not a built-in app. Try: open paint",
    "code": "Install VS Code, or open it from the Start menu",
    "vscode": "Install VS Code, or open it from the Start menu",
    "steam": "Install Steam from steampowered.com",
    "teams": "Install Microsoft Teams, or open it from Start",
}


def _safe_shell_token(s: str) -> bool:
    """Only allow simple tokens for shell start (no injection)."""
    return bool(re.fullmatch(r"[\w.\- ]{1,64}", s))


def _try_cmd_start(token: str) -> bool:
    """Use `start` so Windows App Paths / associations can resolve the app."""
    if sys.platform != "win32" or not _safe_shell_token(token):
        return False
    try:
        completed = subprocess.run(
            f'start "" "{token}"',
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
            check=False,
        )
        return completed.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _resolve_target(name: str) -> tuple[str, str]:
    """Return (display_key, alias_or_raw target string)."""
    key = name.strip().lower()
    return key, _APP_ALIASES.get(key, name.strip())


# Chromium browsers: open a specific multi-user profile (skip profile picker)
_CHROMIUM_APP_KEYS = frozenset(
    {
        "chrome",
        "google chrome",
        "edge",
        "microsoft edge",
        "msedge",
        "brave",
        "brave browser",
        "opera",
        "operagx",
        "opera gx",
        "opera-gx",
        "vivaldi",
    }
)


def _chromium_profile_args(app_key: str, exe: Path | None = None) -> list[str]:
    """Pass --profile-directory so Chrome-style browsers skip the picker."""
    key = (app_key or "").strip().lower()
    if key not in _CHROMIUM_APP_KEYS:
        return []
    try:
        from bolt.tools.browser import profile_directory

        return [f"--profile-directory={profile_directory(exe)}"]
    except Exception:  # noqa: BLE001
        return ["--profile-directory=Profile 1"]


def _is_chromium_app(app_key: str) -> bool:
    return (app_key or "").strip().lower() in _CHROMIUM_APP_KEYS


def _chromium_start_page_url(app_key: str, exe: Path | None = None) -> str:
    """Home/new-tab URL for open chrome/opera — never YouTube."""
    key = (app_key or "").strip().lower()
    parent = str(exe.parent).lower() if exe else ""
    if key in {"opera", "operagx", "opera gx", "opera-gx"} or "opera" in parent:
        return "opera://startpage"
    if key in {"edge", "msedge", "microsoft edge"}:
        return "edge://newtab"
    return "chrome://newtab"


def _launch_chromium_for_control(app_key: str, exe: Path) -> tuple[bool, str] | None:
    """If this Chromium browser is not running, launch it with CDP for ControlBrowser.

    Returns (ok, message) when we handled the launch; None → fall back to a normal open
    (browser already running without debug, port busy, or CDP helpers unavailable).
    """
    if not _is_chromium_app(app_key):
        return None
    try:
        from bolt.tools import browser as br
    except Exception:  # noqa: BLE001
        return None

    br.set_session_cdp_browser(app_key)
    # Already open without debug — cannot dual-instance; open normally after
    if br._browser_process_running(exe):  # noqa: SLF001
        return None
    # Another product already owns the debug port — don't fight over it
    if br.cdp_available(timeout=0.3):
        return None
    # Cold start with remote debugging on real profile.
    # Pass a *browser start page*, never YouTube — "open opera" must not open YT.
    # "open youtube" is a separate ControlBrowser navigate path (untouched).
    start = _chromium_start_page_url(app_key, exe)
    status, msg = br._try_launch_shared(exe, start_url=start)  # noqa: SLF001
    if status == "ok":
        # Prefer focusing the start/new-tab page over a restored YouTube tab.
        # Do not open a second window — start_url already opened the home page.
        try:
            time.sleep(0.5)
            pages = br.list_page_targets()
            chosen = None
            start_l = start.lower()
            for p in pages:
                u = str(p.get("url") or "").lower()
                if start_l in u or "newtab" in u or "startpage" in u:
                    chosen = p
                    break
            if chosen is None:
                for p in pages:
                    u = str(p.get("url") or "").lower()
                    if "youtube.com" not in u and "youtu.be" not in u:
                        chosen = p
                        break
            if chosen and chosen.get("id"):
                br._activate_target(str(chosen["id"]))  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass
        return True, msg or f"Launched {app_key} with browser control"
    # blocked / launched_no_cdp / error — plain open so the user still gets a window
    return None


def _launch_path(resolved: str, app_key: str) -> str | None:
    """Start a resolved executable or protocol.

    Returns an optional status note (e.g. CDP launch message) for the tool result.
    """
    if is_protocol_target(resolved):
        os.startfile(resolved)  # type: ignore[attr-defined]
        return None

    path = Path(resolved)
    if path.exists() and _is_chromium_app(app_key):
        note = _launch_chromium_for_control(app_key, path)
        if note is not None:
            ok, msg = note
            if ok:
                return msg
        # Prefer CDP path failed or browser already open — normal profile open
        try:
            from bolt.tools.browser import set_session_cdp_browser

            set_session_cdp_browser(app_key)
        except Exception:  # noqa: BLE001
            pass

    extra = _chromium_profile_args(app_key, path if path.exists() else None)
    if path.exists():
        # Discord Update.exe needs processStart
        if path.name.lower() == "update.exe" and "discord" in str(path).lower():
            subprocess.Popen(
                [str(path), "--processStart", "Discord.exe"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return None
        subprocess.Popen(
            [str(path), *extra],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return None

    if sys.platform == "win32":
        if extra:
            # start "" "exe" --flags  (flags after quoted path)
            flags = " ".join(f'"{a}"' if " " in a else a for a in extra)
            subprocess.Popen(
                f'start "" "{resolved}" {flags}',
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                f'start "" "{resolved}"',
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    else:
        subprocess.Popen(
            [resolved, *extra],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return None


class LaunchAppTool(Tool):
    name = "launch_app"
    provider_id = "windows"
    capabilities = [Capability.LAUNCH_APPLICATION]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("name"))

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return "Need an app name. Example: open notepad"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        name_raw = str(params["name"]).strip()
        name, target = _resolve_target(name_raw)

        try:
            if is_protocol_target(target):
                os.startfile(target)  # type: ignore[attr-defined]
                return ToolResult(
                    success=True,
                    data={"message": f"Opened {name}", "target": target},
                    confidence=0.9,
                )

            resolved = _resolve_executable(name, target)
            if resolved:
                note = _launch_path(resolved, name)
                msg = note or f"Launched {name}"
                return ToolResult(
                    success=True,
                    data={"message": msg, "target": resolved},
                    confidence=0.9,
                )

            # Last resort: Windows `start` with friendly name / exe stem
            start_tokens = [
                Path(target).stem,
                name_raw.strip(),
                name,
            ]
            for token in start_tokens:
                if _try_cmd_start(token):
                    return ToolResult(
                        success=True,
                        data={
                            "message": f"Launched {name} (via shell start)",
                            "target": token,
                        },
                        confidence=0.75,
                    )

            hint = _APP_HINTS.get(name)
            if not hint:
                hint = (
                    "Check the name, install the app, or open it from Start. "
                    "For a custom path on this PC, add it to "
                    "%LOCALAPPDATA%\\Bolt\\apps.json  "
                    'e.g. {"opera": "D:\\\\Apps\\\\opera.exe"}'
                )
            return ToolResult(
                success=False,
                error=f"Couldn't launch {name_raw!r}: not found on this PC. {hint}",
                confidence=0.3,
            )
        except FileNotFoundError:
            hint = _APP_HINTS.get(name, "Install the app or try a different name.")
            return ToolResult(
                success=False,
                error=f"Couldn't launch {name_raw!r}: not found. {hint}",
                confidence=0.2,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False,
                error=f"Couldn't launch {name_raw!r}: {exc}",
                confidence=0.2,
            )

    def verify(self, params: dict[str, Any], result: ToolResult) -> VerificationResult:
        if not result.success:
            return VerificationResult(ok=False, message=result.error, signals=["launch_failed"])
        return VerificationResult(
            ok=True,
            confidence=result.confidence,
            signals=["process_started"],
            unknown=True,
        )


class OpenUrlTool(Tool):
    name = "open_url"
    provider_id = "windows"
    capabilities = [Capability.OPEN_URL]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(network=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("url"))

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return "Need a URL. Example: browse https://example.com"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        url = str(params["url"])
        try:
            webbrowser.open(url)
            return ToolResult(
                success=True,
                data={"message": f"Opened {url}", "url": url},
                confidence=0.95,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False,
                error=f"Couldn't open URL {url!r}: {exc}. Check the address and try again.",
            )


class OpenFolderTool(Tool):
    name = "open_folder"
    provider_id = "windows"
    capabilities = [Capability.OPEN_FOLDER]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("path"))

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return (
            "Need a folder path. Example: open downloads · open D: · open d drive"
        )

    def execute(self, params: dict[str, Any]) -> ToolResult:
        from bolt.paths import resolve_user_path

        raw = str(params["path"]).strip()
        path = resolve_user_path(raw) or Path(raw).expanduser()
        if not path.exists():
            return ToolResult(
                success=False,
                error=(
                    f"Couldn't open folder: path does not exist ({path}). "
                    "Try: open downloads · open D: · open d drive · list drives"
                ),
            )
        if not path.is_dir():
            return ToolResult(
                success=False,
                error=(
                    f"Couldn't open as folder: {path} is a file. "
                    "Use open on a document path, or list the parent folder."
                ),
            )
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(path)])
            return ToolResult(
                success=True,
                data={"message": f"Opened folder {path}", "path": str(path)},
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False,
                error=f"Couldn't open folder {path}: {exc}",
            )


class OpenDocumentTool(Tool):
    name = "open_document"
    provider_id = "windows"
    capabilities = [Capability.OPEN_DOCUMENT]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("path"))

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return "Need a file path. Example: find notes.txt  then  open 1"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        path = Path(str(params["path"])).expanduser()
        if not path.exists():
            return ToolResult(
                success=False,
                error=(
                    f"Couldn't open file: path does not exist ({path}). "
                    "Try: find <name>  or  list downloads"
                ),
            )
        if not path.is_file():
            return ToolResult(
                success=False,
                error=(
                    f"Couldn't open as file: {path} is a folder. "
                    "Try: open folder path, or list that directory."
                ),
            )
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(path)])
            return ToolResult(
                success=True,
                data={"message": f"Opened {path.name}", "path": str(path)},
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False,
                error=f"Couldn't open {path.name}: {exc}",
            )
