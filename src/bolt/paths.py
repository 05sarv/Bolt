"""Portable Windows path helpers — shell known folders, env-based roots.

Works when users redirect Downloads/Documents to D:\\ or OneDrive.
"""

from __future__ import annotations

import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

# FOLDERID_* from knownfolders.h
_FOLDER_IDS: dict[str, str] = {
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
    "localappdata": "{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}",
    "roamingappdata": "{3EB685DB-65F9-4CF6-A03A-E3EF65729F3D}",
    "profile": "{5E6C858F-0E22-4760-9AFE-EA3317B67173}",
    "programdata": "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}",
    "programfiles": "{905E63B6-C1BF-494E-B29C-65B732D3D21A}",
    "programfilesx86": "{7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E}",
}


def shell_known_folder(folder_id: str) -> Path | None:
    """Resolve a Windows Known Folder GUID via SHGetKnownFolderPath."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return None

    try:
        guid = UUID(folder_id)
    except ValueError:
        return None

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", wintypes.BYTE * 8),
        ]

    # UUID.bytes is big-endian wire form; Data4 is last 8 bytes as signed c_byte
    raw = guid.bytes
    data4 = (wintypes.BYTE * 8)(*raw[8:])
    g = GUID(guid.fields[0], guid.fields[1], guid.fields[2], data4)

    try:
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
        path_ptr = ctypes.c_wchar_p()
        hr = shell32.SHGetKnownFolderPath(
            ctypes.byref(g), 0, None, ctypes.byref(path_ptr)
        )
        if hr != 0 or not path_ptr.value:
            return None
        try:
            return Path(path_ptr.value)
        finally:
            ole32.CoTaskMemFree(path_ptr)
    except Exception:  # noqa: BLE001
        return None


@lru_cache(maxsize=1)
def known_paths() -> dict[str, Path]:
    """
    Well-known user folders for any Windows PC.
    Prefers shell Known Folder API (honors redirects / OneDrive).
    Falls back to %USERPROFILE%\\Name and env vars.
    """
    home = Path.home()
    shell: dict[str, Path] = {}
    for name, fid in _FOLDER_IDS.items():
        p = shell_known_folder(fid)
        if p is not None:
            shell[name] = p

    def pick(shell_key: str, *fallbacks: Path) -> Path:
        if shell_key in shell:
            return shell[shell_key]
        for fb in fallbacks:
            if fb:
                return fb
        return fallbacks[-1] if fallbacks else home

    profile = pick("profile", home)
    downloads = pick("downloads", profile / "Downloads", home / "Downloads")
    documents = pick("documents", profile / "Documents", home / "Documents")
    desktop = pick("desktop", profile / "Desktop", home / "Desktop")
    pictures = pick("pictures", profile / "Pictures", home / "Pictures")
    music = pick("music", profile / "Music", home / "Music")
    videos = pick("videos", profile / "Videos", home / "Videos")
    appdata = pick(
        "roamingappdata",
        Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming"),
    )
    local = pick(
        "localappdata",
        Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local"),
    )

    return {
        "home": profile,
        "user": profile,
        "desktop": desktop,
        "downloads": downloads,
        "documents": documents,
        "docs": documents,
        "pictures": pictures,
        "photos": pictures,
        "music": music,
        "videos": videos,
        "temp": Path(os.environ.get("TEMP") or os.environ.get("TMP") or str(home / "AppData" / "Local" / "Temp")),
        "appdata": appdata,
        "localappdata": local,
    }


def clear_path_cache() -> None:
    known_paths.cache_clear()


def available_drives() -> list[Path]:
    """Existing drive roots on this PC (C:\\, D:\\, …). No hard-coded letters."""
    if sys.platform != "win32":
        home = Path.home()
        return [home] if home.exists() else []
    drives: list[Path] = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(f"{letter}:\\")
        try:
            if root.exists():
                drives.append(root)
        except OSError:
            continue
    return drives


def parse_drive_spec(raw: str) -> Path | None:
    """
    Parse 'D', 'D:', 'D:\\', 'd drive', 'drive d', 'the d disk' → Path('D:\\').
    Returns None if not a drive-only phrase.
    """
    s = (raw or "").strip().lower()
    s = re.sub(r"[!?.…,;:]+$", "", s).strip()
    s = re.sub(r"\s+", " ", s)
    if not s:
        return None
    # d: / d:\ / d:/
    m = re.match(r"^([a-z]):[/\\]?$", s)
    if m:
        return Path(f"{m.group(1).upper()}:\\")
    # d drive / the d drive / d disk
    m = re.match(r"^(?:the\s+)?([a-z])\s+(?:drive|disk)$", s)
    if m:
        return Path(f"{m.group(1).upper()}:\\")
    # drive d / disk d
    m = re.match(r"^(?:drive|disk)\s+([a-z])$", s)
    if m:
        return Path(f"{m.group(1).upper()}:\\")
    # bare letter only when clearly a drive (single letter)
    if re.match(r"^[a-z]$", s):
        p = Path(f"{s.upper()}:\\")
        try:
            if p.exists():
                return p
        except OSError:
            return p
        return p
    return None


def resolve_user_path(raw: str) -> Path | None:
    """
    Resolve known folder name, drive letter, or absolute/relative path.
    Portable: uses shell known folders + exists-check for drives/paths.
    """
    s = (raw or "").strip()
    if not s:
        return None
    # strip wrapping quotes
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        s = s[1:-1].strip()
    key = s.lower().rstrip("\\/")
    # known folders
    known = known_paths()
    if key in known:
        return known[key]
    # drive specs
    drive = parse_drive_spec(s)
    if drive is not None:
        return drive
    # absolute / home-relative
    p = Path(s).expanduser()
    try:
        if p.exists():
            return p
    except OSError:
        return None
    # Windows path that doesn't exist yet still useful for open errors
    if re.match(r"^[a-zA-Z]:[/\\]", s) or s.startswith("\\\\"):
        return p
    return None


def system_drive_root() -> Path | None:
    """Windows system drive (e.g. C:\\) from %SystemRoot%; portable."""
    if sys.platform != "win32":
        return None
    sysroot = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if sysroot:
        try:
            anchor = Path(sysroot).anchor  # e.g. 'C:\\' (str)
            if anchor:
                return Path(anchor)
        except Exception:  # noqa: BLE001
            pass
    p = Path("C:\\")
    try:
        return p if p.exists() else None
    except OSError:
        return None


def default_search_roots(
    root: str | Path | None = None,
    *,
    kind: str | None = None,
) -> list[Path]:
    """
    Roots for PC-wide file search.
    If root is set, only that path/drive.
    Else: user media folders + non-system drives + Users on system drive.
    Order depends on kind so movies hit Videos/D: before Downloads clutter.
    """
    if root is not None and str(root).strip():
        p = resolve_user_path(str(root))
        if p is not None:
            return [p]
        return []

    roots: list[Path] = []
    seen: set[str] = set()

    def add(p: Path | None) -> None:
        if p is None:
            return
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key in seen:
            return
        try:
            if p.exists() and p.is_dir():
                seen.add(key)
                roots.append(p)
        except OSError:
            return

    kp = known_paths()
    home = kp.get("home") or Path.home()
    k = (kind or "").lower()

    sys_drive = system_drive_root()
    sys_key = ""
    if sys_drive is not None:
        try:
            sys_key = str(sys_drive.resolve()).lower().rstrip("\\")
        except OSError:
            sys_key = str(sys_drive).lower().rstrip("\\")

    other_drives: list[Path] = []
    system_extras: list[Path] = []
    for d in available_drives():
        try:
            d_key = str(d.resolve()).lower().rstrip("\\")
        except OSError:
            d_key = str(d).lower().rstrip("\\")
        if sys_key and d_key == sys_key:
            system_extras.append(d / "Users")
            for top in ("Movies", "Videos", "Music", "Photos", "Pictures", "Media", "Games"):
                system_extras.append(d / top)
        else:
            other_drives.append(d)

    # Kind-aware order: data drives first for movies (D: libraries), then user folders
    media_kind = k in {
        "movies",
        "videos",
        "series",
        "shows",
        "tv",
        "photos",
        "images",
        "pictures",
        "music",
        "audio",
        "film",
        "films",
        "episodes",
    }

    if media_kind:
        for d in other_drives:
            add(d)

    if k in {
        "movies",
        "videos",
        "film",
        "films",
        "series",
        "shows",
        "tv",
        "episodes",
    }:
        primary = ("videos", "desktop", "documents", "downloads", "home", "music", "pictures")
    elif k in {"photos", "images", "pictures", "pics", "photo", "image"}:
        primary = ("pictures", "desktop", "downloads", "documents", "videos", "home", "music")
    elif k in {"music", "audio", "songs", "song"}:
        primary = ("music", "downloads", "desktop", "documents", "videos", "home", "pictures")
    elif k in {"documents", "docs", "pdf", "pdfs"}:
        primary = ("documents", "desktop", "downloads", "home", "pictures", "videos", "music")
    else:
        primary = (
            "downloads",
            "desktop",
            "documents",
            "pictures",
            "videos",
            "music",
            "home",
        )

    for name in primary:
        add(kp.get(name))

    for extra in (
        home / "OneDrive",
        home / "OneDrive" / "Pictures",
        home / "OneDrive" / "Videos",
        home / "OneDrive" / "Music",
        home / "OneDrive" / "Documents",
        home / "Videos",
        home / "Pictures",
        home / "Movies",
    ):
        add(extra)

    for p in system_extras:
        add(p)
    if not media_kind:
        for d in other_drives:
            add(d)

    return roots


def broad_search_roots(root: str | Path | None = None) -> list[Path]:
    """
    Wider PC scan when the fast search finds nothing.
    Still portable: all existing drive roots (walk skips Windows/system dirs).
    If root is set, only deepen that path (no surprise other drives).
    """
    if root is not None and str(root).strip():
        p = resolve_user_path(str(root))
        return [p] if p is not None else []

    roots: list[Path] = []
    seen: set[str] = set()

    def add(p: Path | None) -> None:
        if p is None:
            return
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key in seen:
            return
        try:
            if p.exists() and p.is_dir():
                seen.add(key)
                roots.append(p)
        except OSError:
            return

    # Every drive letter that exists — full tree (filters applied in walk)
    for d in available_drives():
        add(d)

    # Also ensure user profile is covered if somehow not under a drive walk
    add(Path.home())

    return roots


def program_files_roots() -> tuple[Path, Path]:
    """(%ProgramFiles%, %ProgramFiles(x86)%). Env vars win (tests + custom layouts)."""
    pf_env = os.environ.get("PROGRAMFILES")
    pf86_env = os.environ.get("PROGRAMFILES(X86)")
    if pf_env and pf86_env:
        return Path(pf_env), Path(pf86_env)
    pf = Path(pf_env or r"C:\Program Files")
    pf86 = Path(pf86_env or r"C:\Program Files (x86)")
    if sys.platform == "win32":
        if not pf_env:
            s_pf = shell_known_folder(_FOLDER_IDS["programfiles"])
            if s_pf:
                pf = s_pf
        if not pf86_env:
            s_x86 = shell_known_folder(_FOLDER_IDS["programfilesx86"])
            if s_x86:
                pf86 = s_x86
    return pf, pf86
