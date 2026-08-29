"""Spotify control — play in Spotify only. No browser, no iTunes, no external catalogs.

Transport: focus Spotify + shortcuts / media keys.
Play / search: spotify_cli search → play URI (UIA Play click only as fallback).
Library: list playlists via spotify_cli (folder list + library list).
Play from library: resolve name → URI → spotify_cli play (no numbered "play 1").
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, StateDelta, ToolResult, VerificationResult


def _tap_vk(vk: int, times: int = 1) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(times):
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


def _tap_combo(ctrl: bool, vk: int) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    VK_CONTROL = 0x11
    if ctrl:
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY if vk in (0x25, 0x27) else 0, 0)
    user32.keybd_event(
        vk, 0, (KEYEVENTF_EXTENDEDKEY if vk in (0x25, 0x27) else 0) | KEYEVENTF_KEYUP, 0
    )
    if ctrl:
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)


def _tap_space() -> None:
    import ctypes

    user32 = ctypes.windll.user32
    KEYEVENTF_KEYUP = 0x0002
    user32.keybd_event(0x20, 0, 0, 0)
    user32.keybd_event(0x20, 0, KEYEVENTF_KEYUP, 0)


def _window_title(hwnd: int) -> str:
    import ctypes

    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value or ""


def _process_exe_path(pid: int) -> str:
    if sys.platform != "win32" or not pid:
        return ""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    h = kernel32.OpenProcess(0x0410, False, pid)
    if not h:
        h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        if psapi.GetModuleFileNameExW(h, None, buf, 1024):
            return buf.value or ""
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value or ""
    except Exception:  # noqa: BLE001
        return ""
    finally:
        kernel32.CloseHandle(h)
    return ""


def _find_spotify_hwnd() -> int | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    candidates: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _enum(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = _process_exe_path(int(pid.value))
        if not exe or Path(exe).name.lower() != "spotify.exe":
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = max(0, int(rect.right) - int(rect.left))
        h = max(0, int(rect.bottom) - int(rect.top))
        if w * h < 200 * 200:
            return True
        candidates.append((w * h, int(hwnd)))
        return True

    user32.EnumWindows(_enum, 0)
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _focus_hwnd(hwnd: int) -> bool:
    import ctypes

    user32 = ctypes.windll.user32
    try:
        user32.ShowWindow(hwnd, 9)
        try:
            user32.AllowSetForegroundWindow(-1)
        except Exception:  # noqa: BLE001
            pass
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)
        return True
    except Exception:  # noqa: BLE001
        return False


def _ensure_spotify_running() -> tuple[bool, str]:
    if _find_spotify_hwnd():
        return True, "Spotify already open"
    try:
        if sys.platform == "win32":
            for base in (os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")):
                if not base:
                    continue
                exe = Path(base) / "Spotify" / "Spotify.exe"
                if exe.is_file():
                    subprocess.Popen(
                        [str(exe)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    break
            else:
                os.startfile("spotify:")  # type: ignore[attr-defined]
            for _ in range(30):
                time.sleep(0.25)
                if _find_spotify_hwnd():
                    return True, "Opened Spotify"
            return True, "Launched Spotify"
    except OSError as exc:
        return False, f"Couldn't open Spotify: {exc}"
    return False, "Spotify not found"


def _open_spotify_uri(uri: str) -> bool:
    try:
        if sys.platform == "win32":
            os.startfile(uri)  # type: ignore[attr-defined]
            return True
        subprocess.Popen(
            ["xdg-open", uri],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except OSError:
        try:
            subprocess.Popen(
                ["explorer.exe", uri],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            return False


def _send_spotify_action(action: str) -> tuple[bool, str]:
    action = action.lower().strip()
    if action == "prev":
        action = "previous"

    ok_launch, launch_msg = _ensure_spotify_running()
    if not ok_launch and action in {"shuffle", "repeat"}:
        return False, launch_msg

    hwnd = _find_spotify_hwnd()
    focused = bool(hwnd and _focus_hwnd(hwnd))

    try:
        if action in {"shuffle", "repeat"}:
            if not focused:
                _ensure_spotify_running()
                hwnd = _find_spotify_hwnd()
                focused = bool(hwnd and _focus_hwnd(hwnd))
            if not focused:
                return False, "Couldn't focus Spotify for shuffle/repeat."
            if action == "shuffle":
                _tap_combo(True, 0x53)
                return True, "Toggled Spotify shuffle"
            _tap_combo(True, 0x52)
            return True, "Toggled Spotify repeat"

        if action in {"play_pause", "play", "pause"}:
            if focused:
                _tap_space()
                return True, "Spotify play/pause"
            _tap_vk(0xB3)
            return True, "Sent media play/pause"

        if action == "next":
            if focused:
                _tap_combo(True, 0x27)
                return True, "Spotify next track"
            _tap_vk(0xB0)
            return True, "Sent media next"

        if action == "previous":
            if focused:
                _tap_combo(True, 0x25)
                return True, "Spotify previous track"
            _tap_vk(0xB1)
            return True, "Sent media previous"

        if action == "stop":
            _tap_vk(0xB2)
            return True, "Sent media stop"

        return False, f"Unknown action {action!r}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _clean_query(name: str) -> str:
    n = (name or "").strip()
    n = re.sub(r"^(?:by|from|artist)\s+", "", n, flags=re.I).strip()
    n = re.sub(
        r"\s+(?:artist|artists|band|singer|album|albums|playlist|playlists|"
        r"songs?|tracks?|music)$",
        "",
        n,
        flags=re.I,
    ).strip()
    n = re.sub(r"\s+(?:on|in)\s+spotify$", "", n, flags=re.I).strip()
    return n


def _title_core(title: str) -> str:
    t = (title or "").strip()
    t = re.sub(r"\s*[\(\[][^)\]]*[\)\]]\s*", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _build_search_query(
    query: str,
    *,
    kind: str = "track",
    query_is_artist: bool = False,
    latest: bool = False,
) -> str:
    """Build Spotify search text only — no external metadata sources."""
    q = _clean_query(query)
    if not q:
        return ""
    kind = (kind or "track").lower().strip()
    if latest and (query_is_artist or kind in {"track", "song", "songs", "tracks", "artist", ""}):
        return f"{q}"
    if query_is_artist and kind in {"album", "albums"}:
        return f"{q} album"
    if query_is_artist and kind in {"playlist", "playlists"}:
        return f"{q} playlist"
    return q


def _cli_type_for_kind(kind: str, *, query_is_artist: bool = False) -> str:
    k = (kind or "track").lower().strip()
    if query_is_artist and k in {"track", "song", "songs", "tracks", ""}:
        return "track"
    if k in {"song", "songs", "tracks", "track", ""}:
        return "track"
    if k in {"album", "albums"}:
        return "album"
    if k in {"artist", "artists"}:
        return "artist"
    if k in {"playlist", "playlists"}:
        return "playlist"
    return "track"


def _cli_search(
    query: str,
    *,
    type_: str = "track",
    limit: int = 8,
) -> tuple[bool, dict[str, Any] | None, str]:
    """spotify_cli search → JSON. Prefer this over UIA for play."""
    q = (query or "").strip()
    if not q:
        return False, None, "empty query"
    args = ["search", q, "--limit", str(max(1, min(limit, 20)))]
    t = (type_ or "").strip().lower()
    if t in {"track", "album", "artist", "playlist", "show", "episode"}:
        args.extend(["--type", t])
    return _cli_json(args, timeout=35.0)


def _flatten_search_hits(
    data: dict[str, Any],
    *,
    prefer: str = "track",
) -> list[dict[str, Any]]:
    """Normalize search JSON into a flat list of {uri,name,type,artists,score_hint}."""
    order = {
        "track": ["tracks", "artists", "albums", "playlists"],
        "album": ["albums", "tracks", "artists", "playlists"],
        "artist": ["artists", "tracks", "albums", "playlists"],
        "playlist": ["playlists", "tracks", "albums", "artists"],
    }.get(prefer, ["tracks", "albums", "artists", "playlists"])

    hits: list[dict[str, Any]] = []
    for key in order:
        rows = data.get(key) or []
        if not isinstance(rows, list):
            continue
        typ = key.rstrip("s") if key != "playlists" else "playlist"
        if key == "tracks":
            typ = "track"
        elif key == "albums":
            typ = "album"
        elif key == "artists":
            typ = "artist"
        for row in rows:
            if not isinstance(row, dict):
                continue
            uri = str(row.get("uri") or "").strip()
            name = str(row.get("name") or "").strip()
            if not uri or not name:
                continue
            artists = row.get("artists") or []
            if isinstance(artists, list):
                artist_s = ", ".join(str(a) for a in artists if a)
            else:
                artist_s = str(artists or "")
            author = str(row.get("author") or "")
            hits.append(
                {
                    "uri": uri,
                    "name": name,
                    "type": typ,
                    "artists": artist_s or author,
                    "raw": row,
                }
            )
    return hits


def _score_hit(query: str, hit: dict[str, Any]) -> int:
    q = _norm_name(query)
    name = _norm_name(str(hit.get("name") or ""))
    artists = _norm_name(str(hit.get("artists") or ""))
    blob = f"{name} {artists}".strip()
    score = 0
    if name == q:
        score += 200
    elif name.startswith(q) or q.startswith(name):
        score += 120
    elif q in name or name in q:
        score += 80
    q_toks = {t for t in q.split() if len(t) > 1}
    n_toks = set(name.split())
    score += 15 * len(q_toks & n_toks)
    if artists and any(t in artists for t in q_toks if len(t) > 2):
        score += 25
    if hit.get("type") == "track":
        score += 5
    return score


def _pick_search_hit(
    data: dict[str, Any],
    query: str,
    *,
    prefer: str = "track",
) -> dict[str, Any] | None:
    hits = _flatten_search_hits(data, prefer=prefer)
    if not hits:
        return None
    ranked = sorted(hits, key=lambda h: -_score_hit(query, h))
    best = ranked[0]
    if _score_hit(query, best) <= 0 and prefer == "track":
        # Still take first catalog hit — Spotify ranking is usually fine
        return hits[0]
    return best


def _play_via_cli_search(
    query: str,
    *,
    kind: str = "track",
    query_is_artist: bool = False,
    latest: bool = False,
) -> ToolResult | None:
    """Search catalog with spotify_cli and play the best URI. None if CLI unusable."""
    search_q = _build_search_query(
        query, kind=kind, query_is_artist=query_is_artist, latest=latest
    )
    if not search_q:
        return None
    prefer = _cli_type_for_kind(kind, query_is_artist=query_is_artist)
    # For "play songs by X" / artist, searching artist then playing artist URI
    # starts their catalog; for tracks by artist, search tracks with artist name.
    ok, data, err = _cli_search(search_q, type_=prefer, limit=10)
    if not ok or not isinstance(data, dict):
        # Retry without type filter (broader results)
        ok, data, err = _cli_search(search_q, type_="", limit=10)
        if not ok or not isinstance(data, dict):
            return None if "not found" in (err or "").lower() else ToolResult(
                success=False,
                error=err or "Spotify search failed",
            )

    hit = _pick_search_hit(data, search_q, prefer=prefer)
    # Artist intent: prefer artist URI when available
    if query_is_artist and prefer in {"track", "artist"} and isinstance(data, dict):
        artists = data.get("artists") or []
        if isinstance(artists, list) and artists:
            a0 = artists[0]
            if isinstance(a0, dict) and a0.get("uri"):
                # Playing artist context is better for "play by artist"
                if prefer == "artist" or kind in {"artist", "artists"}:
                    hit = {
                        "uri": a0["uri"],
                        "name": a0.get("name") or query,
                        "type": "artist",
                        "artists": a0.get("name") or "",
                    }
    if not hit or not hit.get("uri"):
        return ToolResult(
            success=False,
            error=f"No Spotify results for {search_q!r}",
        )

    label = str(hit.get("name") or search_q)
    artists = str(hit.get("artists") or "")
    if artists and hit.get("type") == "track":
        label = f"{label} — {artists}"
    result = _play_uri(str(hit["uri"]), label=label)
    if result.success and isinstance(result.data, dict):
        result.data["search_q"] = search_q
        result.data["via"] = "spotify-cli-search-play"
        result.data["hit_type"] = hit.get("type")
    return result


def _uia_play_from_search(
    search_query: str,
    *,
    title_hint: str | None = None,
    artist_hint: str | None = None,
) -> tuple[bool, str]:
    """Fallback: open Spotify search UI and Invoke a Play control."""
    search_query = (search_query or "").strip()
    if not search_query or sys.platform != "win32":
        return False, "no query or not Windows"

    _ensure_spotify_running()
    time.sleep(0.35)
    uri = "spotify:search:" + urllib.parse.quote(search_query)
    if not _open_spotify_uri(uri):
        try:
            subprocess.Popen(
                ["explorer.exe", uri],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return False, "could not open Spotify search"

    # Wait for results to paint (Spotify UI is slow)
    time.sleep(3.2)
    hwnd = _find_spotify_hwnd()
    if hwnd:
        _focus_hwnd(hwnd)
        time.sleep(0.25)

    title = _title_core(title_hint or search_query)
    title_words = [w for w in re.split(r"\s+", title.lower()) if len(w) > 1][:6]
    artist_words = [
        w
        for w in re.split(r"\s+", (artist_hint or "").lower())
        if len(w) > 1
    ][:4]

    env = os.environ.copy()
    env["BOLT_SP_TITLE"] = title
    env["BOLT_SP_WORDS"] = " ".join(title_words)
    env["BOLT_SP_ARTIST"] = " ".join(artist_words)

    # Broader matching: "Play …", bare "Play", HelpText, AutomationId patterns
    ps = r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$ErrorActionPreference = 'Continue'
function Get-SpotifyRoot {
  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $cls = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ClassNameProperty, 'Chrome_WidgetWin_1')
  $best = $null; $bestArea = 0
  foreach ($a in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cls)) {
    try {
      $p = Get-Process -Id $a.Current.ProcessId -ErrorAction Stop
      if ($p.ProcessName -ne 'Spotify') { continue }
      $r = $a.Current.BoundingRectangle
      $area = [math]::Max(0, $r.Width) * [math]::Max(0, $r.Height)
      if ($area -gt $bestArea) { $bestArea = $area; $best = $a }
    } catch {}
  }
  return $best
}
function Try-Invoke($el) {
  try {
    $p = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
    if ($p) { $p.Invoke(); return $true }
  } catch {}
  try {
    $p = $el.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
    if ($p) { $p.Toggle(); return $true }
  } catch {}
  return $false
}
$title = $env:BOLT_SP_TITLE
$words = @(($env:BOLT_SP_WORDS -split '\s+') | Where-Object { $_ })
$artistWords = @(($env:BOLT_SP_ARTIST -split '\s+') | Where-Object { $_ })
$spotify = Get-SpotifyRoot
if (-not $spotify) { Write-Output 'FAIL:no-window'; exit 2 }
$btnCond = New-Object System.Windows.Automation.PropertyCondition(
  [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
  [System.Windows.Automation.ControlType]::Button)
$btns = $spotify.FindAll([System.Windows.Automation.TreeScope]::Descendants, $btnCond)
$candidates = @()
foreach ($b in $btns) {
  try {
    $n = [string]$b.Current.Name
    $ht = ''
    try { $ht = [string]$b.Current.HelpText } catch {}
    $aid = ''
    try { $aid = [string]$b.Current.AutomationId } catch {}
    $blob = ($n + ' ' + $ht + ' ' + $aid).Trim()
    if (-not $blob) { continue }
    $nl = $blob.ToLowerInvariant()
    $isPlay = ($n -match '(?i)^play(\s|$)') -or ($n -eq 'Play') -or ($nl -match '\bplay\b' -and $nl -notmatch 'playlist|display|player')
    if (-not $isPlay) { continue }
    if ($nl -match 'more options|folder|queue|context') { continue }
    $candidates += [pscustomobject]@{ El = $b; Name = $n; Blob = $blob }
  } catch {}
}
function Score-Btn([string]$blob) {
  $nl = $blob.ToLowerInvariant()
  $score = 0
  if ($title) {
    $tl = $title.ToLowerInvariant()
    if ($nl.StartsWith(('play ' + $tl + ' by '))) { return 1000 }
    if ($nl.Contains($tl)) { $score += 100 }
  }
  foreach ($w in $words) {
    if ($w.Length -gt 2 -and $nl.Contains($w.ToLowerInvariant())) { $score += 10 }
  }
  foreach ($w in $artistWords) {
    if ($w.Length -gt 2 -and $nl.Contains($w.ToLowerInvariant())) { $score += 15 }
  }
  if ($nl -match ' by ') { $score += 8 }
  if ($nl -match ' album') { $score -= 15 }
  if ($nl -match 'playlist|radio|mix') { $score -= 25 }
  # Bare "Play" in main area is better than nothing
  if ($nl -eq 'play' -or $nl.Trim() -eq 'play') { $score += 3 }
  return $score
}
$best = $null; $bestScore = -1; $bestName = ''
foreach ($c in $candidates) {
  $s = Score-Btn $c.Blob
  if ($s -gt $bestScore) { $bestScore = $s; $best = $c.El; $bestName = $c.Name }
}
if (-not $best) {
  Write-Output "FAIL:no-play-btn score=$bestScore count=$($candidates.Count)"
  exit 3
}
# Accept bare Play if it's the only option; otherwise need some score
if ($bestScore -lt 3 -and $candidates.Count -gt 3) {
  Write-Output "FAIL:no-play-btn score=$bestScore count=$($candidates.Count)"
  exit 3
}
if (Try-Invoke $best) {
  Write-Output "OK:$bestName"
  exit 0
}
Write-Output "FAIL:invoke"
exit 4
"""
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                ps,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        out = (proc.stdout or "").strip().splitlines()
        line = out[-1] if out else ""
        if line.startswith("OK:"):
            return True, line[3:]
        err = line or (proc.stderr or "").strip() or f"exit {proc.returncode}"
        return False, err
    except subprocess.TimeoutExpired:
        return False, "uia timeout"
    except OSError as exc:
        return False, str(exc)


