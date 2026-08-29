"""Portable app discovery for any Windows PC.

Resolution order (used by LaunchApp):
1. User map  (%LOCALAPPDATA%\\Bolt\\apps.json or project bolt-apps.json)
2. Absolute path / PATH
3. Registry App Paths (where `start chrome` finds apps)
4. Common install folders (env-based, not machine-specific)
5. Uninstall registry (DisplayName → InstallLocation / DisplayIcon)
6. Start Menu shortcuts (one-time index via WScript.Shell)

No hard dependency on a particular drive letter or custom install path.
Optional override file lets users pin apps on unusual installs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

# Session caches (built once per process)
_start_menu_cache: dict[str, str] | None = None
_user_map_cache: dict[str, str] | None = None


def user_config_paths() -> list[Path]:
    """Where Bolt looks for optional app overrides (first wins)."""
    paths: list[Path] = []
    # Project-local (portable USB / cloned repo): Bolt/bolt-apps.json
    try:
        # src/bolt/discover.py → parents[0]=bolt, [1]=src, [2]=Bolt root
        root = Path(__file__).resolve().parents[2]
        paths.append(root / "bolt-apps.json")
    except (IndexError, OSError):
        pass
    # Also cwd (if user runs from elsewhere with a local map)
    try:
        paths.append(Path.cwd() / "bolt-apps.json")
    except OSError:
        pass
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    paths.append(Path(local) / "Bolt" / "apps.json")
    # de-dupe preserve order
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p.resolve()) if p.exists() else str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def load_user_app_map(*, force: bool = False) -> dict[str, str]:
    """Load optional name → exe path overrides. Keys are lowercased."""
    global _user_map_cache
    if _user_map_cache is not None and not force:
        return _user_map_cache

    merged: dict[str, str] = {}
    for path in user_config_paths():
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                p = Path(os.path.expandvars(v.strip())).expanduser()
                if p.exists():
                    merged[k.strip().lower()] = str(p)
    _user_map_cache = merged
    return merged


def clear_discovery_caches() -> None:
    """Test helper / after editing apps.json."""
    global _start_menu_cache, _user_map_cache
    _start_menu_cache = None
    _user_map_cache = None


def resolve_user_map(app_key: str) -> Path | None:
    m = load_user_app_map()
    key = app_key.strip().lower()
    if key in m:
        return Path(m[key])
    # also try without spaces
    compact = key.replace(" ", "")
    for k, v in m.items():
        if k.replace(" ", "") == compact:
            return Path(v)
    return None


def registry_app_path(exe_name: str) -> Path | None:
    """HKLM/HKCU App Paths — standard Windows launch resolution."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None

    stem = Path(exe_name).name
    variants = [stem]
    if not stem.lower().endswith(".exe"):
        variants.append(f"{stem}.exe")
    variants.extend(
        {
            stem.upper(),
            stem.lower(),
            stem.capitalize(),
            f"{Path(stem).stem}.exe",
            f"{Path(stem).stem.upper()}.EXE",
            f"{Path(stem).stem.capitalize()}.exe",
        }
    )
    seen: set[str] = set()
    names: list[str] = []
    for v in variants:
        k = v.lower()
        if k not in seen:
            seen.add(k)
            names.append(v)

    for name in names:
        sub = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}"
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, sub) as key:
                    val, _ = winreg.QueryValueEx(key, None)
                    if val:
                        p = Path(str(val).strip().strip('"'))
                        if p.exists():
                            return p
            except OSError:
                continue
    return None


