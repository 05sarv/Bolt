"""Open well-known user folders (portable shell Known Folder paths)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from bolt.paths import known_paths
from bolt.tool import Tool
from bolt.types import Capability, ToolResult

# Back-compat re-export
_known_paths = known_paths


class OpenKnownFolderTool(Tool):
    name = "open_known_folder"
    provider_id = "windows"
    capabilities = [Capability.OPEN_KNOWN_FOLDER]

    def can_execute(self, params: dict[str, Any]) -> bool:
        name = str(params.get("name", "")).strip().lower()
        return name in known_paths()

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return "Need a folder name. Example: open downloads / open documents / open desktop"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        name = str(params["name"]).strip().lower()
        paths = known_paths()
        if name not in paths:
            return ToolResult(
                success=False,
                error=f"Unknown folder {name!r}. Try: downloads, documents, desktop, pictures…",
            )
        path = paths[name]
        if not path.exists():
            return ToolResult(
                success=False,
                error=(
                    f"Folder not found: {path}. "
                    "It may have been moved — set location in Windows Settings, "
                    "or open an absolute path."
                ),
            )
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(path)])
            return ToolResult(
                success=True,
                data={
                    "message": f"Opened {name} ({path})",
                    "path": str(path),
                    "name": name,
                },
                confidence=1.0,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))
