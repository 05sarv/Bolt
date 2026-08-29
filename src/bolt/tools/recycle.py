"""Empty Recycle Bin — policy-confirmed, portable."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolRequirements, ToolResult


class EmptyRecycleBinTool(Tool):
    name = "empty_recycle_bin"
    provider_id = "windows"
    capabilities = [Capability.EMPTY_RECYCLE_BIN]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(dangerous=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return "Empty recycle bin needs confirmation — reply yes when asked"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(success=False, error="Empty recycle bin is Windows-only")
        try:
            # Clear-RecycleBin is built into Windows PowerShell (any PC)
            r = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Clear-RecycleBin -Force -ErrorAction SilentlyContinue; "
                    "if (-not $?) { "
                    "  (New-Object -ComObject Shell.Application)"
                    "    .NameSpace(0xA).Items() | ForEach-Object { "
                    "      Remove-Item -LiteralPath $_.Path -Recurse -Force "
                    "        -ErrorAction SilentlyContinue "
                    "    } "
                    "}; 'OK'",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if r.returncode != 0 and "OK" not in (r.stdout or ""):
                err = (r.stderr or r.stdout or "failed").strip()
                return ToolResult(success=False, error=f"Could not empty recycle bin: {err}")
            return ToolResult(
                success=True,
                data={"message": "Recycle Bin emptied"},
                confidence=0.9,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))
