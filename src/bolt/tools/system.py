"""System info, windows, processes."""

from __future__ import annotations

import platform
import sys
import time
from datetime import datetime
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, StateDelta, ToolResult, VerificationResult


def _try_psutil():
    try:
        import psutil

        return psutil
    except ImportError:
        return None


class GetTimeTool(Tool):
    name = "get_time"
    provider_id = "core"
    capabilities = [Capability.GET_TIME]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        now = datetime.now()
        msg = now.strftime("%Y-%m-%d %H:%M:%S")
        return ToolResult(
            success=True,
            data={"message": msg, "iso": now.isoformat()},
            confidence=1.0,
        )


class GetSystemInfoTool(Tool):
    name = "get_system_info"
    provider_id = "core"
    capabilities = [Capability.GET_SYSTEM_INFO]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        info = {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "python": sys.version.split()[0],
            "node": platform.node(),
        }
        psutil = _try_psutil()
        if psutil:
            info["cpu_count"] = psutil.cpu_count()
            vm = psutil.virtual_memory()
            info["memory_total_gb"] = round(vm.total / (1024**3), 2)
            info["memory_available_gb"] = round(vm.available / (1024**3), 2)
        lines = [f"{k}: {v}" for k, v in info.items()]
        return ToolResult(
            success=True,
            data={"message": "\n".join(lines), **info},
            confidence=1.0,
            state_delta=StateDelta(environment={"system_info": info}),
        )


class GetBatteryTool(Tool):
    name = "get_battery"
    provider_id = "core"
    capabilities = [Capability.GET_BATTERY]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        psutil = _try_psutil()
        if not psutil:
            return ToolResult(
                success=False,
                error="psutil not installed (pip install bolt[windows])",
            )
        bat = psutil.sensors_battery()
        if bat is None:
            return ToolResult(
                success=True,
                data={"message": "No battery detected (desktop?)", "present": False},
                confidence=0.9,
            )
        msg = f"{bat.percent}% — {'plugged in' if bat.power_plugged else 'on battery'}"
        return ToolResult(
            success=True,
            data={
                "message": msg,
                "percent": bat.percent,
                "plugged": bat.power_plugged,
                "present": True,
            },
            confidence=1.0,
            state_delta=StateDelta(
                environment={"battery_percent": bat.percent, "plugged": bat.power_plugged}
            ),
        )


class ListWindowsTool(Tool):
    name = "list_windows"
    provider_id = "windows"
    capabilities = [Capability.LIST_WINDOWS, Capability.LIST_ITEMS]

    def can_execute(self, params: dict[str, Any]) -> bool:
        kind = params.get("kind")
        return kind in (None, "windows") or not params

    def execute(self, params: dict[str, Any]) -> ToolResult:
        items = _enum_windows()
        return ToolResult(
            success=True,
            data={"kind": "windows", "items": items},
            confidence=0.95 if items else 0.7,
            state_delta=StateDelta(
                conversation={
                    "last_list": items,
                    "last_list_kind": "windows",
                    "awaiting_selection": True,
                },
                windows={"last_enum": items},
            ),
        )


class ListProcessesTool(Tool):
    name = "list_processes"
    provider_id = "windows"
    capabilities = [Capability.LIST_PROCESSES, Capability.LIST_ITEMS]

    def can_execute(self, params: dict[str, Any]) -> bool:
        kind = params.get("kind")
        return kind in (None, "processes")

    def execute(self, params: dict[str, Any]) -> ToolResult:
        psutil = _try_psutil()
        if not psutil:
            # Fallback without psutil
            items = [{"name": "psutil required for process list", "pid": 0}]
            return ToolResult(
                success=False,
                error="psutil not installed",
                data={"items": items},
            )
        items = []
        for p in psutil.process_iter(["pid", "name"]):
            try:
                info = p.info
                items.append({"pid": info["pid"], "name": info["name"] or "?"})
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        items.sort(key=lambda x: (x["name"] or "").lower())
        # Cap for conversation state
        items = items[:100]
        return ToolResult(
            success=True,
            data={"kind": "processes", "items": items},
            confidence=0.95,
            state_delta=StateDelta(
                conversation={
                    "last_list": items,
                    "last_list_kind": "processes",
                    "awaiting_selection": True,
                }
            ),
        )


def _find_hwnds(title_substr: str = "", hwnd: int | None = None) -> list[int]:
    if hwnd:
        return [int(hwnd)]
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[int] = []
    needle = title_substr.lower()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def enum_proc(h, _lparam):  # type: ignore[no-untyped-def]
        if user32.IsWindowVisible(h):
            length = user32.GetWindowTextLengthW(h)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(h, buf, length + 1)
                if needle in buf.value.lower():
                    found.append(int(h))
        return True

    user32.EnumWindows(enum_proc, 0)
    return found


