"""Volume and media tools."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolResult, VerificationResult

# Windows virtual-key codes
_VK = {
    "mute": 0xAD,
    "vol_down": 0xAE,
    "vol_up": 0xAF,
    "next": 0xB0,
    "prev": 0xB1,
    "stop": 0xB2,
    "play_pause": 0xB3,
    # Navigation (ebook page turn)
    "left": 0x25,
    "right": 0x27,
    "prior": 0x21,  # Page Up
    "next_page": 0x22,  # Page Down
}

# Icecream Ebook Reader (and similar process names)
_EBOOK_EXES = frozenset({"ebookreader.exe", "icebookreader.exe"})
# When voice/CLI steals focus, still treat open reader as active for bare next/prev
_FOCUS_STEAL_EXES = frozenset(
    {
        "python.exe",
        "pythonw.exe",
        "py.exe",
        "windowsterminal.exe",
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "conhost.exe",
        "bolt.exe",
        "windowsapp.exe",
    }
)


def _tap_vk(vk: int, times: int = 1) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(times):
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


def _process_exe_path(pid: int) -> str:
    if sys.platform != "win32" or not pid:
        return ""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    h = kernel32.OpenProcess(0x0410, False, pid)
    if not h:
        h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        if psapi.GetModuleFileNameExW(h, None, buf, 1024):
            return buf.value or ""
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value or ""
    except Exception:  # noqa: BLE001
        return ""
    finally:
        kernel32.CloseHandle(h)
    return ""


def _foreground_exe_name() -> str:
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = _process_exe_path(int(pid.value))
    return Path(exe).name.lower() if exe else ""


def _find_ebook_reader_hwnd() -> int | None:
    """Largest visible top-level Icecream Ebook Reader window, if any."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    candidates: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _enum(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = _process_exe_path(int(pid.value))
        if not exe or Path(exe).name.lower() not in _EBOOK_EXES:
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = max(0, int(rect.right) - int(rect.left))
        h = max(0, int(rect.bottom) - int(rect.top))
        if w * h < 100 * 100:
            return True
        candidates.append((w * h, int(hwnd)))
        return True

    user32.EnumWindows(_enum, 0)
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _focus_hwnd(hwnd: int) -> bool:
    import ctypes

    user32 = ctypes.windll.user32
    try:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        try:
            user32.AllowSetForegroundWindow(-1)
        except Exception:  # noqa: BLE001
            pass
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.12)
        return True
    except Exception:  # noqa: BLE001
        return False


def _ebook_context_active(*, require_focus: bool) -> bool:
    """True when Icecream Ebook Reader should receive page-turn keys."""
    hwnd = _find_ebook_reader_hwnd()
    if not hwnd:
        return False
    if not require_focus:
        return True
    fg = _foreground_exe_name()
    if fg in _EBOOK_EXES:
        return True
    # Voice/CLI often steals focus right before we run
    if fg in _FOCUS_STEAL_EXES or not fg:
        return True
    return False


def _page_ebook(direction: str) -> tuple[bool, str]:
    """Send next/previous page to Icecream Ebook Reader (Right/Left arrow)."""
    hwnd = _find_ebook_reader_hwnd()
    if not hwnd:
        return False, "Icecream Ebook Reader is not open"
    _focus_hwnd(hwnd)
    # Right/Left are the usual Icecream page-turn keys; PageDown/Up as backup feel
    if direction in {"next", "next_page", "forward"}:
        _tap_vk(_VK["right"])
        return True, "Next page (Icecream Ebook Reader)"
    if direction in {"previous", "prev", "previous_page", "back"}:
        _tap_vk(_VK["left"])
        return True, "Previous page (Icecream Ebook Reader)"
    return False, f"Unknown page direction {direction}"


class AdjustVolumeTool(Tool):
    name = "adjust_volume"
    provider_id = "windows"
    capabilities = [Capability.ADJUST_VOLUME]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return params.get("action") in {"up", "down", "mute", "unmute", "set"}

    def execute(self, params: dict[str, Any]) -> ToolResult:
        action = params["action"]
        if sys.platform != "win32":
            return ToolResult(success=False, error="Volume control is Windows-only")

        try:
            if action == "mute":
                _tap_vk(_VK["mute"])
                msg = "Toggled mute"
            elif action == "unmute":
                _tap_vk(_VK["mute"])
                msg = "Toggled mute (unmute is toggle on Windows)"
            elif action == "up":
                _tap_vk(_VK["vol_up"], 2)
                msg = "Volume up"
            elif action == "down":
                _tap_vk(_VK["vol_down"], 2)
                msg = "Volume down"
            elif action == "set":
                level = int(params.get("level", 50))
                level = max(0, min(100, level))
                _tap_vk(_VK["vol_down"], 50)
                taps = max(0, level // 2)
                if taps:
                    _tap_vk(_VK["vol_up"], taps)
                msg = f"Volume set approximately to {level}%"
            else:
                return ToolResult(success=False, error=f"Unknown action {action}")

            return ToolResult(
                success=True,
                data={"message": msg, "action": action},
                confidence=0.75,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))

    def verify(self, params: dict[str, Any], result: ToolResult) -> VerificationResult:
        if not result.success:
            return VerificationResult(ok=False, message=result.error)
        return VerificationResult(
            ok=True,
            confidence=result.confidence,
            signals=["key_event_sent"],
            unknown=True,
        )


