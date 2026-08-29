"""Screen brightness — portable WMI when supported (laptops)."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolResult


class AdjustBrightnessTool(Tool):
    name = "adjust_brightness"
    provider_id = "windows"
    capabilities = [Capability.ADJUST_BRIGHTNESS]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("action") or params.get("level") is not None)

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return "Need brightness action. Example: brightness up  |  brightness 50"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(success=False, error="Brightness is Windows-only")

        action = str(params.get("action", "set")).lower()
        level = params.get("level")

        try:
            current = _get_brightness()
            if action in {"up", "increase", "+"}:
                target = min(100, (current if current is not None else 50) + 10)
            elif action in {"down", "decrease", "-"}:
                target = max(0, (current if current is not None else 50) - 10)
            elif action == "set" or level is not None:
                target = int(level if level is not None else params.get("level", 50))
                target = max(0, min(100, target))
            else:
                return ToolResult(
                    success=False,
                    error=f"Unknown brightness action {action!r}. Use up, down, or 0-100.",
                )

            ok, err = _set_brightness(target)
            if not ok:
                return ToolResult(
                    success=False,
                    error=err
                    or (
                        "Couldn't change brightness on this PC "
                        "(common on desktops without a software-dimmable display). "
                        "Try: night light settings"
                    ),
                )
            return ToolResult(
                success=True,
                data={
                    "message": f"Brightness set to {target}%",
                    "level": target,
                    "previous": current,
                },
                confidence=0.85,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


def _get_brightness() -> int | None:
    script = (
        "try { "
        "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness "
        "-ErrorAction Stop | Select-Object -First 1).CurrentBrightness "
        "} catch { '' }"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        out = (r.stdout or "").strip()
        if out.isdigit():
            return int(out)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _set_brightness(level: int) -> tuple[bool, str | None]:
    script = (
        f"$b = {int(level)}; "
        "try { "
        "$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods "
        "-ErrorAction Stop | Select-Object -First 1; "
        "if (-not $m) { throw 'No brightness method' }; "
        "Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness "
        "-Arguments @{Timeout=1; Brightness=$b} | Out-Null; "
        "'OK' "
        "} catch { $_.Exception.Message }"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        out = (r.stdout or "").strip()
        if out == "OK":
            return True, None
        return False, out or (r.stderr or "").strip() or "Brightness control unavailable"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
