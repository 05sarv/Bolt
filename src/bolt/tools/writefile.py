"""Write a text file to a known folder or absolute path — portable."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from bolt.paths import known_paths
from bolt.tool import Tool
from bolt.types import Capability, ToolResult

# Allow apostrophes so "king's story.txt" is a valid name
_SAFE_NAME = re.compile(r"^[\w.\- ()\[\]'’]{1,120}$", re.UNICODE)


class WriteFileTool(Tool):
    """Create/overwrite a text file. Resolves desktop/documents/… via known_paths."""

    name = "write_file"
    provider_id = "core"
    capabilities = [Capability.WRITE_FILE]

    def can_execute(self, params: dict[str, Any]) -> bool:
        if "text" not in params and "content" not in params:
            return False
        return bool(
            params.get("path")
            or params.get("folder")
            or params.get("name")
            or params.get("filename")
        )

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return (
            "Need text and a place to save. "
            "Example: open notepad, type hello and save it on my desktop"
        )

    def execute(self, params: dict[str, Any]) -> ToolResult:
        text = params.get("text")
        if text is None:
            text = params.get("content", "")
        text = str(text)
        # Normalize common escape sequences from speech/rules
        text = text.replace("\\n", "\n").replace("\\t", "\t")

        try:
            path = _resolve_write_path(params)
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))

        overwrite = bool(params.get("overwrite"))
        if path.exists() and not overwrite:
            # Auto-pick unique name instead of clobbering
            path = _unique_path(path)

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        except OSError as exc:
            return ToolResult(success=False, error=f"Couldn't write {path}: {exc}")

        opened = False
        open_after = params.get("open", params.get("open_after", True))
        if open_after is None:
            open_after = True
        if open_after:
            try:
                if sys.platform == "win32":
                    os.startfile(path)  # type: ignore[attr-defined]
                else:
                    subprocess.Popen(
                        ["xdg-open", str(path)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                opened = True
            except OSError:
                opened = False

        msg = f"Saved {path.name} ({len(text)} chars) → {path}"
        if opened:
            msg += " (opened)"
        return ToolResult(
            success=True,
            data={
                "message": msg,
                "path": str(path),
                "name": path.name,
                "bytes": path.stat().st_size,
                "opened": opened,
            },
            confidence=1.0,
        )


def _resolve_write_path(params: dict[str, Any]) -> Path:
    """Build absolute path from path / folder + filename."""
    raw_path = params.get("path")
    if raw_path:
        p = Path(str(raw_path)).expanduser()
        if p.is_absolute() or p.exists() or p.parent.exists():
            if p.suffix or (p.exists() and p.is_file()):
                return p
            # path is a directory — need filename
            folder = p
            name = _filename_from_params(params)
            return folder / name
        # bare filename
        if not p.parent or str(p.parent) in {".", ""}:
            folder = _folder_from_params(params)
            return folder / p.name
        return p

    folder = _folder_from_params(params)
    name = _filename_from_params(params)
    return folder / name


def _folder_from_params(params: dict[str, Any]) -> Path:
    """Resolve folder: known root, root/sub/path, or absolute path."""
    key = str(params.get("folder") or params.get("location") or "desktop").strip()
    key_norm = key.lower().strip().strip("/\\")
    # "somewhere" / "somewhere safe" → desktop (predictable place user can find)
    if key_norm in {"somewhere", "some place", "someplace", "anywhere"}:
        key_norm = "desktop"
    if key_norm in {"docs"}:
        key_norm = "documents"
    if key_norm in {"photos"}:
        key_norm = "pictures"

    known = known_paths()
    if key_norm in known:
        return known[key_norm]

    # Subpath under known folder: desktop/notes, documents\work\2026
    parts = re.split(r"[/\\]+", key_norm)
    parts = [p for p in parts if p and p not in {".", ".."}]
    if parts and parts[0] in known:
        base = known[parts[0]]
        for seg in parts[1:]:
            # reject path traversal / unsafe segments
            if seg in {".", ".."} or "/" in seg or "\\" in seg:
                raise ValueError(f"Invalid folder segment {seg!r}")
            if not re.fullmatch(r"[\w.\- ()\[\]'’]{1,80}", seg, re.UNICODE):
                # allow spaces/apostrophes; reject other junk
                raise ValueError(
                    f"Invalid folder name {seg!r}. Use letters, numbers, spaces, - _ ' ."
                )
            base = base / seg
        return base

    # Absolute / existing path (preserve original casing for drive letters)
    p = Path(key).expanduser()
    if p.is_absolute():
        return p
    if p.is_dir() or (p.parent.exists() and not p.suffix):
        return p
    raise ValueError(
        f"Unknown folder {key!r}. "
        "Try: desktop, desktop/notes, downloads, documents, or an absolute path."
    )


def _filename_from_params(params: dict[str, Any]) -> str:
    name = params.get("filename") or params.get("name") or params.get("as")
    if name:
        name = str(name).strip().strip("\"'")
        # strip path components — only allow basename
        name = Path(name).name
        if not name or name in {".", ".."}:
            name = None
        elif not _SAFE_NAME.match(name):
            # sanitize (keep apostrophes)
            name = re.sub(r"[^\w.\- ()\[\]'’]+", "_", name)[:120]
        if name:
            if not Path(name).suffix:
                name = name + ".txt"
            return name
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"bolt-note-{stamp}.txt"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for i in range(2, 1000):
        candidate = path.with_name(f"{stem}-{i}{suffix}")
        if not candidate.exists():
            return candidate
    stamp = datetime.now().strftime("%H%M%S")
    return path.with_name(f"{stem}-{stamp}{suffix}")