class PlayMediaTool(Tool):
    """Media keys: play/pause, next, previous, stop.

    Also page-turns Icecream Ebook Reader when it is open/focused:
    next/previous page, or bare next/previous while reading.
    """

    name = "play_media"
    provider_id = "windows"
    capabilities = [Capability.PLAY_MEDIA]

    def can_execute(self, params: dict[str, Any]) -> bool:
        action = params.get("action", "play_pause")
        return action in {
            "play_pause",
            "play",
            "pause",
            "next",
            "previous",
            "prev",
            "stop",
            "next_page",
            "previous_page",
            "prev_page",
            "page_next",
            "page_previous",
            "page_prev",
        }

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(success=False, error="PlayMedia is Windows-only")
        action = str(params.get("action", "play_pause")).lower().strip()
        if action in {"play", "pause"}:
            action = "play_pause"
        if action in {"prev", "page_prev", "page_previous", "prev_page"}:
            action = "previous" if action == "prev" else "previous_page"
        if action == "page_next":
            action = "next_page"

        # Explicit page commands: prefer ebook if open, else browser history
        if action in {"next_page", "previous_page"}:
            if _ebook_context_active(require_focus=False):
                ok, msg = _page_ebook("next" if action == "next_page" else "previous")
                return ToolResult(
                    success=ok,
                    data={"message": msg, "action": action, "via": "ebook-reader"}
                    if ok
                    else None,
                    error=None if ok else msg,
                    confidence=0.9 if ok else 0.0,
                )
            try:
                from bolt.tools.browser import BrowserControlTool

                browser_action = "forward" if action == "next_page" else "back"
                return BrowserControlTool().execute({"action": browser_action})
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    success=False,
                    error=f"No ebook open and browser {action} failed: {exc}",
                )

        # Bare next/previous: page ebook when it is the reading context
        if action in {"next", "previous"} and _ebook_context_active(require_focus=True):
            ok, msg = _page_ebook(action)
            if ok:
                return ToolResult(
                    success=True,
                    data={
                        "message": msg,
                        "action": action,
                        "via": "ebook-reader",
                    },
                    confidence=0.9,
                )

        key_map = {
            "play_pause": ("play_pause", "play/pause"),
            "next": ("next", "next track"),
            "previous": ("prev", "previous track"),
            "stop": ("stop", "stop"),
        }
        if action not in key_map:
            return ToolResult(success=False, error=f"Unknown media action {action}")
        vk_name, label = key_map[action]
        try:
            _tap_vk(_VK[vk_name])
            return ToolResult(
                success=True,
                data={"message": f"Sent media key: {label}", "action": action},
                confidence=0.7,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))

    def verify(self, params: dict[str, Any], result: ToolResult) -> VerificationResult:
        if not result.success:
            return VerificationResult(ok=False, message=result.error)
        via = ""
        if isinstance(result.data, dict):
            via = str(result.data.get("via") or "")
        return VerificationResult(
            ok=True,
            confidence=result.confidence,
            signals=["ebook_page" if via == "ebook-reader" else "media_key_sent"],
            unknown=True,
        )


class SearchMediaTool(Tool):
    """Search media: Spotify app (no browser) or YouTube in browser."""

    name = "search_media"
    provider_id = "windows"
    capabilities = [Capability.SEARCH_MEDIA]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("query"))

    def execute(self, params: dict[str, Any]) -> ToolResult:
        query = str(params["query"]).strip()
        service = str(
            params.get("service") or params.get("provider") or "youtube"
        ).lower().strip()
        if service in {"spot", "spotify.com"}:
            service = "spotify"
        if service in {"yt", "youtube.com"}:
            service = "youtube"

        # Spotify → play/search in the desktop app (never open Chrome/Google)
        if service == "spotify":
            from bolt.tools.spotify import SpotifyControlTool

            play = bool(params.get("play"))
            return SpotifyControlTool().execute(
                {
                    "action": "play_item" if play else "search",
                    "query": query,
                    "kind": "track",
                    "play": play,
                }
            )

        # YouTube — prefer CDP ControlBrowser so scroll/play hit the same tab.
        # Fall back to opening a normal browser if CDP cannot start.
        play = bool(params.get("play"))
        try:
            from bolt.tools.browser import BrowserControlTool

            result = BrowserControlTool().execute(
                {
                    "action": "search",
                    "query": query,
                    "site": "youtube",
                    "play": play,
                    "index": 1 if play else None,
                }
            )
            if result.success:
                if isinstance(result.data, dict):
                    result.data.setdefault("service", "youtube")
                    result.data.setdefault("via", "cdp")
                # BrowserControlTool already sets youtube session_mode
                return result
            # Soft-fallback only when CDP/browser missing
            err = (result.error or "").lower()
            if "chrome" not in err and "edge" not in err and "cdp" not in err and "browser" not in err:
                return result
        except Exception:  # noqa: BLE001
            pass

        import time
        import urllib.parse

        from bolt.tools.web import open_in_browser
        from bolt.types import StateDelta

        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(
            query
        )
        ok, via = open_in_browser(url)
        if not ok:
            return ToolResult(success=False, error="Couldn't open browser")
        return ToolResult(
            success=True,
            data={
                "message": f"YouTube · Searching YouTube for {query!r} ({via})",
                "query": query,
                "service": "youtube",
                "url": url,
                "browser": via,
                "session_mode": "youtube",
            },
            confidence=0.9,
            state_delta=StateDelta(
                conversation={
                    "session_mode": "youtube",
                    "session_mode_at": time.time(),
                }
            ),
        )
