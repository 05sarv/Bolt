"""Disk space info."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, StateDelta, ToolResult


class GetDiskSpaceTool(Tool):
    name = "get_disk_space"
    provider_id = "core"
    capabilities = [Capability.GET_DISK_SPACE]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        path = params.get("path") or str(Path.home().anchor or Path.home())
        # On Windows, home.anchor is like 'C:\\'
        try:
            usage = shutil.disk_usage(path)
        except OSError as exc:
            return ToolResult(success=False, error=str(exc))

        total_gb = usage.total / (1024**3)
        used_gb = usage.used / (1024**3)
        free_gb = usage.free / (1024**3)
        pct = (usage.used / usage.total * 100) if usage.total else 0
        msg = (
            f"Disk {path}: {free_gb:.1f} GB free / {total_gb:.1f} GB total "
            f"({pct:.0f}% used)"
        )
        data = {
            "message": msg,
            "path": str(path),
            "total_gb": round(total_gb, 2),
            "used_gb": round(used_gb, 2),
            "free_gb": round(free_gb, 2),
            "percent_used": round(pct, 1),
        }
        return ToolResult(
            success=True,
            data=data,
            confidence=1.0,
            state_delta=StateDelta(environment={"disk": data}),
        )
