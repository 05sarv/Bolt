"""Browser control via Chrome DevTools Protocol (CDP).

Works with Chrome / Edge / Opera / Brave when remote debugging is available.
If nothing is listening, Bolt launches the user's Chromium browser with
``--remote-debugging-port=9222`` and ``--profile-directory=Profile 1``
(skips the multi-profile picker) on the **real** profile.

Chrome 136+ refuses CDP on the default User Data path, so shared launches use
a directory junction under ``%%LOCALAPPDATA%%\\Bolt\\browser-profiles\\`` that
still points at the stock profile (cookies / extensions / logins intact).

Opt-in empty isolated profile: ``BOLT_CDP_USE_BOLT_PROFILE=1`` →
``%%LOCALAPPDATA%%\\Bolt\\browser-cdp``.

No extra pip deps — HTTP + minimal WebSocket over stdlib sockets.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolRequirements, ToolResult, VerificationResult

# ---------------------------------------------------------------------------
# Config (portable — env overrides, no hard-coded user paths)
# ---------------------------------------------------------------------------


def _cdp_host() -> str:
    return (os.environ.get("BOLT_CDP_HOST") or "127.0.0.1").strip()


def _cdp_port() -> int:
    try:
        return int(os.environ.get("BOLT_CDP_PORT") or "9222")
    except ValueError:
        return 9222


def _cdp_base() -> str:
    return f"http://{_cdp_host()}:{_cdp_port()}"


def _use_bolt_profile() -> bool:
    """Opt-in isolated profile. Default is the user's normal browser profile (A1)."""
    v = (os.environ.get("BOLT_CDP_USE_BOLT_PROFILE") or "").strip().lower()
    return v in {"1", "true", "yes", "on"}


def _bolt_browser_profile() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(
        Path.home() / "AppData" / "Local"
    )
    return Path(local) / "Bolt" / "browser-cdp"


def _normalize_profile_name(raw: str) -> str:
    """Map env / Local State profile names to Chromium --profile-directory values."""
    text = (raw or "").strip()
    if not text:
        return "Profile 1"
    low = text.lower().replace("_", " ").strip()
    if low in {"default", "0", "person 1", "person1"}:
        return "Default"
    # bare number → "Profile N"
    if re.fullmatch(r"\d+", low):
        return f"Profile {low}"
    # "profile 1" / "profile1" / "Profile 1"
    m = re.fullmatch(r"profile\s*(\d+)", low)
    if m:
        return f"Profile {m.group(1)}"
    return text


def _last_used_profile(user_data: Path) -> str | None:
    """Read Chromium Local State last_used profile if that folder still exists."""
    state_path = user_data / "Local State"
    if not state_path.is_file():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    last = (data.get("profile") or {}).get("last_used")
    if not isinstance(last, str) or not last.strip():
        return None
    name = _normalize_profile_name(last)
    if (user_data / name).is_dir():
        return name
    # Some Local State values already match the folder name exactly
    if (user_data / last).is_dir():
        return last
    return None


def profile_directory(exe: Path | None = None) -> str:
    """Chromium multi-profile folder name for --profile-directory.

    Override with ``BOLT_CDP_PROFILE``:
      - ``Profile 1`` / ``1`` / ``profile1`` → Profile 1
      - ``Default`` / ``0`` → Default
      - any other string is passed through as-is (e.g. ``Profile 10``)

    When unset, pick the browser's **last used** profile from Local State
    (Opera GX is often ``Default``; multi-profile Chrome is often ``Profile 1``).
    Fallback: ``Profile 1`` if present, else ``Default``, else ``Profile 1``.
    """
    raw = (os.environ.get("BOLT_CDP_PROFILE") or "").strip()
    if raw:
        return _normalize_profile_name(raw)

    target = exe
    if target is None:
        try:
            cands = _chromium_candidates()
            target = cands[0] if cands else None
        except Exception:  # noqa: BLE001
            target = None

    if target is not None:
        ud = _default_user_data_dir(target)
        if ud is not None and ud.is_dir():
            last = _last_used_profile(ud)
            if last:
                return last
            if (ud / "Profile 1").is_dir():
                return "Profile 1"
            if (ud / "Default").is_dir():
                return "Default"

    return "Profile 1"


# Discover order for shippable install: env preference → Opera → Chrome → Edge → Brave
_BROWSER_DISCOVER_KEYS: list[tuple[str, str]] = [
    # (preference key / env value, resolve_executable app_key)
    ("opera", "opera"),
    ("operagx", "opera"),
    ("opera gx", "opera"),
    ("chrome", "chrome"),
    ("google chrome", "chrome"),
    ("edge", "edge"),
    ("msedge", "edge"),
    ("brave", "brave"),
]


# Session override: "open chrome" / successful CDP on Chrome should stick for this run.
_session_cdp_browser: str | None = None


def set_session_cdp_browser(name: str | None) -> None:
    """Remember which Chromium product the user wants for CDP this session.

    Called from LaunchApp (open chrome/edge/opera) so ControlBrowser does not keep
    hammering a different default (e.g. Opera GX) that is already open without debug.
    """
    global _session_cdp_browser
    raw = (name or "").strip().lower()
    if not raw:
        _session_cdp_browser = None
        return
    if raw in {"operagx", "opera-gx", "opera gx", "gx", "opera"}:
        _session_cdp_browser = "opera"
    elif raw in {"chrome", "google chrome", "google-chrome"}:
        _session_cdp_browser = "chrome"
    elif raw in {"edge", "msedge", "microsoft edge"}:
        _session_cdp_browser = "edge"
    elif raw in {"brave", "brave browser"}:
        _session_cdp_browser = "brave"
    else:
        _session_cdp_browser = raw


def _preferred_browser_keys() -> list[str]:
    """Ordered preference keys (lower). Env BOLT_CDP_BROWSER wins, then session, then default."""
    env = (os.environ.get("BOLT_CDP_BROWSER") or "").strip().lower()
    keys: list[str] = []

    def _expand(pref: str) -> None:
        if not pref or pref in keys:
            return
        keys.append(pref)
        if pref in {"operagx", "opera-gx", "opera gx", "gx"}:
            for a in ("opera", "operagx"):
                if a not in keys:
                    keys.append(a)
        elif pref in {"edge", "msedge", "microsoft edge"}:
            for a in ("edge", "msedge"):
                if a not in keys:
                    keys.append(a)
        elif pref in {"chrome", "google chrome", "google-chrome"}:
            for a in ("chrome", "google chrome"):
                if a not in keys:
                    keys.append(a)
        elif pref in {"opera"}:
            for a in ("opera", "operagx"):
                if a not in keys:
                    keys.append(a)
        elif pref in {"brave", "brave browser"}:
            if "brave" not in keys:
                keys.append("brave")

    if env:
        _expand(env)
    if _session_cdp_browser:
        _expand(_session_cdp_browser)
    # Default shippable order: Opera/GX first, then Chrome, Edge, Brave.
    # Missing browsers are skipped by discovery — still works on Chrome-only PCs.
    for k in (
        "opera",
        "operagx",
        "chrome",
        "edge",
        "brave",
    ):
        if k not in keys:
            keys.append(k)
    return keys


def _known_browser_paths() -> list[Path]:
    """Portable known install locations (env-based, no hard-coded user dirs)."""
    local = Path(os.environ.get("LOCALAPPDATA") or "")
    pf = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
    pf86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
    return [
        # Chrome
        pf / "Google" / "Chrome" / "Application" / "chrome.exe",
        pf86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        local / "Google" / "Chrome" / "Application" / "chrome.exe",
        # Edge
        pf / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        # Opera / Opera GX
        pf / "Opera" / "opera.exe",
        pf86 / "Opera" / "opera.exe",
        local / "Programs" / "Opera" / "opera.exe",
        local / "Programs" / "Opera GX" / "opera.exe",
        pf / "Opera GX" / "opera.exe",
        # Brave
        pf / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        pf86 / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        local / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
    ]


def _chromium_candidates() -> list[Path]:
    """Auto-find Chromium browsers for CDP (Chrome / Edge / Opera / Brave).

    Order: BOLT_CDP_BROWSER_PATH → BOLT_CDP_BROWSER preference → apps.json /
    discover → common install folders. Firefox is not supported (no CDP).
    """
    found: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path | str | None) -> None:
        if not p:
            return
        path = Path(p)
        try:
            if not path.is_file():
                return
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
            if not path.is_file():
                return
        if key in seen:
            return
        seen.add(key)
        found.append(path)

    # 1. Explicit path (shippable override)
    env_path = (os.environ.get("BOLT_CDP_BROWSER_PATH") or "").strip()
    if env_path:
        _add(Path(os.path.expandvars(env_path)).expanduser())

    # 2. Portable discovery (apps.json, PATH, App Paths, known dirs, Start Menu)
    try:
        from bolt.discover import resolve_executable

        for key in _preferred_browser_keys():
            # Map preference → exe name for resolve
            target = {
                "chrome": "chrome.exe",
                "google chrome": "chrome.exe",
                "edge": "msedge.exe",
                "msedge": "msedge.exe",
                "opera": "opera.exe",
                "operagx": "opera.exe",
                "opera gx": "opera.exe",
                "brave": "brave.exe",
            }.get(key, f"{key}.exe" if not key.endswith(".exe") else key)
            resolved = resolve_executable(key.split()[0], target)
            if resolved and not str(resolved).startswith("ms-"):
                _add(resolved)
    except Exception:  # noqa: BLE001
        pass

    # 3. Known folders (covers Opera GX under LocalAppData\\Programs)
    # Respect preference order when sorting known paths
    pref = _preferred_browser_keys()
    known = [p for p in _known_browser_paths() if p.is_file()]

    def _rank(p: Path) -> int:
        name = p.name.lower()
        for i, k in enumerate(pref):
            if k in ("chrome", "google chrome") and name == "chrome.exe":
                return i
            if k in ("edge", "msedge") and name == "msedge.exe":
                return i
            if k in ("opera", "operagx", "opera gx") and name == "opera.exe":
                return i
            if k == "brave" and name == "brave.exe":
                return i
        return 100

    for p in sorted(known, key=_rank):
        _add(p)

    return found


def _browser_label(exe: Path) -> str:
    n = exe.name.lower()
    parent = str(exe.parent).lower()
    if "opera gx" in parent or "operagx" in parent:
        return "Opera GX"
    if n == "chrome.exe":
        return "Chrome"
    if n == "msedge.exe":
        return "Edge"
    if n == "opera.exe":
        return "Opera"
    if n == "brave.exe":
        return "Brave"
    return exe.stem


def _default_user_data_dir(exe: Path) -> Path | None:
    """Real Chromium profile root for this browser (cookies, extensions, logins)."""
    local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    roaming = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    n = exe.name.lower()
    parent = str(exe.parent).lower()
    if n == "chrome.exe":
        return local / "Google" / "Chrome" / "User Data"
    if n == "msedge.exe":
        return local / "Microsoft" / "Edge" / "User Data"
    if n == "brave.exe":
        return local / "BraveSoftware" / "Brave-Browser" / "User Data"
    if n == "opera.exe":
        if "opera gx" in parent or "operagx" in parent:
            return roaming / "Opera Software" / "Opera GX Stable"
        return roaming / "Opera Software" / "Opera Stable"
    return None


def _browser_profile_key(exe: Path) -> str:
    """Stable folder name under Bolt for the profile junction."""
    n = exe.name.lower()
    parent = str(exe.parent).lower()
    if n == "chrome.exe":
        return "chrome"
    if n == "msedge.exe":
        return "edge"
    if n == "brave.exe":
        return "brave"
    if n == "opera.exe":
        if "opera gx" in parent or "operagx" in parent:
            return "opera-gx"
        return "opera"
    return re.sub(r"[^a-z0-9]+", "-", exe.stem.lower()).strip("-") or "browser"


