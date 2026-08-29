"""List directory contents into conversation list."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from bolt.paths import available_drives, resolve_user_path
from bolt.tool import Tool
from bolt.types import Capability, StateDelta, ToolResult


class ListDirectoryTool(Tool):
    name = "list_directory"
    provider_id = "core"
    capabilities = [Capability.LIST_DIRECTORY, Capability.LIST_ITEMS]

    def can_execute(self, params: dict[str, Any]) -> bool:
        kind = params.get("kind")
        if kind not in (None, "directory", "files", "folder", "drives"):
            return False
        if kind == "drives" or str(params.get("path") or "").lower() in {
            "drives",
            "disks",
        }:
            return True
        path = params.get("path") or params.get("name")
        return bool(path) or params.get("kind") == "directory"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        raw = str(params.get("path") or params.get("name") or "home").strip()
        if raw.lower() in {"drives", "disks", "my drives"} or params.get("kind") == "drives":
            return _list_drives()

        path = resolve_user_path(raw)
        if path is None or not path.is_dir():
            return ToolResult(
                success=False,
                error=(
                    f"Not a directory: {raw}. "
                    "Try: list downloads · list D: · list d drive · list drives"
                ),
            )

        limit = int(params.get("limit", 50))
        items: list[dict[str, Any]] = []
        try:
            entries = sorted(
                path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
            )
            for p in entries[:limit]:
                items.append(
                    {
                        "name": p.name,
                        "path": str(p),
                        "type": "dir" if p.is_dir() else "file",
                    }
                )
        except OSError as exc:
            return ToolResult(success=False, error=str(exc))

        lines = [f"Contents of {path} ({len(items)} shown):"]
        for i, it in enumerate(items, 1):
            mark = "/" if it["type"] == "dir" else ""
            lines.append(f"  {i}. {it['name']}{mark}")
        if items:
            lines.append('Say "open 1" to open an item.')

        return ToolResult(
            success=True,
            data={
                "kind": "files",
                "items": items,
                "path": str(path),
                "message": "\n".join(lines),
            },
            confidence=1.0,
            state_delta=StateDelta(
                conversation={
                    "last_list": items,
                    "last_list_kind": "files",
                    "awaiting_selection": bool(items),
                }
            ),
        )


def _list_drives() -> ToolResult:
    drives = available_drives()
    items: list[dict[str, Any]] = []
    for d in drives:
        letter = str(d)[:2] if len(str(d)) >= 2 else str(d)
        items.append({"name": letter, "path": str(d), "type": "dir"})
    if not items:
        return ToolResult(success=False, error="No drives found on this PC.")
    lines = [f"Drives on this PC ({len(items)}):"]
    for i, it in enumerate(items, 1):
        lines.append(f"  {i}. {it['name']}  —  {it['path']}")
    lines.append('Say "list D:" or "open D drive" · "open 1" opens that drive.')
    return ToolResult(
        success=True,
        data={
            "kind": "files",
            "items": items,
            "message": "\n".join(lines),
        },
        confidence=1.0,
        state_delta=StateDelta(
            conversation={
                "last_list": items,
                "last_list_kind": "files",
                "awaiting_selection": bool(items),
            }
        ),
    )