def uninstall_registry_find(query: str) -> Path | None:
    """Match DisplayName in Uninstall keys → InstallLocation or DisplayIcon exe."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None

    q = query.strip().lower()
    if not q:
        return None
    # Prefer longer / more specific queries; skip tiny tokens
    needles = {q, q.replace(" ", "")}
    if q.endswith(".exe"):
        needles.add(Path(q).stem.lower())

    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]

    best: Path | None = None
    best_score = 0

    for hive, base in roots:
        try:
            with winreg.OpenKey(hive, base) as root:
                i = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(root, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(root, sub_name) as sub:
                            display = _reg_str(sub, "DisplayName")
                            if not display:
                                continue
                            dl = display.lower()
                            score = _name_match_score(dl, needles)
                            if score <= 0:
                                continue
                            path = _path_from_uninstall_key(sub)
                            if path and path.exists() and score > best_score:
                                best = path
                                best_score = score
                    except OSError:
                        continue
        except OSError:
            continue

    return best


def _reg_str(key: Any, name: str) -> str | None:
    try:
        val, _ = __import__("winreg").QueryValueEx(key, name)
        return str(val) if val else None
    except OSError:
        return None


def _path_from_uninstall_key(key: Any) -> Path | None:
    # DisplayIcon often "C:\...\app.exe,0"
    icon = _reg_str(key, "DisplayIcon")
    if icon:
        cleaned = icon.strip().strip('"').split(",")[0].strip().strip('"')
        p = Path(cleaned)
        if p.suffix.lower() == ".exe" and p.exists():
            return p
    loc = _reg_str(key, "InstallLocation")
    if loc:
        folder = Path(loc.strip().strip('"'))
        if folder.is_dir():
            # common layout: one main .exe in root
            exes = list(folder.glob("*.exe"))
            # prefer non-uninstaller
            ranked = sorted(
                exes,
                key=lambda e: (
                    0 if "unins" not in e.name.lower() and "setup" not in e.name.lower() else 1,
                    len(e.name),
                ),
            )
            for e in ranked:
                if e.exists():
                    return e
    return None


def _name_match_score(display_lower: str, needles: set[str]) -> int:
    """Higher = better match. 0 = no match."""
    for n in needles:
        if not n or len(n) < 2:
            continue
        if display_lower == n:
            return 100
        if display_lower.startswith(n + " ") or display_lower.endswith(" " + n):
            return 80
        if n in display_lower:
            return 50 + min(len(n), 20)
    return 0


def known_install_candidates(app_key: str) -> list[Path]:
    """Common install locations using env vars (portable across drive letters)."""
    from bolt.paths import program_files_roots

    # Prefer env so tests and custom profiles work without shell cache
    local = Path(
        os.environ.get("LOCALAPPDATA")
        or (Path.home() / "AppData" / "Local")
    )
    pf, pf86 = program_files_roots()
    user = Path(os.environ.get("USERPROFILE") or Path.home())

    key = app_key.strip().lower()
    chrome = [
        pf / "Google" / "Chrome" / "Application" / "chrome.exe",
        pf86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        local / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    edge = [
        pf / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    opera = [
        local / "Programs" / "Opera" / "opera.exe",
        local / "Programs" / "Opera" / "launcher.exe",
        local / "Programs" / "Opera GX" / "opera.exe",
        local / "Programs" / "Opera GX" / "launcher.exe",
        pf / "Opera" / "opera.exe",
        pf / "Opera GX" / "opera.exe",
        pf86 / "Opera" / "opera.exe",
        pf86 / "Opera GX" / "opera.exe",
        user / "AppData" / "Local" / "Programs" / "Opera" / "opera.exe",
        user / "AppData" / "Local" / "Programs" / "Opera GX" / "opera.exe",
    ]
    code = [
        local / "Programs" / "Microsoft VS Code" / "Code.exe",
        pf / "Microsoft VS Code" / "Code.exe",
        pf86 / "Microsoft VS Code" / "Code.exe",
    ]
    office_roots = [
        pf / "Microsoft Office" / "root" / "Office16",
        pf / "Microsoft Office" / "Office16",
        pf86 / "Microsoft Office" / "root" / "Office16",
        pf86 / "Microsoft Office" / "Office15",
    ]
    word = [r / "WINWORD.EXE" for r in office_roots]
    excel = [r / "EXCEL.EXE" for r in office_roots]
    ppt = [r / "POWERPNT.EXE" for r in office_roots]
    outlook = [r / "OUTLOOK.EXE" for r in office_roots]

    table: dict[str, list[Path]] = {
        "chrome": chrome,
        "google chrome": chrome,
        "edge": edge,
        "microsoft edge": edge,
        "msedge": edge,
        "firefox": [
            pf / "Mozilla Firefox" / "firefox.exe",
            pf86 / "Mozilla Firefox" / "firefox.exe",
            local / "Mozilla Firefox" / "firefox.exe",
        ],
        "opera": opera,
        "operagx": opera,
        "opera gx": opera,
        "opera-gx": opera,
        "brave": [
            local / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            pf / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        ],
        "brave browser": [
            local / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            pf / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        ],
        "vivaldi": [
            local / "Vivaldi" / "Application" / "vivaldi.exe",
            pf / "Vivaldi" / "Application" / "vivaldi.exe",
        ],
        "spotify": [
            local / "Microsoft" / "WindowsApps" / "Spotify.exe",
            local / "Programs" / "Spotify" / "Spotify.exe",
        ],
        "discord": _discord_candidates(local),
        "steam": [
            pf / "Steam" / "steam.exe",
            pf86 / "Steam" / "steam.exe",
        ],
        "code": code,
        "vscode": code,
        "vs code": code,
        "visual studio code": code,
        "slack": [
            local / "slack" / "slack.exe",
            pf / "Slack" / "slack.exe",
        ],
        "word": word,
        "excel": excel,
        "powerpoint": ppt,
        "outlook": outlook,
        "teams": [
            local / "Microsoft" / "Teams" / "current" / "Teams.exe",
            local / "Microsoft" / "WindowsApps" / "ms-teams.exe",
            pf / "WindowsApps" / "ms-teams.exe",
        ],
        "microsoft teams": [
            local / "Microsoft" / "Teams" / "current" / "Teams.exe",
            local / "Microsoft" / "WindowsApps" / "ms-teams.exe",
        ],
    }
    return table.get(key, [])


def _discord_candidates(local: Path) -> list[Path]:
    """Discord uses versioned app-* folders; prefer Update.exe launcher."""
    out: list[Path] = [
        local / "Discord" / "Update.exe",
        local / "Discord" / "Discord.exe",
    ]
    root = local / "Discord"
    if root.is_dir():
        try:
            for child in sorted(root.glob("app-*"), reverse=True):
                exe = child / "Discord.exe"
                if exe.exists():
                    out.append(exe)
        except OSError:
            pass
    return out


def start_menu_roots() -> list[Path]:
    roots: list[Path] = []
    pd = os.environ.get("PROGRAMDATA")
    if pd:
        roots.append(Path(pd) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    else:
        roots.append(Path(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs"))
    appdata = os.environ.get("APPDATA")
    if appdata:
        roots.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return roots


def build_start_menu_index(*, force: bool = False) -> dict[str, str]:
    """
    Map lowercased shortcut name → target .exe path.
    Built once per process via a single PowerShell pass (works without pywin32).
    """
    global _start_menu_cache
    if _start_menu_cache is not None and not force:
        return _start_menu_cache

    index: dict[str, str] = {}
    if sys.platform != "win32":
        _start_menu_cache = index
        return index

    # Prefer pywin32 COM when available (faster, no process spawn)
    if _index_start_menu_com(index):
        _start_menu_cache = index
        return index

    _index_start_menu_powershell(index)
    _start_menu_cache = index
    return index


def _index_start_menu_com(index: dict[str, str]) -> bool:
    try:
        import win32com.client  # type: ignore[import-untyped]
    except ImportError:
        return False

    try:
        shell = win32com.client.Dispatch("WScript.Shell")
    except Exception:  # noqa: BLE001
        return False

    for root in start_menu_roots():
        if not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                try:
                    sc = shell.CreateShortCut(str(lnk))
                    target = str(sc.Targetpath or "").strip()
                    if not target:
                        continue
                    p = Path(target)
                    if p.suffix.lower() != ".exe" or not p.exists():
                        continue
                    stem = lnk.stem.lower()
                    index[stem] = str(p)
                    # also index by exe stem if not taken
                    ex = p.stem.lower()
                    index.setdefault(ex, str(p))
                except Exception:  # noqa: BLE001
                    continue
        except OSError:
            continue
    return True


def _index_start_menu_powershell(index: dict[str, str]) -> None:
    roots = [str(r) for r in start_menu_roots() if r.is_dir()]
    if not roots:
        return
    # Single PowerShell pass — portable, no pywin32 required
    roots_ps = ",".join(f"'{r.replace(chr(39), chr(39)+chr(39))}'" for r in roots)
    script = f"""