def _ensure_user_data_link(real: Path, *, browser_key: str) -> Path:
    """Directory junction/symlink to *real* profile under a non-default path.

    Chrome 136+ refuses remote debugging on the **default** User Data path
    (even when passed via ``--user-data-dir``)::

        DevTools remote debugging requires a non-default data directory.

    A junction at ``%LOCALAPPDATA%\\Bolt\\browser-profiles\\<browser>`` still
    reads/writes the same files (Profile 1, cookies, extensions) so control
    works on the user's real profile — not an empty Bolt window.
    """
    local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    link_root = local / "Bolt" / "browser-profiles"
    link_root.mkdir(parents=True, exist_ok=True)
    link = link_root / browser_key
    real_res = real.resolve() if real.exists() else real

    def _points_at_real(path: Path) -> bool:
        try:
            return path.resolve() == real_res
        except OSError:
            return False

    if link.exists() or link.is_symlink():
        if _points_at_real(link):
            return link
        # Stale / wrong target — remove junction only (never delete real profile data)
        try:
            if link.is_symlink():
                link.unlink()
            else:
                # Windows junction looks like a dir; rmdir removes the link, not target
                link.rmdir()
        except OSError:
            # Fall back to a unique link name rather than clobbering data
            link = link_root / f"{browser_key}-{abs(hash(str(real_res))) % 10_000_000}"
            if (link.exists() or link.is_symlink()) and _points_at_real(link):
                return link

    if not real.exists():
        # First-run / missing profile — create real root so Chrome can init
        real.mkdir(parents=True, exist_ok=True)

    if sys.platform == "win32":
        # Junction does not require admin; symlink often does.
        if link.exists() or link.is_symlink():
            # Still present after failed cleanup — use alternate name
            link = link_root / f"{browser_key}-{abs(hash(str(real_res))) % 10_000_000}"
            if (link.exists() or link.is_symlink()) and _points_at_real(link):
                return link
        r = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(real)],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode != 0 or not (link.exists() or link.is_symlink()):
            err = (r.stderr or r.stdout or "").strip() or f"exit {r.returncode}"
            raise OSError(f"Couldn't create profile junction {link} → {real}: {err}")
        return link

    # POSIX: symlink
    try:
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(real, target_is_directory=True)
    except OSError as exc:
        raise OSError(f"Couldn't create profile symlink {link} → {real}: {exc}") from exc
    return link