def _spotify_cli_path() -> Path | None:
    if sys.platform != "win32":
        return None
    for base in (os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")):
        if not base:
            continue
        p = Path(base) / "Spotify" / "spotify_cli.exe"
        if p.is_file():
            return p
    return None


def _cli_json(args: list[str], *, timeout: float = 45.0) -> tuple[bool, Any, str]:
    """Run spotify_cli with --format json. Returns (ok, parsed_or_None, err)."""
    cli = _spotify_cli_path()
    if not cli:
        return False, None, "spotify_cli.exe not found (is Spotify desktop installed?)"
    try:
        proc = subprocess.run(
            [str(cli), *args, "--format", "json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return False, None, "spotify_cli timed out"
    except OSError as exc:
        return False, None, str(exc)
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    data: Any = None
    if out:
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            # Some commands print plain text; still ok if exit 0
            if proc.returncode == 0:
                return True, {"raw": out}, ""
            return False, None, err or f"bad json from spotify_cli: {out[:200]}"
    if proc.returncode != 0:
        return False, data, err or f"spotify_cli exit {proc.returncode}"
    # Exit 0 with empty body is still success (e.g. `play` on some builds)
    return True, data if data is not None else {}, ""


def _norm_name(s: str) -> str:
    t = (s or "").strip().lower()
    t = re.sub(r"\s+", " ", t)
    return t


def _fetch_library_items() -> tuple[bool, list[dict[str, Any]], str]:
    """Full library tree: playlists (+ folders) via spotify_cli folder list --recursive."""
    _ensure_spotify_running()
    # Spotify CLI needs a logged-in desktop session
    ok_st, st, err_st = _cli_json(["status"], timeout=15.0)
    if ok_st and isinstance(st, dict) and st.get("logged_in") is False:
        return False, [], "Spotify is not logged in"
    if not ok_st and "not found" in err_st.lower():
        return False, [], err_st

    ok, data, err = _cli_json(
        ["folder", "list", "--recursive"], timeout=60.0
    )
    if not ok or not isinstance(data, dict):
        return False, [], err or "Couldn't read Spotify library"

    raw_items = data.get("items") or []
    if not isinstance(raw_items, list):
        return False, [], "Unexpected library response"

    # Map folder uri → name for parent labels
    folder_names: dict[str, str] = {}
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        if str(it.get("type") or "").lower() == "folder" and it.get("uri"):
            folder_names[str(it["uri"])] = str(it.get("name") or "Folder")

    items: list[dict[str, Any]] = []
    # Synthetic Liked Songs (always available)
    items.append(
        {
            "name": "Liked Songs",
            "type": "playlist",
            "uri": "spotify:collection:tracks",
            "folder": None,
            "depth": 0,
        }
    )

    seen_uri: set[str] = {"spotify:collection:tracks"}
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        uri = str(it.get("uri") or "").strip()
        typ = str(it.get("type") or "").lower().strip()
        if not name or not uri or uri in seen_uri:
            continue
        if typ not in {"playlist", "folder"}:
            continue
        seen_uri.add(uri)
        parent = str(it.get("parent_uri") or "").strip() or None
        folder = folder_names.get(parent) if parent else None
        items.append(
            {
                "name": name,
                "type": typ,
                "uri": uri,
                "folder": folder,
                "depth": int(it.get("depth") or 0),
            }
        )

    return True, items, ""


def _format_library_message(
    items: list[dict[str, Any]],
    *,
    list_type: str = "all",
) -> tuple[str, list[dict[str, Any]]]:
    """Build user-facing list (names only — no index numbers, no 'play 1')."""
    list_type = (list_type or "all").lower().strip()
    if list_type in {"playlist", "playlists"}:
        show = [i for i in items if i.get("type") == "playlist"]
    elif list_type in {"folder", "folders"}:
        show = [i for i in items if i.get("type") == "folder"]
    else:
        show = list(items)

    playlists = [i for i in show if i.get("type") == "playlist"]
    folders = [i for i in show if i.get("type") == "folder"]

    lines: list[str] = [
        f"Your Spotify library: {len(playlists)} playlist(s)"
        + (f", {len(folders)} folder(s)" if folders else "")
        + "."
    ]
    ordered = playlists + folders
    for it in ordered:
        typ = it.get("type") or "?"
        name = it.get("name") or "?"
        folder = it.get("folder")
        if typ == "folder":
            lines.append(f"  • [folder] {name}")
        elif folder:
            lines.append(f"  • {name}  (in {folder})")
        else:
            lines.append(f"  • {name}")
    if not ordered:
        lines.append("  (empty)")
    else:
        lines.append(
            'To play one: say "play <name> from my library" (by name, not number).'
        )
    return "\n".join(lines), ordered


def _clear_selection_delta() -> StateDelta:
    """Clear numbered-selection state so library list never enables 'play 1'."""
    return StateDelta(
        conversation={
            "last_list": [],
            "last_list_kind": None,
            "awaiting_selection": False,
        }
    )


def _list_library(*, list_type: str = "all") -> ToolResult:
    ok, items, err = _fetch_library_items()
    if not ok:
        if "not found" in (err or "").lower():
            _ensure_spotify_running()
            try:
                if sys.platform == "win32":
                    os.startfile("spotify:collection:tracks")  # type: ignore[attr-defined]
                    return ToolResult(
                        success=True,
                        data={
                            "message": (
                                "Couldn't list library via Spotify CLI "
                                f"({err}). Opened Liked Songs instead."
                            ),
                            "kind": "library",
                        },
                        state_delta=_clear_selection_delta(),
                        confidence=0.5,
                    )
            except OSError as exc:
                return ToolResult(success=False, error=str(exc))
        return ToolResult(success=False, error=err or "Couldn't list library")

    msg, ordered = _format_library_message(items, list_type=list_type)
    list_items = [
        {
            "name": it["name"],
            "type": it.get("type"),
            "uri": it.get("uri"),
            "folder": it.get("folder"),
        }
        for it in ordered
    ]
    return ToolResult(
        success=True,
        data={
            "message": msg,
            "kind": "spotify_library",
            "items": list_items,
            "total_playlists": sum(1 for i in items if i.get("type") == "playlist"),
            "total_folders": sum(1 for i in items if i.get("type") == "folder"),
        },
        # Explicitly clear last_list so user is never prompted to "play 1"
        state_delta=_clear_selection_delta(),
        confidence=0.95,
    )


def _open_liked_songs() -> ToolResult:
    _ensure_spotify_running()
    try:
        if sys.platform == "win32":
            os.startfile("spotify:collection:tracks")  # type: ignore[attr-defined]
            return ToolResult(
                success=True,
                data={
                    "message": "Opened Spotify Liked Songs",
                    "url": "spotify:collection:tracks",
                    "kind": "liked",
                },
                confidence=0.85,
            )
    except OSError as exc:
        return ToolResult(success=False, error=str(exc))
    return ToolResult(success=False, error="Couldn't open Liked Songs")


def _match_library(
    query: str,
    items: list[dict[str, Any]],
    *,
    prefer_type: str | None = "playlist",
) -> list[dict[str, Any]]:
    """Rank library items matching query (exact → startswith → contains)."""
    q = _norm_name(query)
    if not q:
        return []
    pool = items
    if prefer_type:
        typed = [i for i in items if i.get("type") == prefer_type]
        if typed:
            pool = typed

    exact = [i for i in pool if _norm_name(str(i.get("name") or "")) == q]
    if exact:
        return exact
    starts = [
        i
        for i in pool
        if _norm_name(str(i.get("name") or "")).startswith(q)
    ]
    if starts:
        return starts
    contains = [
        i for i in pool if q in _norm_name(str(i.get("name") or ""))
    ]
    if contains:
        return contains
    # Token overlap
    q_tokens = {t for t in q.split() if len(t) > 1}
    if not q_tokens:
        return []
    scored: list[tuple[int, dict[str, Any]]] = []
    for i in pool:
        name_t = set(_norm_name(str(i.get("name") or "")).split())
        hit = len(q_tokens & name_t)
        if hit:
            scored.append((hit, i))
    scored.sort(key=lambda x: (-x[0], _norm_name(str(x[1].get("name") or ""))))
    return [i for _, i in scored]


def _play_uri(uri: str, *, label: str | None = None) -> ToolResult:
    uri = (uri or "").strip()
    if not uri.startswith("spotify:"):
        return ToolResult(success=False, error=f"Invalid Spotify URI: {uri!r}")
    _ensure_spotify_running()
    time.sleep(0.2)
    ok, data, err = _cli_json(["play", uri], timeout=30.0)
    if not ok:
        # Fallback: open URI in Spotify desktop
        if _open_spotify_uri(uri):
            return ToolResult(
                success=True,
                data={
                    "message": (
                        f"Opened {label or uri} in Spotify "
                        f"(CLI play failed: {err}). Press Play if needed."
                    ),
                    "uri": uri,
                    "played": False,
                    "via": "spotify-uri",
                },
                confidence=0.55,
            )
        return ToolResult(success=False, error=err or "Couldn't play URI")

    now = ""
    if isinstance(data, dict):
        cp = data.get("currently_playing") or data
        if isinstance(cp, dict):
            now = str(cp.get("description") or "")
            ctx = str(cp.get("context_description") or "")
            if ctx and not now:
                now = ctx
    # Confirm via now-playing when play body was empty
    if not now:
        ok_np, np, _ = _cli_json(["now-playing"], timeout=10.0)
        if ok_np and isinstance(np, dict):
            cp = np.get("currently_playing") or np
            if isinstance(cp, dict):
                now = str(cp.get("description") or "")
                ctx = str(cp.get("context_description") or "")
                if ctx and label:
                    now = f"{now} ({ctx})" if now else ctx
                elif ctx and not now:
                    now = ctx
    name = label or uri
    # Avoid "Name — Name" when now-playing mirrors the label
    if now and _norm_name(now) != _norm_name(name) and _norm_name(name) not in _norm_name(now):
        msg = f"Playing: {name} — {now}"
    elif now:
        msg = f"Playing: {now}"
    else:
        msg = f"Playing: {name}"
    return ToolResult(
        success=True,
        data={
            "message": msg,
            "uri": uri,
            "name": name,
            "played": True,
            "via": "spotify-cli-play",
            "now_playing": now or None,
        },
        confidence=0.95,
    )


def _play_from_library(
    query: str,
    *,
    kind: str = "playlist",
    require_library: bool = True,
) -> ToolResult | None:
    """Play a library item by name (playlist first). No numbered picks."""
    query = (query or "").strip()
    if not query:
        return ToolResult(success=False, error="Need a playlist name")

    if query.startswith("spotify:"):
        return _play_uri(query, label=query)

    ok, items, err = _fetch_library_items()
    if not ok:
        if require_library:
            return ToolResult(
                success=False,
                error=err or "Couldn't read library to find that playlist",
            )
        return None

    prefer = "playlist" if kind in {"playlist", "playlists", "track", "song", ""} else kind
    matches = _match_library(query, items, prefer_type=prefer)
    if not matches:
        matches = _match_library(query, items, prefer_type=None)

    if not matches:
        # Last resort for "from my library": search catalog tracks and keep
        # only URIs that library contains (liked / saved).
        if require_library:
            lib_track = _play_library_track_via_search(query)
            if lib_track is not None:
                return lib_track
            return ToolResult(
                success=False,
                error=(
                    f"No library item matching {query!r}. "
                    'Say "list my spotify library" then play by name.'
                ),
                state_delta=_clear_selection_delta(),
            )
        return None

    playable = [m for m in matches if m.get("type") == "playlist"]
    if not playable:
        folder = matches[0]
        fname = folder.get("name")
        children = [
            i
            for i in items
            if i.get("type") == "playlist" and i.get("folder") == fname
        ]
        if children:
            msg, ordered = _format_library_message(children, list_type="playlist")
            msg = f"'{fname}' is a folder. Playlists inside:\n" + "\n".join(
                msg.split("\n")[1:]
            )
            return ToolResult(
                success=True,
                data={
                    "message": msg,
                    "kind": "spotify_library",
                    "items": [
                        {
                            "name": it["name"],
                            "type": it.get("type"),
                            "uri": it.get("uri"),
                            "folder": it.get("folder"),
                        }
                        for it in ordered
                    ],
                    "played": False,
                },
                state_delta=_clear_selection_delta(),
                confidence=0.85,
            )
        return ToolResult(
            success=False,
            error=(
                f"'{fname}' is a folder, not a playlist. "
                'List library and play a playlist by name.'
            ),
            state_delta=_clear_selection_delta(),
        )

    if len(playable) > 1 and _norm_name(str(playable[0].get("name"))) != _norm_name(
        query
    ):
        exact = [
            p
            for p in playable
            if _norm_name(str(p.get("name") or "")) == _norm_name(query)
        ]
        if len(exact) == 1:
            playable = exact
        elif len(exact) > 1:
            playable = exact
        else:
            lines = [f"Multiple playlists match {query!r}:"]
            list_items = []
            for p in playable[:15]:
                folder = p.get("folder")
                label = p.get("name")
                if folder:
                    lines.append(f"  • {label}  (in {folder})")
                else:
                    lines.append(f"  • {label}")
                list_items.append(
                    {
                        "name": p["name"],
                        "type": "playlist",
                        "uri": p.get("uri"),
                        "folder": folder,
                    }
                )
            lines.append(
                'Say the full name: play <name> from my library'
            )
            return ToolResult(
                success=True,
                data={
                    "message": "\n".join(lines),
                    "kind": "spotify_library",
                    "items": list_items,
                    "played": False,
                    "ambiguous": True,
                },
                state_delta=_clear_selection_delta(),
                confidence=0.8,
            )

    pick = playable[0]
    return _play_uri(str(pick["uri"]), label=str(pick.get("name") or query))


def _play_library_track_via_search(query: str) -> ToolResult | None:
    """Search tracks, keep ones in the user's library, play the best match."""
    q = (query or "").strip()
    if not q:
        return None
    ok, data, _err = _cli_search(q, type_="track", limit=10)
    if not ok or not isinstance(data, dict):
        return None
    hits = _flatten_search_hits(data, prefer="track")
    uris = [str(h["uri"]) for h in hits if h.get("uri")]
    if not uris:
        return None
    # library contains <uri...>
    ok_c, contains, _ = _cli_json(
        ["library", "contains", *uris[:10]], timeout=25.0
    )
    in_lib: set[str] = set()
    if ok_c and isinstance(contains, dict):
        cmap = contains.get("contains") or contains
        if isinstance(cmap, dict):
            for u, flag in cmap.items():
                if flag:
                    in_lib.add(str(u))
    if not in_lib:
        return None
    for h in sorted(hits, key=lambda x: -_score_hit(q, x)):
        if str(h.get("uri")) in in_lib:
            label = str(h.get("name") or q)
            artists = str(h.get("artists") or "")
            if artists:
                label = f"{label} — {artists}"
            return _play_uri(str(h["uri"]), label=label)
    return None


def _play_in_spotify(
    query: str,
    *,
    kind: str = "track",
    play: bool = True,
    query_is_artist: bool = False,
    latest: bool = False,
    from_library: bool = False,
    uri: str | None = None,
) -> ToolResult:
    # Direct URI (from library match)
    if uri and str(uri).startswith("spotify:"):
        return _play_uri(str(uri), label=query or None)

    kind_l = (kind or "track").lower().strip()
    # Library path: playlists / "from my library"
    if from_library or kind_l in {"playlist", "playlists"}:
        lib = _play_from_library(
            query,
            kind="playlist",
            require_library=bool(from_library),
        )
        if lib is not None:
            return lib

    query = _clean_query(query) if (query_is_artist or latest) else (query or "").strip()
    if not query:
        return ToolResult(success=False, error="Need a song or artist name")

    # Exact unique playlist name even for bare "play X"
    if play and not query_is_artist and not latest and kind_l in {"track", "song", ""}:
        ok, items, _err = _fetch_library_items()
        if ok:
            exact = [
                i
                for i in items
                if i.get("type") == "playlist"
                and _norm_name(str(i.get("name") or "")) == _norm_name(query)
            ]
            if len(exact) == 1:
                return _play_uri(str(exact[0]["uri"]), label=str(exact[0]["name"]))

    search_q = _build_search_query(
        query, kind=kind, query_is_artist=query_is_artist or latest, latest=latest
    )
    artist_hint = query if (query_is_artist or latest) else None

    if not play:
        _ensure_spotify_running()
        search_uri = "spotify:search:" + urllib.parse.quote(search_q)
        ok = _open_spotify_uri(search_uri)
        return ToolResult(
            success=ok,
            data={
                "message": f"Spotify search: {search_q!r}",
                "query": query,
                "search_q": search_q,
                "played": False,
                "via": "spotify-search",
            },
            error=None if ok else "Couldn't open Spotify search",
            confidence=0.8 if ok else 0.0,
        )

    # Primary: CLI search → play URI (reliable; no Play button hunting)
    cli_result = _play_via_cli_search(
        query,
        kind=kind,
        query_is_artist=query_is_artist or latest,
        latest=latest,
    )
    if cli_result is not None and cli_result.success:
        return cli_result

    # Fallback: UIA click Play in search UI
    uia_ok, uia_detail = _uia_play_from_search(
        search_q,
        title_hint=search_q if not (query_is_artist or latest) else None,
        artist_hint=artist_hint,
    )
    if uia_ok:
        msg = f"Playing in Spotify: {uia_detail}"
        if latest:
            msg = f"Playing (Spotify search for {query!r}): {uia_detail}"
        return ToolResult(
            success=True,
            data={
                "message": msg,
                "query": query,
                "search_q": search_q,
                "played": True,
                "via": "uia-play",
                "uia_button": uia_detail,
                "latest": latest,
            },
            confidence=0.85,
        )

    cli_err = ""
    if cli_result is not None and not cli_result.success:
        cli_err = cli_result.error or ""
    detail = uia_detail
    if cli_err:
        detail = f"cli: {cli_err}; uia: {uia_detail}"
    return ToolResult(
        success=True,
        data={
            "message": (
                f"Opened Spotify search for {search_q!r}. "
                f"Couldn't auto-play ({detail}). Click Play in Spotify."
            ),
            "query": query,
            "search_q": search_q,
            "played": False,
            "via": "spotify-search",
            "uia_error": uia_detail,
            "latest": latest,
        },
        confidence=0.5,
    )


class SpotifyControlTool(Tool):
    """Play in Spotify only. No browser, no iTunes, no external catalog APIs."""

    name = "spotify_control"
    provider_id = "spotify"
    capabilities = [Capability.CONTROL_SPOTIFY]

    def can_execute(self, params: dict[str, Any]) -> bool:
        action = str(params.get("action") or "").lower().strip()
        if action in {
            "play_pause",
            "play",
            "pause",
            "next",
            "previous",
            "prev",
            "stop",
            "shuffle",
            "repeat",
            "library",
            "liked",
            "collection",
            "my_library",
            "list_library",
            "list_playlists",
            "playlists",
        }:
            return True
        if action in {"search", "play_item", "play_query", "play_playlist"}:
            return bool(
                params.get("query")
                or params.get("name")
                or params.get("q")
                or params.get("uri")
            )
        return bool(params.get("query") or params.get("name") or params.get("uri"))

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return (
            "Need a Spotify action. Examples: list my playlists, "
            "play Grounding Music playlist, spotify pause, play songs by c418"
        )

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(success=False, error="Spotify control is Windows-focused")

        action = str(params.get("action") or "play_pause").lower().strip()
        query = str(
            params.get("query") or params.get("name") or params.get("q") or ""
        ).strip()
        uri = str(params.get("uri") or "").strip() or None
        kind = str(params.get("kind") or params.get("type") or "track").lower()
        list_type = str(
            params.get("list_type") or params.get("filter") or "all"
        ).lower()
        from_library = bool(
            params.get("from_library")
            or params.get("library")
            or params.get("in_library")
        )
        query_is_artist = bool(
            params.get("query_is_artist")
            or params.get("by_artist")
            or params.get("artist")
        )
        latest = bool(
            params.get("latest")
            or params.get("newest")
            or params.get("most_recent")
        )
        play = params.get("play")
        if play is None:
            play = action in {"play_item", "play_query", "play", "play_playlist"}
        play = bool(play)

        if action in {"liked", "liked_songs", "collection"}:
            return _open_liked_songs()

        if action in {
            "library",
            "my_library",
            "list_library",
            "list_playlists",
            "playlists",
        }:
            # "liked songs" phrases use liked action; bare library lists contents
            if list_type in {"liked", "tracks", "songs"}:
                return _open_liked_songs()
            return _list_library(list_type=list_type)

        if action == "play_playlist" or (
            from_library and query and action in {"play_item", "play_query", "play", "search"}
        ):
            if uri:
                return _play_uri(uri, label=query or None)
            return _play_from_library(
                query, kind="playlist", require_library=True
            ) or ToolResult(success=False, error="Couldn't play from library")

        if action in {"search", "play_item", "play_query"} or (query and action == "play") or uri:
            if uri and not query:
                return _play_uri(uri)
            if not query and not uri:
                if action == "play":
                    ok, msg = _send_spotify_action("play_pause")
                    return ToolResult(
                        success=ok,
                        data={"message": msg, "action": "play_pause"} if ok else None,
                        error=None if ok else msg,
                        confidence=0.75 if ok else 0.0,
                    )
                return ToolResult(success=False, error="Need a name/query")
            return _play_in_spotify(
                query,
                kind=kind,
                play=play or action in {"play_item", "play_query", "play", "play_playlist"},
                query_is_artist=query_is_artist or latest,
                latest=latest,
                from_library=from_library or kind in {"playlist", "playlists"},
                uri=uri,
            )

        if action in {
            "play_pause",
            "play",
            "pause",
            "next",
            "previous",
            "prev",
            "stop",
            "shuffle",
            "repeat",
        }:
            ok, msg = _send_spotify_action(action)
            return ToolResult(
                success=ok,
                data={"message": msg, "action": action} if ok else None,
                error=None if ok else msg,
                confidence=0.8 if ok else 0.0,
            )

        if query or uri:
            return _play_in_spotify(
                query,
                kind=kind,
                play=play,
                query_is_artist=query_is_artist or latest,
                latest=latest,
                from_library=from_library,
                uri=uri,
            )

        return ToolResult(success=False, error=self.cannot_execute_reason(params))

    def verify(
        self, params: dict[str, Any], result: ToolResult
    ) -> VerificationResult:
        if not result.success:
            return VerificationResult(ok=False, message=result.error)
        return VerificationResult(
            ok=True,
            confidence=result.confidence,
            signals=["spotify"],
            unknown=True,
        )