class FocusWindowTool(Tool):
    name = "focus_window"
    provider_id = "windows"
    capabilities = [Capability.FOCUS_WINDOW]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("title") or params.get("hwnd"))

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(success=False, error="FocusWindow is Windows-only")
        title = str(params.get("title", ""))
        try:
            import ctypes

            user32 = ctypes.windll.user32
            found = _find_hwnds(title, params.get("hwnd"))
            if not found:
                return ToolResult(
                    success=False,
                    error=(
                        f"No window matching {title!r}. "
                        "Try: list windows  then  focus 2  or  close the second one"
                    ),
                )
            h = found[0]
            user32.ShowWindow(h, 9)  # SW_RESTORE
            user32.SetForegroundWindow(h)
            return ToolResult(
                success=True,
                data={"message": f"Focused window matching {title!r}", "hwnd": h},
                confidence=0.85,
                state_delta=StateDelta(
                    conversation={
                        "awaiting_selection": False,
                        "last_selected": {"title": title, "_kind": "windows"},
                    }
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))

    def verify(self, params: dict[str, Any], result: ToolResult) -> VerificationResult:
        if not result.success:
            return VerificationResult(ok=False, message=result.error)
        return VerificationResult(
            ok=True,
            confidence=result.confidence,
            signals=["set_foreground_called"],
            unknown=True,
        )


class CloseWindowTool(Tool):
    name = "close_window"
    provider_id = "windows"
    capabilities = [Capability.CLOSE_WINDOW]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("title") or params.get("hwnd"))

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(success=False, error="CloseWindow is Windows-only")
        title = str(params.get("title", ""))
        try:
            import ctypes

            user32 = ctypes.windll.user32
            WM_CLOSE = 0x0010
            found = _find_hwnds(title, params.get("hwnd"))
            if not found:
                return ToolResult(
                    success=False,
                    error=(
                        f"No window matching {title!r}. "
                        "Try: list windows  then  close 2"
                    ),
                )
            h = found[0]
            user32.PostMessageW(h, WM_CLOSE, 0, 0)
            return ToolResult(
                success=True,
                data={"message": f"Close requested for window matching {title!r}", "hwnd": h},
                confidence=0.8,
                state_delta=StateDelta(
                    conversation={
                        "awaiting_selection": False,
                        "last_selected": {"title": title, "_kind": "windows"},
                    }
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))

    def verify(self, params: dict[str, Any], result: ToolResult) -> VerificationResult:
        if not result.success:
            return VerificationResult(ok=False, message=result.error)
        return VerificationResult(
            ok=True,
            confidence=result.confidence,
            signals=["wm_close_posted"],
            unknown=True,
        )


# ShowWindow nCmdShow values
_SW_MINIMIZE = 6
_SW_MAXIMIZE = 3
_SW_RESTORE = 9


class MinimizeWindowTool(Tool):
    name = "minimize_window"
    provider_id = "windows"
    capabilities = [Capability.MINIMIZE_WINDOW]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("title") or params.get("hwnd"))

    def execute(self, params: dict[str, Any]) -> ToolResult:
        return _window_show(params, _SW_MINIMIZE, "Minimized")


class MaximizeWindowTool(Tool):
    name = "maximize_window"
    provider_id = "windows"
    capabilities = [Capability.MAXIMIZE_WINDOW]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("title") or params.get("hwnd"))

    def execute(self, params: dict[str, Any]) -> ToolResult:
        return _window_show(params, _SW_MAXIMIZE, "Maximized")


def _window_show(params: dict[str, Any], cmd: int, label: str) -> ToolResult:
    if sys.platform != "win32":
        return ToolResult(success=False, error="Window actions are Windows-only")
    title = str(params.get("title", ""))
    try:
        import ctypes

        user32 = ctypes.windll.user32
        found = _find_hwnds(title, params.get("hwnd"))
        if not found:
            return ToolResult(
                success=False,
                error=(
                    f"No window matching {title!r}. "
                    f"Try: list windows  then  {label.lower()} 2"
                ),
            )
        h = found[0]
        user32.ShowWindow(h, cmd)
        return ToolResult(
            success=True,
            data={"message": f"{label} window matching {title!r}", "hwnd": h},
            confidence=0.85,
            state_delta=StateDelta(
                conversation={
                    "awaiting_selection": False,
                    "last_selected": {"title": title, "_kind": "windows"},
                }
            ),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(success=False, error=str(exc))


class ShowDesktopTool(Tool):
    name = "show_desktop"
    provider_id = "windows"
    capabilities = [Capability.SHOW_DESKTOP]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(success=False, error="ShowDesktop is Windows-only")
        try:
            import subprocess

            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(New-Object -ComObject Shell.Application).MinimizeAll()",
                ],
                timeout=10,
                check=False,
                capture_output=True,
            )
            return ToolResult(
                success=True,
                data={"message": "Show desktop (minimized all windows)"},
                confidence=0.85,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


def _enum_windows() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return [{"title": f"(non-Windows: {platform.system()})", "hwnd": 0}]
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        items: list[dict[str, Any]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def enum_proc(hwnd, _lparam):  # type: ignore[no-untyped-def]
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value.strip()
                    if title:
                        items.append({"title": title, "hwnd": int(hwnd)})
            return True

        user32.EnumWindows(enum_proc, 0)
        return items
    except Exception:  # noqa: BLE001
        return []
