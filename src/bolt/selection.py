"""L1 list → select helpers (DESIGN: fixed workflows)."""

from __future__ import annotations

import re
from typing import Any

from bolt.state import BoltState
from bolt.types import Capability, Intent, PlannerLevel

_ORDINALS = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
    "sixth": 6,
    "6th": 6,
    "seventh": 7,
    "7th": 7,
    "eighth": 8,
    "8th": 8,
    "ninth": 9,
    "9th": 9,
    "tenth": 10,
    "10th": 10,
    "last": -1,
}

_ORDINAL_ALT = (
    "first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    "1st|2nd|3rd|4th|5th|6th|7th|8th|9th|10th|last"
)

# Map user verbs → selection action keys
_ACTIONS = {
    "close": "close",
    "minimize": "minimize",
    "min": "minimize",
    "maximize": "maximize",
    "max": "maximize",
    "focus": "focus",
    "activate": "focus",
    "switch": "focus",
    "open": "open",
    "select": "open",
    "pick": "open",
    "choose": "open",
    "use": "open",
    "show": "open",
}

_PRONOUN = r"(?:that|it|this|them)"


def parse_selection_index(text: str) -> int | None:
    """Return 1-based index, or -1 for last, or None if not a selection phrase."""
    lower = text.strip().lower()

    if re.fullmatch(r"\d{1,3}", lower):
        return int(lower)

    m = re.fullmatch(
        r"(?:select|pick|choose|focus|open|use|go\s+to|number|#)\s*#?(\d{1,3})",
        lower,
    )
    if m:
        return int(m.group(1))

    m = re.fullmatch(
        rf"(?:the\s+)?({_ORDINAL_ALT})(?:\s+one)?",
        lower,
    )
    if m:
        return _ORDINALS[m.group(1)]

    m = re.fullmatch(
        rf"(?:focus|open|select|pick|choose)\s+(?:the\s+)?"
        rf"({_ORDINAL_ALT})(?:\s+one)?",
        lower,
    )
    if m:
        return _ORDINALS[m.group(1)]

    return None


# File/list type filters: "open that pdf", "open the first folder"
_TYPE_FILTERS: dict[str, str] = {
    "pdf": "pdf",
    "folder": "folder",
    "folders": "folder",
    "directory": "folder",
    "dir": "folder",
    "file": "file",
    "files": "file",
    "image": "image",
    "images": "image",
    "picture": "image",
    "pictures": "image",
    "photo": "image",
    "photos": "image",
    "png": "png",
    "jpg": "jpg",
    "jpeg": "jpg",
    "gif": "gif",
    "webp": "webp",
    "txt": "txt",
    "text": "txt",
    "doc": "doc",
    "docx": "docx",
    "xls": "xls",
    "xlsx": "xlsx",
    "csv": "csv",
    "zip": "zip",
    "mp3": "mp3",
    "mp4": "mp4",
    "video": "video",
    "videos": "video",
    "audio": "audio",
}

_TYPE_ALT = "|".join(sorted(_TYPE_FILTERS.keys(), key=len, reverse=True))


def parse_selection_action(text: str) -> tuple[str | None, int | None, str | None]:
    """
    Parse action + index + optional type from phrases like:
      close 2 | minimize the second one | open that | open that pdf | open first folder
    Returns (action, index, type_filter) where index -2 = that/it, -1 = last.
    """
    lower = text.strip().lower()
    lower = re.sub(r"[!?.…]+$", "", lower).strip()
    lower = re.sub(r"\s+", " ", lower)

    # open that pdf | close that window (window ignored as type)
    m = re.fullmatch(
        rf"(close|minimize|min|maximize|max|focus|activate|open|show)\s+"
        rf"{_PRONOUN}(?:\s+({_TYPE_ALT}))?",
        lower,
    )
    if m:
        t = _TYPE_FILTERS.get(m.group(2)) if m.group(2) else None
        return _ACTIONS[m.group(1)], -2, t

    # open the first pdf | open first folder | open the second one
    m = re.fullmatch(
        rf"(close|minimize|min|maximize|max|focus|activate|open|show|select|pick|choose)"
        rf"\s+(?:the\s+)?({_ORDINAL_ALT}|\d{{1,3}})"
        rf"(?:\s+(?:one|file|item))?(?:\s+({_TYPE_ALT}))?",
        lower,
    )
    if m:
        action = _ACTIONS[m.group(1)]
        token = m.group(2)
        t = _TYPE_FILTERS.get(m.group(3)) if m.group(3) else None
        if token.isdigit():
            return action, int(token), t
        return action, _ORDINALS[token], t

    # open a pdf | open the pdf | open folder (first matching type)
    m = re.fullmatch(
        rf"(open|show|select|pick|choose)\s+(?:a\s+|the\s+|any\s+)?({_TYPE_ALT})$",
        lower,
    )
    if m:
        return _ACTIONS[m.group(1)], 1, _TYPE_FILTERS[m.group(2)]

    # bare pronoun with no verb — treated as default action by caller
    if re.fullmatch(_PRONOUN, lower):
        return None, -2, None

    return None, None, None


