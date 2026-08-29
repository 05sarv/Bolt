"""File search across user folders and drives (portable)."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from bolt.paths import broad_search_roots, default_search_roots
from bolt.tool import Tool
from bolt.types import Capability, StateDelta, ToolResult

# Shared video extensions (common library / camera / disc formats)
_VIDEO_EXTS = frozenset(
    {
        ".mp4",
        ".mkv",
        ".avi",
        ".mov",
        ".wmv",
        ".m4v",
        ".webm",
        ".mpeg",
        ".mpg",
        ".mpe",
        ".mpv",
        ".flv",
        ".f4v",
        ".ts",
        ".mts",
        ".m2ts",
        ".m2v",
        ".vob",
        ".3gp",
        ".3g2",
        ".ogv",
        ".divx",
        ".asf",
        ".rm",
        ".rmvb",
    }
)
_IMAGE_EXTS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".bmp",
        ".heic",
        ".heif",
        ".tiff",
        ".tif",
        ".raw",
        ".cr2",
        ".nef",
        ".svg",
        ".ico",
        ".jfif",
    }
)
_AUDIO_EXTS = frozenset(
    {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".wma", ".opus", ".aiff"}
)
_DOC_EXTS = frozenset(
    {
        ".pdf",
        ".doc",
        ".docx",
        ".txt",
        ".rtf",
        ".odt",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".csv",
        ".md",
    }
)

_KIND_EXTENSIONS: dict[str, frozenset[str]] = {
    "movies": _VIDEO_EXTS,
    "videos": _VIDEO_EXTS,
    "series": _VIDEO_EXTS,
    "shows": _VIDEO_EXTS,
    "tv": _VIDEO_EXTS,
    "photos": _IMAGE_EXTS,
    "images": _IMAGE_EXTS,
    "pictures": _IMAGE_EXTS,
    "music": _AUDIO_EXTS,
    "audio": _AUDIO_EXTS,
    "documents": _DOC_EXTS,
    "pdfs": frozenset({".pdf"}),
    "pdf": frozenset({".pdf"}),
}

_KIND_ALIASES: dict[str, str] = {
    "movie": "movies",
    "movies": "movies",
    "film": "movies",
    "films": "movies",
    "series": "series",
    "show": "shows",
    "shows": "shows",
    "tv": "tv",
    "tv show": "shows",
    "tv shows": "shows",
    "television": "shows",
    "episodes": "series",
    "episode": "series",
    "seasons": "series",
    "season": "series",
    "video": "videos",
    "videos": "videos",
    "photo": "photos",
    "photos": "photos",
    "picture": "pictures",
    "pictures": "pictures",
    "image": "images",
    "images": "images",
    "pic": "photos",
    "pics": "photos",
    "music": "music",
    "song": "music",
    "songs": "music",
    "audio": "audio",
    "document": "documents",
    "documents": "documents",
    "docs": "documents",
    "pdf": "pdfs",
    "pdfs": "pdfs",
    "file": "all",
    "files": "all",
    "media": "all",
    "stuff": "all",
}

_SKIP_DIRS = frozenset(
    {
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "$recycle.bin",
        "system volume information",
        "recovery",
        "perflogs",
        "appdata",
        "node_modules",
        "__pycache__",
        ".git",
        ".svn",
        ".hg",
        "cache",
        "caches",
        "temp",
        "tmp",
        "windowsapps",
        "winsxs",
        "installer",
        ".venv",
        "venv",
        "site-packages",
        "msocache",
        "config.msi",
        "documents and settings",
        "intel",
        "amd",
        "nvidia",
        "$windows.~bt",
        "$windows.~ws",
    }
)


def normalize_kind(raw: str | None) -> str | None:
    if not raw:
        return None
    k = str(raw).strip().lower()
    if k in {"all", "*", "any", ""}:
        return None
    return _KIND_ALIASES.get(k, k)


def extensions_for_kind(kind: str | None) -> frozenset[str] | None:
    if not kind:
        return None
    if kind in _KIND_EXTENSIONS:
        return _KIND_EXTENSIONS[kind]
    if kind.startswith(".") and 2 <= len(kind) <= 6:
        return frozenset({kind.lower()})
    if re.match(r"^[a-z0-9]{1,5}$", kind):
        return frozenset({f".{kind}"})
    return None


def _is_drive_root(p: Path) -> bool:
    try:
        s = str(p.resolve()).replace("/", "\\")
    except OSError:
        s = str(p).replace("/", "\\")
    # C:\ or C:
    return bool(re.match(r"^[A-Za-z]:\\?$", s.rstrip("\\") + "\\"))


def _result_label(kind: str | None, query: str) -> str:
    if kind and query:
        return f"{kind} matching {query!r}"
    if kind:
        return kind
    if query:
        return f"file(s) matching {query!r}"
    return "file(s)"


def parse_media_play_query(text: str) -> dict[str, Any]:
    """
    Parse 'walking dead s2 ep 8 on my pc' → title, season, episode, root.
    Portable pure-string helper (no disk I/O).
    """
    s = (text or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"^(?:play|watch|open|start)\s+", "", s).strip()

    root: str | None = None
    m_root = re.search(
        r"\s+(?:on|in|from)\s+(?:my\s+|the\s+)?"
        r"([a-z]:\\[\w .\\-]*|[a-z]:|[a-z]\s+drive|drive\s+[a-z]|"
        r"desktop|downloads|documents|videos|movies)\s*$",
        s,
    )
    if m_root:
        root = m_root.group(1).strip()
        s = s[: m_root.start()].strip()

    s = re.sub(
        r"\s+(?:on|in|from)\s+(?:my\s+|this\s+|the\s+)?"
        r"(?:pc|computer|machine|laptop|hard\s+drive|disk|local(?:ly)?|"
        r"files?|videos?|movies?|library)\s*$",
        "",
        s,
    ).strip()

    season: int | None = None
    episode: int | None = None

    patterns = [
        # S02E08 / s2e8 / s2x08
        r"\bs\s*(\d{1,2})\s*[ex]\s*(\d{1,3})\b",
        # s2 ep 8 / s02 episode 08
        r"\bs\s*(\d{1,2})\s*(?:ep\.?|episode)\s*(\d{1,3})\b",
        # season 2 episode 8
        r"\bseason\s*(\d{1,2})\s*(?:episode|ep\.?)\s*(\d{1,3})\b",
        # 2x08
        r"\b(\d{1,2})\s*x\s*(\d{1,3})\b",
        # episode 8 of season 2
        r"\b(?:episode|ep\.?)\s*(\d{1,3})\s*(?:of\s+)?season\s*(\d{1,2})\b",
    ]
    for i, pat in enumerate(patterns):
        m = re.search(pat, s)
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        if i == 4:  # episode first, season second
            episode, season = a, b
        else:
            season, episode = a, b
        s = (s[: m.start()] + " " + s[m.end() :]).strip()
        break

    # leftover "ep 8" without season — keep as episode-only weak signal
    if episode is None:
        m = re.search(r"\b(?:ep\.?|episode)\s*(\d{1,3})\b", s)
        if m:
            episode = int(m.group(1))
            s = (s[: m.start()] + " " + s[m.end() :]).strip()

    title = re.sub(r"\s+", " ", s).strip(" -_.,")
    title = re.sub(
        r"\b(?:the\s+)?(?:movie|film|series|show|tv\s*show|video)\b\s*$",
        "",
        title,
    ).strip()
    return {
        "title": title,
        "season": season,
        "episode": episode,
        "root": root,
        "tokens": _title_tokens(title),
    }


def _title_tokens(title: str) -> list[str]:
    raw = re.split(r"[^a-z0-9]+", (title or "").lower())
    # Keep short tokens like "it"; drop pure noise
    stop = {"a", "an", "of", "and", "or", "the", "in", "on", "to", "for"}
    tokens = [t for t in raw if t and (len(t) > 1 or t.isdigit()) and t not in stop]
    # If everything was stop words (e.g. "the"), keep non-empty raw
    if not tokens and title.strip():
        tokens = [t for t in raw if t]
    return tokens


def _episode_patterns(season: int, episode: int) -> list[str]:
    return [
        rf"s\s*0*{season}\s*[ex]\s*0*{episode}\b",
        rf"s\s*0*{season}\s*ep(?:isode)?\s*0*{episode}\b",
        rf"{season}\s*x\s*0*{episode}\b",
        rf"season\s*0*{season}\D{{0,12}}(?:episode|ep\.?)\s*0*{episode}\b",
        rf"(?:episode|ep\.?)\s*0*{episode}\D{{0,12}}season\s*0*{season}\b",
    ]


def score_media_item(
    item: dict[str, Any],
    *,
    tokens: list[str],
    season: int | None,
    episode: int | None,
) -> float:
    name = str(item.get("name") or "").lower()
    path = str(item.get("path") or "").lower()
    blob = f"{path} {name}"
    sc = 0.0
    for t in tokens:
        if t in name:
            sc += 4.0
        elif t in path:
            sc += 2.0
        else:
            return -1.0  # missing required token
    if season is not None and episode is not None:
        if any(re.search(p, blob) for p in _episode_patterns(season, episode)):
            sc += 100.0
        else:
            # title hits but wrong/missing episode — still keep, low rank
            sc -= 40.0
    elif episode is not None:
        if re.search(rf"(?:e|ep|episode|x)\s*0*{episode}\b", blob):
            sc += 30.0
    size = float(item.get("size") or 0)
    sc += min(size / (200 * 1024 * 1024), 8.0)  # prefer larger files a bit
    return sc


def _open_local_file(path: Path) -> tuple[bool, str]:
    try:
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            import subprocess

            subprocess.Popen(["xdg-open", str(path)])
        return True, f"Playing {path.name}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _matches_query(
    name: str,
    full_path: str,
    *,
    query: str,
    tokens: list[str] | None,
) -> bool:
    """Substring or all-title-tokens match against name + path."""
    nl = name.lower()
    blob = f"{full_path.lower()} {nl}"
    if tokens:
        return all(t in blob for t in tokens)
    if query:
        return query in nl or query in blob
    return True


class SearchFilesTool(Tool):
    name = "search_files"
    provider_id = "core"
    capabilities = [Capability.SEARCH_FILES]

    def can_execute(self, params: dict[str, Any]) -> bool:
        query = str(params.get("query") or "").strip()
        kind = normalize_kind(params.get("kind") or params.get("type"))
        if kind == "all":
            kind = None
        # Name search, category (movies/photos/…), or root-only listing search needs query or kind
        return bool(query) or bool(kind)

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return (
            "Need a file name or type. "
            "Examples: find notes.txt · what movies are on my pc · "
            "search photos on d drive"
        )

    def execute(self, params: dict[str, Any]) -> ToolResult:
        query = str(params.get("query") or "").strip().lower()
        query = re.sub(
            r"^(?:a\s+file\s+(?:called|named)\s+|file\s+(?:called|named)\s+)",
            "",
            query,
        ).strip()
        kind = normalize_kind(params.get("kind") or params.get("type"))
        if kind == "all":
            kind = None
        exts = extensions_for_kind(kind)
        play = bool(
            params.get("play")
            or str(params.get("action") or "").lower() in {"play", "watch", "open"}
        )
        season = params.get("season")
        episode = params.get("episode")
        try:
            season_i = int(season) if season is not None and str(season) != "" else None
        except (TypeError, ValueError):
            season_i = None
        try:
            episode_i = (
                int(episode) if episode is not None and str(episode) != "" else None
            )
        except (TypeError, ValueError):
            episode_i = None

        # Play with a natural title may include s2e8 still in query — re-parse
        tokens: list[str] | None = None
        if play or season_i is not None or episode_i is not None:
            parsed = parse_media_play_query(query or "")
            if parsed.get("title") and (
                not query
                or season_i is not None
                or episode_i is not None
                or " ep" in query
                or re.search(r"\bs\d", query)
            ):
                if parsed["title"]:
                    query = parsed["title"]
                if season_i is None:
                    season_i = parsed.get("season")
                if episode_i is None:
                    episode_i = parsed.get("episode")
            tokens = list(parsed.get("tokens") or _title_tokens(query))
        elif query and " " in query:
            tokens = _title_tokens(query)

        # Unknown kind word with no query → treat as name query
        if kind and exts is None and kind not in _KIND_EXTENSIONS:
            if not query:
                query = kind
            kind = None
            exts = None

        if not query and exts is None:
            return ToolResult(
                success=False,
                error=self.cannot_execute_reason(params),
            )

        # Local play defaults to video library search
        if play and not kind:
            kind = "series" if season_i is not None else "videos"
            exts = extensions_for_kind(kind)

        root_param = params.get("root") or params.get("path") or params.get("drive")
        max_results = int(params.get("limit", 80 if play else 40))
        max_depth = int(params.get("max_depth", 8 if play else (6 if not root_param else 8)))
        time_budget = float(params.get("timeout_s", 30.0 if play else 25.0))
        # Opt out of deep fallback: full_scan=false or no_broad=true
        allow_broad = params.get("full_scan", params.get("broad", True))
        if isinstance(allow_broad, str):
            allow_broad = allow_broad.strip().lower() not in {"0", "false", "no", "off"}

        roots = default_search_roots(root_param, kind=kind or ("series" if play else None))
        if not roots:
            hint = str(root_param) if root_param else "this PC"
            return ToolResult(
                success=False,
                error=f"No searchable folders found for {hint!r}.",
            )

        items: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        t0 = time.monotonic()
        scanned_roots: list[str] = []
        used_broad = False

        # Library video (movies/series) — not Game Bar clips or game cutscenes
        _library_video = {
            "movies",
            "films",
            "film",
            "series",
            "shows",
            "tv",
            "episodes",
            "videos",
        }
        skip_capture_dirs = kind in _library_video or play
        min_size = int(params.get("min_size", 0))
        if (kind in _library_video or play) and min_size <= 0:
            min_size = 30 * 1024 * 1024  # 30 MB — skip tiny clips by default

        # Collect more candidates when ranking episodes
        walk_limit = max(max_results, 120) if play or season_i is not None else max_results

        def _run_walk(
            walk_roots: list[Path],
            *,
            depth: int,
            budget: float,
            size_min: int,
            skip_caps: bool,
        ) -> None:
            for root in walk_roots:
                if len(items) >= walk_limit:
                    break
                if time.monotonic() - t0 > budget:
                    break
                rkey = str(root)
                if rkey not in scanned_roots:
                    scanned_roots.append(rkey)
                self._walk(
                    root,
                    query=query,
                    tokens=tokens,
                    exts=exts,
                    items=items,
                    seen_paths=seen_paths,
                    max_results=walk_limit,
                    max_depth=depth,
                    t0=t0,
                    time_budget=budget,
                    skip_capture_dirs=skip_caps,
                    min_size=size_min,
                )

        def _rank(current: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], float]:
            if current and (tokens or season_i is not None or episode_i is not None):
                scored: list[tuple[float, dict[str, Any]]] = []
                for it in current:
                    sc = score_media_item(
                        it,
                        tokens=tokens or _title_tokens(query),
                        season=season_i,
                        episode=episode_i,
                    )
                    if sc >= 0:
                        scored.append((sc, it))
                scored.sort(key=lambda x: x[0], reverse=True)
                ranked = [it for _, it in scored[:max_results]]
                best = scored[0][0] if scored else -1.0
                return ranked, best
            return current[:max_results], (1.0 if current else -1.0)

        # Pass 1: fast / usual places
        _run_walk(
            roots,
            depth=max_depth,
            budget=time_budget,
            size_min=min_size,
            skip_caps=skip_capture_dirs,
        )
        items, best_score = _rank(items)

        # Pass 2: broader PC scan if nothing useful (or no confident episode hit)
        need_broad = False
        if allow_broad:
            if not items:
                need_broad = True
            elif (
                play
                and season_i is not None
                and episode_i is not None
                and best_score < 60
            ):
                # Title found but wrong/missing episode — dig deeper once
                need_broad = True

        if need_broad:
            broad_roots = broad_search_roots(root_param)
            # Prefer roots we have not already fully covered; always re-walk drives deeper
            if broad_roots:
                used_broad = True
                # Reset list for pure empty case; keep seen_paths to avoid dupes
                if not items:
                    items = []
                else:
                    # Keep prior candidates; add more
                    pass
                broad_budget = time_budget + float(params.get("broad_timeout_s", 45.0))
                broad_depth = max(max_depth, int(params.get("broad_max_depth", 12)))
                # Slightly looser size floor so odd encodes still match
                broad_min = min_size
                if min_size >= 30 * 1024 * 1024:
                    broad_min = min(min_size, 10 * 1024 * 1024)
                # On full-PC fallback, still skip Captures/games for video library
                # but if still empty after that... we already only do one broad pass
                _run_walk(
                    broad_roots,
                    depth=broad_depth,
                    budget=broad_budget,
                    size_min=broad_min,
                    skip_caps=skip_capture_dirs,
                )
                items, best_score = _rank(items)

                # Last resort for play/name: allow smaller files, don't skip game dirs
                if not items and (play or bool(query)):
                    _run_walk(
                        broad_roots,
                        depth=broad_depth,
                        budget=broad_budget + 20.0,
                        size_min=0,
                        skip_caps=False,
                    )
                    items, best_score = _rank(items)

        label = _result_label(kind, query)
        if season_i is not None and episode_i is not None:
            label = f"{query!r} S{season_i:02d}E{episode_i:02d}"

        if not items:
            scope = f" under {root_param}" if root_param else " on this PC"
            msg = f"No {label} found{scope}."
            if used_broad:
                msg += " Searched usual folders and a full-PC pass"
            elif scanned_roots:
                msg += " Searched usual folders"
            if scanned_roots:
                shown = ", ".join(scanned_roots[:6])
                msg += f" ({shown}"
                if len(scanned_roots) > 6:
                    msg += f" +{len(scanned_roots) - 6} more"
                msg += ")."
            else:
                msg += "."
            msg += ' Try: list D: · find "name" · play walking dead s2 ep 8 on my pc'
            return ToolResult(
                success=True,
                data={
                    "kind": "files",
                    "items": [],
                    "message": msg,
                    "roots": scanned_roots,
                    "broad_scan": used_broad,
                },
                confidence=0.75,
                state_delta=StateDelta(
                    conversation={
                        "last_list": [],
                        "last_list_kind": "files",
                        "awaiting_selection": False,
                    }
                ),
            )

        # Auto-play best match when asked
        if play:
            best = items[0]
            ep_ok = season_i is None or best_score >= 60
            if not ep_ok and season_i is not None:
                # No confident episode hit — list instead of wrong episode
                lines = [
                    f"Couldn't confidently match {label}. Closest files:",
                ]
                for i, it in enumerate(items[:8], 1):
                    lines.append(f"  {i}. {it['name']}  —  {it['path']}")
                lines.append('Say "open 1" to play one, or refine season/episode.')
                return ToolResult(
                    success=True,
                    data={
                        "kind": "files",
                        "items": items[:8],
                        "message": "\n".join(lines),
                        "played": False,
                    },
                    confidence=0.7,
                    state_delta=StateDelta(
                        conversation={
                            "last_list": items[:8],
                            "last_list_kind": "files",
                            "awaiting_selection": True,
                        }
                    ),
                )
            ok, open_msg = _open_local_file(Path(best["path"]))
            if not ok:
                return ToolResult(success=False, error=f"Found file but couldn't play it: {open_msg}")
            extra = ""
            if len(items) > 1:
                extra = f"\n({len(items)} matches; played best. Say \"open 2\" for another.)"
            broad_note = "\n(Found after a full-PC scan.)" if used_broad else ""
            return ToolResult(
                success=True,
                data={
                    "kind": "files",
                    "items": items[:10],
                    "message": f"{open_msg}\n{best['path']}{extra}{broad_note}",
                    "path": best["path"],
                    "played": True,
                    "broad_scan": used_broad,
                },
                confidence=0.95,
                state_delta=StateDelta(
                    conversation={
                        "last_list": items[:10],
                        "last_list_kind": "files",
                        "awaiting_selection": len(items) > 1,
                        "last_selected": {
                            "path": best["path"],
                            "name": best["name"],
                            "_kind": "files",
                        },
                    }
                ),
            )

        lines = [f"Found {len(items)} {label}:"]
        if used_broad:
            lines[0] += " (after full-PC scan)"
        for i, it in enumerate(items, 1):
            lines.append(f"  {i}. {it['name']}  —  {it['path']}")
        if len(items) >= max_results:
            lines.append(f"(Showing first {max_results}. Narrow with a name or drive.)")

        return ToolResult(
            success=True,
            data={
                "kind": "files",
                "items": items,
                "message": "\n".join(lines),
                "total": len(items),
                "roots": scanned_roots,
                "search_kind": kind,
                "query": query or None,
                "broad_scan": used_broad,
            },
            confidence=0.95,
            state_delta=StateDelta(
                conversation={
                    "last_list": items,
                    "last_list_kind": "files",
                    "awaiting_selection": True,
                }
            ),
        )

    def _walk(
        self,
        root: Path,
        *,
        query: str,
        tokens: list[str] | None = None,
        exts: frozenset[str] | None,
        items: list[dict[str, Any]],
        seen_paths: set[str],
        max_results: int,
        max_depth: int,
        t0: float,
        time_budget: float,
        skip_capture_dirs: bool = False,
        min_size: int = 0,
    ) -> None:
        is_drive = _is_drive_root(root)
        capture_names = frozenset(
            {"captures", "screen recordings", "screenrecords", "xbox game bar"}
        )
        # Game installs often ship .mp4 cutscenes — skip when hunting "movies"
        game_skip = frozenset(
            {
                "steam",
                "steamapps",
                "epic games",
                "games",
                "origin games",
                "ubisoft game launcher",
                "battle.net",
                "gog galaxy",
                "riot games",
                "xboxgames",
                "unity",
            }
        )
        try:
            for dirpath, dirnames, filenames in os.walk(root, topdown=True):
                if len(items) >= max_results:
                    return
                if time.monotonic() - t0 > time_budget:
                    return

                current = Path(dirpath)
                try:
                    rel = current.relative_to(root)
                    depth = 0 if str(rel) == "." else len(rel.parts)
                except ValueError:
                    depth = 0

                if depth > max_depth:
                    dirnames.clear()
                    continue

                kept: list[str] = []
                for d in dirnames:
                    dl = d.lower()
                    if dl.startswith(".") and dl not in {".config"}:
                        continue
                    if dl in _SKIP_DIRS:
                        continue
                    if skip_capture_dirs and dl in capture_names:
                        continue
                    if skip_capture_dirs and dl in game_skip:
                        continue
                    # At drive root, skip system top-level folders
                    if is_drive and depth == 0 and dl in _SKIP_DIRS:
                        continue
                    kept.append(d)
                dirnames[:] = kept

                for name in filenames:
                    if len(items) >= max_results:
                        return
                    suffix = Path(name).suffix.lower()
                    if exts is not None and suffix not in exts:
                        continue
                    full = current / name
                    full_s = str(full)
                    if not _matches_query(
                        name, full_s, query=query, tokens=tokens
                    ):
                        continue
                    # Need at least name match or extension filter
                    if not query and not tokens and exts is None:
                        continue
                    key = full_s.lower()
                    if key in seen_paths:
                        continue
                    try:
                        size = full.stat().st_size
                    except OSError:
                        size = 0
                    if min_size and size < min_size:
                        continue
                    seen_paths.add(key)
                    items.append(
                        {
                            "name": name,
                            "path": full_s,
                            "type": "file",
                            "ext": suffix,
                            "size": size,
                        }
                    )
        except OSError:
            return
