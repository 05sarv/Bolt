"""Search inside files for text content."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

from bolt.paths import default_search_roots
from bolt.tool import Tool
from bolt.types import Capability, StateDelta, ToolResult

# Re-use _SKIP_DIRS from bolt.tools.files
from bolt.tools.files import _SKIP_DIRS

# Text file extensions to search inside
_TEXT_EXTS = frozenset(
    {
        ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".json", ".csv",
        ".html", ".htm", ".xml", ".ini", ".cfg", ".log", ".yaml", ".yml",
        ".sh", ".ps1", ".bat", ".cmd", ".java", ".cpp", ".c", ".h", ".cs",
        ".go", ".rs", ".toml", ".css", ".scss", ".less", ".sql", ".properties"
    }
)


class SearchFileContentTool(Tool):
    name = "search_file_content"
    provider_id = "core"
    capabilities = [Capability.SEARCH_FILE_CONTENT]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("query"))

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return "Need a search query. Example: search in files for 'TODO'"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        query = str(params["query"]).strip()
        if not query:
            return ToolResult(
                success=False,
                error=self.cannot_execute_reason(params)
            )

        root_param = params.get("root") or params.get("path") or params.get("drive")
        limit = int(params.get("limit", 20))
        max_depth = int(params.get("max_depth", 6))
        time_budget = float(params.get("timeout_s", 15.0))

        roots = default_search_roots(root_param)
        if not roots:
            hint = str(root_param) if root_param else "this PC"
            return ToolResult(
                success=False,
                error=f"No searchable folders found for {hint!r}.",
            )

        items: list[dict[str, Any]] = []
        t0 = time.monotonic()
        
        # Walk directories and search file contents
        try:
            for root in roots:
                if time.monotonic() - t0 > time_budget or len(items) >= limit:
                    break
                self._search_dir(
                    root,
                    query.lower(),
                    items,
                    max_depth=max_depth,
                    limit=limit,
                    time_budget=time_budget,
                    t0=t0,
                )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))

        # Format message
        lines = [f"Found {len(items)} file(s) containing {query!r}:"]
        for i, it in enumerate(items, 1):
            snippet = it.get("snippet", "")
            lines.append(f"  {i}. {it['name']} ({it['path']})")
            if snippet:
                lines.append(f"     > ... {snippet.strip()} ...")
        
        if items:
            lines.append('Say "open 1" to open the first match.')

        return ToolResult(
            success=True,
            data={
                "kind": "files",
                "items": items,
                "message": "\n".join(lines),
            },
            confidence=0.9,
            state_delta=StateDelta(
                conversation={
                    "last_list": items,
                    "last_list_kind": "files",
                    "awaiting_selection": bool(items),
                }
            ),
        )

    def _search_dir(
        self,
        current_dir: Path,
        query_lower: str,
        items: list[dict[str, Any]],
        depth: int = 0,
        max_depth: int = 6,
        limit: int = 20,
        time_budget: float = 15.0,
        t0: float = 0.0,
    ) -> None:
        if depth > max_depth or len(items) >= limit or time.monotonic() - t0 > time_budget:
            return

        try:
            for entry in current_dir.iterdir():
                if time.monotonic() - t0 > time_budget or len(items) >= limit:
                    return

                name_lower = entry.name.lower()
                if entry.is_dir():
                    if name_lower in _SKIP_DIRS or name_lower.startswith("."):
                        continue
                    self._search_dir(
                        entry,
                        query_lower,
                        items,
                        depth=depth + 1,
                        max_depth=max_depth,
                        limit=limit,
                        time_budget=time_budget,
                        t0=t0,
                    )
                elif entry.is_file():
                    suffix = entry.suffix.lower()
                    is_text = suffix in _TEXT_EXTS or (not suffix and name_lower in {"license", "readme", "dockerfile", "makefile", "gemfile"})
                    
                    if not is_text:
                        continue

                    # Skip huge files (> 1MB) to keep it fast
                    try:
                        if entry.stat().st_size > 1024 * 1024:
                            continue
                    except OSError:
                        continue

                    snippet = self._check_file_content(entry, query_lower)
                    if snippet is not None:
                        items.append(
                            {
                                "name": entry.name,
                                "path": str(entry),
                                "type": "file",
                                "snippet": snippet,
                            }
                        )
        except OSError:
            pass

    def _check_file_content(self, path: Path, query_lower: str) -> str | None:
        # Try UTF-8 first, fallback to latin-1
        for enc in ("utf-8", "latin-1"):
            try:
                with open(path, "r", encoding=enc, errors="ignore") as f:
                    for line in f:
                        if query_lower in line.lower():
                            snippet = line.strip()
                            if len(snippet) > 80:
                                idx = snippet.lower().find(query_lower)
                                start = max(0, idx - 30)
                                end = min(len(snippet), idx + len(query_lower) + 40)
                                snippet = snippet[start:end]
                            return snippet
                return None
            except (UnicodeDecodeError, OSError):
                continue
        return None