def item_matches_type(item: Any, type_filter: str | None) -> bool:
    """True if list item matches a type filter (pdf, folder, image, …)."""
    if not type_filter:
        return True
    if not isinstance(item, dict):
        return type_filter in str(item).lower()

    name = str(item.get("name") or item.get("title") or "").lower()
    path = str(item.get("path") or "").lower()
    itype = str(item.get("type") or "").lower()
    blob = f"{name} {path}"

    if type_filter == "folder":
        return itype == "dir" or (not path and "folder" in name)
    if type_filter == "file":
        return itype == "file" or (bool(path) and itype != "dir")
    if type_filter == "image":
        return any(blob.endswith(ext) or f".{ext}" in blob for ext in ("png", "jpg", "jpeg", "gif", "webp", "bmp"))
    if type_filter == "video":
        return any(blob.endswith(ext) for ext in (".mp4", ".mkv", ".avi", ".mov", ".webm"))
    if type_filter == "audio":
        return any(blob.endswith(ext) for ext in (".mp3", ".wav", ".flac", ".m4a", ".aac"))
    if type_filter == "doc":
        return path.endswith((".doc", ".docx")) or name.endswith((".doc", ".docx"))
    if type_filter == "xls":
        return path.endswith((".xls", ".xlsx")) or name.endswith((".xls", ".xlsx"))
    # extension match
    return path.endswith(f".{type_filter}") or name.endswith(f".{type_filter}")


def try_selection_intent(text: str, state: BoltState) -> Intent | None:
    """If user is picking from last_list (or last_selected), return SelectItem intent."""
    raw = text.strip()
    lower = re.sub(r"[!?.…]+$", "", raw.lower()).strip()
    lower = re.sub(r"\s+", " ", lower)

    has_list = bool(state.conversation.last_list)
    has_selected = bool(state.conversation.last_selected)

    # Action + index / that / type (needs list or last_selected for "that")
    action, idx, type_filter = parse_selection_action(lower)
    if action is not None and idx is not None:
        if idx == -2 and not has_list and not has_selected:
            return None  # let ambiguity / rules handle
        if idx != -2 and not has_list:
            return None
        # type-only pick needs a list
        if type_filter and not has_list and idx != -2:
            return None
        params: dict[str, Any] = {
            "index": idx,
            "action": action,
            "list_kind": state.conversation.last_list_kind,
        }
        if type_filter:
            params["type_filter"] = type_filter
        return Intent(
            raw=raw,
            capability=Capability.SELECT_ITEM,
            params=params,
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )

    if not has_list:
        return None

    # Plain index / ordinal (default action)
    idx = parse_selection_index(lower)
    if idx is None:
        return None
    if not state.conversation.awaiting_selection and not re.search(
        r"select|pick|choose|focus|open|number|#|first|second|third|last|\d",
        lower,
    ):
        return None

    return Intent(
        raw=raw,
        capability=Capability.SELECT_ITEM,
        params={
            "index": idx,
            "list_kind": state.conversation.last_list_kind,
        },
        confidence=1.0,
        planner_level=PlannerLevel.L1,
    )


def resolve_list_item(
    state: BoltState,
    index: int,
    type_filter: str | None = None,
) -> tuple[Any | None, str | None]:
    """Resolve 1-based index (-1 = last, -2 = that/last_selected) against list."""
    items = list(state.conversation.last_list or [])
    if type_filter:
        filtered = [i for i in items if item_matches_type(i, type_filter)]
        if not filtered and index != -2:
            return None, (
                f"No {type_filter} in the list. "
                "Try 'list downloads' or a different filter."
            )
        items = filtered or items

    if index == -2:
        if state.conversation.last_selected:
            sel = state.conversation.last_selected
            if type_filter and not item_matches_type(sel, type_filter):
                # fall through to first matching in list
                if items and type_filter:
                    match = [i for i in (state.conversation.last_list or []) if item_matches_type(i, type_filter)]
                    if match:
                        return match[0], None
                return None, f"Last selection is not a {type_filter}."
            return sel, None
        if len(items) == 1:
            return items[0], None
        if items:
            if type_filter:
                return items[0], None  # first matching type
            return None, (
                f"Which one? Reply with a number 1–{len(state.conversation.last_list)}, "
                "or 'first' / 'last'."
            )
        return None, "Nothing selected yet. Try 'list windows' or 'list downloads' first."

    if not items:
        return None, "No list to select from. Try 'list windows' or 'find …' first."
    if index == -1:
        return items[-1], None
    if index < 1 or index > len(items):
        label = f"{type_filter} " if type_filter else ""
        return None, f"Pick a number between 1 and {len(items)} for {label}items (got {index})."
    return items[index - 1], None


def _default_action(kind: str | None) -> str:
    if kind == "windows":
        return "focus"
    if kind in {"files", "directory"}:
        return "open"
    return "open"


