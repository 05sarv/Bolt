"""Web search / open — fastest installed browser (Google by default)."""

from __future__ import annotations

import os
import subprocess
import sys
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolRequirements, ToolResult

_ENGINES = {
    "google": "https://www.google.com/search?q=",
    "duckduckgo": "https://duckduckgo.com/?q=",
    "ddg": "https://duckduckgo.com/?q=",
}
_DEFAULT_ENGINE = "google"


def _browser_candidates() -> list[Path]:
    """Ordered: Chrome → Edge → Brave → Firefox (fast common installs)."""
    local = Path(os.environ.get("LOCALAPPDATA") or "")
    pf = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
    pf86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
    paths = [
        pf / "Google" / "Chrome" / "Application" / "chrome.exe",
        pf86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        local / "Google" / "Chrome" / "Application" / "chrome.exe",
        pf / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        pf / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        pf86 / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        local / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        pf / "Mozilla Firefox" / "firefox.exe",
        pf86 / "Mozilla Firefox" / "firefox.exe",
    ]
    return [p for p in paths if p.is_file()]


def open_in_browser(url: str) -> tuple[bool, str]:
    """Open URL in the first available browser. Returns (ok, how)."""
    url = (url or "").strip()
    if not url:
        return False, "empty url"

    if sys.platform == "win32":
        for exe in _browser_candidates():
            try:
                subprocess.Popen(
                    [str(exe), url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True, exe.stem.lower()
            except OSError:
                continue

    try:
        if webbrowser.open(url):
            return True, "default"
    except Exception:  # noqa: BLE001
        pass
    return False, "none"


def search_url(query: str, engine: str | None = None) -> str:
    engine = (engine or _DEFAULT_ENGINE).lower().strip()
    if engine == "bing":
        engine = _DEFAULT_ENGINE
    base = _ENGINES.get(engine, _ENGINES[_DEFAULT_ENGINE])
    return base + urllib.parse.quote(query)


def open_browser_search(query: str, engine: str | None = None) -> ToolResult:
    """Open a web search for query in the fastest available browser."""
    query = (query or "").strip()
    if not query:
        return ToolResult(success=False, error="Need a search query")
    engine = (engine or _DEFAULT_ENGINE).lower().strip()
    if engine == "bing":
        engine = _DEFAULT_ENGINE
    url = search_url(query, engine)
    ok, via = open_in_browser(url)
    if not ok:
        return ToolResult(
            success=False,
            error="Couldn't open a browser. Install Chrome/Edge or set a default browser.",
        )
    eng_name = "Google" if engine == "google" else engine
    return ToolResult(
        success=True,
        data={
            "message": f"Searching {eng_name} for {query!r} ({via})",
            "url": url,
            "query": query,
            "engine": engine if engine in _ENGINES else _DEFAULT_ENGINE,
            "browser": via,
            "via": "browser-search",
        },
        confidence=0.95,
    )


class SearchWebTool(Tool):
    name = "search_web"
    provider_id = "browser"
    capabilities = [Capability.SEARCH_WEB]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(network=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("query"))

    def execute(self, params: dict[str, Any]) -> ToolResult:
        query = str(params["query"]).strip()
        engine = str(params.get("engine") or _DEFAULT_ENGINE)

        # If Bolt's CDP browser is already open, search there so follow-ups
        # (scroll / play) hit the same window. site=auto uses YouTube when the
        # active tab is youtube.com (after "open youtube"), else Google.
        try:
            from bolt.tools.browser import BrowserControlTool, cdp_available

            if cdp_available():
                site = "auto" if engine in {_DEFAULT_ENGINE, "google"} else "google"
                result = BrowserControlTool().execute(
                    {
                        "action": "search",
                        "query": query,
                        "site": site,
                    }
                )
                if result.success:
                    if isinstance(result.data, dict):
                        result.data.setdefault("via", "cdp")
                        result.data.setdefault("engine", engine)
                    return result
        except Exception:  # noqa: BLE001
            pass

        result = open_browser_search(query, engine=engine)
        if result.success:
            import time

            from bolt.types import StateDelta

            result.state_delta = StateDelta(
                conversation={
                    "session_mode": "web",
                    "session_mode_at": time.time(),
                }
            )
            if isinstance(result.data, dict):
                result.data["session_mode"] = "web"
        return result