$sh = New-Object -ComObject WScript.Shell
$roots = @({roots_ps})
foreach ($root in $roots) {{
  if (-not (Test-Path -LiteralPath $root)) {{ continue }}
  Get-ChildItem -LiteralPath $root -Recurse -Filter *.lnk -ErrorAction SilentlyContinue | ForEach-Object {{
    try {{
      $t = $sh.CreateShortcut($_.FullName).TargetPath
      if ($t -and ($t -like '*.exe') -and (Test-Path -LiteralPath $t)) {{
        Write-Output ($_.BaseName + [char]9 + $t)
      }}
    }} catch {{}}
  }}
}}
"""
    try:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return

    for line in (completed.stdout or "").splitlines():
        if "\t" not in line:
            continue
        name, path = line.split("\t", 1)
        name = name.strip().lower()
        path = path.strip()
        if name and path and Path(path).exists():
            index[name] = path
            ex = Path(path).stem.lower()
            index.setdefault(ex, path)


def start_menu_find(app_key: str, exe_name: str = "") -> Path | None:
    """Find an app via Start Menu shortcut names."""
    index = build_start_menu_index()
    if not index:
        return None

    queries: list[str] = []
    for q in (app_key, Path(exe_name).stem if exe_name else ""):
        q = q.strip().lower()
        if q and q not in queries:
            queries.append(q)

    # exact
    for q in queries:
        if q in index:
            return Path(index[q])

    # normalized (spaces/dashes)
    def norm(s: str) -> str:
        return re.sub(r"[\s\-_]+", "", s.lower())

    qnorms = {norm(q) for q in queries if q}
    for name, path in index.items():
        if norm(name) in qnorms:
            return Path(path)

    # substring: query in shortcut name or reverse
    for q in queries:
        if len(q) < 3:
            continue
        for name, path in index.items():
            if q in name or name in q:
                return Path(path)
            # "opera gx" vs "opera gx browser"
            if all(part in name for part in q.split() if len(part) > 1):
                return Path(path)

    # exe stem in path
    if exe_name:
        stem = Path(exe_name).stem.lower()
        for name, path in index.items():
            if stem in Path(path).stem.lower() or stem in name:
                return Path(path)

    return None


def is_protocol_target(target: str) -> bool:
    """True for Windows app protocol URIs (portable; not drive letters).

    Examples: ms-clock:, ms-settings:, msnweather:, bingmaps:, mailto:
    """
    t = target.strip().lower()
    if t.startswith("microsoft."):
        return True
    # Known / Windows protocol schemes (not single-letter drive C:)
    if re.match(r"^ms-[a-z0-9][a-z0-9.+-]*:", t):
        return True
    if re.match(
        r"^(msnweather|bingmaps|outlookcal|outlookmail|mailto|shell):",
        t,
    ):
        return True
    return False


def resolve_executable(app_key: str, target: str) -> str | None:
    """
    Full portable resolution.
    Order: user map → abs path → PATH → App Paths → known folders →
           uninstall reg → Start Menu.
    """
    if is_protocol_target(target):
        return target

    # 1. User override
    um = resolve_user_map(app_key)
    if um:
        return str(um)

    tpath = Path(os.path.expandvars(target)).expanduser()
    if tpath.is_absolute() and tpath.exists():
        return str(tpath)

    # 2. PATH
    which = shutil.which(target)
    if which:
        return which
    which2 = shutil.which(Path(target).name)
    if which2:
        return which2

    # 3. Registry App Paths
    for try_name in (Path(target).name, app_key, f"{app_key}.exe", target):
        reg = registry_app_path(try_name)
        if reg:
            return str(reg)

    # 4. Common install dirs (env-based)
    for cand in known_install_candidates(app_key):
        if cand.exists():
            return str(cand)
    base = Path(target).name.lower().replace(".exe", "")
    for cand in known_install_candidates(base):
        if cand.exists():
            return str(cand)

    # 5. Uninstall registry (handles custom install dirs)
    for q in (app_key, Path(target).stem, target):
        found = uninstall_registry_find(q)
        if found:
            return str(found)
    # browser-friendly names
    for alias in _uninstall_aliases(app_key):
        found = uninstall_registry_find(alias)
        if found:
            return str(found)

    # 6. Start Menu (works for almost any installed desktop app)
    sm = start_menu_find(app_key, target)
    if sm:
        return str(sm)

    return None


def _uninstall_aliases(app_key: str) -> list[str]:
    key = app_key.strip().lower()
    table = {
        "chrome": ["Google Chrome", "Chrome"],
        "google chrome": ["Google Chrome"],
        "edge": ["Microsoft Edge"],
        "firefox": ["Mozilla Firefox", "Firefox"],
        "opera": ["Opera", "Opera GX", "Opera Stable"],
        "operagx": ["Opera GX", "Opera"],
        "opera gx": ["Opera GX"],
        "brave": ["Brave"],
        "code": ["Microsoft Visual Studio Code", "Visual Studio Code"],
        "vscode": ["Microsoft Visual Studio Code", "Visual Studio Code"],
        "spotify": ["Spotify"],
        "discord": ["Discord"],
        "steam": ["Steam"],
        "slack": ["Slack"],
        "word": ["Microsoft Office", "Word"],
        "excel": ["Microsoft Office", "Excel"],
    }
    return table.get(key, [app_key])


def discovery_status() -> dict[str, Any]:
    """Snapshot for `bolt doctor` — no side effects beyond caches."""
    um = load_user_app_map()
    sm = build_start_menu_index()
    return {
        "user_map_entries": len(um),
        "user_map_paths": [str(p) for p in user_config_paths()],
        "start_menu_shortcuts": len(sm),
        "platform": sys.platform,
    }