def _window_capability(action: str) -> Capability:
    return {
        "close": Capability.CLOSE_WINDOW,
        "minimize": Capability.MINIMIZE_WINDOW,
        "maximize": Capability.MAXIMIZE_WINDOW,
        "focus": Capability.FOCUS_WINDOW,
        "open": Capability.FOCUS_WINDOW,
    }.get(action, Capability.FOCUS_WINDOW)


def selection_to_concrete_intent(intent: Intent, state: BoltState) -> Intent:
    """Expand SelectItem into a concrete capability using conversation list."""
    index = int(intent.params.get("index", 0))
    action = str(intent.params.get("action") or "").strip().lower() or None
    type_filter = intent.params.get("type_filter")
    if isinstance(type_filter, str):
        type_filter = type_filter.strip().lower() or None
    else:
        type_filter = None
    item, err = resolve_list_item(state, index, type_filter=type_filter)
    if err or item is None:
        return Intent(
            raw=intent.raw,
            capability=Capability.ECHO,
            params={"text": err or "Nothing selected."},
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )

    kind = (
        state.conversation.last_list_kind
        or intent.params.get("list_kind")
        or (item.get("kind") if isinstance(item, dict) else None)
    )
    # last_selected may carry kind
    if isinstance(item, dict) and item.get("_kind"):
        kind = item.get("_kind")

    if not action:
        action = _default_action(kind if isinstance(kind, str) else None)

    if kind == "windows" or (
        isinstance(item, dict) and "title" in item and "path" not in item
    ):
        title = item.get("title") if isinstance(item, dict) else str(item)
        cap = _window_capability(action)
        if action in {"open", "focus", "close", "minimize", "maximize"}:
            return Intent(
                raw=intent.raw,
                capability=cap,
                params={
                    "title": title,
                    "from_selection": True,
                    "_selected": {"title": title, "_kind": "windows"},
                },
                confidence=1.0,
                planner_level=PlannerLevel.L1,
            )

    if kind == "files" or (
        isinstance(item, dict) and item.get("path") is not None
    ):
        path = item.get("path") if isinstance(item, dict) else str(item)
        item_type = item.get("type") if isinstance(item, dict) else None
        if action in {"close", "minimize", "maximize", "focus"}:
            # Not a window list — explain
            return Intent(
                raw=intent.raw,
                capability=Capability.ECHO,
                params={
                    "text": (
                        f"Can't {action} a file/folder from the list. "
                        "Say 'open 2' or 'open the first one', "
                        "or 'list windows' for window actions."
                    )
                },
                confidence=1.0,
                planner_level=PlannerLevel.L1,
            )
        # open directory vs file
        if item_type == "dir":
            return Intent(
                raw=intent.raw,
                capability=Capability.OPEN_FOLDER,
                params={
                    "path": path,
                    "from_selection": True,
                    "_selected": {"path": path, "name": item.get("name") if isinstance(item, dict) else None, "_kind": "files"},
                },
                confidence=1.0,
                planner_level=PlannerLevel.L1,
            )
        return Intent(
            raw=intent.raw,
            capability=Capability.OPEN_DOCUMENT,
            params={
                "path": path,
                "from_selection": True,
                "_selected": {"path": path, "name": item.get("name") if isinstance(item, dict) else None, "_kind": "files"},
            },
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )

    if kind == "processes":
        if action == "close" or action == "open":
            # kill needs confirm — surface guidance
            if isinstance(item, dict):
                name = item.get("name", "?")
                pid = item.get("pid", "?")
                msg = (
                    f"Selected process {name} (pid {pid}). "
                    f"To end it: kill {pid}  (requires confirmation)"
                )
            else:
                msg = f"Selected: {item}"
            return Intent(
                raw=intent.raw,
                capability=Capability.ECHO,
                params={"text": msg},
                confidence=1.0,
                planner_level=PlannerLevel.L1,
            )
        if isinstance(item, dict):
            name = item.get("name", "?")
            pid = item.get("pid", "?")
            msg = (
                f"Selected process {name} (pid {pid}). "
                f"To end it: kill {pid}  (requires confirmation)"
            )
        else:
            msg = f"Selected: {item}"
        return Intent(
            raw=intent.raw,
            capability=Capability.ECHO,
            params={"text": msg},
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )

    if kind == "capabilities":
        name = item.get("name") if isinstance(item, dict) else str(item)
        return Intent(
            raw=intent.raw,
            capability=Capability.ECHO,
            params={
                "text": (
                    f"Capability: {name}. "
                    "Describe what you want in natural language and I'll use it."
                )
            },
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )

    # Generic
    if isinstance(item, dict):
        label = item.get("name") or item.get("title") or str(item)
    else:
        label = str(item)
    return Intent(
        raw=intent.raw,
        capability=Capability.ECHO,
        params={"text": f"Selected ({kind or 'item'}): {label}"},
        confidence=1.0,
        planner_level=PlannerLevel.L1,
    )