def _resolved_user_data_dir(exe: Path) -> Path | None:
    """Path for ``--user-data-dir``: custom override, or junction to real profile."""
    custom = (os.environ.get("BOLT_CDP_USER_DATA") or "").strip()
    if custom:
        return Path(os.path.expandvars(custom)).expanduser()
    real = _default_user_data_dir(exe)
    if real is None:
        return None
    # Opt out of junction (only if you know CDP works on default path)
    raw = (os.environ.get("BOLT_CDP_DIRECT_USER_DATA") or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return real
    return _ensure_user_data_link(real, browser_key=_browser_profile_key(exe))


# ---------------------------------------------------------------------------
# HTTP helpers for /json endpoints
# ---------------------------------------------------------------------------


def _http_get_json(url: str, *, timeout: float = 3.0) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    if not body.strip():
        return None
    return json.loads(body)


def _http_get_text(url: str, *, timeout: float = 3.0) -> str:
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def cdp_available(*, timeout: float = 1.5) -> bool:
    try:
        data = _http_get_json(f"{_cdp_base()}/json/version", timeout=timeout)
        return isinstance(data, dict) and bool(
            data.get("webSocketDebuggerUrl") or data.get("Browser")
        )
    except Exception:  # noqa: BLE001
        return False


def list_targets() -> list[dict[str, Any]]:
    try:
        data = _http_get_json(f"{_cdp_base()}/json/list", timeout=2.5)
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(data, list):
        return []
    return [t for t in data if isinstance(t, dict)]


def list_page_targets() -> list[dict[str, Any]]:
    pages = [
        t
        for t in list_targets()
        if str(t.get("type") or "") == "page" and t.get("webSocketDebuggerUrl")
    ]
    # Prefer normal tabs over chrome:// / about: / extension pages.
    # Do NOT hard-prefer YouTube — that made every "click on X" hit a YT tab.
    # YouTube-specific actions pass prefer_url_substr="youtube.com" instead.
    def _rank(t: dict[str, Any]) -> tuple[int, str]:
        url = str(t.get("url") or "")
        score = 0
        if url.startswith("http"):
            score -= 10
        if url.startswith(("chrome://", "edge://", "opera://", "brave://", "about:")):
            score += 5
        if "devtools://" in url or url.startswith("chrome-extension://"):
            score += 20
        return (score, str(t.get("title") or ""))

    pages.sort(key=_rank)
    return pages


# ---------------------------------------------------------------------------
# Minimal WebSocket client (client → server frames only; enough for CDP)
# ---------------------------------------------------------------------------


class _WsClient:
    def __init__(self, ws_url: str, *, timeout: float = 10.0) -> None:
        self._url = ws_url
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._next_id = 1
        self._pending: dict[int, dict[str, Any]] = {}
        self._closed = False

    def connect(self) -> None:
        parsed = urllib.parse.urlparse(self._url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        sock = socket.create_connection((host, port), timeout=self._timeout)
        sock.settimeout(self._timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        sock.sendall(req.encode("ascii"))
        # Read HTTP response headers
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP WebSocket handshake failed (empty)")
            data += chunk
            if len(data) > 65536:
                raise ConnectionError("CDP WebSocket handshake too large")
        header, rest = data.split(b"\r\n\r\n", 1)
        status_line = header.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        if "101" not in status_line:
            raise ConnectionError(f"CDP WebSocket upgrade failed: {status_line}")
        expected = base64.b64encode(
            hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
            ).digest()
        ).decode("ascii")
        # Accept header check (best-effort)
        if expected.encode("ascii") not in header and b"Sec-WebSocket-Accept" in header:
            # some proxies rewrite; still try
            pass
        self._sock = sock
        if rest:
            self._buf.extend(rest)

    def close(self) -> None:
        self._closed = True
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        if self._sock is None:
            raise ConnectionError("WebSocket not connected")
        mask_key = os.urandom(4)
        plen = len(payload)
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        if plen < 126:
            header.append(0x80 | plen)
        elif plen < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", plen))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", plen))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(header + masked)

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("CDP WebSocket closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _recv_frame(self) -> tuple[int, bytes]:
        b0 = self._recv_exact(1)[0]
        b1 = self._recv_exact(1)[0]
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        plen = b1 & 0x7F
        if plen == 126:
            plen = struct.unpack("!H", self._recv_exact(2))[0]
        elif plen == 127:
            plen = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if masked else b""
        payload = self._recv_exact(plen)
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 0x8:  # close
            self._closed = True
            raise ConnectionError("CDP WebSocket closed by peer")
        if opcode == 0x9:  # ping → pong
            self._send_frame(payload, opcode=0xA)
            return self._recv_frame()
        if opcode == 0xA:  # pong
            return self._recv_frame()
        return opcode, payload

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            msg_id = self._next_id
            self._next_id += 1
            payload = {"id": msg_id, "method": method}
            if params is not None:
                payload["params"] = params
            self._send_frame(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            deadline = time.time() + (timeout if timeout is not None else self._timeout)
            while time.time() < deadline:
                remaining = max(0.1, deadline - time.time())
                if self._sock is not None:
                    self._sock.settimeout(remaining)
                try:
                    opcode, data = self._recv_frame()
                except socket.timeout as exc:
                    raise TimeoutError(f"CDP timeout waiting for {method}") from exc
                if opcode != 0x1:
                    continue
                try:
                    msg = json.loads(data.decode("utf-8"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("id") == msg_id:
                    if "error" in msg:
                        err = msg["error"]
                        if isinstance(err, dict):
                            raise RuntimeError(
                                f"CDP {method}: {err.get('message') or err}"
                            )
                        raise RuntimeError(f"CDP {method}: {err}")
                    result = msg.get("result")
                    return result if isinstance(result, dict) else {"value": result}
            raise TimeoutError(f"CDP timeout waiting for {method}")


# ---------------------------------------------------------------------------
# Session helpers
# ---------------------------------------------------------------------------


def _browser_process_running(exe: Path) -> bool:
    """True if a process with this exe name is running (Windows tasklist)."""
    if sys.platform != "win32":
        return False
    name = exe.name
    try:
        r = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (r.stdout or "").lower()
        return name.lower() in out
    except Exception:  # noqa: BLE001
        return False


def _cdp_already_open_message(
    label: str,
    exe: Path,
    port: int,
    *,
    also_blocked: list[str] | None = None,
    tried_others: bool = False,
) -> str:
    prof = profile_directory(exe)
    extra = ""
    if also_blocked:
        names = ", ".join(also_blocked)
        extra = f" Also already open without debugging: {names}."
    hint = ""
    if tried_others:
        hint = (
            " No other Chromium browser was free to launch with control. "
            "Close one of them (or say open chrome / open edge when that app is fully quit), "
            "then try again."
        )
    else:
        hint = (
            f" Close all {label} windows completely, then try again "
            f"(Bolt will reopen {label} with --remote-debugging-port={port} "
            f"and --profile-directory={prof} on your real profile)."
        )
    return (
        f"{label} is already open without remote debugging, so Bolt can't control it."
        f"{extra}{hint} "
        f'Or start it yourself: "{exe}" --remote-debugging-port={port} '
        f"--profile-directory={prof}"
    )


def _exe_pref_key(exe: Path) -> str:
    n = exe.name.lower()
    parent = str(exe.parent).lower()
    if "opera gx" in parent or "operagx" in parent or n == "opera.exe":
        return "opera"
    if n == "chrome.exe":
        return "chrome"
    if n == "msedge.exe":
        return "edge"
    if n == "brave.exe":
        return "brave"
    return exe.stem.lower()


def _try_free_browser_siblings(
    exes: list[Path],
    *,
    start_url: str | None = None,
    skip: Path | None = None,
) -> tuple[bool, str] | None:
    """If preferred is stuck open without CDP, launch another product that is free.

    Does not open empty isolated profiles. Does not re-try a browser that already
    failed mid-launch (caller handles that separately).
    """
    skip_key = str(skip.resolve()).lower() if skip else ""
    blocked_labels: list[str] = []
    for exe in exes:
        try:
            key = str(exe.resolve()).lower()
        except OSError:
            key = str(exe).lower()
        if skip and key == skip_key:
            continue
        st, m = _try_launch_shared(exe, start_url=start_url, deadline_s=10.0)
        if st == "ok":
            set_session_cdp_browser(_exe_pref_key(exe))
            return True, m
        if st == "blocked":
            blocked_labels.append(_browser_label(exe))
            continue
        # launched_no_cdp / error on sibling — keep looking; don't dual-spawn
        if st == "launched_no_cdp":
            return False, (
                f"Started {_browser_label(exe)} but remote debugging did not come up. "
                f"Close all {_browser_label(exe)} windows and try again."
            )
    if blocked_labels:
        return False, ""  # signal caller to build multi-blocked message
    return None


def _uses_shared_user_data() -> bool:
    """True when launching into the stock browser profile (cannot dual-instance).

    Isolated Bolt profile and a custom ``BOLT_CDP_USER_DATA`` path can run
    beside a normal Chrome window; the default User Data root cannot.
    """
    if _use_bolt_profile():
        return False
    if (os.environ.get("BOLT_CDP_USER_DATA") or "").strip():
        return False
    return True


def _allow_isolated_fallback() -> bool:
    """Open empty Bolt profile window when main Chrome can't take the debug port.

    **Default off** — that empty window is what users see as "new window without
    profile". Opt in with ``BOLT_CDP_ALLOW_ISOLATED=1`` if you want play/scroll
    while main Chrome is already open. ``BOLT_CDP_NO_ISOLATED_FALLBACK=1``
    still forces off (legacy).
    """
    off = (os.environ.get("BOLT_CDP_NO_ISOLATED_FALLBACK") or "").strip().lower()
    if off in {"1", "true", "yes", "on"}:
        return False
    on = (os.environ.get("BOLT_CDP_ALLOW_ISOLATED") or "").strip().lower()
    return on in {"1", "true", "yes", "on"}


def _allow_other_browser_fallback() -> bool:
    """Opt-in: if Chrome fails, try Edge/Opera. Default off — users want their Chrome."""
    v = (os.environ.get("BOLT_CDP_ALLOW_BROWSER_FALLBACK") or "").strip().lower()
    return v in {"1", "true", "yes", "on"}


def _poll_cdp_ready(*, deadline_s: float = 12.0, interval_s: float = 0.2) -> bool:
    """Wait until CDP answers. Check immediately, then poll (Chrome cold start can be slow)."""
    end = time.time() + max(0.5, deadline_s)
    while True:
        if cdp_available(timeout=0.25):
            return True
        if time.time() >= end:
            return False
        time.sleep(interval_s)


def _popen_browser(args: list[str], label: str) -> tuple[bool, str]:
    try:
        subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, ""
    except OSError as exc:
        return False, f"Couldn't launch {label}: {exc}"


def _launch_args_shared(exe: Path, *, start_url: str | None = None) -> list[str]:
    """Real browser profile (last-used / Profile 1) + remote debugging.

    Passes ``--user-data-dir`` via a junction to the stock profile root (Chrome
    136+ blocks CDP on the default path itself). Same profile data on disk.
    """
    port = _cdp_port()
    host = _cdp_host()
    ud = _resolved_user_data_dir(exe)
    args = [
        str(exe),
        f"--remote-debugging-port={port}",
        f"--remote-debugging-address={host}",
        # Required for CDP WebSocket clients on Chrome 111+
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if ud is not None:
        # Only create if override path; stock Chrome User Data must already exist
        custom = (os.environ.get("BOLT_CDP_USER_DATA") or "").strip()
        if custom:
            ud.mkdir(parents=True, exist_ok=True)
        args.append(f"--user-data-dir={ud}")
    args.append(f"--profile-directory={profile_directory(exe)}")
    if start_url:
        args.append(start_url)
    return args


def _launch_args_isolated(exe: Path, *, start_url: str = "about:blank") -> tuple[list[str], Path]:
    """Separate user-data-dir so CDP works even when main Chrome is already open."""
    port = _cdp_port()
    host = _cdp_host()
    profile = _bolt_browser_profile()
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        str(exe),
        f"--remote-debugging-port={port}",
        f"--remote-debugging-address={host}",
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
        f"--user-data-dir={profile}",
        start_url or "about:blank",
    ]
    return args, profile


def _try_launch_shared(
    exe: Path,
    *,
    start_url: str | None = None,
    deadline_s: float = 12.0,
) -> tuple[str, str]:
    """Try shared Profile 1 launch.

    Returns (status, message) where status is:
      ok | blocked | launched_no_cdp | error
    """
    label = _browser_label(exe)
    port = _cdp_port()
    prof = profile_directory(exe)
    # Stock User Data cannot dual-instance. Custom BOLT_CDP_USER_DATA can.
    custom = (os.environ.get("BOLT_CDP_USER_DATA") or "").strip()
    if _browser_process_running(exe) and not custom:
        return "blocked", label
    try:
        args = _launch_args_shared(exe, start_url=start_url)
    except OSError as exc:
        return "error", f"Couldn't use BOLT_CDP_USER_DATA: {exc}"
    ok, err = _popen_browser(args, label)
    if not ok:
        return "error", err
    if _poll_cdp_ready(deadline_s=deadline_s):
        return "ok", f"Launched {label} ({prof}, debug port {port})"
    # Chromium often needs a little extra after first paint
    if _browser_process_running(exe) and _poll_cdp_ready(deadline_s=5.0):
        return "ok", f"Launched {label} ({prof}, debug port {port})"
    if _browser_process_running(exe):
        return "launched_no_cdp", label
    return "error", f"{label} exited before remote debugging was ready"


def _try_launch_isolated(
    exe: Path,
    *,
    start_url: str | None = None,
    note: str = "",
    deadline_s: float = 12.0,
) -> tuple[bool, str]:
    label = _browser_label(exe)
    port = _cdp_port()
    try:
        args, _profile = _launch_args_isolated(
            exe, start_url=start_url or "about:blank"
        )
    except OSError as exc:
        return False, f"Couldn't create Bolt browser profile: {exc}"
    ok, err = _popen_browser(args, label)
    if not ok:
        return False, err
    if _poll_cdp_ready(deadline_s=deadline_s):
        extra = f" {note}" if note else ""
        return True, (
            f"Launched controllable {label} (Bolt profile, debug port {port})."
            f"{extra}"
        )
    return False, (
        f"Launched {label} (Bolt profile) but CDP not ready on port {port}. "
        "Close other debug sessions, or set BOLT_CDP_PORT."
    )


def _launch_debug_browser(*, start_url: str | None = None) -> tuple[bool, str]:
    """Start a Chromium browser with --remote-debugging-port on the real profile.

    Preferred product first (env → session "open chrome" → Opera → Chrome…).

    If preferred is **already open without debugging**, try the next free browser
    (e.g. Opera stuck open → launch Chrome with CDP). That is not the dual-browser
    bug: we never start two products after a slow launch of the first.

    After preferred **starts but CDP never appears**, do not cascade to another
    product (that opened Opera + Chrome together). Isolated empty profile is opt-in.
    """
    exes = _chromium_candidates()
    if not exes:
        return False, (
            "No Opera / Chrome / Edge / Brave found. Install one, add it to "
            r"%LOCALAPPDATA%\Bolt\apps.json, or set BOLT_CDP_BROWSER_PATH, "
            f"or start a browser with --remote-debugging-port={_cdp_port()}"
        )

    port = _cdp_port()
    preferred = exes[0]
    pref_label = _browser_label(preferred)
    pref_prof = profile_directory(preferred)
    force_isolated = _use_bolt_profile()

    # --- Explicit isolated mode (BOLT_CDP_USE_BOLT_PROFILE=1) ---
    if force_isolated:
        return _try_launch_isolated(preferred, start_url=start_url)

    # --- A1: preferred browser, real profile ---
    status, msg = _try_launch_shared(preferred, start_url=start_url)
    if status == "ok":
        set_session_cdp_browser(_exe_pref_key(preferred))
        return True, msg
    if status == "error" and msg.startswith("Couldn't use BOLT_CDP_USER_DATA"):
        return False, msg

    if status == "blocked":
        # Main browser already open without debug. Default: do NOT open an empty
        # Bolt-profile window. Prefer another installed browser that is free.
        if _allow_isolated_fallback():
            ok, imsg = _try_launch_isolated(
                preferred,
                start_url=start_url,
                note=(
                    f"{pref_label} was already open without debugging. "
                    f"This is an empty Bolt profile window (opt-in). "
                    f"Close all {pref_label} for your real {pref_prof}."
                ),
            )
            if ok:
                return True, imsg
            return False, imsg

        sibling = _try_free_browser_siblings(
            exes, start_url=start_url, skip=preferred
        )
        if sibling is not None:
            ok, sm = sibling
            if ok:
                return True, sm
            if sm:
                return False, sm
            # All siblings blocked too
            also = [
                _browser_label(e)
                for e in exes[1:]
                if _browser_process_running(e)
            ]
            return False, _cdp_already_open_message(
                pref_label,
                preferred,
                port,
                also_blocked=also or None,
                tried_others=True,
            )
        return False, _cdp_already_open_message(pref_label, preferred, port)

    if status == "launched_no_cdp":
        # We already started the user's real profile (possibly with start_url).
        # Never open a second product or empty-profile window unless allowed.
        if _allow_isolated_fallback():
            ok, imsg = _try_launch_isolated(
                preferred,
                start_url=start_url,
                note=(
                    f"Shared {pref_label} did not expose debugging; "
                    "using empty Bolt profile window (opt-in)."
                ),
            )
            if ok:
                return True, imsg
        # Prefer soft-open path: browser may already show start_url in real profile
        return False, (
            f"Started {pref_label} ({pref_prof}) but remote debugging "
            f"did not come up on port {port}. "
            f"Close all {pref_label} completely (system tray too), then try again "
            f"so Bolt can control your real profile. "
            f'Or start it yourself: "{preferred}" --remote-debugging-port={port} '
            f'--profile-directory={pref_prof}'
        )

    # Preferred failed to start (error) — optional other browsers (opt-in only)
    if _allow_other_browser_fallback():
        for exe in exes[1:]:
            st, m = _try_launch_shared(exe, start_url=start_url, deadline_s=8.0)
            if st == "ok":
                set_session_cdp_browser(_exe_pref_key(exe))
                return True, m
            if st == "blocked":
                continue
            if st == "launched_no_cdp" and _allow_isolated_fallback():
                ok, imsg = _try_launch_isolated(exe, start_url=start_url)
                if ok:
                    return True, imsg

    return False, (
        f"Couldn't start controllable {pref_label}. "
        f"Close all {pref_label} windows and try again, or set "
        f"BOLT_CDP_BROWSER / BOLT_CDP_BROWSER_PATH."
    )


def ensure_cdp(*, start_url: str | None = None) -> tuple[bool, str]:
    """Ensure a CDP endpoint is up. Optionally open start_url in the launched browser."""
    if cdp_available(timeout=0.6):
        return True, "CDP ready"
    return _launch_debug_browser(start_url=start_url)


def _open_url_without_cdp(url: str, *, cdp_error: str | None = None) -> ToolResult:
    """Open a URL in the preferred browser (real profile) without CDP control.

    Used when the preferred browser is already running without debugging so
    'open youtube' still does something useful instead of hanging then failing.
    """
    url = (url or "").strip()
    if not url:
        return ToolResult(success=False, error=cdp_error or "Need a URL")

    exes = _chromium_candidates()
    label = "browser"
    via = "default"
    prof = profile_directory()
    if exes:
        exe = exes[0]
        label = _browser_label(exe)
        prof = profile_directory(exe)
        args = [str(exe)]
        if not _use_bolt_profile():
            args.append(f"--profile-directory={prof}")
        args.append(url)
        try:
            subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            via = label.lower().replace(" ", "")
        except OSError:
            exes = []

    if not exes:
        try:
            from bolt.tools.web import open_in_browser

            ok, via = open_in_browser(url)
            if not ok:
                return ToolResult(
                    success=False,
                    error=cdp_error
                    or "Couldn't open browser (CDP unavailable and no browser found)",
                )
            label = via
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False,
                error=cdp_error or f"Couldn't open browser: {exc}",
            )

    tip = ""
    err_l = (cdp_error or "").lower()
    if "already open" in err_l or "remote debugging" in err_l:
        tip = (
            f" Opened in your {label} ({prof}) without control. "
            f"Close all {label} windows (system tray too), then say open youtube "
            f"again for play/scroll on your real profile."
        )
    else:
        tip = f" ({label}, {prof}, no CDP control)"

    return ToolResult(
        success=True,
        data={
            "message": f"Opened {url}.{tip}",
            "url": url,
            "action": "navigate",
            "via": "soft-open",
            "browser": via,
            "cdp": False,
            "profile": prof if not _use_bolt_profile() else "Bolt profile",
        },
        confidence=0.75,
    )


def _pick_page(
    *,
    tab: str | int | None = None,
    prefer_url_substr: str | None = None,
) -> dict[str, Any] | None:
    pages = list_page_targets()
    if not pages:
        return None

    if tab is not None:
        if isinstance(tab, int) or (isinstance(tab, str) and str(tab).isdigit()):
            idx = int(tab)
            # 1-based for users
            if 1 <= idx <= len(pages):
                return pages[idx - 1]
            if 0 <= idx < len(pages):
                return pages[idx]
        else:
            needle = str(tab).lower().strip()
            for p in pages:
                title = str(p.get("title") or "").lower()
                url = str(p.get("url") or "").lower()
                if needle in title or needle in url:
                    return p

    if prefer_url_substr:
        sub = prefer_url_substr.lower()
        for p in pages:
            if sub in str(p.get("url") or "").lower():
                return p

    # Prefer non-blank http(s) tabs
    for p in pages:
        url = str(p.get("url") or "")
        if url.startswith("http"):
            return p
    return pages[0]


def _activate_target(target_id: str) -> None:
    try:
        _http_get_text(f"{_cdp_base()}/json/activate/{target_id}", timeout=2.0)
    except Exception:  # noqa: BLE001
        pass


def _new_tab(url: str = "about:blank") -> dict[str, Any] | None:
    q = urllib.parse.quote(url, safe=":/?&=#%+")
    try:
        data = _http_get_json(f"{_cdp_base()}/json/new?{q}", timeout=5.0)
    except Exception:  # noqa: BLE001
        # Some Chrome builds want PUT
        try:
            req = urllib.request.Request(
                f"{_cdp_base()}/json/new?{q}",
                method="PUT",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace") or "null")
        except Exception:  # noqa: BLE001
            return None
    return data if isinstance(data, dict) else None


def _with_page(
    fn: Any,
    *,
    tab: str | int | None = None,
    prefer_url_substr: str | None = None,
    create_if_missing: bool = True,
) -> tuple[bool, Any, str]:
    ok, msg = ensure_cdp()
    if not ok:
        return False, None, msg

    page = _pick_page(tab=tab, prefer_url_substr=prefer_url_substr)
    if page is None and create_if_missing:
        page = _new_tab("about:blank")
        time.sleep(0.2)
        if page is None:
            page = _pick_page()
    if page is None:
        return False, None, "No browser tabs available"

    ws_url = str(page.get("webSocketDebuggerUrl") or "")
    if not ws_url:
        return False, None, "Tab has no debugger URL"

    tid = str(page.get("id") or "")
    if tid:
        _activate_target(tid)

    # Short connect/call timeouts — a hung page WS used to block ~20s on open youtube
    client = _WsClient(ws_url, timeout=6.0)
    try:
        client.connect()
        # Domain enables are optional; never burn multi-second waits here
        try:
            client.call("Page.enable", {}, timeout=1.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            client.call("Runtime.enable", {}, timeout=1.0)
        except Exception:  # noqa: BLE001
            pass
        result = fn(client, page)
        return True, result, ""
    except Exception as exc:  # noqa: BLE001
        return False, None, str(exc)
    finally:
        client.close()


def _evaluate(
    client: _WsClient,
    expression: str,
    *,
    await_promise: bool = True,
    timeout: float = 8.0,
) -> Any:
    result = client.call(
        "Runtime.evaluate",
        {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
            "userGesture": True,
        },
        timeout=timeout,
    )
    if result.get("exceptionDetails"):
        details = result["exceptionDetails"]
        text = ""
        if isinstance(details, dict):
            text = str(details.get("text") or "")
            ex = details.get("exception") or {}
            if isinstance(ex, dict) and ex.get("description"):
                text = str(ex["description"])
        raise RuntimeError(text or "JS exception")
    remote = result.get("result") or {}
    if isinstance(remote, dict):
        return remote.get("value")
    return remote


def _navigate(client: _WsClient, url: str) -> None:
    # Keep timeout tight: stuck page targets used to hang open youtube ~20s
    client.call("Page.navigate", {"url": url}, timeout=5.0)
    # Brief settle — full load wait is fragile across sites
    time.sleep(0.35)


def _url_host(url: str) -> str:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _page_matches_url(page: dict[str, Any], url: str) -> bool:
    """True if tab is already on the same site (or exact URL)."""
    page_url = str(page.get("url") or "")
    if not page_url:
        return False
    target = (url or "").rstrip("/")
    current = page_url.rstrip("/")
    if target and current.lower() == target.lower():
        return True
    th = _url_host(url)
    ph = _url_host(page_url)
    if th and ph and th == ph:
        # Same site — good enough for "open youtube" when a YT tab exists
        return True
    return False


def _wait_for_matching_page(
    url: str,
    *,
    timeout_s: float = 6.0,
    interval_s: float = 0.15,
) -> dict[str, Any] | None:
    """Poll CDP until a same-site tab appears (cold launch with start_url)."""
    end = time.time() + max(0.3, timeout_s)
    while True:
        for page in list_page_targets():
            if _page_matches_url(page, url):
                return page
        if time.time() >= end:
            return None
        time.sleep(interval_s)


def _first_usable_page() -> dict[str, Any] | None:
    """Any page target we can drive (prefer http, else first)."""
    pages = list_page_targets()
    if not pages:
        return None
    for p in pages:
        u = str(p.get("url") or "")
        if u.startswith("http") or u.startswith("about:") or "newtab" in u.lower():
            return p
    return pages[0]


def _navigate_result(
    url: str,
    *,
    title: str = "",
    via: str = "cdp",
    tab_id: Any = None,
) -> ToolResult:
    return ToolResult(
        success=True,
        data={
            "message": f"Opened {url}" + (f" — {title}" if title else ""),
            "url": url,
            "title": title,
            "action": "navigate",
            "via": via,
            "cdp": True,
            **({"tab_id": tab_id} if tab_id else {}),
        },
        confidence=0.9,
    )


def _js_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Page actions
# ---------------------------------------------------------------------------


def action_list_tabs() -> ToolResult:
    ok, msg = ensure_cdp()
    if not ok:
        return ToolResult(success=False, error=msg)
    pages = list_page_targets()
    lines = [f"Browser tabs ({len(pages)}):"]
    items: list[dict[str, Any]] = []
    for i, p in enumerate(pages, 1):
        title = str(p.get("title") or "(no title)").strip() or "(no title)"
        url = str(p.get("url") or "")
        lines.append(f"  {i}. {title}")
        if url:
            lines.append(f"     {url}")
        items.append({"index": i, "title": title, "url": url, "id": p.get("id")})
    if not pages:
        lines.append("  (none — say 'go to youtube.com' to open a page)")
    return ToolResult(
        success=True,
        data={
            "message": "\n".join(lines),
            "tabs": items,
            "kind": "browser_tabs",
        },
        confidence=0.95,
    )


def action_status() -> ToolResult:
    cands = _chromium_candidates()
    prefer = _browser_label(cands[0]) if cands else "(none found)"
    if _use_bolt_profile():
        profile = "Bolt profile"
    else:
        profile = profile_directory(cands[0] if cands else None)
    if not cdp_available(timeout=0.6):
        blocked = ""
        free_alt = ""
        if cands and _uses_shared_user_data() and _browser_process_running(cands[0]):
            alts = [
                _browser_label(e)
                for e in cands[1:]
                if not _browser_process_running(e)
            ]
            if alts:
                free_alt = (
                    f" {prefer} is open without debugging — next control command "
                    f"will try {alts[0]} instead (real profile + debug port)."
                )
            else:
                blocked = (
                    f" {prefer} is already running without debugging — "
                    f"close it (or another Chromium browser) for full control "
                    f"(open youtube will still open the page)."
                )
        return ToolResult(
            success=True,
            data={
                "message": (
                    f"No browser on CDP {_cdp_base()}. "
                    f"Next browser command will launch {prefer} "
                    f"({profile}, --remote-debugging-port={_cdp_port()})."
                    f"{free_alt}{blocked} "
                    "Set BOLT_CDP_BROWSER=chrome|opera|edge|brave · "
                    "BOLT_CDP_PROFILE=Profile 1|Default|… · "
                    "or say open chrome / open edge first."
                ),
                "cdp": False,
                "endpoint": _cdp_base(),
                "preferred_browser": prefer,
                "profile": profile,
                "browser_running": bool(
                    cands and _browser_process_running(cands[0])
                ),
            },
            confidence=0.9,
        )
    pages = list_page_targets()
    cur = _pick_page()
    title = str((cur or {}).get("title") or "")
    url = str((cur or {}).get("url") or "")
    return ToolResult(
        success=True,
        data={
            "message": (
                f"CDP ready at {_cdp_base()} — {len(pages)} tab(s) · {profile}. "
                f"Active: {title or url or '(blank)'}"
            ),
            "cdp": True,
            "endpoint": _cdp_base(),
            "tabs": len(pages),
            "title": title,
            "url": url,
            "preferred_browser": prefer,
            "profile": profile,
        },
        confidence=0.95,
    )


# Bare site names users say out loud → real URLs
_SITE_ALIASES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "youtu": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "maps": "https://maps.google.com",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "facebook": "https://www.facebook.com",
    "fb": "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "ig": "https://www.instagram.com",
    "github": "https://github.com",
    "netflix": "https://www.netflix.com",
    "twitch": "https://www.twitch.tv",
    "wikipedia": "https://www.wikipedia.org",
    "amazon": "https://www.amazon.com",
    "bing": "https://www.bing.com",
    "duckduckgo": "https://duckduckgo.com",
    "ddg": "https://duckduckgo.com",
    "chatgpt": "https://chatgpt.com",
    "chat gpt": "https://chatgpt.com",
    "openai": "https://chatgpt.com",
}


def resolve_navigate_url(url: str) -> str | None:
    """Turn 'youtube', 'youtube.com', or full URLs into an https URL."""
    url = (url or "").strip()
    if not url:
        return None
    key = url.lower().rstrip("/")
    key = re.sub(r"^https?://(www\.)?", "", key)
    # bare alias: youtube, yt, google, …
    if key in _SITE_ALIASES:
        return _SITE_ALIASES[key]
    # alias with path leftovers rare; also "www.youtube" without TLD
    if key in {"www.youtube", "m.youtube"}:
        return _SITE_ALIASES["youtube"]
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url):
        return url
    if "." in url or url.startswith("localhost"):
        return "https://" + url.lstrip("/")
    # last resort: treat single token as .com
    if re.fullmatch(r"[a-zA-Z0-9-]+", url):
        return f"https://www.{url.lower()}.com"
    return None


def action_navigate(url: str, *, tab: str | int | None = None) -> ToolResult:
    """Open a URL under CDP control.

    Fast path (default): reuse an existing same-site tab, else HTTP ``/json/new``
    (typically <50ms). Avoids flaky page WebSocket ``Page.navigate`` hangs that
    used to block ~20s then soft-open without control.

    Cold launch passes ``start_url`` so Chrome opens YouTube immediately — after
    that we must **not** call ``/json/new`` or soft-open again (second window).
    """
    resolved = resolve_navigate_url(url)
    if not resolved:
        return ToolResult(
            success=False,
            error=f"Not a URL: {url!r}. Try youtube.com or https://…",
        )
    url = resolved

    # Only pass start_url when we will actually launch a browser process.
    # If CDP is already up, start_url is ignored by ensure_cdp — keep that.
    had_cdp = cdp_available(timeout=0.5)
    cold_start_url = None if had_cdp else url
    ok, msg = ensure_cdp(start_url=cold_start_url)
    if not ok:
        # Shared launch already opened start_url in the real profile but CDP
        # never came up — do not soft-open again (second tab/window).
        msg_l = (msg or "").lower()
        if cold_start_url and "started" in msg_l and "debugging" in msg_l:
            return ToolResult(
                success=True,
                data={
                    "message": (
                        f"Opened {url} in your browser profile. "
                        f"{msg}"
                    ),
                    "url": url,
                    "action": "navigate",
                    "via": "launch-no-cdp",
                    "cdp": False,
                    "profile": profile_directory(
                        (lambda c: c[0] if c else None)(_chromium_candidates())
                    ),
                },
                confidence=0.7,
            )
        return _open_url_without_cdp(url, cdp_error=msg)

    def _fail_or_soft(err: str | None) -> ToolResult:
        # Never soft-open while CDP is live — that pops a second uncontrolled window.
        if cdp_available(timeout=0.4):
            return ToolResult(
                success=False,
                error=err or "Couldn't navigate under CDP control",
            )
        return _open_url_without_cdp(url, cdp_error=err)

    # Explicit tab index/name → navigate that tab via WebSocket
    if tab is not None:

        def _do_tab(client: _WsClient, page: dict[str, Any]) -> dict[str, Any]:
            _navigate(client, url)
            title = ""
            try:
                title = str(
                    _evaluate(client, "document.title", timeout=2.0) or ""
                )
            except Exception:  # noqa: BLE001
                pass
            return {"url": url, "title": title, "tab_id": page.get("id")}

        ok2, data, err = _with_page(_do_tab, tab=tab, create_if_missing=False)
        if not ok2:
            return _fail_or_soft(err)
        return _navigate_result(
            url,
            title=str((data or {}).get("title") or ""),
            via="cdp",
            tab_id=(data or {}).get("tab_id"),
        )

    # 1) Already open on this site → just focus (open youtube while YT tab exists)
    for page in list_page_targets():
        if not _page_matches_url(page, url):
            continue
        tid = str(page.get("id") or "")
        if tid:
            _activate_target(tid)
        title = str(page.get("title") or "")
        return _navigate_result(
            url, title=title, via="cdp-focus", tab_id=tid or None
        )

    # 1b) Cold launch already opened this URL in the process args — wait for it.
    # Opening /json/new here was the "YouTube opens, then another window" bug.
    if not had_cdp:
        page = _wait_for_matching_page(url, timeout_s=6.0)
        if page:
            tid = str(page.get("id") or "")
            if tid:
                _activate_target(tid)
            title = str(page.get("title") or "")
            return _navigate_result(
                url, title=title, via="cdp-launch", tab_id=tid or None
            )
        # Tab still blank/newtab while start_url loads — drive that tab, no new window
        existing = _first_usable_page()
        if existing:

            def _do_existing(
                client: _WsClient, page: dict[str, Any]
            ) -> dict[str, Any]:
                if not _page_matches_url(page, url):
                    _navigate(client, url)
                title = ""
                try:
                    title = str(
                        _evaluate(client, "document.title", timeout=2.0) or ""
                    )
                except Exception:  # noqa: BLE001
                    pass
                return {"url": url, "title": title, "tab_id": page.get("id")}

            ok_e, data_e, err_e = _with_page(
                _do_existing,
                tab=str(existing.get("id") or "") or None,
                create_if_missing=False,
            )
            if ok_e:
                return _navigate_result(
                    url,
                    title=str((data_e or {}).get("title") or ""),
                    via="cdp-launch",
                    tab_id=(data_e or {}).get("tab_id"),
                )
            # CDP is up but this page is stuck — still no soft-open / no second window
            return _fail_or_soft(err_e)

    # 2) CDP already running, no matching tab → HTTP new tab (one tab only)
    page = _new_tab(url)
    if page:
        tid = str(page.get("id") or "")
        if tid:
            _activate_target(tid)
        title = str(page.get("title") or "")
        return _navigate_result(
            url, title=title, via="cdp-new", tab_id=tid or None
        )

    # 3) Last CDP attempt: Page.navigate on current tab (short timeouts)
    def _do(client: _WsClient, page: dict[str, Any]) -> dict[str, Any]:
        _navigate(client, url)
        title = ""
        try:
            title = str(_evaluate(client, "document.title", timeout=2.0) or "")
        except Exception:  # noqa: BLE001
            pass
        return {"url": url, "title": title, "tab_id": page.get("id")}

    ok3, data, err = _with_page(_do)
    if not ok3:
        return _fail_or_soft(err)
    return _navigate_result(
        url,
        title=str((data or {}).get("title") or ""),
        via="cdp",
        tab_id=(data or {}).get("tab_id"),
    )


def action_new_tab(url: str = "about:blank") -> ToolResult:
    ok, msg = ensure_cdp()
    if not ok:
        return ToolResult(success=False, error=msg)
    url = (url or "about:blank").strip()
    if url != "about:blank" and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url):
        url = "https://" + url
    page = _new_tab(url)
    if not page:
        # Fallback: navigate current
        return action_navigate(url)
    time.sleep(0.5)
    title = str(page.get("title") or "")
    return ToolResult(
        success=True,
        data={
            "message": f"New tab: {url}",
            "url": url,
            "title": title,
            "action": "new_tab",
            "id": page.get("id"),
        },
        confidence=0.9,
    )


def action_activate_tab(tab: str | int) -> ToolResult:
    ok, msg = ensure_cdp()
    if not ok:
        return ToolResult(success=False, error=msg)
    page = _pick_page(tab=tab)
    if not page:
        return ToolResult(success=False, error=f"No tab matching {tab!r}")
    tid = str(page.get("id") or "")
    if tid:
        _activate_target(tid)
    title = str(page.get("title") or "")
    url = str(page.get("url") or "")
    return ToolResult(
        success=True,
        data={
            "message": f"Switched to tab: {title or url}",
            "title": title,
            "url": url,
            "action": "activate_tab",
        },
        confidence=0.9,
    )


def action_scroll(
    direction: str = "down",
    *,
    amount: int | None = None,
    tab: str | int | None = None,
) -> ToolResult:
    direction = (direction or "down").lower().strip()
    px = amount if amount is not None else 250
    px = max(50, min(int(px), 5000))

    # YouTube (and many SPAs) scroll inside #content / ytd-app, not always window
    if direction in {"up", "scrollup", "pageup"}:
        delta = -px
        label = f"Scrolled up ({px}px)"
    elif direction in {"top", "home", "start"}:
        delta = None
        label = "Scrolled to top"
    elif direction in {"bottom", "end"}:
        delta = "bottom"
        label = "Scrolled to bottom"
    else:
        delta = px
        label = f"Scrolled down ({px}px)"

    if delta is None:
        js = """(() => {
  const roots = [
    document.scrollingElement, document.documentElement, document.body,
    document.querySelector('#content'), document.querySelector('ytd-app'),
    document.querySelector('#page-manager'), document.querySelector('ytd-browse'),
  ].filter(Boolean);
  for (const el of roots) {
    try { el.scrollTop = 0; } catch (e) {}
  }
  window.scrollTo(0, 0);
  return 'top';
})()"""
    elif delta == "bottom":
        js = """(() => {
  const roots = [
    document.scrollingElement, document.documentElement, document.body,
    document.querySelector('#content'), document.querySelector('ytd-app'),
    document.querySelector('#page-manager'),
  ].filter(Boolean);
  for (const el of roots) {
    try { el.scrollTop = el.scrollHeight; } catch (e) {}
  }
  window.scrollTo(0, document.body.scrollHeight);
  return 'bottom';
})()"""
    else:
        js = f"""(() => {{
  const d = {int(delta)};
  const roots = [
    document.scrollingElement, document.documentElement, document.body,
    document.querySelector('#content'), document.querySelector('ytd-app'),
    document.querySelector('#page-manager'), document.querySelector('ytd-browse'),
    document.querySelector('ytd-search'),
  ].filter(Boolean);
  let moved = false;
  for (const el of roots) {{
    try {{
      const before = el.scrollTop;
      el.scrollBy(0, d);
      if (el.scrollTop !== before) moved = true;
    }} catch (e) {{}}
  }}
  window.scrollBy(0, d);
  return moved ? 'scrolled' : 'scrolled-window';
}})()"""

    def _do(client: _WsClient, page: dict[str, Any]) -> Any:
        return {
            "result": _evaluate(client, js),
            "url": str(page.get("url") or ""),
            "title": str(page.get("title") or ""),
        }

    # Prefer a real http(s) / YouTube tab over about:blank
    ok, data, err = _with_page(
        _do, tab=tab, prefer_url_substr="youtube.com" if tab is None else None
    )
    if not ok:
        return ToolResult(success=False, error=err or "Scroll failed")
    where = ""
    if isinstance(data, dict) and data.get("title"):
        where = f" on {data['title']}"
    elif isinstance(data, dict) and data.get("url"):
        where = f" on {data['url']}"
    return ToolResult(
        success=True,
        data={
            "message": label + where,
            "action": "scroll",
            "direction": direction,
            "url": (data or {}).get("url") if isinstance(data, dict) else None,
        },
        confidence=0.85,
    )


def action_open_channel(
    name: str,
    *,
    tab: str | int | None = None,
) -> ToolResult:
    """Open a YouTube channel by name/handle."""
    name = (name or "").strip()
    name = re.sub(r"^(?:the\s+)?", "", name, flags=re.I).strip()
    name = re.sub(r"\s+channel$", "", name, flags=re.I).strip()
    if not name:
        return ToolResult(success=False, error="Need a channel name")

    # Handle-like: single token → try @handle first
    handle = name.lstrip("@").strip()
    handle_ok = bool(re.fullmatch(r"[A-Za-z0-9._-]{2,}", handle)) and " " not in handle

    def _do(client: _WsClient, _page: dict[str, Any]) -> dict[str, Any]:
        if handle_ok:
            _navigate(client, f"https://www.youtube.com/@{handle}")
            time.sleep(1.5)
            href = str(_evaluate(client, "location.href") or "")
            title = str(_evaluate(client, "document.title") or "")
            # If YouTube 404 / still on search-ish, fall through to search
            body = str(
                _evaluate(
                    client,
                    "document.body && (document.body.innerText||'').slice(0,400) || ''",
                )
                or ""
            ).lower()
            if (
                "/@" in href
                and "this page isn't available" not in body
                and "404" not in title.lower()
            ):
                return {
                    "ok": True,
                    "via": "handle",
                    "url": href,
                    "title": title,
                    "name": handle,
                }

        # Search + click channel card
        q = urllib.parse.quote(name)
        _navigate(
            client,
            f"https://www.youtube.com/results?search_query={q}",
        )
        time.sleep(1.8)
        needle = _js_str(name.lower())
        clicked = _evaluate(
            client,
            f"""(() => {{
  const needle = {needle};
  // Prefer channel renderers
  const cards = Array.from(document.querySelectorAll(
    'ytd-channel-renderer, ytd-channel-name, a.channel-link, ' +
    'ytd-video-owner-renderer a, #channel-name a, a[href*="/@"], a[href*="/channel/"], a[href*="/c/"]'
  ));
  const items = [];
  const seen = new Set();
  for (const el of cards) {{
    let a = el;
    if (el.tagName !== 'A') {{
      a = el.querySelector('a[href*="/@"], a[href*="/channel/"], a[href*="/c/"], a#main-link, a.yt-simple-endpoint');
    }}
    if (!a || !a.href) continue;
    if (!/\\/@|\\/channel\\/|\\/c\\//.test(a.href)) continue;
    const href = a.href.split('?')[0];
    if (seen.has(href)) continue;
    seen.add(href);
    const t = ((a.innerText || a.textContent || a.getAttribute('aria-label') || a.title || '') + '').trim();
    items.push({{el: a, title: t, href}});
  }}
  // Also scan video channel names in results
  if (!items.length) {{
    for (const a of document.querySelectorAll('ytd-channel-name a, #channel-info a, #text.ytd-channel-name a')) {{
      if (!a.href || seen.has(a.href)) continue;
      if (!/\\/@|\\/channel\\/|\\/c\\//.test(a.href)) continue;
      seen.add(a.href);
      items.push({{el: a, title: (a.innerText||'').trim(), href: a.href}});
    }}
  }}
  if (!items.length) return {{ok:false, error:'no channel results'}};
  let best = items[0], bestScore = -1;
  for (const it of items) {{
    const tl = (it.title || '').toLowerCase();
    let score = 0;
    if (tl === needle) score = 100;
    else if (tl.includes(needle)) score = 70;
    else if (needle.includes(tl) && tl.length > 2) score = 50;
    else {{
      const parts = needle.split(/\\s+/).filter(w => w.length > 1);
      let hits = 0;
      for (const w of parts) if (tl.includes(w)) hits++;
      if (parts.length) score = (hits / parts.length) * 40;
    }}
    // Prefer dedicated channel renderer hits (usually listed first)
    if (score > bestScore) {{ bestScore = score; best = it; }}
  }}
  best.el.scrollIntoView({{block:'center'}});
  best.el.click();
  return {{ok:true, via:'search-click', title: best.title, href: best.href, score: bestScore}};
}})()""",
        )
        time.sleep(1.2)
        href = str(_evaluate(client, "location.href") or "")
        title = str(_evaluate(client, "document.title") or "")
        if isinstance(clicked, dict) and clicked.get("ok"):
            return {
                "ok": True,
                "via": clicked.get("via"),
                "url": href,
                "title": title or clicked.get("title"),
                "name": name,
                "detail": clicked,
            }
        return {
            "ok": False,
            "error": (clicked or {}).get("error")
            if isinstance(clicked, dict)
            else "channel not found",
            "url": href,
            "title": title,
        }

    ok, data, err = _with_page(
        _do, tab=tab, prefer_url_substr="youtube.com", create_if_missing=True
    )
    if not ok:
        return ToolResult(success=False, error=err or "Couldn't open channel")
    if not isinstance(data, dict) or not data.get("ok"):
        err_m = ""
        if isinstance(data, dict):
            err_m = str(data.get("error") or "")
        return ToolResult(
            success=False,
            error=err_m or f"Couldn't find channel {name!r}",
        )
    label = data.get("title") or name
    return ToolResult(
        success=True,
        data={
            "message": f"Opened channel: {label}",
            "name": name,
            "url": data.get("url"),
            "title": data.get("title"),
            "via": data.get("via"),
            "action": "open_channel",
        },
        confidence=0.85,
    )


def action_back_forward(which: str, *, tab: str | int | None = None) -> ToolResult:
    which = which.lower().strip()
    js = "history.back(); 'back'" if which == "back" else "history.forward(); 'forward'"

    def _do(client: _WsClient, _page: dict[str, Any]) -> Any:
        return _evaluate(client, js)

    ok, _data, err = _with_page(_do, tab=tab)
    if not ok:
        return ToolResult(success=False, error=err or f"{which} failed")
    time.sleep(0.5)
    return ToolResult(
        success=True,
        data={"message": f"Browser {which}", "action": which},
        confidence=0.8,
    )


def action_reload(*, tab: str | int | None = None) -> ToolResult:
    def _do(client: _WsClient, _page: dict[str, Any]) -> Any:
        client.call("Page.reload", {"ignoreCache": False}, timeout=10.0)
        return True

    ok, _data, err = _with_page(_do, tab=tab)
    if not ok:
        return ToolResult(success=False, error=err or "Reload failed")
    return ToolResult(
        success=True,
        data={"message": "Reloaded page", "action": "reload"},
        confidence=0.9,
    )


def action_type(
    text: str,
    *,
    submit: bool = False,
    tab: str | int | None = None,
) -> ToolResult:
    text = text if text is not None else ""
    if not str(text):
        return ToolResult(success=False, error="Need text to type")

    def _do(client: _WsClient, _page: dict[str, Any]) -> Any:
        # Prefer CDP Input for real key events; also set value on focused field
        esc = _js_str(text)
        _evaluate(
            client,
            f"""(() => {{
  const el = document.activeElement;
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) {{
    if (el.isContentEditable) {{ el.focus(); }}
    else {{
      el.focus();
      const proto = el.tagName === 'TEXTAREA'
        ? window.HTMLTextAreaElement.prototype
        : window.HTMLInputElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, 'value');
      if (desc && desc.set) desc.set.call(el, {esc});
      else el.value = {esc};
      el.dispatchEvent(new Event('input', {{ bubbles: true }}));
      el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }}
    return 'filled';
  }}
  return 'no-focus';
}})()""",
        )
        try:
            client.call("Input.insertText", {"text": text}, timeout=5.0)
        except Exception:  # noqa: BLE001
            pass
        if submit:
            try:
                client.call(
                    "Input.dispatchKeyEvent",
                    {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
                    timeout=3.0,
                )
                client.call(
                    "Input.dispatchKeyEvent",
                    {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
                    timeout=3.0,
                )
            except Exception:  # noqa: BLE001
                _evaluate(
                    client,
                    """(() => {
  const f = document.activeElement && document.activeElement.form;
  if (f) { f.submit(); return 'submit'; }
  document.activeElement && document.activeElement.dispatchEvent(
    new KeyboardEvent('keydown', {key:'Enter', bubbles:true}));
  return 'enter';
})()""",
                )
        return True

    ok, _data, err = _with_page(_do, tab=tab)
    if not ok:
        return ToolResult(success=False, error=err or "Type failed")
    return ToolResult(
        success=True,
        data={
            "message": f"Typed {text!r}" + (" (Enter)" if submit else ""),
            "action": "type",
            "text": text,
        },
        confidence=0.75,
    )


def action_click(
    *,
    text: str | None = None,
    selector: str | None = None,
    tab: str | int | None = None,
) -> ToolResult:
    text = (text or "").strip()
    selector = (selector or "").strip()
    if not text and not selector:
        return ToolResult(success=False, error="Need click text or CSS selector")

    def _do(client: _WsClient, page: dict[str, Any]) -> Any:
        if selector:
            sel = _js_str(selector)
            return _evaluate(
                client,
                f"""(() => {{
  const el = document.querySelector({sel});
  if (!el) return {{ok:false, error:'selector not found'}};
  el.scrollIntoView({{block:'center', inline:'nearest'}});
  el.click();
  return {{ok:true, via:'selector', text:(el.innerText||el.textContent||'').slice(0,80)}};
}})()""",
            )
        needle = _js_str(text.lower())
        page_url = _js_str(str(page.get("url") or ""))
        page_title = _js_str(str(page.get("title") or "")[:80])
        # Fuzzy text match on the *current* tab (not forced onto YouTube).
        # Walks open shadow roots + common speed-dial / toolbar labels.
        result = _evaluate(
            client,
            f"""(() => {{
  const needle = {needle};
  const pageUrl = {page_url};
  const pageTitle = {page_title};
  const parts = needle.split(/\\s+/).filter(w => w.length > 0);
  const scoreText = (tl) => {{
    if (!tl) return 0;
    const t = tl.toLowerCase().replace(/\\s+/g, ' ').trim();
    if (!t) return 0;
    if (t === needle) return 100;
    if (t.includes(needle)) return 70 + Math.min(20, needle.length);
    if (needle.includes(t) && t.length > 2) return 50;
    if (!parts.length) return 0;
    let hits = 0;
    for (const w of parts) {{
      if (w.length < 2) continue;
      if (t.includes(w)) hits += 1;
      else if (w.length > 3 && t.split(/\\s+/).some(x => x.startsWith(w.slice(0, Math.max(3, w.length - 1))))) hits += 0.6;
    }}
    const useful = parts.filter(w => w.length > 1).length || 1;
    return (hits / useful) * 55;
  }};
  const collectDeep = (root, out) => {{
    if (!root) return;
    let nodes;
    try {{ nodes = root.querySelectorAll('*'); }} catch (e) {{ return; }}
    for (const el of nodes) {{
      out.push(el);
      try {{
        if (el.shadowRoot) collectDeep(el.shadowRoot, out);
      }} catch (e) {{}}
    }}
  }};
  const all = [];
  collectDeep(document, all);
  // Video titles (YouTube) — only boost when we are actually on YouTube
  const onYt = /youtube\\.com|youtu\\.be/i.test(pageUrl);
  const items = [];
  const seen = new Set();
  if (onYt) {{
    const videoNodes = Array.from(document.querySelectorAll(
      'ytd-video-renderer, ytd-rich-item-renderer, ytd-rich-grid-media, ' +
      'ytd-compact-video-renderer, ytd-playlist-video-renderer, ' +
      'ytd-grid-video-renderer, ytd-reel-item-renderer, ' +
      'a#video-title, a#video-title-link'
    ));
    for (const n of videoNodes) {{
      let a = n;
      if (n.tagName !== 'A') {{
        a = n.querySelector('a#video-title, a#video-title-link, a#thumbnail, a[href*="/watch"], a[href*="/shorts/"]');
      }}
      if (!a || !a.href) continue;
      if (!/\\/watch|\\/shorts\\//.test(a.href)) continue;
      const href = a.href.split('&')[0];
      if (seen.has(href)) continue;
      seen.add(href);
      let t = (a.getAttribute('title') || a.innerText || a.textContent || '').trim();
      if (!t && n.querySelector) {{
        const tEl = n.querySelector('#video-title, #video-title-link, yt-formatted-string');
        if (tEl) t = (tEl.getAttribute('title') || tEl.innerText || '').trim();
      }}
      items.push({{el: a, title: t, href, video: true}});
    }}
  }}
  const labelOf = (el) => {{
    const bits = [
      el.getAttribute && el.getAttribute('aria-label'),
      el.getAttribute && el.getAttribute('title'),
      el.getAttribute && el.getAttribute('alt'),
      el.getAttribute && el.getAttribute('placeholder'),
      el.getAttribute && el.getAttribute('data-title'),
      el.getAttribute && el.getAttribute('data-name'),
      el.value,
      el.innerText,
      el.textContent,
    ];
    let t = bits.filter(Boolean).join(' ').replace(/\\s+/g, ' ').trim();
    if (t.length > 200) t = t.slice(0, 200);
    return t;
  }};
  const isClickish = (el) => {{
    if (!el || !el.tagName) return false;
    const tag = el.tagName.toLowerCase();
    if (['a', 'button', 'summary'].includes(tag)) return true;
    if (tag === 'input') {{
      const ty = (el.type || '').toLowerCase();
      return ['button', 'submit', 'image', 'checkbox', 'radio'].includes(ty) || ty === '';
    }}
    const role = (el.getAttribute && (el.getAttribute('role') || '')) || '';
    if (['button', 'link', 'tab', 'menuitem', 'option', 'checkbox', 'switch'].includes(role)) return true;
    if (el.onclick || (el.getAttribute && el.getAttribute('onclick'))) return true;
    if (el.getAttribute && el.getAttribute('tabindex') != null) return true;
    // Speed dials / tiles often use div/span with short labels
    if (['div', 'span', 'li', 'img', 'yt-formatted-string'].includes(tag)) {{
      const t = labelOf(el);
      return t.length > 0 && t.length <= 80;
    }}
    return !!(el.getAttribute && (el.getAttribute('aria-label') || el.getAttribute('title')));
  }};
  for (const el of all) {{
    if (!isClickish(el)) continue;
    const t = labelOf(el);
    if (!t || t.length > 200) continue;
    const key = t.slice(0, 80) + '|' + ((el.href || '') + '|' + el.tagName);
    if (seen.has(key)) continue;
    seen.add(key);
    items.push({{el, title: t, href: el.href || '', video: false}});
  }}
  let best = null, bestScore = -1;
  const samples = [];
  for (const it of items) {{
    let score = scoreText((it.title || '').toLowerCase());
    // Prefer href host match: "click on youtube" → link to youtube.com
    try {{
      if (it.href && needle.length > 2) {{
        const u = new URL(it.href, location.href);
        const host = (u.hostname || '').replace(/^www\\./, '').toLowerCase();
        if (host.includes(needle) || needle.includes(host.split('.')[0])) score = Math.max(score, 72);
        if (u.href.toLowerCase().includes(needle)) score = Math.max(score, 60);
      }}
    }} catch (e) {{}}
    if (it.video && score > 0) score += 8;
    if (score > 0 && samples.length < 8) samples.push((it.title || '').slice(0, 40));
    if (score > bestScore) {{ bestScore = score; best = it; }}
  }}
  if (!best || bestScore < 12) {{
    return {{
      ok:false,
      error:'no matching clickable text',
      tried: needle,
      candidates: items.length,
      page: pageUrl,
      pageTitle: pageTitle,
      samples: samples.slice(0, 6)
    }};
  }}
  best.el.scrollIntoView({{block:'center', inline:'nearest'}});
  try {{ best.el.focus && best.el.focus(); }} catch (e) {{}}
  best.el.click();
  return {{
    ok:true,
    via: best.video ? 'video-title' : 'text',
    text: (best.title || '').slice(0, 120),
    href: best.href || '',
    score: bestScore,
    page: pageUrl
  }};
}})()""",
        )
        # On YouTube, if generic click missed, try dedicated video picker
        url = str(page.get("url") or "")
        if (
            isinstance(result, dict)
            and not result.get("ok")
            and "youtube.com" in url
            and text
        ):
            played = _play_on_page(client, title=text, query_hint=text)
            if isinstance(played, dict) and played.get("ok"):
                return {
                    "ok": True,
                    "via": "play_video_fallback",
                    "text": played.get("title") or text,
                    "href": played.get("href") or "",
                    "score": played.get("score"),
                    "detail": played,
                }
        return result

    # Use the active/first normal tab — never force YouTube for generic "click on X"
    ok, data, err = _with_page(_do, tab=tab, prefer_url_substr=None)
    if not ok:
        return ToolResult(success=False, error=err or "Click failed")
    if isinstance(data, dict) and not data.get("ok", True):
        tried = str(data.get("tried") or text or "")
        page = str(data.get("page") or data.get("pageTitle") or "")
        samples = data.get("samples") or []
        bits = [str(data.get("error") or "Click failed")]
        if tried:
            bits.append(f"tried {tried!r}")
        if page:
            bits.append(f"on {page[:100]}")
        if samples:
            bits.append("seen: " + ", ".join(repr(s) for s in samples[:5]))
        # Known site name with no DOM hit → open that site (not a fake click)
        low = re.sub(r"^(the\s+|a\s+)", "", (text or "").lower().strip())
        site_fallback = resolve_navigate_url(low) if low else None
        # Only for short site-like phrases (avoid "click on search" → bogus URL)
        if site_fallback and (
            low in _SITE_ALIASES
            or low in {"www.youtube", "m.youtube"}
            or (low.endswith(".com") and " " not in low)
        ):
            nav = action_navigate(site_fallback)
            if nav.success:
                return ToolResult(
                    success=True,
                    data={
                        "message": (
                            f"No clickable {text!r} on this page — opened {site_fallback} instead"
                        ),
                        "action": "click",
                        "via": "navigate-fallback",
                        "url": site_fallback,
                        "detail": data,
                    },
                    confidence=0.7,
                )
        return ToolResult(success=False, error="; ".join(bits))
    label = ""
    if isinstance(data, dict):
        label = str(data.get("text") or text or selector or "")
    return ToolResult(
        success=True,
        data={
            "message": f"Clicked {label!r}" if label else "Clicked",
            "action": "click",
            "detail": data,
        },
        confidence=0.75,
    )


def _youtube_search_url(query: str) -> str:
    return "https://www.youtube.com/results?search_query=" + urllib.parse.quote(
        query
    )


def _google_search_url(query: str) -> str:
    return "https://www.google.com/search?q=" + urllib.parse.quote(query)


def action_search(
    query: str,
    *,
    site: str = "auto",
    play: bool = False,
    index: int | None = None,
    title: str | None = None,
    tab: str | int | None = None,
) -> ToolResult:
    query = (query or "").strip()
    if not query:
        return ToolResult(success=False, error="Need a search query")
    site = (site or "auto").lower().strip()
    if site in {"yt", "you tube"}:
        site = "youtube"
    if site in {"goog", "web"}:
        site = "google"

    prefer = None
    if site == "youtube":
        prefer = "youtube.com"
    elif site == "google":
        prefer = "google."

    def _do(client: _WsClient, page: dict[str, Any]) -> dict[str, Any]:
        url = str(page.get("url") or "")
        use_site = site
        if use_site == "auto":
            if "youtube.com" in url:
                use_site = "youtube"
            elif "google." in url:
                use_site = "google"
            else:
                use_site = "youtube" if play else "google"

        if use_site == "youtube":
            target = _youtube_search_url(query)
        elif use_site == "current":
            # Try common search boxes then fall back to Google
            q = _js_str(query)
            filled = _evaluate(
                client,
                f"""(() => {{
  const sel = [
    'input#search', 'input[name="search_query"]',
    'input[name="q"]', 'input[type="search"]', 'textarea[name="q"]'
  ];
  for (const s of sel) {{
    const el = document.querySelector(s);
    if (!el) continue;
    el.focus();
    el.value = {q};
    el.dispatchEvent(new Event('input', {{bubbles:true}}));
    const form = el.form;
    if (form) {{ form.submit(); return 'form'; }}
    el.dispatchEvent(new KeyboardEvent('keydown', {{key:'Enter', keyCode:13, bubbles:true}}));
    return 'enter';
  }}
  return null;
}})()""",
            )
            if not filled:
                target = _google_search_url(query)
                _navigate(client, target)
                use_site = "google"
            else:
                time.sleep(1.0)
                target = str(_evaluate(client, "location.href") or url)
        else:
            target = _google_search_url(query)

        if use_site != "current":
            _navigate(client, target)
            time.sleep(1.5 if use_site == "youtube" else 1.0)

        played = None
        if play or index is not None or title:
            played = _play_on_page(
                client,
                index=index or 1,
                title=title,
                query_hint=query,
            )
        return {
            "site": use_site,
            "url": target if use_site != "current" else str(
                _evaluate(client, "location.href") or ""
            ),
            "played": played,
        }

    ok, data, err = _with_page(
        _do, tab=tab, prefer_url_substr=prefer, create_if_missing=True
    )
    if not ok:
        # Soft-open search results when CDP can't attach (browser already open)
        use_site = site if site not in {"auto", "current"} else (
            "youtube" if play else "google"
        )
        if use_site == "youtube":
            soft_url = _youtube_search_url(query)
        else:
            soft_url = _google_search_url(query)
        soft = _open_url_without_cdp(soft_url, cdp_error=err)
        if soft.success and isinstance(soft.data, dict):
            soft.data.update(
                {
                    "message": (
                        f"Searched {use_site} for {query!r} (opened without control). "
                        "Close the browser completely, then retry for play/scroll."
                    ),
                    "query": query,
                    "site": use_site,
                    "action": "search",
                    "play_skipped": bool(play),
                }
            )
        return soft

    site_used = (data or {}).get("site") or site
    played = (data or {}).get("played")
    msg = f"Searched {site_used} for {query!r}"
    if isinstance(played, dict) and played.get("ok"):
        msg += f" — playing: {played.get('title') or 'video'}"
    elif play and isinstance(played, dict) and not played.get("ok"):
        msg += f" (couldn't auto-play: {played.get('error') or 'no match'})"

    return ToolResult(
        success=True,
        data={
            "message": msg,
            "query": query,
            "site": site_used,
            "url": (data or {}).get("url"),
            "played": played,
            "action": "search",
            "via": "cdp",
            "cdp": True,
        },
        confidence=0.85 if not play else 0.75,
    )


def _play_on_page(
    client: _WsClient,
    *,
    index: int | None = None,
    title: str | None = None,
    query_hint: str | None = None,
) -> dict[str, Any]:
    """Click a video on the current page (YouTube-aware) or play HTML5 video."""
    idx = int(index) if index is not None else None
    title_s = (title or query_hint or "").strip()
    title_js = _js_str(title_s.lower()) if title_s else "''"
    idx_js = "null" if idx is None else str(max(1, idx))

    return _evaluate(
        client,
        f"""(() => {{
  const wantTitle = {title_js};
  const wantIndex = {idx_js};

  // Already on a watch page — press play on the player
  const isWatch = /youtube\\.com\\/watch/.test(location.href)
    || /youtube\\.com\\/shorts\\//.test(location.href)
    || /youtu\\.be\\//.test(location.href);
  const video = document.querySelector('video');
  if (isWatch && video) {{
    try {{
      if (window.yt && yt.player && yt.player.getPlayerByElement) {{
        /* ignore */
      }}
    }} catch (e) {{}}
    const mp = document.getElementById('movie_player');
    try {{
      if (mp && typeof mp.playVideo === 'function') {{ mp.playVideo(); }}
      else {{ video.play(); }}
    }} catch (e) {{ video.play().catch(() => {{}}); }}
    const t = (document.title || '').replace(/\\s*-\\s*YouTube\\s*$/i, '').trim();
    return {{ok:true, via:'player', title:t}};
  }}

  // Collect video links (YouTube results / home / related / shorts shelf)
  const nodes = Array.from(document.querySelectorAll(
    'ytd-video-renderer, ytd-rich-item-renderer, ytd-rich-grid-media, ' +
    'ytd-compact-video-renderer, ytd-playlist-video-renderer, ' +
    'ytd-grid-video-renderer, ytd-reel-item-renderer, ' +
    'a#video-title, a#video-title-link, a#thumbnail, ' +
    'a.yt-simple-endpoint[href*="/watch"], a.yt-simple-endpoint[href*="/shorts/"]'
  ));
  const items = [];
  const seen = new Set();
  for (const n of nodes) {{
    let a = n;
    if (n.tagName !== 'A') {{
      a = n.querySelector('a#video-title, a#video-title-link, a#thumbnail, a[href*="/watch"]');
    }}
    if (!a || !a.href) continue;
    if (!/\\/watch|\\/shorts\\//.test(a.href)) continue;
    const href = a.href.split('&')[0];
    if (seen.has(href)) continue;
    seen.add(href);
    let t = (a.getAttribute('title') || a.innerText || a.textContent || '').trim();
    if (!t && n.querySelector) {{
      const tEl = n.querySelector('#video-title, #video-title-link, yt-formatted-string');
      if (tEl) t = (tEl.getAttribute('title') || tEl.innerText || '').trim();
    }}
    items.push({{el: a, title: t, href}});
  }}

  // Generic: any link that looks like a video
  if (!items.length) {{
    for (const a of document.querySelectorAll('a[href]')) {{
      const h = a.href || '';
      if (!/\\/watch|vimeo|dailymotion|\\/video/.test(h)) continue;
      const t = (a.getAttribute('title') || a.innerText || '').trim();
      if (t.length < 2) continue;
      if (seen.has(h)) continue;
      seen.add(h);
      items.push({{el: a, title: t, href: h}});
    }}
  }}

  if (!items.length) {{
    if (video) {{
      try {{ video.play(); }} catch (e) {{}}
      return {{ok:true, via:'html5-video', title: document.title || ''}};
    }}
    return {{ok:false, error:'no videos found on page'}};
  }}

  let pick = null;
  let pickScore = 0;
  if (wantTitle) {{
    let best = null, bestScore = -1;
    const parts = wantTitle.split(/\\s+/).filter(w => w.length > 1);
    for (const it of items) {{
      const tl = (it.title || '').toLowerCase();
      let score = 0;
      if (tl === wantTitle) score = 100;
      else if (tl.includes(wantTitle)) score = 70 + Math.min(20, wantTitle.length);
      else if (wantTitle.includes(tl) && tl.length > 2) score = 45;
      else if (parts.length) {{
        let hits = 0;
        for (const w of parts) {{
          if (tl.includes(w)) hits += 1;
          else if (w.length > 3 && tl.split(/\\s+/).some(t => t.startsWith(w.slice(0, Math.max(3, w.length - 1))))) hits += 0.6;
        }}
        score = (hits / parts.length) * 55;
      }}
      if (score > bestScore) {{ bestScore = score; best = it; }}
    }}
    // Accept imperfect titles (partial words / wrong order) down to ~15
    if (best && bestScore >= 15) {{ pick = best; pickScore = bestScore; }}
  }}
  if (!pick && wantIndex != null) {{
    const i = Math.max(1, wantIndex) - 1;
    pick = items[i] || null;
  }}
  // Only default to first video when no title was requested
  if (!pick && !wantTitle) pick = items[0];
  if (!pick) {{
    return {{ok:false, error:'no video matching title', want: wantTitle, count: items.length}};
  }}

  pick.el.scrollIntoView({{block:'center', inline:'nearest'}});
  pick.el.click();
  return {{ok:true, via:'click', title: pick.title || '', href: pick.href || '', count: items.length, score: pickScore}};
}})()""",
    )


def action_play_video(
    *,
    index: int | None = None,
    title: str | None = None,
    query: str | None = None,
    tab: str | int | None = None,
) -> ToolResult:
    """Play a video on the current page, or search YouTube then play."""
    title = (title or "").strip() or None
    query = (query or "").strip() or None

    # If user gave a name and we're not necessarily on results — search + play
    if query and not title:
        title = query

    def _do(client: _WsClient, page: dict[str, Any]) -> dict[str, Any]:
        url = str(page.get("url") or "")
        # Need a YouTube surface for "play the Nth video"
        if index is not None and "youtube.com" not in url:
            _navigate(client, "https://www.youtube.com")
            time.sleep(2.0)
            url = str(_evaluate(client, "location.href") or url)
        # Named video → search results
        if (title or query) and "youtube.com/watch" not in url:
            on_results = "youtube.com/results" in url
            q = query or title or ""
            if q and not on_results:
                _navigate(client, _youtube_search_url(q))
                time.sleep(2.0)
                url = str(_evaluate(client, "location.href") or url)

        played: dict[str, Any] = {"ok": False, "error": "no videos found on page"}
        for attempt in range(4):
            played = _play_on_page(
                client,
                index=index,
                title=title,
                query_hint=query,
            )
            if isinstance(played, dict) and played.get("ok"):
                break
            # SPA still loading / consent wall — wait and retry
            time.sleep(1.0 + attempt * 0.4)
            try:
                _evaluate(
                    client,
                    "window.scrollBy(0, Math.min(600, window.innerHeight||600))",
                )
            except Exception:  # noqa: BLE001
                pass
        return {"played": played, "url": str(_evaluate(client, "location.href") or url)}

    prefer = "youtube.com" if (title or query or index) else None
    ok, data, err = _with_page(
        _do, tab=tab, prefer_url_substr=prefer, create_if_missing=True
    )
    if not ok:
        return ToolResult(success=False, error=err or "Play failed")

    played = (data or {}).get("played")
    if not isinstance(played, dict) or not played.get("ok"):
        err_m = ""
        if isinstance(played, dict):
            err_m = str(played.get("error") or "")
        hint = ""
        if index is not None:
            hint = (
                " Try: open youtube → search for something → play the 6th video "
                "(needs a results/home feed with video cards)."
            )
        return ToolResult(
            success=False,
            error=(err_m or "Couldn't find a video to play on the page") + hint,
        )

    vtitle = str(played.get("title") or title or query or "video")
    return ToolResult(
        success=True,
        data={
            "message": f"Playing: {vtitle}",
            "title": vtitle,
            "via": played.get("via"),
            "url": (data or {}).get("url"),
            "action": "play_video",
            "detail": played,
        },
        confidence=0.8,
    )


def action_media_transport(
    action: str,
    *,
    tab: str | int | None = None,
) -> ToolResult:
    action = (action or "").lower().strip()
    if action in {"play", "resume"}:
        js = """(() => {
  const v = document.querySelector('video');
  const mp = document.getElementById('movie_player');
  try {
    if (mp && typeof mp.playVideo === 'function') { mp.playVideo(); return 'yt-play'; }
    if (v) { v.play(); return 'video-play'; }
  } catch (e) {}
  return 'none';
})()"""
        label = "Play"
    elif action in {"pause"}:
        js = """(() => {
  const v = document.querySelector('video');
  const mp = document.getElementById('movie_player');
  try {
    if (mp && typeof mp.pauseVideo === 'function') { mp.pauseVideo(); return 'yt-pause'; }
    if (v) { v.pause(); return 'video-pause'; }
  } catch (e) {}
  return 'none';
})()"""
        label = "Pause"
    elif action in {"play_pause", "toggle"}:
        js = """(() => {
  const v = document.querySelector('video');
  const mp = document.getElementById('movie_player');
  try {
    if (mp && typeof mp.getPlayerState === 'function') {
      // 1 = playing
      if (mp.getPlayerState() === 1) { mp.pauseVideo(); return 'yt-pause'; }
      mp.playVideo(); return 'yt-play';
    }
    if (v) {
      if (v.paused) { v.play(); return 'video-play'; }
      v.pause(); return 'video-pause';
    }
  } catch (e) {}
  return 'none';
})()"""
        label = "Play/pause"
    elif action in {"mute", "unmute"}:
        js = """(() => {
  const v = document.querySelector('video');
  const mp = document.getElementById('movie_player');
  try {
    if (mp && typeof mp.isMuted === 'function') {
      if (mp.isMuted()) { mp.unMute(); return 'yt-unmute'; }
      mp.mute(); return 'yt-mute';
    }
    if (v) { v.muted = !v.muted; return v.muted ? 'muted' : 'unmuted'; }
  } catch (e) {}
  return 'none';
})()"""
        label = "Mute toggle"
    elif action in {"fullscreen", "full_screen"}:
        js = """(() => {
  const v = document.querySelector('video');
  const mp = document.getElementById('movie_player');
  try {
    if (mp && typeof mp.setFullscreen === 'function') { mp.setFullscreen(true); return 'yt-fs'; }
    if (v && v.requestFullscreen) { v.requestFullscreen(); return 'fs'; }
  } catch (e) {}
  return 'none';
})()"""
        label = "Fullscreen"
    else:
        return ToolResult(success=False, error=f"Unknown media action {action!r}")

    def _do(client: _WsClient, _page: dict[str, Any]) -> Any:
        return _evaluate(client, js)

    ok, data, err = _with_page(_do, tab=tab, prefer_url_substr="youtube.com")
    if not ok:
        return ToolResult(success=False, error=err or f"{label} failed")
    if data == "none":
        return ToolResult(
            success=False,
            error="No video player found on the page. Open a video first.",
        )
    return ToolResult(
        success=True,
        data={"message": f"{label} (page video)", "action": action, "via": data},
        confidence=0.8,
    )


def action_eval(expression: str, *, tab: str | int | None = None) -> ToolResult:
    expression = (expression or "").strip()
    if not expression:
        return ToolResult(success=False, error="Need a JS expression")

    def _do(client: _WsClient, _page: dict[str, Any]) -> Any:
        return _evaluate(client, expression)

    ok, data, err = _with_page(_do, tab=tab)
    if not ok:
        return ToolResult(success=False, error=err or "Eval failed")
    return ToolResult(
        success=True,
        data={
            "message": f"Result: {data!r}"[:500],
            "value": data,
            "action": "eval",
        },
        confidence=0.85,
    )


# ---------------------------------------------------------------------------
# Tool
# ---------------------------------------------------------------------------


def _session_mode_delta(mode: str | None) -> Any:
    """Conversation delta for light B2 activity mode."""
    from bolt.types import StateDelta

    if not mode:
        return StateDelta()
    return StateDelta(
        conversation={
            "session_mode": mode,
            "session_mode_at": time.time(),
        }
    )


def _with_session_mode(result: ToolResult, mode: str | None) -> ToolResult:
    if not result.success or not mode:
        return result
    # Prefix short mode tag so voice/text feedback is clear
    if isinstance(result.data, dict) and result.data.get("message"):
        tag = {"youtube": "YouTube", "web": "Web", "spotify": "Spotify"}.get(
            mode, mode
        )
        msg = str(result.data["message"])
        if not msg.startswith(f"{tag} ·") and not msg.startswith(f"{tag}:"):
            result.data["message"] = f"{tag} · {msg}"
        result.data["session_mode"] = mode
    result.state_delta = _session_mode_delta(mode)
    return result


def _infer_mode_from_action(
    action: str,
    *,
    url: str = "",
    site: str = "",
    query: str = "",
) -> str | None:
    a = (action or "").lower()
    u = (url or query or "").lower()
    s = (site or "").lower()
    if a in {"open_channel", "channel", "go_channel"}:
        return "youtube"
    if a == "search":
        if s in {"youtube", "yt"}:
            return "youtube"
        if s in {"google", "web"}:
            return "web"
        if s == "auto":
            return None  # leave to URL after search; keep prior mode
        return None
    if a in {"navigate", "goto", "go", "open", "new_tab"}:
        if "youtube" in u or u in {"youtube.com", "youtu.be", "yt"}:
            return "youtube"
        if "google." in u or u in {"google.com", "google"}:
            return "web"
        return None
    if a in {"play_video"} or (a == "play" and (query or site)):
        return "youtube"
    return None


class BrowserControlTool(Tool):
    """Control Chromium browsers via CDP (user's Chrome/Opera/Edge + YouTube helpers)."""

    name = "browser_control"
    provider_id = "cdp"
    capabilities = [Capability.CONTROL_BROWSER]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(network=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        action = str(params.get("action") or "").lower().strip()
        if action in {
            "list_tabs",
            "tabs",
            "status",
            "scroll",
            "back",
            "forward",
            "reload",
            "refresh",
            "play",
            "pause",
            "play_pause",
            "mute",
            "unmute",
            "fullscreen",
            "play_video",
            "new_tab",
            "activate_tab",
            "focus_tab",
        }:
            return True
        if action in {"open_channel", "channel", "go_channel"}:
            return bool(
                params.get("name")
                or params.get("query")
                or params.get("channel")
                or params.get("q")
            )
        if action in {"navigate", "goto", "go", "open"}:
            return bool(params.get("url") or params.get("query"))
        if action in {"search"}:
            return bool(params.get("query") or params.get("q") or params.get("text"))
        if action in {"type", "type_text"}:
            return bool(params.get("text") or params.get("query"))
        if action in {"click"}:
            return bool(
                params.get("text")
                or params.get("query")
                or params.get("selector")
                or params.get("name")
            )
        if action in {"eval", "evaluate", "js"}:
            return bool(params.get("expression") or params.get("code") or params.get("js"))
        # Default: play_video if title/query/index present
        return bool(
            params.get("query")
            or params.get("title")
            or params.get("index")
            or params.get("url")
        )

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return (
            "Need a browser action. Examples: scroll down, list browser tabs, "
            "go to youtube.com, search for cats on youtube and play, "
            "play the first video, pause the video, type hello"
        )

    def execute(self, params: dict[str, Any]) -> ToolResult:
        action = str(params.get("action") or "status").lower().strip()
        tab = params.get("tab") or params.get("tab_index") or params.get("target")
        if isinstance(tab, str) and tab.isdigit():
            tab = int(tab)

        query = str(
            params.get("query") or params.get("q") or params.get("name") or ""
        ).strip()
        text = str(params.get("text") or "").strip()
        url = str(params.get("url") or "").strip()
        title = str(params.get("title") or "").strip() or None
        site = str(params.get("site") or params.get("service") or "auto").lower()
        selector = str(params.get("selector") or params.get("css") or "").strip() or None
        direction = str(params.get("direction") or "down").lower()
        amount = params.get("amount") or params.get("pixels")
        index = params.get("index") or params.get("n") or params.get("number")
        if index is not None:
            try:
                index = int(index)
            except (TypeError, ValueError):
                index = None
        play = bool(params.get("play"))
        submit = bool(params.get("submit") or params.get("enter"))

        try:
            if action in {"list_tabs", "tabs"}:
                result = action_list_tabs()
            elif action == "status":
                result = action_status()
            elif action in {"navigate", "goto", "go", "open"}:
                result = action_navigate(url or query, tab=tab)
            elif action in {"open_channel", "channel", "go_channel"}:
                ch = str(
                    params.get("name")
                    or params.get("channel")
                    or query
                    or text
                    or ""
                ).strip()
                result = action_open_channel(ch, tab=tab)
            elif action == "new_tab":
                result = action_new_tab(url or query or "about:blank")
            elif action in {"activate_tab", "focus_tab"}:
                if tab is None and query:
                    tab = query
                if tab is None:
                    return ToolResult(success=False, error="Need tab number or title")
                result = action_activate_tab(tab)
            elif action == "scroll":
                if amount is not None:
                    try:
                        amount = int(amount)
                    except (TypeError, ValueError):
                        amount = None
                result = action_scroll(direction, amount=amount, tab=tab)
            elif action == "back":
                result = action_back_forward("back", tab=tab)
            elif action == "forward":
                result = action_back_forward("forward", tab=tab)
            elif action in {"reload", "refresh"}:
                result = action_reload(tab=tab)
            elif action in {"type", "type_text"}:
                result = action_type(text or query, submit=submit, tab=tab)
            elif action == "click":
                result = action_click(
                    text=text or query or title,
                    selector=selector,
                    tab=tab,
                )
            elif action == "search":
                result = action_search(
                    query or text,
                    site=site,
                    play=play or bool(params.get("play_first")),
                    index=index,
                    title=title,
                    tab=tab,
                )
            elif action == "play_video":
                result = action_play_video(
                    index=index,
                    title=title,
                    query=query or text or None,
                    tab=tab,
                )
            elif action in {
                "play",
                "pause",
                "play_pause",
                "mute",
                "unmute",
                "fullscreen",
            }:
                if action == "play" and (query or title or index):
                    result = action_play_video(
                        index=index,
                        title=title,
                        query=query or None,
                        tab=tab,
                    )
                else:
                    result = action_media_transport(action, tab=tab)
            elif action in {"eval", "evaluate", "js"}:
                expr = str(
                    params.get("expression")
                    or params.get("code")
                    or params.get("js")
                    or ""
                )
                result = action_eval(expr, tab=tab)
            elif url:
                result = action_navigate(url, tab=tab)
            elif query:
                result = action_play_video(
                    query=query, title=title, index=index, tab=tab
                )
            else:
                return ToolResult(
                    success=False, error=f"Unknown browser action {action!r}"
                )

            mode = _infer_mode_from_action(
                action, url=url or query, site=site, query=query
            )
            # Infer from result URL (search auto, navigate, scroll tab title)
            if result.success and isinstance(result.data, dict):
                ru = str(
                    result.data.get("url")
                    or result.data.get("title")
                    or ""
                ).lower()
                if mode is None:
                    if "youtube" in ru:
                        mode = "youtube"
                    elif "google." in ru or ru.startswith("google"):
                        mode = "web"
            return _with_session_mode(result, mode)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))

    def verify(self, params: dict[str, Any], result: ToolResult) -> VerificationResult:
        if not result.success:
            return VerificationResult(ok=False, message=result.error)
        return VerificationResult(
            ok=True,
            confidence=result.confidence,
            signals=["cdp_action"],
            unknown=True,
        )
