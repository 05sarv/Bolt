"""Understanding: fast rules + optional Ollama (Phi-4 Mini) for natural language."""

from __future__ import annotations

import json
import re
from typing import Any

from bolt.llm import LLMBackend, NullLLM
from bolt.selection import try_selection_intent
from bolt.state import BoltState
from bolt.types import Capability, Intent, PlannerLevel

# Confidence at/above this skips the LLM (exact command patterns).
RULE_CONFIDENCE_THRESHOLD = 0.9

# How many LLM exchanges to keep before wiping context (fresh start).
LLM_MEMORY_MAX_TURNS = 3

_SYSTEM = """You are Bolt's language understanding layer.
Map the user's natural language request to ONE capability and parameters.
You never execute actions yourself. Output JSON only.

Valid capabilities and typical params:
- LaunchApplication: {"name": "app name"}
- OpenUrl: {"url": "https://..."}
- OpenFolder: {"path": "C:\\\\..."}
- OpenKnownFolder: {"name": "desktop"|"downloads"|"documents"|"pictures"|"music"|"videos"|"home"|"temp"}
- OpenDocument: {"path": "C:\\\\...\\\\file.ext"}
- WriteFile: {"text": "full document body to save", "folder"?: "desktop"|"desktop/notes"|"documents/work", "filename"?: "note.txt", "path"?: "full path"}
  // If the user asks to write a story/poem/essay/etc., put the FULL generated body in text
  // (not the brief). Prefer filename from "save as …". Example: story about a king → long story text.
- SearchWeb: {"query": "...", "engine"?: "google"|"duckduckgo"}
- SearchFiles: {"query"?: "name substring", "kind"?: "movies"|"series"|"shows"|"videos"|"photos"|"images"|"music"|"documents"|"pdfs", "root"?: "D:"|"d drive"|"downloads"|"C:\\\\...", "play"?: true, "season"?: 2, "episode"?: 8}
  // PC-wide or drive-scoped. "what movies/series on my pc" → kind. "find notes on d drive" → query+root.
  // Local play: "play walking dead s2 ep 8 on my pc" → play=true, query="walking dead", season=2, episode=8 (NOT Spotify).
- SearchFileContent: {"query": "text to find", "root"?: "path or drive"}
  // Search for specific text inside files (not just filename). E.g. find files containing 'hello'.
- ListWindows: {}
- ListProcesses: {}
- ListItems: {"kind": "capabilities"}
- SelectItem: {"index": 1, "action"?: "focus"|"open"|"close"|"minimize"|"maximize"}
  // 1-based pick from last list; index -1 = last; use "2", "the second one", "close 2", "minimize the first"
- FocusWindow: {"title": "partial window title"}
- CloseWindow: {"title": "partial window title"}
- MinimizeWindow: {"title": "partial window title"}
- MaximizeWindow: {"title": "partial window title"}
- ShowDesktop: {}
- ListDirectory: {"path": "downloads"|"desktop"|"D:"|"d drive"|"drives"|"C:\\\\..." }
- OpenSettings: {"name": "display"|"wifi"|"bluetooth"|"sound"|"update"|"network"|...}
- AdjustVolume: {"action": "up"|"down"|"mute"|"unmute"|"set", "level"?: 0-100}
- PlayMedia: {"action": "play_pause"|"next"|"previous"|"stop"}  // system media keys
- SearchMedia: {"query": "...", "service"?: "youtube"|"spotify"}
- ControlSpotify: {"action": "play_pause"|"next"|"previous"|"shuffle"|"repeat"|"search"|"library"|"play_item",
    "query"?: "...", "kind"?: "track"|"artist"|"album"|"playlist", "play"?: true}
  // Spotify desktop: transport, shuffle/repeat, search & play, library, play by artist/album/playlist
- ControlBrowser: {"action": "scroll"|"search"|"navigate"|"open_channel"|"play_video"|"play"|"pause"|"play_pause"|"click"|"type"|"list_tabs"|"back"|"forward"|"reload"|"new_tab"|"activate_tab"|"status",
    "query"?: "...", "url"?: "...", "name"?: "channel name", "direction"?: "down"|"up"|"top"|"bottom", "index"?: 1,
    "title"?: "...", "site"?: "youtube"|"google"|"current"|"auto", "text"?: "...", "play"?: true, "tab"?: 1}
  // CDP browser: open youtube, go to youtube, open X's channel on youtube, scroll, play first video, search+play
- GetSystemInfo: {}
- GetBattery: {}
- GetDiskSpace: {}
- GetNetworkInfo: {}
- GetTime: {}
- ClipboardGet: {}
- ClipboardSet: {"text": "..."}
- Notify: {"message": "...", "delay_seconds"?: 0}
- EmptyRecycleBin: {"confirmed": false}
- AdjustBrightness: {"action": "up"|"down"|"set", "level"?: 0-100}
- KillProcess: {"name": "process.exe"} or {"pid": 1234}
- RunShell: {"command": "..."}
- LockWorkstation: {}
- Sleep: {}
- Shutdown: {}
- Restart: {}
- TakeScreenshot: {}
- Echo: {"text": "message to show the user"}
For multi-step (open X and search Y; open notepad type X save on desktop), you may set
params._plan_steps as a list of {"capability": "...", "params": {}} objects and set
capability to the first step's name. Prefer WriteFile + OpenDocument for "type and save".

If the user is only chatting or the request is unclear/ambiguous, use Echo with a short
clarifying question (do not guess). Suggest they rephrase or type help.

Respond with JSON:
{
  "capability": "CapabilityName",
  "params": {},
  "confidence": 0.0-1.0,
  "reason": "short"
}
"""


# Light session mode (B2) — expires after idle so it never becomes long-term memory
SESSION_MODE_TTL_SEC = 15 * 60  # 15 minutes


def get_session_mode(state: BoltState | None) -> str | None:
    """Return active session mode (youtube|web|spotify) or None if expired/unset."""
    if state is None:
        return None
    mode = state.conversation.session_mode
    if not mode:
        return None
    at = state.conversation.session_mode_at
    if at is not None:
        import time

        try:
            if time.time() - float(at) > SESSION_MODE_TTL_SEC:
                state.conversation.clear_session_mode()
                return None
        except (TypeError, ValueError):
            pass
    return str(mode).strip().lower() or None


def apply_session_mode(intent: Intent, text: str, state: BoltState | None) -> Intent:
    """Rewrite short ambiguous commands using light activity mode (B2).

    Example: after Open YouTube, bare "Search Ken" → YouTube search (not Google).
    Explicit site words always win. Does not build full conversation memory.
    """
    mode = get_session_mode(state)
    if not mode or intent.capability is None:
        return intent

    lower = normalize_command(text)
    # Explicit leave / switch
    if lower in {
        "leave youtube",
        "exit youtube mode",
        "clear mode",
        "reset mode",
        "leave youtube mode",
    }:
        if state is not None:
            state.conversation.clear_session_mode()
        return Intent(
            raw=intent.raw,
            capability=Capability.ECHO,
            params={"text": "Mode cleared."},
            confidence=1.0,
        )

    # Bare "search X" / "look up X" while in YouTube mode → CDP YouTube search
    if mode == "youtube" and intent.capability == Capability.SEARCH_WEB:
        # Don't steal explicit Google / DDG
        if re.match(r"^(?:google|duckduckgo|ddg)\s+", lower):
            return intent
        if re.search(r"\b(?:on|in|inside)\s+google\b", lower):
            return intent
        engine = str(intent.params.get("engine") or "google").lower()
        if engine in {"duckduckgo", "ddg"}:
            return intent
        # Only rewrite plain search/look-up (not "web search …" forced elsewhere)
        if re.match(r"^(?:search|look\s+up|lookup)\s+(.+)$", lower):
            q = str(intent.params.get("query") or "").strip()
            if q:
                return Intent(
                    raw=intent.raw,
                    capability=Capability.CONTROL_BROWSER,
                    params={
                        "action": "search",
                        "query": q,
                        "site": "youtube",
                        "play": False,
                    },
                    confidence=1.0,
                )

    # Bare "search X" while in web mode stays SearchWeb (already correct)
    return intent


def normalize_command(text: str) -> str:
    """Lowercase, strip trailing punctuation, collapse whitespace (for rules)."""
    t = text.strip().lower()
    # Preserve trailing drive letter "d:" / "c:\" (do not strip that colon)
    m_drive = re.search(r"(.*\b)([a-z]:)[/\\]?$", t)
    if m_drive:
        t = m_drive.group(1) + m_drive.group(2)
    else:
        t = re.sub(r"[!?.…,;:]+$", "", t).strip()
    t = re.sub(r"\s+", " ", t)
    return t


def try_clarify_intent(text: str, state: BoltState | None = None) -> Intent | None:
    """Ask instead of guessing on known ambiguous phrases."""
    raw = text.strip()
    lower = normalize_command(raw)
    state = state or BoltState()

    # Pronouns without a list / last selection
    pronoun_cmds = {
        "open it",
        "open that",
        "open this",
        "close it",
        "close that",
        "close this",
        "minimize it",
        "minimize that",
        "maximize it",
        "maximize that",
        "focus it",
        "focus that",
    }
    if lower in pronoun_cmds:
        if state.conversation.last_list or state.conversation.last_selected:
            return None  # selection layer handles
        return Intent(
            raw=raw,
            capability=Capability.ECHO,
            params={
                "text": (
                    "Which one? First list something — "
                    "e.g. 'list windows' or 'list downloads' — then say "
                    "'close 2' or 'open the first one'."
                )
            },
            confidence=1.0,
            planner_level=PlannerLevel.L0,
        )

    if lower in {"play it", "play that", "play this"}:
        return Intent(
            raw=raw,
            capability=Capability.ECHO,
            params={
                "text": (
                    "What should I play? Say 'play' for media play/pause, "
                    "or 'search media <song name>'."
                )
            },
            confidence=1.0,
        )

    if lower in {
        "open my project",
        "open project",
        "open the project",
        "launch my project",
    }:
        return Intent(
            raw=raw,
            capability=Capability.ECHO,
            params={
                "text": (
                    "Which project? Give a folder path "
                    "(open C:\\path\\to\\project) or name a known folder "
                    "(open downloads)."
                )
            },
            confidence=1.0,
        )

    if lower in {
        "launch the browser",
        "open the browser",
        "open browser",
        "start the browser",
        "launch browser",
    }:
        return Intent(
            raw=raw,
            capability=Capability.ECHO,
            params={
                "text": "Which browser — Chrome, Edge, or Firefox? Example: open chrome"
            },
            confidence=1.0,
        )

    if lower in {"open settings", "settings"}:
        # Root Settings is fine; still offer pages if user only said "settings"
        if lower == "settings":
            return Intent(
                raw=raw,
                capability=Capability.ECHO,
                params={
                    "text": (
                        "Open Windows Settings, or a page? "
                        "Try: open settings  |  wifi settings  |  bluetooth settings  |  display settings"
                    )
                },
                confidence=1.0,
            )

    return None


def _try_browser_intent(raw: str, lower: str) -> Intent | None:
    """CDP browser control: scroll, search, play video on page, tabs, navigate."""

    def _cb(action: str, **params: Any) -> Intent:
        return Intent(
            raw=raw,
            capability=Capability.CONTROL_BROWSER,
            params={"action": action, **params},
            confidence=1.0,
        )

    # --- List / status ---
    if lower in {
        "list browser tabs",
        "list tabs",
        "browser tabs",
        "show browser tabs",
        "show tabs",
        "what tabs are open",
        "what tabs do i have",
    }:
        return _cb("list_tabs")
    if lower in {
        "browser status",
        "cdp status",
        "browser ready",
    }:
        return _cb("status")

    # --- Open YouTube / bare sites (not LaunchApplication) ---
    if lower in {
        "open youtube",
        "open yt",
        "launch youtube",
        "start youtube",
        "open youtube.com",
        "go youtube",
        "youtube",
        "open the youtube",
        "open youtube app",
    }:
        return _cb("navigate", url="youtube.com")
    if lower in {
        "open google",
        "launch google",
        "go google",
        "open google.com",
    }:
        return _cb("navigate", url="google.com")

    # --- YouTube channel: "open ken's channel on youtube", STT "openken's channel…" ---
    if m := re.match(
        r"^(?:open|go\s+to|show|visit|open\s+up)\s+"
        r"(.+?)(?:'s)?\s+channel\s+(?:on|in)\s+(?:youtube|yt)$",
        lower,
    ):
        name = m.group(1).strip()
        name = re.sub(r"^(?:the\s+)", "", name).strip()
        if name:
            return _cb("open_channel", name=name, query=name)
    # STT often glues "Open Ken's" → "openken's"
    if m := re.match(
        r"^open\s*(.+?)(?:'s)?\s*channel\s+(?:on|in)\s+(?:youtube|yt)$",
        lower,
    ):
        name = m.group(1).strip()
        name = re.sub(r"^(?:the\s+)", "", name).strip()
        if name:
            return _cb("open_channel", name=name, query=name)
    if m := re.match(
        r"^(?:open|go\s+to|show|visit)\s+(?:the\s+)?(?:youtube\s+)?channel\s+"
        r"(.+?)(?:\s+on\s+(?:youtube|yt))?$",
        lower,
    ):
        name = m.group(1).strip()
        if name and name not in {"on", "in"}:
            return _cb("open_channel", name=name, query=name)
    if m := re.match(
        r"^(?:youtube\s+channel|channel\s+on\s+youtube)\s+(.+)$",
        lower,
    ):
        return _cb("open_channel", name=m.group(1).strip(), query=m.group(1).strip())

    # --- Scroll ---
    if m := re.match(
        r"^(?:(?:in\s+(?:the\s+)?browser|on\s+(?:the\s+)?(?:page|youtube)|browser)\s+)?"
        r"scroll\s+(down|up|top|bottom)(?:\s+(?:a\s+bit|more|page|alot|a\s+lot))?$",
        lower,
    ):
        return _cb("scroll", direction=m.group(1))
    if lower in {
        "scroll down",
        "scroll up",
        "scroll to top",
        "scroll to bottom",
        "page down",
        "page up",
    }:
        direction = "down"
        if "up" in lower and "top" not in lower:
            direction = "up"
        elif "top" in lower:
            direction = "top"
        elif "bottom" in lower:
            direction = "bottom"
        return _cb("scroll", direction=direction)
    if lower in {"scroll", "scroll page"}:
        return _cb("scroll", direction="down")

    # --- Back / forward / reload (short forms for YouTube / browser control) ---
    # Note: "next page" / "previous page" are PlayMedia (ebook page-turn when
    # Icecream Ebook Reader is open; otherwise browser forward/back).
    if lower in {
        "browser back",
        "go back in browser",
        "back in browser",
        "go back",
        "back",
        "browser go back",
        "youtube back",
        "go back on youtube",
        "back on youtube",
        "back in youtube",
    }:
        return _cb("back")
    if lower in {
        "browser forward",
        "go forward in browser",
        "go forward",
        "forward",
        "browser go forward",
        "forward on youtube",
    }:
        return _cb("forward")
    if lower in {
        "reload page",
        "reload the page",
        "refresh page",
        "refresh the page",
        "browser reload",
        "browser refresh",
        "reload",
        "refresh",
        "reload tab",
        "refresh tab",
        "reload the tab",
        "refresh the tab",
        "reload youtube",
        "refresh youtube",
        "reload the video",
        "refresh the video",
    }:
        return _cb("reload")

    # --- Navigate (bare names OK: youtube, google, reddit…) ---
    if m := re.match(
        r"^(?:(?:in\s+(?:the\s+)?browser|browser)\s+)?"
        r"(?:go\s+to|navigate\s+to|open\s+url|goto)\s+(\S+)$",
        lower,
    ):
        return _cb("navigate", url=m.group(1).strip())
    if m := re.match(
        r"^(?:browser\s+go\s+to|browser\s+open)\s+(\S+)$",
        lower,
    ):
        return _cb("navigate", url=m.group(1).strip())
    # "go youtube" / "go to yt" without "to"
    if m := re.match(r"^go\s+(?:to\s+)?(youtube|yt|google|reddit|github|netflix)$", lower):
        return _cb("navigate", url=m.group(1))

    # --- Tabs ---
    if m := re.match(
        r"^(?:switch\s+to|activate|focus)\s+(?:browser\s+)?tab\s+(\d+)$",
        lower,
    ):
        return _cb("activate_tab", tab=int(m.group(1)))
    if m := re.match(r"^tab\s+(\d+)$", lower):
        return _cb("activate_tab", tab=int(m.group(1)))
    if m := re.match(
        r"^(?:new\s+(?:browser\s+)?tab|open\s+new\s+tab)(?:\s+(?:to\s+|with\s+)?(\S+))?$",
        lower,
    ):
        url = (m.group(1) or "about:blank").strip()
        return _cb("new_tab", url=url)

    # --- Page video transport (not system media keys / not Spotify) ---
    if lower in {
        "pause the video",
        "pause video",
        "pause youtube",
        "pause the youtube",
    }:
        return _cb("pause")
    if lower in {
        "play the video",
        "resume the video",
        "resume video",
        "unpause video",
        "unpause the video",
    }:
        return _cb("play")
    if lower in {
        "play pause video",
        "toggle video",
        "toggle the video",
    }:
        return _cb("play_pause")
    if lower in {"mute the video", "mute video", "unmute the video", "unmute video"}:
        return _cb("mute" if "unmute" not in lower else "unmute")
    if lower in {"fullscreen video", "full screen video", "video fullscreen"}:
        return _cb("fullscreen")

    # --- Play Nth / titled video on page ---
    if m := re.match(
        r"^(?:play|click|open)\s+(?:the\s+)?"
        r"(first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th|\d+)(?:st|nd|rd|th)?"
        r"\s+video(?:\s+on\s+(?:the\s+)?(?:page|youtube))?$",
        lower,
    ):
        word = m.group(1)
        ordinals = {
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
        }
        idx = ordinals.get(word)
        if idx is None:
            try:
                idx = int(word)
            except ValueError:
                idx = 1
        return _cb("play_video", index=idx)

    if m := re.match(
        r"^(?:play|open)\s+video\s+(\d+)(?:\s+on\s+(?:the\s+)?(?:page|youtube))?$",
        lower,
    ):
        return _cb("play_video", index=int(m.group(1)))

    # "play <title> video" / "play the video <title>" / "play <title> on the page"
    if m := re.match(
        r"^(?:play|open)\s+(?:the\s+)?video\s+(?:called\s+|titled\s+|named\s+)?(.+?)"
        r"(?:\s+on\s+(?:the\s+)?(?:page|youtube))?$",
        lower,
    ):
        return _cb("play_video", title=m.group(1).strip(), query=m.group(1).strip())
    if m := re.match(
        r"^(?:play|open)\s+(.+?)\s+video(?:\s+on\s+(?:the\s+)?(?:page|youtube))?$",
        lower,
    ):
        name = m.group(1).strip()
        # Avoid stealing "play media" style or empty
        if name and name not in {"the", "a", "this", "that", "my"} and "spotify" not in name:
            # "first/second" already handled
            if name not in {
                "first",
                "second",
                "third",
                "fourth",
                "fifth",
            }:
                return _cb("play_video", title=name, query=name)
    if m := re.match(
        r"^(?:play|open)\s+(.+?)\s+on\s+(?:the\s+)?page$",
        lower,
    ):
        return _cb("play_video", title=m.group(1).strip(), query=m.group(1).strip())

    # --- Search (browser / youtube) and optional play ---
    # "search for X on/in/inside youtube and play" / "search ken youtube"
    if m := re.match(
        r"^(?:(?:in\s+(?:the\s+)?browser|browser)\s+)?"
        r"(?:search\s+(?:for\s+)?|look\s+up\s+)"
        r"(.+?)"
        r"\s+(?:on|in|inside)\s+(youtube|yt|google)"
        r"(?:\s+and\s+play(?:\s+(?:it|the\s+first(?:\s+one|\s+video)?))?)?$",
        lower,
    ):
        q = m.group(1).strip()
        site = m.group(2)
        if site == "yt":
            site = "youtube"
        play = bool(re.search(r"\band\s+play\b", lower))
        return _cb("search", query=q, site=site, play=play, index=1 if play else None)

    # "search ken youtube" / "search kenyan youtube" (site word trailing, no on/in)
    if m := re.match(
        r"^(?:search\s+(?:for\s+)?|look\s+up\s+)"
        r"(.+?)\s+(youtube|yt)$",
        lower,
    ):
        q = m.group(1).strip()
        if q and q not in {"on", "in", "inside", "for"}:
            return _cb("search", query=q, site="youtube", play=False)

    if m := re.match(
        r"^(?:search\s+(?:for\s+)?|look\s+up\s+)"
        r"(.+?)"
        r"\s+(?:in|on|inside)\s+(?:the\s+)?browser"
        r"(?:\s+and\s+play)?$",
        lower,
    ):
        play = bool(re.search(r"\band\s+play\b", lower))
        return _cb("search", query=m.group(1).strip(), site="auto", play=play)

    if m := re.match(
        r"^browser\s+search\s+(?:for\s+)?(.+)$",
        lower,
    ):
        q = m.group(1).strip()
        play = bool(re.search(r"\band\s+play\b", q))
        q = re.sub(r"\s+and\s+play(?:\s+it)?$", "", q).strip()
        site = "auto"
        if re.search(r"\s+(?:on|in|inside)\s+(?:youtube|yt)$", q):
            site = "youtube"
            q = re.sub(r"\s+(?:on|in|inside)\s+(?:youtube|yt)$", "", q).strip()
        elif q.endswith(" youtube") or q.endswith(" yt"):
            site = "youtube"
            q = re.sub(r"\s+(?:youtube|yt)$", "", q).strip()
        elif q.endswith(" on google"):
            site = "google"
            q = re.sub(r"\s+on\s+google$", "", q).strip()
        return _cb("search", query=q, site=site, play=play)

    # "play X on youtube" via CDP search+play (better than open-results-only)
    if m := re.match(
        r"^(?:play|watch)\s+(.+?)\s+on\s+(youtube|yt)$",
        lower,
    ):
        q = m.group(1).strip()
        q = re.sub(r"^(?:the\s+)?(?:video\s+)?", "", q).strip()
        if q and "spotify" not in q:
            return _cb("search", query=q, site="youtube", play=True, index=1)

    # --- Click / type ---
    # "click on the video titled X" / "click video called X" / "click video 3"
    # → play by fuzzy title (or Nth if a number)
    if m := re.match(
        r"^(?:(?:in\s+(?:the\s+)?browser|browser)\s+)?"
        r"(?:click|open|play)\s+(?:on\s+)?"
        r"(?:the\s+)?video\s+(?:called\s+|titled\s+|named\s+|with\s+title\s+)?(.+)$",
        lower,
    ):
        name = m.group(1).strip()
        if name and name not in {"the", "a", "this", "that"}:
            if re.fullmatch(r"\d+", name):
                return _cb("play_video", index=int(name))
            return _cb("play_video", title=name, query=name)
    # "click on X" — title/button text (fuzzy match in tool; imperfect titles OK)
    if m := re.match(
        r"^(?:(?:in\s+(?:the\s+)?browser|browser)\s+)?click\s+(?:on\s+)?(.+)$",
        lower,
    ):
        return _cb("click", text=m.group(1).strip())
    if m := re.match(
        r"^(?:(?:in\s+(?:the\s+)?browser|browser)\s+)?type\s+(.+?)(?:\s+and\s+(?:press\s+)?enter)?$",
        lower,
    ):
        t = m.group(1).strip()
        submit = bool(re.search(r"\band\s+(?:press\s+)?enter$", lower))
        return _cb("type", text=t, submit=submit)

    return None


def _try_spotify_intent(raw: str, lower: str) -> Intent | None:
    """Spotify transport, shuffle/repeat, search+play, library, play by type."""

    def _cs(action: str, **params: Any) -> Intent:
        return Intent(
            raw=raw,
            capability=Capability.CONTROL_SPOTIFY,
            params={"action": action, **params},
            confidence=1.0,
        )

    def _transport_action(word: str) -> str:
        w = word.replace(" ", "").replace("/", "")
        if w in {"playpause", "pause", "resume", "play"}:
            return "play_pause"
        if w in {"next", "skip"}:
            return "next"
        if w in {"previous", "prev", "goback", "lasttrack"}:
            return "previous"
        if w == "stop":
            return "stop"
        if w == "shuffle":
            return "shuffle"
        if w == "repeat":
            return "repeat"
        return word

    # --- Library (list only; play phrases fall through) ---
    # "what's in my library", "list my playlists", "spotify library", "liked songs"
    # Do not treat "play X from my library" / "play my playlist X" as list.
    if re.search(r"\b(?:document|photo|picture|video|file|download)s?\s+library\b", lower):
        pass  # not Spotify
    elif re.match(r"^(?:play|start|put\s+on)\b", lower):
        pass  # play-from-library / play playlist handled below
    elif re.search(r"\bliked\s+songs\b", lower):
        return _cs("liked")
    elif re.search(
        r"(?:what(?:'s|s| is)\s+in\s+my\s+(?:spotify\s+)?library|"
        r"what(?:'s|s| is)\s+in\s+my\s+spotify|"
        r"(?:show|open|list)\s+(?:my\s+)?(?:spotify\s+)?library|"
        r"list\s+my\s+spotify|"
        r"(?:show|list)\s+(?:my\s+)?(?:spotify\s+)?playlists?|"
        r"^my\s+(?:spotify\s+)?playlists?$|"
        r"^spotify\s+playlists?$|"
        r"what\s+playlists?\s+do\s+i\s+have|"
        r"^my\s+spotify\s+library$|"
        r"^spotify\s+library$|"
        r"^list\s+library$|"
        r"^my\s+(?:music\s+)?library$)",
        lower,
    ):
        list_type = "playlist" if re.search(r"\bplaylists?\b", lower) else "all"
        return _cs("library", list_type=list_type)

    # --- Transport / shuffle / repeat (explicit Spotify) ---
    if m := re.match(
        r"^spotify\s+(play\s*/\s*pause|play[\s\-]?pause|pause|resume|play|"
        r"next|skip|previous|prev|stop|shuffle|repeat)$",
        lower,
    ):
        return _cs(_transport_action(m.group(1)))

    if m := re.match(
        r"^(play\s*/\s*pause|play[\s\-]?pause|pause|resume|next|skip|"
        r"previous|prev|stop|shuffle|repeat)"
        r"\s+(?:on\s+)?spotify$",
        lower,
    ):
        return _cs(_transport_action(m.group(1)))

    # Bare shuffle/repeat (no system media keys for these)
    if lower in {
        "shuffle",
        "toggle shuffle",
        "shuffle on",
        "shuffle off",
    }:
        return _cs("shuffle")
    if lower in {
        "repeat",
        "toggle repeat",
        "repeat on",
        "repeat off",
        "repeat one",
        "repeat all",
    }:
        return _cs("repeat")

    # --- Search and play ---
    if "youtube" in lower or re.search(r"\bon\s+yt\b", lower):
        pass
    elif m := re.match(
        r"^(?:search\s+(?:for\s+)?|look\s+up\s+|find\s+)"
        r"(.+?)"
        r"(?:\s+on\s+spotify|\s+in\s+spotify)?"
        r"\s+and\s+play(?:\s+it)?(?:\s+on\s+spotify)?$",
        lower,
    ):
        q = re.sub(r"\s+(?:on|in)\s+spotify$", "", m.group(1).strip()).strip()
        return _cs("search", query=q, kind="track", play=True)

    if m := re.match(
        r"^(?:spotify\s+search|search\s+spotify(?:\s+for)?)\s+(.+)$",
        lower,
    ):
        q = m.group(1).strip()
        play = bool(re.search(r"\band\s+play\b", q))
        q = re.sub(r"\s+and\s+play(?:\s+it)?$", "", q).strip()
        return _cs("search", query=q, kind="track", play=play)

    _KIND = {
        "artist": "artist",
        "album": "album",
        "playlist": "playlist",
        "song": "track",
        "track": "track",
        "songs": "track",
        "tracks": "track",
        "albums": "album",
        "artists": "artist",
        "playlists": "playlist",
    }

    def _clean_artist_query(name: str) -> str:
        """Strip speech fluff so 'pinkpanthress artist' → 'pinkpanthress'."""
        n = (name or "").strip()
        n = re.sub(r"^(?:by|from|artist)\s+", "", n).strip()
        # trailing kind words users often tack on: "… by X artist", "… by X song"
        n = re.sub(
            r"\s+(?:artist|artists|band|singer|album|albums|playlist|playlists|"
            r"songs?|tracks?|music)$",
            "",
            n,
        ).strip()
        n = re.sub(r"\s+(?:on|in)\s+spotify$", "", n).strip()
        return n

    def _play_item(
        query: str,
        kind: str,
        *,
        query_is_artist: bool = False,
        latest: bool = False,
        from_library: bool = False,
    ) -> Intent:
        q = query.strip()
        if query_is_artist or latest:
            q = _clean_artist_query(q)
        params: dict[str, Any] = {
            "action": "play_item",
            "query": q,
            "kind": kind,
            "play": True,
        }
        # "play c418 album" → search albums by artist C418, not album titled "c418 album"
        if query_is_artist:
            params["query_is_artist"] = True
        if latest:
            params["latest"] = True
        if from_library:
            params["from_library"] = True
            params["kind"] = "playlist"
        return _cs(**params)

    # --- Play from library ---
    # "play liked songs"
    if re.match(
        r"^(?:play|start|put\s+on)\s+(?:my\s+)?liked\s+songs(?:\s+on\s+spotify)?$",
        lower,
    ):
        return _cs(
            "play_item",
            query="Liked Songs",
            kind="playlist",
            play=True,
            from_library=True,
            uri="spotify:collection:tracks",
        )

    # "play grounding music from my library" / "play liminal from library"
    # "play x from my spotify library" / "play x in my library"
    if m := re.match(
        r"^(?:play|start|put\s+on)\s+(?:the\s+)?"
        r"(.+?)\s+(?:from|in)\s+(?:my\s+)?(?:spotify\s+)?library$",
        lower,
    ):
        name = m.group(1).strip()
        name = re.sub(
            r"\s+(?:playlist|playlists|song|track|album)$", "", name
        ).strip()
        if name:
            return _play_item(name, "playlist", from_library=True)

    # "play my playlist grounding music" / "play playlist liminal from library"
    if m := re.match(
        r"^(?:play|start|put\s+on)\s+(?:my\s+)?playlist\s+"
        r"(.+?)(?:\s+from\s+(?:my\s+)?(?:spotify\s+)?library)?$",
        lower,
    ):
        name = m.group(1).strip()
        if name:
            return _play_item(name, "playlist", from_library=True)

    # --- Play by artist / album / playlist / track ---
    # "play latest c418 song" / "play newest c418 track" (artist before song word)
    if m := re.match(
        r"^(?:play|start)\s+(?:the\s+)?"
        r"(?:latest|newest|most\s+recent|new|recent)\s+"
        r"(.+?)\s+(?:songs?|tracks?|music)"
        r"(?:\s+artist)?"
        r"(?:\s+(?:on|in)\s+spotify)?$",
        lower,
    ):
        artist = _clean_artist_query(m.group(1))
        artist = re.sub(r"^(?:by|from)\s+", "", artist).strip()
        if artist and artist not in {"song", "track", "music", "by", "from"}:
            return _play_item(artist, "track", query_is_artist=True, latest=True)

    # "play latest/newest song by c418" / "… by pinkpanthress artist in spotify"
    if m := re.match(
        r"^(?:play|start)\s+(?:the\s+)?"
        r"(?:latest|newest|most\s+recent|new|recent)\s+"
        r"(?:songs?|tracks?|music)\s+"
        r"(?:by\s+|from\s+)(?:artist\s+)?(.+?)"
        r"(?:\s+artist)?"
        r"(?:\s+(?:on|in)\s+spotify)?$",
        lower,
    ):
        artist = _clean_artist_query(m.group(1))
        if artist:
            return _play_item(artist, "track", query_is_artist=True, latest=True)

    # "play latest by c418" / "play newest from c418"
    if m := re.match(
        r"^(?:play|start)\s+(?:the\s+)?"
        r"(?:latest|newest|most\s+recent|new|recent)\s+"
        r"(?:by\s+|from\s+)(?:artist\s+)?(.+?)"
        r"(?:\s+artist)?"
        r"(?:\s+(?:on|in)\s+spotify)?$",
        lower,
    ):
        artist = _clean_artist_query(m.group(1))
        if artist:
            return _play_item(artist, "track", query_is_artist=True, latest=True)

    # "play songs by X" / "play album by c418" / "play by artist X" (before kind+name)
    if m := re.match(
        r"^(?:play|start)\s+(?:songs?\s+|music\s+|tracks?\s+|album\s+|albums\s+)?"
        r"by\s+(?:artist\s+|the\s+artist\s+)?(.+?)(?:\s+(?:on|in)\s+spotify)?$",
        lower,
    ):
        if re.search(r"\balbums?\s+by\b", lower):
            return _play_item(m.group(1).strip(), "album", query_is_artist=True)
        return _play_item(m.group(1).strip(), "artist")

    # "play album c418", "play artist queen", "play the playlist discover weekly"
    if m := re.match(
        r"^(?:play|start|put\s+on)\s+(?:the\s+|this\s+)?"
        r"(artist|album|playlist|song|track|songs|tracks|albums|artists|playlists)\s+"
        r"(.+?)(?:\s+(?:on|in)\s+spotify)?$",
        lower,
    ):
        name = m.group(2).strip()
        # strip leading "latest/newest" on the name
        latest = False
        if re.match(r"^(?:latest|newest|most\s+recent|new|recent)\s+", name):
            latest = True
            name = re.sub(
                r"^(?:latest|newest|most\s+recent|new|recent)\s+", "", name
            ).strip()
        if name.lower().startswith("by "):
            # "play album by c418" should have matched above; safety net
            return _play_item(
                name[3:].strip(),
                _KIND[m.group(1)],
                query_is_artist=_KIND[m.group(1)] in {"album", "track"},
                latest=latest,
            )
        return _play_item(
            name,
            _KIND[m.group(1)],
            query_is_artist=_KIND[m.group(1)] in {"album", "track"}
            and not name.lower().startswith("by "),
            latest=latest,
        )

    # "play c418 album", "play queen artist", "play discover weekly playlist"
    # name BEFORE kind (common speech order)
    if m := re.match(
        r"^(?:play|start|put\s+on)\s+(.+?)\s+"
        r"(artist|album|playlist|song|track|songs|tracks|albums|artists|playlists)"
        r"(?:\s+(?:on|in)\s+spotify)?$",
        lower,
    ):
        name, kind_w = m.group(1).strip(), m.group(2)
        kind = _KIND[kind_w]
        latest = False
        if re.match(r"^(?:latest|newest|most\s+recent|new|recent)\s+", name):
            latest = True
            name = re.sub(
                r"^(?:latest|newest|most\s+recent|new|recent)\s+", "", name
            ).strip()
        # "c418 album" / "taylor swift artist" → name is usually the artist
        q_is_artist = kind in {"album", "track"}
        # For "play X playlist" the name is the playlist title, not artist
        if kind == "playlist":
            q_is_artist = False
        if kind == "artist":
            q_is_artist = False
        return _play_item(
            name, kind, query_is_artist=q_is_artist, latest=latest
        )

    # "play X on/in spotify" (track default; still strip trailing kind words)
    if m := re.match(r"^(?:play|start)\s+(.+?)\s+(?:on|in)\s+spotify$", lower):
        q = m.group(1).strip()
        # "album c418" / "c418 album" inside the middle
        m2 = re.match(
            r"^(artist|album|playlist|song|track|songs|tracks|albums|artists|playlists)\s+(.+)$",
            q,
        )
        if m2:
            return _play_item(m2.group(2), _KIND[m2.group(1)])
        m3 = re.match(
            r"^(.+?)\s+(artist|album|playlist|song|track|songs|tracks|albums|artists|playlists)$",
            q,
        )
        if m3:
            name, kind_w = m3.group(1).strip(), m3.group(2)
            kind = _KIND[kind_w]
            q_is_artist = kind in {"album", "track"}
            if kind == "playlist":
                q_is_artist = False
            if kind == "artist":
                q_is_artist = False
            return _play_item(name, kind, query_is_artist=q_is_artist)
        return _play_item(q, "track")

    # "spotify play X"
    if m := re.match(r"^spotify\s+play\s+(.+)$", lower):
        q = m.group(1).strip()
        if q in {"pause", "next", "previous", "prev", "shuffle", "repeat"}:
            return _cs(_transport_action(q))
        m2 = re.match(
            r"^(artist|album|playlist|song|track|songs|tracks|albums|artists|playlists)\s+(.+)$",
            q,
        )
        if m2:
            return _play_item(m2.group(2), _KIND[m2.group(1)])
        m3 = re.match(
            r"^(.+?)\s+(artist|album|playlist|song|track|songs|tracks|albums|artists|playlists)$",
            q,
        )
        if m3:
            name, kind_w = m3.group(1).strip(), m3.group(2)
            kind = _KIND[kind_w]
            q_is_artist = kind in {"album", "track"}
            if kind in {"playlist", "artist"}:
                q_is_artist = False
            return _play_item(name, kind, query_is_artist=q_is_artist)
        return _play_item(q, "track")

    return None


def parse_intent(text: str) -> Intent:
    """Rule-based understanding — no model required."""
    raw = text.strip()
    if not raw:
        return Intent(raw=raw, confidence=0.0)

    lower = normalize_command(raw)

    # Echo / help
    if lower in {"help", "?", "capabilities"}:
        return Intent(
            raw=raw,
            capability=Capability.LIST_ITEMS,
            params={"kind": "capabilities"},
            confidence=1.0,
            planner_level=PlannerLevel.L0,
        )

    # Volume
    if m := re.match(r"^(?:volume|vol)\s+(up|down|mute|unmute|\d+)$", lower):
        arg = m.group(1)
        params: dict[str, Any] = {}
        if arg == "up":
            params = {"action": "up"}
        elif arg == "down":
            params = {"action": "down"}
        elif arg == "mute":
            params = {"action": "mute"}
        elif arg == "unmute":
            params = {"action": "unmute"}
        else:
            params = {"action": "set", "level": int(arg)}
        return Intent(
            raw=raw,
            capability=Capability.ADJUST_VOLUME,
            params=params,
            confidence=1.0,
        )

    if lower in {
        "mute",
        "unmute",
        "mute everything",
        "mute all",
        "unmute everything",
    }:
        action = "unmute" if "unmute" in lower else "mute"
        return Intent(
            raw=raw,
            capability=Capability.ADJUST_VOLUME,
            params={"action": action},
            confidence=1.0,
        )

    if lower in {
        "quieter",
        "make it quieter",
        "turn the volume down",
        "turn volume down",
        "volume down a little",
        "turn the volume down a little",
        "lower the volume",
        "volume down",
    }:
        return Intent(
            raw=raw,
            capability=Capability.ADJUST_VOLUME,
            params={"action": "down"},
            confidence=1.0,
        )

    if lower in {
        "louder",
        "make it louder",
        "turn the volume up",
        "turn volume up",
        "volume up",
        "raise the volume",
    }:
        return Intent(
            raw=raw,
            capability=Capability.ADJUST_VOLUME,
            params={"action": "up"},
            confidence=1.0,
        )

    # Show desktop (before known-folder "desktop")
    if lower in {"show desktop", "desktop view", "minimize all"}:
        return Intent(
            raw=raw,
            capability=Capability.SHOW_DESKTOP,
            params={},
            confidence=1.0,
        )

    # Known folders (before generic "open X" → launch app)
    # Do not use bare "show desktop" here — that is ShowDesktop above.
    _folders = (
        "desktop|downloads|documents|docs|pictures|photos|music|videos|home|temp"
    )
    if m := re.match(
        rf"^(?:open\s+|show\s+me\s+|take\s+me\s+to\s+|go\s+to\s+)?({_folders})(?:\s+folder)?$",
        lower,
    ):
        return Intent(
            raw=raw,
            capability=Capability.OPEN_KNOWN_FOLDER,
            params={"name": m.group(1)},
            confidence=1.0,
        )

    # Optional polite prefix for rules below
    lower = re.sub(
        r"^(?:please\s+|could you\s+|can you\s+|would you\s+(?:mind\s+)?)",
        "",
        lower,
    ).strip()
    lower = re.sub(r"\s+for me$", "", lower).strip()

    # Multi-step: "open chrome and search for python" (before single open)
    multi = _try_multi_step(raw, lower)
    if multi is not None:
        return multi

    # Local PC media play before Spotify: "play walking dead s2 ep 8 on my pc"
    local_play = _try_local_media_play_intent(raw, lower)
    if local_play is not None:
        return local_play

    # Browser CDP control (scroll, play video on page, tabs) before Spotify
    # so "play the first video" is not treated as Spotify catalog play.
    browser_intent = _try_browser_intent(raw, lower)
    if browser_intent is not None:
        return browser_intent

    # Spotify before launch: "start the latest track by X" must not become
    # LaunchApplication(name="the latest track by X").
    spotify_intent = _try_spotify_intent(raw, lower)
    if spotify_intent is not None:
        return spotify_intent

    # "I need the Downloads folder" (before generic open)
    if m := re.match(
        rf"^(?:i\s+need|i\s+want|show\s+me)\s+(?:the\s+)?({_folders})(?:\s+folder)?$",
        lower,
    ):
        return Intent(
            raw=raw,
            capability=Capability.OPEN_KNOWN_FOLDER,
            params={"name": m.group(1)},
            confidence=1.0,
        )

    # Open / launch app (many phrasings)
    _launch_verbs = (
        r"open|launch|start|run|fire\s+up|bring\s+up|boot\s+up|"
        r"i\s+need|i\s+want|let'?s\s+use|let\s+me\s+open"
    )
    if m := re.match(rf"^(?:{_launch_verbs})\s+(.+)$", lower):
        target = m.group(1).strip()
        # Strip trailing noise words
        target = re.sub(r"\s+for\s+me$", "", target).strip()
        target = re.sub(r"^(?:the\s+app\s+|app\s+)", "", target).strip()
        if target in {"it", "that", "this", "them"}:
            return Intent(raw=raw, confidence=0.0)  # clarify / selection
        if target in {"the browser", "browser", "a browser"}:
            return Intent(raw=raw, confidence=0.0)
        # Media-play phrasing that slipped past Spotify rules — not an app name
        if re.search(
            r"\b(?:latest|newest|most\s+recent|recent)\b.+\b(?:song|track|music|album)\b"
            r"|\b(?:song|track|music|album)\b.+\b(?:by|from)\b"
            r"|\b(?:shuffle|repeat|liked\s+songs)\b",
            target,
        ):
            pass  # fall through (unknown / other handlers)
        elif target.startswith("http://") or target.startswith("https://"):
            return Intent(
                raw=raw,
                capability=Capability.OPEN_URL,
                params={"url": target},
                confidence=1.0,
            )
        elif (
            re.match(r"^[a-z]:\\", target)
            or target.startswith("\\\\")
            or re.match(
                r"^(?:the\s+)?[a-z]\s+(?:drive|disk)$|^drive\s+[a-z]$|^[a-z]:$",
                target,
            )
        ):
            path_m = re.search(rf"(?:{_launch_verbs})\s+(.+)$", raw, re.I)
            path = path_m.group(1).strip() if path_m else target
            path = re.sub(r"[!?.…]+$", "", path).strip()
            return Intent(
                raw=raw,
                capability=Capability.OPEN_FOLDER
                if not _looks_like_file(path)
                else Capability.OPEN_DOCUMENT,
                params={"path": path},
                confidence=0.95,
            )
        else:
            name_m = re.search(rf"(?:{_launch_verbs})\s+(.+)$", raw, re.I)
            name = name_m.group(1).strip() if name_m else target
            name = re.sub(r"[!?.…]+$", "", name).strip()
            name = re.sub(r"\s+for\s+me$", "", name, flags=re.I).strip()
            name = re.sub(r"^(?:the\s+app\s+|app\s+)", "", name, flags=re.I).strip()
            return Intent(
                raw=raw,
                capability=Capability.LAUNCH_APPLICATION,
                params={"name": name},
                confidence=0.95,
            )

    # Open URL explicitly
    if m := re.match(r"^(?:browse|url|goto)\s+(\S+)$", lower):
        url = m.group(1)
        if not url.startswith("http"):
            url = "https://" + url
        return Intent(
            raw=raw,
            capability=Capability.OPEN_URL,
            params={"url": url},
            confidence=1.0,
        )

    # Search media — Spotify / YouTube (before generic web search)
    # "search for X in/on/inside youtube", "search ken youtube", "play X on spotify"
    # Note: "play … on spotify" should already match ControlSpotify above; this
    # is a safety net. Never route play-intent Spotify to SearchMedia (search-only).
    if m := re.match(
        r"^(?:search\s+(?:for\s+)?|look\s+up\s+|play\s+)?(.+?)\s+(?:in|on|inside)\s+(spotify|youtube|yt)$",
        lower,
    ):
        q = m.group(1).strip()
        had_play_verb = bool(re.match(r"^play\s+", lower))
        q = re.sub(r"^(?:search|look up|play)\s+", "", q).strip()
        # strip trailing "and play" handled in _try_spotify; leftover safety
        play_flag = had_play_verb or bool(re.search(r"\band\s+play\b", q))
        q = re.sub(r"\s+and\s+play\b", "", q).strip()
        svc = m.group(2)
        if svc == "yt":
            svc = "youtube"
        if svc == "spotify" and play_flag:
            # Detect latest-by-artist shapes that slipped past _try_spotify_intent
            latest = bool(
                re.search(
                    r"\b(?:latest|newest|most\s+recent|new|recent)\b",
                    q,
                )
            )
            artist = q
            if m2 := re.match(
                r"^(?:the\s+)?(?:latest|newest|most\s+recent|new|recent)\s+"
                r"(?:songs?|tracks?|music)\s+(?:by\s+|from\s+)?(?:artist\s+)?(.+)$",
                q,
            ):
                artist = m2.group(1).strip()
            elif m2 := re.match(
                r"^(?:the\s+)?(?:latest|newest|most\s+recent|new|recent)\s+"
                r"(.+?)\s+(?:songs?|tracks?|music)$",
                q,
            ):
                artist = m2.group(1).strip()
            artist = re.sub(r"^(?:by|from|artist)\s+", "", artist).strip()
            artist = re.sub(
                r"\s+(?:artist|artists|band|singer|album|songs?|tracks?|music)$",
                "",
                artist,
            ).strip()
            return Intent(
                raw=raw,
                capability=Capability.CONTROL_SPOTIFY,
                params={
                    "action": "play_item",
                    "query": artist or q,
                    "kind": "track",
                    "play": True,
                    "query_is_artist": latest or bool(
                        re.search(r"\b(?:by|from|artist)\b", q)
                    ),
                    "latest": latest,
                },
                confidence=1.0,
            )
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_MEDIA,
            params={"query": q, "service": svc},
            confidence=1.0,
        )
    # "search ken youtube" / "look up lo-fi youtube" (trailing site word)
    if m := re.match(
        r"^(?:search\s+(?:for\s+)?|look\s+up\s+)(.+?)\s+(youtube|yt|spotify)$",
        lower,
    ):
        q = m.group(1).strip()
        svc = m.group(2)
        if svc == "yt":
            svc = "youtube"
        if q and q not in {"on", "in", "inside", "for", "the"}:
            return Intent(
                raw=raw,
                capability=Capability.SEARCH_MEDIA,
                params={"query": q, "service": svc},
                confidence=1.0,
            )
    if m := re.match(
        r"^(?:search\s+)?(?:spotify|youtube|yt)(?:\s+for)?\s+(.+)$",
        lower,
    ):
        # Re-parse service from start of match
        svc_m = re.match(r"^(?:search\s+)?(spotify|youtube|yt)\b", lower)
        svc = (svc_m.group(1) if svc_m else "youtube")
        if svc == "yt":
            svc = "youtube"
        q = m.group(1).strip()
        play_flag = bool(re.search(r"\band\s+play\b", q))
        q = re.sub(r"\s+and\s+play\b", "", q).strip()
        if svc == "spotify" and play_flag:
            return Intent(
                raw=raw,
                capability=Capability.CONTROL_SPOTIFY,
                params={
                    "action": "search",
                    "query": q,
                    "kind": "track",
                    "play": True,
                },
                confidence=1.0,
            )
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_MEDIA,
            params={"query": q, "service": svc},
            confidence=1.0,
        )
    if m := re.match(
        r"^(?:search media|media search|youtube search)\s+(.+)$",
        lower,
    ):
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_MEDIA,
            params={"query": m.group(1).strip(), "service": "youtube"},
            confidence=1.0,
        )

    # File content search first
    file_content_search = _try_file_content_search_intent(raw, lower)
    if file_content_search is not None:
        return file_content_search

    # File / media search before generic web "search …" (movies, photos, on D drive)
    file_search = _try_file_search_intent(raw, lower)
    if file_search is not None:
        return file_search

    # Search web (google / duckduckgo / generic → Google; no dedicated Bing)
    if m := re.match(r"^(?:google)\s+(.+)$", lower):
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_WEB,
            params={"query": m.group(1).strip(), "engine": "google"},
            confidence=1.0,
        )
    if m := re.match(r"^(?:duckduckgo|ddg)\s+(.+)$", lower):
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_WEB,
            params={"query": m.group(1).strip(), "engine": "duckduckgo"},
            confidence=1.0,
        )
    if m := re.match(r"^(?:search|web|look up|lookup)\s+(.+)$", lower):
        q = m.group(1).strip()
        q = re.sub(r"\s+on the web$", "", q).strip()
        engine = "google"
        if q.startswith("google "):
            engine, q = "google", q[7:].strip()
        elif q.endswith(" on google"):
            engine, q = "google", q[: -len(" on google")].strip()
        elif q.startswith("duckduckgo ") or q.startswith("ddg "):
            if q.startswith("ddg "):
                engine, q = "duckduckgo", q[4:].strip()
            else:
                engine, q = "duckduckgo", q[11:].strip()
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_WEB,
            params={"query": q, "engine": engine},
            confidence=1.0,
        )

    # List windows / processes
    if lower in {"list windows", "windows", "show windows"}:
        return Intent(
            raw=raw,
            capability=Capability.LIST_WINDOWS,
            params={},
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )
    if lower in {"list processes", "processes", "ps"}:
        return Intent(
            raw=raw,
            capability=Capability.LIST_PROCESSES,
            params={},
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )

    # Focus / close / min / max window
    if m := re.match(r"^(?:focus|switch to|activate)\s+(.+)$", lower):
        return Intent(
            raw=raw,
            capability=Capability.FOCUS_WINDOW,
            params={"title": m.group(1).strip()},
            confidence=0.9,
        )
    if m := re.match(r"^(?:close window|close)\s+(.+)$", lower):
        target = m.group(1).strip()
        if target not in {"window", "it", "that", "this", "them"}:
            return Intent(
                raw=raw,
                capability=Capability.CLOSE_WINDOW,
                params={"title": target},
                confidence=0.9,
            )
    if m := re.match(r"^(?:minimize|min)\s+(.+)$", lower):
        target = m.group(1).strip()
        if target not in {"it", "that", "this", "them"}:
            return Intent(
                raw=raw,
                capability=Capability.MINIMIZE_WINDOW,
                params={"title": target},
                confidence=0.9,
            )
    if m := re.match(r"^(?:maximize|max)\s+(.+)$", lower):
        target = m.group(1).strip()
        if target not in {"it", "that", "this", "them"}:
            return Intent(
                raw=raw,
                capability=Capability.MAXIMIZE_WINDOW,
                params={"title": target},
                confidence=0.9,
            )
    # List directory — known folders, drives, paths
    # "what's on my desktop", "list D:", "list d drive", "list drives"
    _known_folder = (
        r"desktop|downloads|documents|docs|pictures|photos|music|videos|home|temp"
    )
    _drive_path = (
        r"(?:[a-z]:\\?|[a-z]\s+drive|drive\s+[a-z]|the\s+[a-z]\s+drive|"
        r"drives|disks|my\s+drives)"
    )
    if lower in {"list drives", "list disks", "show drives", "my drives", "what drives"}:
        return Intent(
            raw=raw,
            capability=Capability.LIST_DIRECTORY,
            params={"path": "drives"},
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )
    if m := re.match(
        r"^(?:what(?:'s|s|\s+is|\s+are)?\s+(?:in|on)\s+(?:my\s+)?|"
        r"what\s+files?\s+(?:are\s+)?(?:in|on)\s+(?:my\s+)?|"
        r"show\s+(?:me\s+)?(?:the\s+)?(?:files?\s+(?:in|on)\s+(?:my\s+)?)?|"
        r"list\s+(?:files?\s+(?:in|on)\s+(?:my\s+)?)?|"
        r"ls\s+|dir\s+)"
        rf"({_known_folder}|{_drive_path}|[a-z]:\\[\w .\\-]*)$",
        lower,
    ):
        folder = m.group(1).strip()
        if folder in {"docs", "photos"}:
            folder = "documents" if folder == "docs" else "pictures"
        return Intent(
            raw=raw,
            capability=Capability.LIST_DIRECTORY,
            params={"path": folder},
            confidence=0.95,
            planner_level=PlannerLevel.L1,
        )
    if m := re.match(
        r"^(?:list|ls|dir)\s+(.+)$",
        lower,
    ):
        return Intent(
            raw=raw,
            capability=Capability.LIST_DIRECTORY,
            params={"path": m.group(1).strip()},
            confidence=0.95,
            planner_level=PlannerLevel.L1,
        )

    # Settings pages
    if m := re.match(
        r"^(?:open\s+)?(?:windows\s+)?settings(?:\s+for)?(?:\s+(.+))?$",
        lower,
    ):
        page = (m.group(1) or "settings").strip()
        return Intent(
            raw=raw,
            capability=Capability.OPEN_SETTINGS,
            params={"name": page},
            confidence=0.95,
        )
    if m := re.match(
        r"^open\s+(display|wifi|bluetooth|sound|network|privacy|update|storage|battery)\s+settings$",
        lower,
    ):
        return Intent(
            raw=raw,
            capability=Capability.OPEN_SETTINGS,
            params={"name": m.group(1)},
            confidence=1.0,
        )
    if m := re.match(
        r"^(display|wifi|bluetooth|sound|network)\s+settings$",
        lower,
    ):
        return Intent(
            raw=raw,
            capability=Capability.OPEN_SETTINGS,
            params={"name": m.group(1)},
            confidence=1.0,
        )

    # System info
    if lower in {
        "system info",
        "sysinfo",
        "system",
        "about",
        "tell me about this computer",
        "about this computer",
        "about this pc",
    }:
        return Intent(
            raw=raw,
            capability=Capability.GET_SYSTEM_INFO,
            params={},
            confidence=1.0,
        )

    # Battery
    if lower in {
        "battery",
        "battery status",
        "power",
        "battery level",
        "what's the battery level",
        "whats the battery level",
        "how much battery",
    }:
        return Intent(
            raw=raw,
            capability=Capability.GET_BATTERY,
            params={},
            confidence=1.0,
        )

    # Disk / network
    if lower in {
        "disk",
        "disk space",
        "storage",
        "free space",
        "how much space",
        "how much disk space",
        "how much disk space do i have left",
    }:
        return Intent(
            raw=raw,
            capability=Capability.GET_DISK_SPACE,
            params={},
            confidence=1.0,
        )
    if lower in {
        "network",
        "ip",
        "my ip",
        "what's my ip",
        "whats my ip",
        "what's my ip address",
        "whats my ip address",
        "network info",
        "wifi",
        "connection",
    }:
        return Intent(
            raw=raw,
            capability=Capability.GET_NETWORK_INFO,
            params={},
            confidence=1.0,
        )

    # Media keys + ebook page turn (Icecream Ebook Reader when open/focused)
    if lower in {"play", "pause", "play pause", "play/pause"}:
        return Intent(
            raw=raw,
            capability=Capability.PLAY_MEDIA,
            params={"action": "play_pause"},
            confidence=1.0,
        )
    if lower in {
        "next page",
        "nextpage",
        "page next",
        "page forward",
        "turn the page",
        "turn page",
    }:
        return Intent(
            raw=raw,
            capability=Capability.PLAY_MEDIA,
            params={"action": "next_page"},
            confidence=1.0,
        )
    if lower in {
        "previous page",
        "prev page",
        "page previous",
        "page prev",
        "page back",
        "last page",
        "go back a page",
    }:
        return Intent(
            raw=raw,
            capability=Capability.PLAY_MEDIA,
            params={"action": "previous_page"},
            confidence=1.0,
        )
    if lower in {"next", "next track", "skip"}:
        return Intent(
            raw=raw,
            capability=Capability.PLAY_MEDIA,
            params={"action": "next"},
            confidence=1.0,
        )
    if lower in {"previous", "prev", "previous track", "last track"}:
        return Intent(
            raw=raw,
            capability=Capability.PLAY_MEDIA,
            params={"action": "previous"},
            confidence=1.0,
        )
    if lower in {"stop", "stop music", "stop media"}:
        return Intent(
            raw=raw,
            capability=Capability.PLAY_MEDIA,
            params={"action": "stop"},
            confidence=1.0,
        )

    # Time
    if lower in {"time", "date", "what time", "what time is it"}:
        return Intent(
            raw=raw,
            capability=Capability.GET_TIME,
            params={},
            confidence=1.0,
        )

    # Clipboard
    if lower in {
        "clipboard",
        "get clipboard",
        "paste",
        "what's on my clipboard",
        "whats on my clipboard",
        "what's on the clipboard",
        "whats on the clipboard",
        "show clipboard",
        "read clipboard",
    }:
        return Intent(
            raw=raw,
            capability=Capability.CLIPBOARD_GET,
            params={},
            confidence=1.0,
        )
    if m := re.match(
        r"^(?:set clipboard|copy|replace my clipboard with|put on clipboard)\s+(.+)$",
        lower,
        re.I,
    ):
        # Preserve original text after the verb (not lowercased)
        for prefix in (
            "set clipboard ",
            "copy ",
            "replace my clipboard with ",
            "put on clipboard ",
        ):
            if lower.startswith(prefix):
                text_val = raw[len(prefix) :]
                break
        else:
            text_val = m.group(1)
        text_val = text_val.strip().strip("\"'")
        return Intent(
            raw=raw,
            capability=Capability.CLIPBOARD_SET,
            params={"text": text_val},
            confidence=1.0,
        )

    # Notify / remind (immediate or timed — tool handles delay)
    if m := re.match(
        r"^(?:in\s+(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\s+)?"
        r"(?:notify(?:\s+me)?|toast|alert|remind me(?: to)?|show a notification(?: saying)?)"
        r"(?:\s+in\s+(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h))?"
        r"(?:\s+to)?\s+(.+)$",
        lower,
    ):
        msg = m.group(5).strip()
        delay = 0
        if m.group(1) and m.group(2):
            delay = _delay_to_seconds(int(m.group(1)), m.group(2))
        elif m.group(3) and m.group(4):
            delay = _delay_to_seconds(int(m.group(3)), m.group(4))
        # delay may also be inside message ("… in 5 minutes")
        from bolt.tools.notify import parse_delay_seconds

        if delay <= 0:
            msg, delay = parse_delay_seconds(msg)
        params_n: dict[str, Any] = {"message": msg}
        if delay > 0:
            params_n["delay_seconds"] = delay
        return Intent(
            raw=raw,
            capability=Capability.NOTIFY,
            params=params_n,
            confidence=1.0,
        )
    # "in 5 minutes remind me to …" already covered; also "remind me in 5 minutes to X"
    if m := re.match(
        r"^remind me\s+in\s+(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\s+"
        r"(?:to\s+)?(.+)$",
        lower,
    ):
        return Intent(
            raw=raw,
            capability=Capability.NOTIFY,
            params={
                "message": m.group(3).strip(),
                "delay_seconds": _delay_to_seconds(int(m.group(1)), m.group(2)),
            },
            confidence=1.0,
        )

    # Brightness
    if lower in {
        "brightness up",
        "brighter",
        "increase brightness",
        "raise brightness",
    }:
        return Intent(
            raw=raw,
            capability=Capability.ADJUST_BRIGHTNESS,
            params={"action": "up"},
            confidence=1.0,
        )
    if lower in {
        "brightness down",
        "dimmer",
        "decrease brightness",
        "lower brightness",
        "dim the screen",
    }:
        return Intent(
            raw=raw,
            capability=Capability.ADJUST_BRIGHTNESS,
            params={"action": "down"},
            confidence=1.0,
        )
    if m := re.match(r"^(?:brightness|bright)\s+(\d{1,3})$", lower):
        return Intent(
            raw=raw,
            capability=Capability.ADJUST_BRIGHTNESS,
            params={"action": "set", "level": int(m.group(1))},
            confidence=1.0,
        )
    if m := re.match(r"^set brightness(?:\s+to)?\s+(\d{1,3})$", lower):
        return Intent(
            raw=raw,
            capability=Capability.ADJUST_BRIGHTNESS,
            params={"action": "set", "level": int(m.group(1))},
            confidence=1.0,
        )

    # Night light → settings (portable)
    if lower in {
        "night light",
        "night light on",
        "turn on night light",
        "enable night light",
        "nightlight",
        "blue light filter",
    }:
        return Intent(
            raw=raw,
            capability=Capability.OPEN_SETTINGS,
            params={"name": "night light"},
            confidence=1.0,
        )

    # Empty recycle bin (confirm)
    if lower in {
        "empty recycle bin",
        "empty the recycle bin",
        "clear recycle bin",
        "empty trash",
        "empty the trash",
        "clear trash",
    }:
        return Intent(
            raw=raw,
            capability=Capability.EMPTY_RECYCLE_BIN,
            params={"confirmed": False},
            confidence=1.0,
        )

    # Kill process
    if m := re.match(r"^(?:kill|stop process)\s+(.+)$", lower):
        target = m.group(1).strip()
        params = {"confirmed": False}
        if target.isdigit():
            params["pid"] = int(target)
        else:
            params["name"] = target
        return Intent(
            raw=raw,
            capability=Capability.KILL_PROCESS,
            params=params,
            confidence=0.9,
        )

    # Shell (dangerous)
    if m := re.match(r"^(?:shell|cmd|exec)\s+(.+)$", lower):
        return Intent(
            raw=raw,
            capability=Capability.RUN_SHELL,
            params={"command": m.group(1).strip(), "confirmed": False},
            confidence=0.85,
        )

    # Lock / sleep / shutdown / restart
    if lower in {"lock", "lock pc", "lock workstation"}:
        return Intent(
            raw=raw,
            capability=Capability.LOCK_WORKSTATION,
            params={},
            confidence=1.0,
        )
    if lower in {"sleep", "suspend"}:
        return Intent(
            raw=raw,
            capability=Capability.SLEEP,
            params={"confirmed": False},
            confidence=1.0,
        )
    if lower in {"shutdown", "shut down"}:
        return Intent(
            raw=raw,
            capability=Capability.SHUTDOWN,
            params={"confirmed": False},
            confidence=1.0,
        )
    if lower in {"restart", "reboot"}:
        return Intent(
            raw=raw,
            capability=Capability.RESTART,
            params={"confirmed": False},
            confidence=1.0,
        )

    # Screenshot
    if lower in {
        "screenshot",
        "capture screen",
        "screen cap",
        "take a screenshot",
        "take screenshot",
        "snap screen",
    }:
        return Intent(
            raw=raw,
            capability=Capability.TAKE_SCREENSHOT,
            params={},
            confidence=1.0,
        )

    # Echo fallback for debugging
    if lower.startswith("echo "):
        return Intent(
            raw=raw,
            capability=Capability.ECHO,
            params={"text": raw[5:]},
            confidence=1.0,
        )

    # Unknown — escalate to LLM if available
    return Intent(raw=raw, confidence=0.0, planner_level=PlannerLevel.L0)


def _looks_like_file(path: str) -> bool:
    # Drive letters like "D:" are folders, not files
    if re.match(r"^[a-zA-Z]:\\?$", path.strip()):
        return False
    if re.search(r"(?:drive|disk)\s*$", path.strip(), re.I):
        return False
    return bool(re.search(r"\.[a-zA-Z0-9]{1,8}$", path))


def _try_local_media_play_intent(raw: str, lower: str) -> Intent | None:
    """
    Play/watch a local video file on this PC (not Spotify).
    Examples: play walking dead s2 ep 8 on my pc · watch s02e08 walking dead
    """
    if re.search(r"\b(?:spotify|youtube|yt)\b", lower):
        return None
    if not re.match(r"^(?:play|watch)\s+\S", lower):
        return None

    # Bare transport: "play" alone handled elsewhere
    body = re.sub(r"^(?:play|watch)\s+", "", lower).strip()
    if not body or body in {"it", "that", "this", "pause", "next", "previous"}:
        return None

    has_pc = bool(
        re.search(
            r"\b(?:on|in|from)\s+(?:my\s+|this\s+|the\s+)?"
            r"(?:pc|computer|machine|laptop|hard\s+drive|disk|local(?:ly)?|"
            r"files?|videos?|movies?)\b",
            lower,
        )
    )
    has_ep = bool(
        re.search(
            r"\bs\s*\d{1,2}\s*[ex]\s*\d{1,3}\b|"
            r"\bs\s*\d{1,2}\s*(?:ep\.?|episode)\s*\d{1,3}\b|"
            r"\bseason\s*\d{1,2}\s*(?:episode|ep\.?)\s*\d{1,3}\b|"
            r"\b\d{1,2}\s*x\s*\d{1,3}\b|"
            r"\b(?:episode|ep\.?)\s*\d{1,3}\s*(?:of\s+)?season\s*\d{1,2}\b",
            lower,
        )
    )
    has_video_ext = bool(
        re.search(
            r"\.(?:mp4|mkv|avi|mov|wmv|m4v|webm|mpeg|mpg|mpe|mpv|flv|f4v|"
            r"ts|mts|m2ts|m2v|vob|3gp|3g2|ogv|divx|asf|rm|rmvb)\b",
            lower,
        )
    )
    # Explicit local without needing episode
    has_local_word = bool(re.search(r"\b(?:local(?:ly)?|offline|from\s+disk)\b", lower))

    if not (has_pc or has_ep or has_video_ext or has_local_word):
        return None

    # Lazy import keeps understanding free of tool side effects at import time
    from bolt.tools.files import parse_media_play_query

    parsed = parse_media_play_query(body)
    title = (parsed.get("title") or "").strip()
    if not title and not has_video_ext:
        # e.g. "play s02e08 on my pc" — too vague
        if has_ep:
            return Intent(
                raw=raw,
                capability=Capability.ECHO,
                params={
                    "text": (
                        "Which show or movie? "
                        'Example: play walking dead s2 ep 8 on my pc'
                    )
                },
                confidence=1.0,
            )
        return None

    # Filename-only play: play movie.mkv on my pc
    if has_video_ext and not title:
        m = re.search(
            r"([\w.\- ()\[\]']+\.(?:mp4|mkv|avi|mov|wmv|m4v|webm|mpeg|mpg))",
            body,
            re.I,
        )
        if m:
            title = m.group(1)

    if not title:
        return None

    params: dict[str, Any] = {
        "query": title,
        "play": True,
        "kind": "series" if parsed.get("season") is not None else "videos",
    }
    if parsed.get("season") is not None:
        params["season"] = parsed["season"]
    if parsed.get("episode") is not None:
        params["episode"] = parsed["episode"]
    if parsed.get("root"):
        params["root"] = parsed["root"]

    return Intent(
        raw=raw,
        capability=Capability.SEARCH_FILES,
        params=params,
        confidence=0.96,
        planner_level=PlannerLevel.L1,
    )


_MEDIA_KIND_WORDS = (
    r"movies?|films?|series|shows?|tv\s*shows?|episodes?|seasons?|videos?|"
    r"photos?|pictures?|images?|pics?|"
    r"music|songs?|audio|documents?|docs|pdfs?"
)


def _try_file_search_intent(raw: str, lower: str) -> Intent | None:
    """
    PC / drive file search: movies, photos, name find, scoped to D: etc.
    Shippable rules — no external index required.
    """
    # Strip trailing filler: "on my pc", "on this computer"
    def _strip_pc_suffix(s: str) -> tuple[str, str | None]:
        root: str | None = None
        s2 = s.strip()
        # on d drive / on d: / under d:\foo / in downloads
        m_root = re.search(
            r"\s+(?:on|in|under|from)\s+"
            r"(?:my\s+|the\s+)?"
            r"("
            r"[a-z]:\\[\w .\\-]*|"
            r"[a-z]:|"
            r"[a-z]\s+drive|"
            r"drive\s+[a-z]|"
            r"desktop|downloads|documents|docs|pictures|photos|music|videos|home"
            r")\s*$",
            s2,
        )
        if m_root:
            root = m_root.group(1).strip()
            s2 = s2[: m_root.start()].strip()
        s2 = re.sub(
            r"\s+(?:on|in)\s+(?:my\s+|this\s+|the\s+)?(?:pc|computer|machine|hard\s+drive|laptop)s?\s*$",
            "",
            s2,
        ).strip()
        s2 = re.sub(r"\s+on\s+here\s*$", "", s2).strip()
        return s2, root

    def _kind_from_word(w: str) -> str | None:
        w = w.lower().strip()
        w = re.sub(r"\s+", " ", w)
        aliases = {
            "movie": "movies",
            "movies": "movies",
            "film": "movies",
            "films": "movies",
            "series": "series",
            "show": "shows",
            "shows": "shows",
            "tv": "shows",
            "tv show": "shows",
            "tv shows": "shows",
            "episode": "series",
            "episodes": "series",
            "season": "series",
            "seasons": "series",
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
        }
        return aliases.get(w)

    def _make(query: str | None = None, kind: str | None = None, root: str | None = None) -> Intent:
        params: dict[str, Any] = {}
        if query:
            params["query"] = query
        if kind:
            params["kind"] = kind
        if root:
            params["root"] = root
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_FILES,
            params=params,
            confidence=0.95,
            planner_level=PlannerLevel.L1,
        )

    # "what movies are on my pc" / "what photos do i have" / "what x is on my pc"
    if m := re.match(
        rf"^(?:what(?:'s|s)?|which)\s+(?:all\s+)?({_MEDIA_KIND_WORDS}|[\w.\-]+)"
        r"(?:\s+(?:files?|media))?"
        r"(?:\s+(?:are|is|do\s+i\s+have|have\s+i))?"
        r"(?:\s+(?:on|in)\s+(?:my\s+|this\s+|the\s+)?(?:pc|computer|machine|hard\s+drive|laptop)s?)?"
        r"(?:\s+(?:on|in|under)\s+(?:my\s+|the\s+)?"
        r"([a-z]:\\?|[a-z]\s+drive|drive\s+[a-z]|desktop|downloads|documents|pictures|videos|music))?"
        r"$",
        lower,
    ):
        word = m.group(1).strip()
        root = m.group(2).strip() if m.group(2) else None
        kind = _kind_from_word(word)
        if kind:
            return _make(kind=kind, root=root)
        # "what report is on my pc" → name search
        if word not in {"file", "files", "stuff", "thing", "things"}:
            return _make(query=word, root=root)

    # "show me all movies" / "show my photos" / "list all videos on d drive"
    if m := re.match(
        rf"^(?:show(?:\s+me)?|list|find|search(?:\s+for)?)\s+"
        rf"(?:all\s+|my\s+|any\s+)?"
        rf"({_MEDIA_KIND_WORDS})"
        rf"(?:\s+files?)?"
        r"(?:\s+(?:on|in|under)\s+(?:my\s+|the\s+|this\s+)?"
        r"(.+))?$",
        lower,
    ):
        kind = _kind_from_word(m.group(1))
        rest = (m.group(2) or "").strip()
        rest, root = _strip_pc_suffix(rest) if rest else ("", None)
        if rest and not root:
            # rest might be "d drive" or "my pc"
            if re.search(r"\b(?:pc|computer|machine|laptop)\b", rest):
                root = None
            else:
                root = rest or None
        if kind:
            return _make(kind=kind, root=root)

    # "find movies on d drive" / "search photos on d:"
    if m := re.match(
        rf"^(?:find|search(?:\s+for)?|locate|look\s+for)\s+"
        rf"(?:all\s+|my\s+)?"
        rf"({_MEDIA_KIND_WORDS})"
        r"(?:\s+(?:on|in|under)\s+(.+))?$",
        lower,
    ):
        kind = _kind_from_word(m.group(1))
        rest = (m.group(2) or "").strip()
        rest, root = _strip_pc_suffix(rest) if rest else ("", None)
        if rest and not root:
            root = rest
        if kind:
            return _make(kind=kind, root=root)

    # Classic name search: find / locate / do i have a file called
    if m := re.match(
        r"^(?:find|search files?|locate|do i have(?: a file(?: called)?)?)\s+(.+)$",
        lower,
    ):
        q = m.group(1).strip()
        q = re.sub(r"^(?:a file called|file called|a file named|file named)\s+", "", q)
        q, root = _strip_pc_suffix(q)
        # "find movies" already handled; if still a bare kind word:
        kind = _kind_from_word(q)
        if kind and " " not in q:
            return _make(kind=kind, root=root)
        return _make(query=q, root=root)

    if m := re.match(r"^look for (?:anything named |anything called )?(.+)$", lower):
        q, root = _strip_pc_suffix(m.group(1).strip())
        return _make(query=q, root=root)

    # "search for report.pdf on d drive"
    if m := re.match(
        r"^(?:search\s+for|search)\s+(.+?)(?:\s+(?:on|in|under)\s+(.+))?$",
        lower,
    ):
        q = m.group(1).strip()
        # Avoid stealing web search (search for X on google handled elsewhere — already passed)
        if re.search(r"\b(?:google|youtube|spotify|duckduckgo|web|internet)\b", lower):
            return None
        root = (m.group(2) or "").strip() or None
        if root:
            root = re.sub(
                r"^(?:my\s+|the\s+|this\s+)?(?:pc|computer|machine)s?$",
                "",
                root,
            ).strip() or None
        kind = _kind_from_word(q)
        if kind and " " not in q:
            return _make(kind=kind, root=root)
        # only treat as file search if looks like a filename or has path scope
        if root or re.search(r"\.[a-z0-9]{1,8}$", q) or "file" in q:
            q = re.sub(r"\bfiles?\b", "", q).strip()
            return _make(query=q or None, kind=kind, root=root)

    return None


def _delay_to_seconds(n: int, unit: str) -> int:
    u = unit.lower()
    if u.startswith("h"):
        return n * 3600
    if u.startswith("m"):
        return n * 60
    return n


_SAVE_ROOTS = (
    r"desktop|downloads|documents|docs|pictures|photos|music|videos|"
    r"home|temp|somewhere|someplace|anywhere"
)
# root or root/sub/… (slashes or backslashes)
_SAVE_FOLDER_PATH = rf"(?:{_SAVE_ROOTS})(?:[/\\][\w.\- ()\[\]'’]+)*"
# single subfolder name (for "notes folder on desktop")
_SUBFOLDER_NAME = r"[\w.\- '’]{1,60}?"
# save-as filename (allows "king's story")
_SAVE_FILENAME = r"[\w.\- ()\[\]'’]+"

# "a story about a king" / "short story about dragons" → generate body, don't save the brief
_CREATIVE_BRIEF = re.compile(
    r"^(?:(?:a|an|the|me|my|some)\s+)*"
    r"(?P<kind>short\s+story|story|poem|essay|letter|note|article|speech|script|"
    r"song|rhyme|tale|paragraph|blog\s+post)"
    r"(?:\s+about|\s+to|\s+for|\s+on)\s+(?P<topic>.+)$",
    re.I,
)


def _normalize_save_folder(folder: str) -> str:
    """Normalize to root or root/sub/path (forward slashes)."""
    f = folder.strip().lower().rstrip(".,;!")
    f = re.sub(r"^(?:my\s+|the\s+)", "", f).strip()
    f = re.sub(r"\s+folder$", "", f).strip()
    # normalize path separators
    f = re.sub(r"[/\\]+", "/", f).strip("/")
    parts = [p.strip() for p in f.split("/") if p.strip()]
    if not parts:
        return "desktop"
    if parts[0] in {"somewhere", "someplace", "anywhere", "some place"}:
        parts[0] = "desktop"
    if parts[0] == "docs":
        parts[0] = "documents"
    if parts[0] == "photos":
        parts[0] = "pictures"
    return "/".join(parts)


def _extract_type_text(raw: str) -> str | None:
    """Get original-cased text after type/write/put … before and save/save."""
    m = re.search(
        r"(?:type|write|put)\s+(.+?)\s+(?:and\s+)?(?:save|store)\b",
        raw,
        re.I | re.S,
    )
    if m:
        return m.group(1).strip().strip("\"'")
    return None


def _clean_save_filename(name: str | None) -> str | None:
    if not name:
        return None
    n = name.strip().strip("\"'").rstrip(".,;:!")
    n = re.sub(r"\s+", " ", n).strip()
    return n or None


def _parse_save_target(lower: str) -> tuple[str | None, str | None]:
    """Return (filename|None, folder|None). Supports subfolders.

    Examples:
      save it on my desktop
      save it in desktop/notes
      save it in the notes folder on my desktop
      save as foo.txt in documents/work
      save it to desktop as king's story
    """
    # save [it] as NAME on/in FOLDER[/sub…]
    m = re.search(
        rf"(?:save|store)(?:\s+it)?\s+as\s+({_SAVE_FILENAME})\s+"
        rf"(?:in|on|to|into|onto|inside)\s+(?:my\s+|the\s+)?({_SAVE_FOLDER_PATH})\b",
        lower,
    )
    if m:
        return _clean_save_filename(m.group(1)), _normalize_save_folder(m.group(2))

    # save [it] in/on the SUB folder on/in ROOT
    # e.g. "save it in the notes folder on my desktop"
    m = re.search(
        rf"(?:save|store)(?:\s+it)?\s+"
        rf"(?:in|on|to|into|onto|inside)\s+(?:the\s+|my\s+)?"
        rf"({_SUBFOLDER_NAME})\s+folder\s+"
        rf"(?:on|in|under|inside)\s+(?:my\s+|the\s+)?({_SAVE_ROOTS})\b"
        rf"(?:\s+as\s+({_SAVE_FILENAME}))?",
        lower,
    )
    if m:
        sub = m.group(1).strip()
        root = _normalize_save_folder(m.group(2))
        name = _clean_save_filename(m.group(3)) if m.group(3) else None
        # avoid matching "desktop folder on desktop"
        if sub not in {
            "desktop",
            "downloads",
            "documents",
            "docs",
            "pictures",
            "photos",
            "music",
            "videos",
            "home",
            "temp",
        }:
            return name, f"{root}/{sub.strip()}"

    # save [it] in/on SUB on/in ROOT  (e.g. "in notes on desktop")
    m = re.search(
        rf"(?:save|store)(?:\s+it)?\s+"
        rf"(?:in|on|to|into|onto|inside)\s+(?:the\s+|my\s+)?"
        rf"({_SUBFOLDER_NAME})\s+"
        rf"(?:on|in|under|inside)\s+(?:my\s+|the\s+)?({_SAVE_ROOTS})\b"
        rf"(?:\s+as\s+({_SAVE_FILENAME}))?",
        lower,
    )
    if m:
        sub = m.group(1).strip()
        root = _normalize_save_folder(m.group(2))
        name = _clean_save_filename(m.group(3)) if m.group(3) else None
        # skip if sub is a known root (handled by path pattern below)
        if sub not in {
            "desktop",
            "downloads",
            "documents",
            "docs",
            "pictures",
            "photos",
            "music",
            "videos",
            "home",
            "temp",
            "my",
            "the",
        } and not re.match(rf"^{_SAVE_ROOTS}$", sub):
            return name, f"{root}/{sub.strip()}"

    # save [it] on/in FOLDER[/sub…] [as NAME]
    m = re.search(
        rf"(?:save|store)(?:\s+it)?\s+"
        rf"(?:in|on|to|into|onto|inside)\s+(?:my\s+|the\s+)?({_SAVE_FOLDER_PATH})"
        rf"(?:\s+as\s+({_SAVE_FILENAME}))?\b",
        lower,
    )
    if m:
        folder = _normalize_save_folder(m.group(1))
        name = _clean_save_filename(m.group(2)) if m.group(2) else None
        return name, folder

    # save [it] somewhere
    m = re.search(
        r"(?:save|store)(?:\s+it)?\s+(somewhere|someplace|anywhere)\b",
        lower,
    )
    if m:
        return None, "desktop"
    return None, None


def is_creative_write_brief(text: str) -> bool:
    """True when text is a brief like 'a story about a king', not body content."""
    t = text.strip().strip("\"'")
    if len(t) > 200:
        return False
    return _CREATIVE_BRIEF.match(t) is not None


def _fallback_creative_document(brief: str) -> str:
    """Deterministic short document when no LLM is available."""
    m = _CREATIVE_BRIEF.match(brief.strip().strip("\"'"))
    kind = (m.group("kind") if m else "story").strip().lower()
    topic = (m.group("topic") if m else brief).strip().rstrip(".,;!")
    title = kind.title()
    if kind in {"story", "short story", "tale"}:
        return (
            f"The {title}\n\n"
            f"Once, in a land shaped by {topic}, a quiet courage decided the day.\n"
            f"People remembered not the crown or the noise, but the choice to be kind.\n"
            f"And long after the banners faded, the story of {topic} was still told.\n\n"
            f"The End\n"
        )
    if kind == "poem":
        return (
            f"A poem about {topic}\n\n"
            f"Soft light on {topic},\n"
            f"a path we walk once more—\n"
            f"small words, full of sky.\n"
        )
    return (
        f"{title} about {topic}\n\n"
        f"This is a short {kind} about {topic}.\n"
        f"It was written so you have something real on disk, even offline.\n"
    )


def generate_write_content(brief: str, llm: LLMBackend | None = None) -> str:
    """Turn a creative brief into full document text (LLM if available)."""
    brief = brief.strip()
    if not brief:
        return brief
    if llm is not None and llm.is_available():
        try:
            out = llm.complete(
                (
                    f'Write the following document only. No preamble, no quotes, no "here is".\n'
                    f"Plain text. About 200-500 words unless a poem (then shorter).\n\n"
                    f"Request: write {brief}\n"
                ),
                system=(
                    "You write short plain-text documents for a desktop assistant. "
                    "Output only the document body."
                ),
                format=None,
                temperature=0.7,
            )
            out = (out or "").strip()
            # strip accidental wrapping quotes / code fences
            if out.startswith("```"):
                out = re.sub(r"^```(?:\w+)?\s*", "", out)
                out = re.sub(r"\s*```$", "", out)
            if len(out) >= 40:
                return out
        except Exception:  # noqa: BLE001
            pass
    return _fallback_creative_document(brief)


def expand_write_file_intent(intent: Intent, llm: LLMBackend | None = None) -> Intent:
    """If WriteFile text is a creative brief, generate the body before execute."""
    if intent.capability != Capability.WRITE_FILE:
        return intent
    text = intent.params.get("text")
    if text is None:
        text = intent.params.get("content")
    if text is None or not is_creative_write_brief(str(text)):
        return intent
    body = generate_write_content(str(text), llm)
    params = dict(intent.params)
    params["text"] = body
    params.pop("content", None)
    params["_generated_from"] = str(text)
    return intent.model_copy(update={"params": params})


def _write_and_open_plan(
    raw: str, text: str, folder: str, filename: str | None
) -> Intent:
    """WriteFile (+ open in default app, usually Notepad for .txt)."""
    write_params: dict[str, Any] = {
        "text": text,
        "folder": folder,
        "open": True,
    }
    if filename:
        write_params["filename"] = filename
    return Intent(
        raw=raw,
        capability=Capability.WRITE_FILE,
        params=write_params,
        confidence=1.0,
        planner_level=PlannerLevel.L0,
    )


def _try_notepad_type_save(raw: str, lower: str) -> Intent | None:
    """open notepad, type X and save it on desktop / somewhere."""
    if not re.search(r"\b(?:notepad|text\s*edit(?:or)?|wordpad)\b", lower):
        return None
    if not re.search(r"\b(?:type|write|put)\b", lower):
        return None
    if not re.search(r"\b(?:save|store)\b", lower):
        return None
    text = _extract_type_text(raw)
    if not text:
        return None
    filename, folder = _parse_save_target(lower)
    if not folder:
        folder = "desktop"
    return _write_and_open_plan(raw, text, folder, filename)


def _try_type_and_save(raw: str, lower: str) -> Intent | None:
    """type X and save it on my desktop (no app name)."""
    if not re.match(r"^(?:type|write|put)\s+", lower):
        return None
    if not re.search(r"\b(?:save|store)\b", lower):
        return None
    text = _extract_type_text(raw)
    if not text:
        return None
    filename, folder = _parse_save_target(lower)
    if not folder:
        return None
    return _write_and_open_plan(raw, text, folder, filename)


def _try_multi_step(raw: str, lower: str) -> Intent | None:
    """Parse common multi-action phrases into L2 plan steps."""
    # open notepad, type X and save it [as name] on/in desktop|somewhere
    notepad_save = _try_notepad_type_save(raw, lower)
    if notepad_save is not None:
        return notepad_save

    # type/write X and save [as name] on desktop (no open — still write + open)
    type_save = _try_type_and_save(raw, lower)
    if type_save is not None:
        return type_save

    # open spotify and play/search/pause/… (before generic open A and B)
    m = re.match(
        r"^(?:open|launch|start)\s+spotify\s+and\s+(.+)$",
        lower,
    )
    if m:
        rest = m.group(1).strip()
        # Re-parse the second clause as a Spotify intent
        rest_intent = _try_spotify_intent(raw, rest)
        if rest_intent is None and not rest.startswith(
            ("play", "search", "pause", "next", "previous", "shuffle", "repeat")
        ):
            rest_intent = _try_spotify_intent(raw, f"play {rest}")
        if rest_intent is not None and rest_intent.capability == Capability.CONTROL_SPOTIFY:
            return Intent(
                raw=raw,
                capability=Capability.LAUNCH_APPLICATION,
                params={
                    "_plan_steps": [
                        {
                            "capability": Capability.LAUNCH_APPLICATION.value,
                            "params": {"name": "spotify"},
                        },
                        {
                            "capability": Capability.CONTROL_SPOTIFY.value,
                            "params": dict(rest_intent.params),
                        },
                    ]
                },
                confidence=1.0,
                planner_level=PlannerLevel.L2,
            )
        # Fallback: open Spotify then play_item with the rest as query
        if rest.startswith("play "):
            q = rest[5:].strip()
        else:
            q = rest
        # Strip "latest … song" shape into params
        latest = bool(
            re.match(r"^(?:the\s+)?(?:latest|newest|most\s+recent|new|recent)\b", q)
        )
        artist = q
        if m2 := re.match(
            r"^(?:the\s+)?(?:latest|newest|most\s+recent|new|recent)\s+"
            r"(.+?)\s+(?:songs?|tracks?|music)(?:\s+artist)?$",
            q,
        ):
            artist = m2.group(1).strip()
        elif m2 := re.match(
            r"^(?:the\s+)?(?:latest|newest|most\s+recent|new|recent)\s+"
            r"(?:songs?|tracks?|music)\s+(?:by\s+|from\s+)?(?:artist\s+)?(.+?)"
            r"(?:\s+artist)?$",
            q,
        ):
            artist = m2.group(1).strip()
        elif m2 := re.match(
            r"^(?:the\s+)?(?:latest|newest|most\s+recent|new|recent)\s+"
            r"(?:by\s+|from\s+)(?:artist\s+)?(.+?)(?:\s+artist)?$",
            q,
        ):
            artist = m2.group(1).strip()
        artist = re.sub(r"^(?:by|from|artist)\s+", "", artist).strip()
        artist = re.sub(
            r"\s+(?:artist|artists|band|singer|album|albums|playlist|playlists|"
            r"songs?|tracks?|music)$",
            "",
            artist,
        ).strip()
        return Intent(
            raw=raw,
            capability=Capability.LAUNCH_APPLICATION,
            params={
                "_plan_steps": [
                    {
                        "capability": Capability.LAUNCH_APPLICATION.value,
                        "params": {"name": "spotify"},
                    },
                    {
                        "capability": Capability.CONTROL_SPOTIFY.value,
                        "params": {
                            "action": "play_item",
                            "query": artist,
                            "kind": "track",
                            "play": True,
                            "query_is_artist": True,
                            "latest": latest,
                        },
                    },
                ]
            },
            confidence=1.0,
            planner_level=PlannerLevel.L2,
        )

    # open X and search/google/look up Y (default Google; no Bing)
    m = re.match(
        r"^(?:open|launch|start)\s+(.+?)\s+and\s+"
        r"(?:search(?:\s+for)?|google|look\s+up)\s+(.+)$",
        lower,
    )
    if m:
        app, query = m.group(1).strip(), m.group(2).strip()
        tail = lower.split(" and ", 1)[-1]
        engine = "google"
        if "duckduckgo" in tail or tail.startswith("ddg"):
            engine = "duckduckgo"
        return Intent(
            raw=raw,
            capability=Capability.LAUNCH_APPLICATION,
            params={
                "_plan_steps": [
                    {
                        "capability": Capability.LAUNCH_APPLICATION.value,
                        "params": {"name": app},
                    },
                    {
                        "capability": Capability.SEARCH_WEB.value,
                        "params": {"query": query, "engine": engine},
                    },
                ]
            },
            confidence=1.0,
            planner_level=PlannerLevel.L2,
        )

    # open X and go to URL / open X and open URL
    m = re.match(
        r"^(?:open|launch|start)\s+(.+?)\s+and\s+"
        r"(?:go\s+to|open|browse)\s+(\S+)$",
        lower,
    )
    if m:
        app, url = m.group(1).strip(), m.group(2).strip()
        if not url.startswith("http"):
            url = "https://" + url
        return Intent(
            raw=raw,
            capability=Capability.LAUNCH_APPLICATION,
            params={
                "_plan_steps": [
                    {
                        "capability": Capability.LAUNCH_APPLICATION.value,
                        "params": {"name": app},
                    },
                    {
                        "capability": Capability.OPEN_URL.value,
                        "params": {"url": url},
                    },
                ]
            },
            confidence=1.0,
            planner_level=PlannerLevel.L2,
        )

    # open downloads and list [files]
    m = re.match(
        r"^(?:open|show)\s+(desktop|downloads|documents|docs|pictures|music|videos|home)"
        r"\s+and\s+list(?:\s+(?:files?|them|it))?$",
        lower,
    )
    if m:
        folder = m.group(1)
        return Intent(
            raw=raw,
            capability=Capability.OPEN_KNOWN_FOLDER,
            params={
                "_plan_steps": [
                    {
                        "capability": Capability.OPEN_KNOWN_FOLDER.value,
                        "params": {"name": folder},
                    },
                    {
                        "capability": Capability.LIST_DIRECTORY.value,
                        "params": {"path": folder},
                    },
                ]
            },
            confidence=1.0,
            planner_level=PlannerLevel.L2,
        )

    # open A and open B  /  open A and B (second is app name)
    m = re.match(
        r"^(?:open|launch|start)\s+(.+?)\s+and\s+(?:open\s+|launch\s+|start\s+)?(.+)$",
        lower,
    )
    if m:
        a, b = m.group(1).strip(), m.group(2).strip()
        # Avoid stealing type/save and search multi-steps / spotify play
        if "type" in a or "write" in a or b.startswith(
            (
                "search",
                "google",
                "look up",
                "go to",
                "save",
                "type",
                "write",
                "play",
                "pause",
                "next",
                "previous",
                "shuffle",
                "repeat",
            )
        ):
            return None
        if " and " in a:
            return None
        # Don't multi-step known single phrases
        if a in {"it", "that", "this"} or b in {"it", "that", "this"}:
            return None
        return Intent(
            raw=raw,
            capability=Capability.LAUNCH_APPLICATION,
            params={
                "_plan_steps": [
                    {
                        "capability": Capability.LAUNCH_APPLICATION.value,
                        "params": {"name": a},
                    },
                    {
                        "capability": Capability.LAUNCH_APPLICATION.value,
                        "params": {"name": b},
                    },
                ]
            },
            confidence=0.95,
            planner_level=PlannerLevel.L2,
        )

    return None


def _try_file_content_search_intent(raw: str, lower: str) -> Intent | None:
    def _strip_pc_suffix(s: str) -> tuple[str, str | None]:
        root: str | None = None
        s2 = s.strip()
        m_root = re.search(
            r"\s+(?:on|in|under|from)\s+"
            r"(?:my\s+|the\s+)?"
            r"("
            r"[a-z]:\\[\w .\\-]*|"
            r"[a-z]:|"
            r"[a-z]\s+drive|"
            r"drive\s+[a-z]|"
            r"desktop|downloads|documents|docs|pictures|photos|music|videos|home"
            r")\s*$",
            s2,
        )
        if m_root:
            root = m_root.group(1).strip()
            s2 = s2[: m_root.start()].strip()
        s2 = re.sub(
            r"\s+(?:on|in)\s+(?:my\s+|this\s+|the\s+)?(?:pc|computer|machine|hard\s+drive|laptop)s?\s*$",
            "",
            s2,
        ).strip()
        s2 = re.sub(r"\s+on\s+here\s*$", "", s2).strip()
        return s2, root

    def _strip_quotes(s: str) -> str:
        s = s.strip()
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
            return s[1:-1].strip()
        return s

    m = re.match(
        r"^(?:search\s+inside|search\s+in)\s+(?:my\s+)?files\s+for\s+(.+)$",
        lower,
    )
    if m:
        q, root = _strip_pc_suffix(m.group(1).strip())
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_FILE_CONTENT,
            params={"query": _strip_quotes(q), "root": root},
            confidence=0.98,
            planner_level=PlannerLevel.L1,
        )

    m = re.match(
        r"^(?:find|search)\s+(?:my\s+)?files\s+containing\s+(.+)$",
        lower,
    )
    if m:
        q, root = _strip_pc_suffix(m.group(1).strip())
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_FILE_CONTENT,
            params={"query": _strip_quotes(q), "root": root},
            confidence=0.98,
            planner_level=PlannerLevel.L1,
        )

    m = re.match(
        r"^find\s+text\s+(.+?)\s+(?:inside|in)\s+(?:my\s+)?files$",
        lower,
    )
    if m:
        q, root = _strip_pc_suffix(m.group(1).strip())
        return Intent(
            raw=raw,
            capability=Capability.SEARCH_FILE_CONTENT,
            params={"query": _strip_quotes(q), "root": root},
            confidence=0.98,
            planner_level=PlannerLevel.L1,
        )

    return None


def _pending_confirm_intent(text: str, state: BoltState) -> Intent | None:
    """If conversation has a pending policy action, handle yes/no."""
    cap_name = state.conversation.pending_capability
    if not cap_name:
        return None
    lower = text.strip().lower()
    if lower in {"yes", "y", "confirm", "ok", "okay", "do it", "proceed", "sure"}:
        cap = _capability_from_name(cap_name)
        if cap is None:
            return None
        params = dict(state.conversation.pending_params)
        params["confirmed"] = True
        # Dangerous power tools also need force for actual effect
        if cap in {
            Capability.SHUTDOWN,
            Capability.RESTART,
            Capability.SLEEP,
        }:
            params["force"] = True
        return Intent(
            raw=text.strip(),
            capability=cap,
            params=params,
            confidence=1.0,
            planner_level=PlannerLevel.L1,
        )
    if lower in {"no", "n", "cancel", "stop", "nevermind", "never mind", "abort"}:
        state.conversation.clear_pending()
        return Intent(
            raw=text.strip(),
            capability=Capability.ECHO,
            params={"text": "Cancelled."},
            confidence=1.0,
            planner_level=PlannerLevel.L0,
        )
    return None


def _capability_from_name(name: str | None) -> Capability | None:
    if not name:
        return None
    key = name.strip()
    for cap in Capability:
        if cap.value.lower() == key.lower() or cap.name.lower() == key.lower():
            return cap
    return None


def _extract_json(text: str) -> dict[str, Any] | None:
    text = text.strip()
    if not text:
        return None
    # Direct parse
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    # Fenced or embedded object
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            return None
    return None


def intent_from_llm_response(raw_user: str, model_text: str) -> Intent:
    data = _extract_json(model_text)
    if not data:
        return Intent(
            raw=raw_user,
            capability=Capability.ECHO,
            params={
                "text": (
                    "I couldn't parse that request. "
                    "Try rephrasing, or type 'help' for capabilities."
                )
            },
            confidence=0.2,
            planner_level=PlannerLevel.L2,
        )

    cap = _capability_from_name(str(data.get("capability", "")))
    params = data.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    conf = data.get("confidence", 0.7)
    try:
        conf_f = float(conf)
    except (TypeError, ValueError):
        conf_f = 0.7
    conf_f = max(0.0, min(1.0, conf_f))

    if cap is None:
        reason = data.get("reason") or model_text[:200]
        return Intent(
            raw=raw_user,
            capability=Capability.ECHO,
            params={"text": str(reason)},
            confidence=conf_f,
            planner_level=PlannerLevel.L2,
        )

    # Policy-sensitive tools: never auto-confirm from model
    if cap in {
        Capability.KILL_PROCESS,
        Capability.RUN_SHELL,
        Capability.SHUTDOWN,
        Capability.RESTART,
        Capability.SLEEP,
        Capability.EMPTY_RECYCLE_BIN,
    }:
        params = dict(params)
        params["confirmed"] = False

    return Intent(
        raw=raw_user,
        capability=cap,
        params=params,
        confidence=conf_f,
        planner_level=PlannerLevel.L2,
    )


class Understanding:
    """Rules first; Ollama/Phi-4 Mini for natural language when needed."""

    def __init__(
        self,
        llm: LLMBackend | None = None,
        *,
        prefer_llm: bool = False,
        rule_threshold: float = RULE_CONFIDENCE_THRESHOLD,
        memory_max_turns: int = LLM_MEMORY_MAX_TURNS,
    ) -> None:
        self.llm: LLMBackend = llm or NullLLM()
        self.prefer_llm = prefer_llm
        self.rule_threshold = rule_threshold
        self.memory_max_turns = max(1, int(memory_max_turns))
        self.last_source: str = "none"  # rules | selection | llm | …
        # Multi-turn LLM context: alternating user/assistant messages.
        # Cleared after memory_max_turns successful LLM exchanges (or /reset).
        self.llm_memory: list[dict[str, str]] = []
        self.llm_turn_count: int = 0
        self.last_memory_reset: bool = False  # True when auto-reset just fired

    def reset_llm_memory(self) -> str:
        """Clear multi-turn LLM context. Return a short status line."""
        turns = self.llm_turn_count
        msgs = len(self.llm_memory)
        self.llm_memory.clear()
        self.llm_turn_count = 0
        self.last_memory_reset = False
        if turns or msgs:
            return f"LLM memory reset ({turns} turn(s) cleared)."
        return "LLM memory already empty."

    def llm_memory_status(self) -> str:
        """Short status for /llm or diagnostics."""
        return (
            f"LLM memory: {self.llm_turn_count}/{self.memory_max_turns} turn(s)"
            f"  ·  {len(self.llm_memory)} message(s)"
        )

    def _remember_llm_turn(self, user_content: str, assistant_content: str) -> None:
        """Append one exchange; hard-reset after memory_max_turns."""
        self.llm_memory.append({"role": "user", "content": user_content})
        self.llm_memory.append({"role": "assistant", "content": assistant_content})
        self.llm_turn_count += 1
        self.last_memory_reset = False
        if self.llm_turn_count >= self.memory_max_turns:
            self.llm_memory.clear()
            self.llm_turn_count = 0
            self.last_memory_reset = True

    def _call_llm(self, user_content: str) -> str:
        """Call chat (preferred) or complete, including prior LLM memory."""
        chat_fn = getattr(self.llm, "chat", None)
        if callable(chat_fn):
            messages: list[dict[str, str]] = [
                {"role": "system", "content": _SYSTEM},
                *self.llm_memory,
                {"role": "user", "content": user_content},
            ]
            return str(chat_fn(messages, format="json"))

        history_block = ""
        if self.llm_memory:
            lines = [f"{m['role']}: {m['content']}" for m in self.llm_memory]
            history_block = "Prior turns:\n" + "\n".join(lines) + "\n\n"
        return str(
            self.llm.complete(
                f"{history_block}{user_content}",
                system=_SYSTEM,
                format="json",
            )
        )

    def understand(self, text: str, state: BoltState | None = None) -> Intent:
        state = state or BoltState()
        self.last_memory_reset = False

        # Policy confirm / cancel while an action is pending
        pending = _pending_confirm_intent(text, state)
        if pending is not None:
            self.last_source = "confirm" if pending.params.get("confirmed") else "cancel"
            return pending

        # L1 selection phrases against last_list (before generic rules)
        sel = try_selection_intent(text, state)
        if sel is not None:
            self.last_source = "selection"
            return sel

        # Ambiguous phrases → ask, don't guess (before LLM)
        clarify = try_clarify_intent(text, state)
        if clarify is not None:
            self.last_source = "clarify"
            return clarify

        rules = parse_intent(text)
        # Light session mode (B2): bare "search ken" after YouTube → YT search
        rules = apply_session_mode(rules, text, state)
        # Creative WriteFile briefs ("a story about…") → full body via LLM if possible
        rules = expand_write_file_intent(rules, self.llm)
        llm_ready = self.llm is not None and self.llm.is_available()

        use_llm = llm_ready and (
            self.prefer_llm
            or rules.capability is None
            or rules.confidence < self.rule_threshold
        )

        if not use_llm:
            self.last_source = "rules"
            if get_session_mode(state) and rules.capability == Capability.CONTROL_BROWSER:
                self.last_source = "rules+mode"
            return rules

        try:
            # Give model a tiny bit of list context for "the second one"
            list_hint = ""
            if state.conversation.last_list:
                list_hint = (
                    f"\nLast list kind={state.conversation.last_list_kind!r}, "
                    f"count={len(state.conversation.last_list)}. "
                    "If user is picking from it, use SelectItem with 1-based index "
                    "and optional action close/minimize/maximize/focus/open."
                )
            mode = get_session_mode(state)
            if mode:
                list_hint += (
                    f"\nActive session mode={mode!r} (short-lived). "
                    "Bare 'search X' while mode is youtube → ControlBrowser search on youtube."
                )
            user_content = (
                f'User said: """{text.strip()}"""{list_hint}\n\nReturn JSON only.'
            )
            model_text = self._call_llm(user_content)
            # Always record successful LLM exchanges (even if rules win later)
            self._remember_llm_turn(user_content, model_text)
            intent = intent_from_llm_response(text.strip(), model_text)
            intent = expand_write_file_intent(intent, self.llm)
            self.last_source = "llm"
            if (
                rules.capability is not None
                and rules.confidence >= self.rule_threshold
                and intent.confidence < rules.confidence
            ):
                self.last_source = "rules"
                return rules
            return intent
        except Exception as exc:  # noqa: BLE001
            if rules.capability is not None:
                self.last_source = "rules+llm-fallback"
                return rules
            self.last_source = "llm-error"
            return Intent(
                raw=text.strip(),
                capability=Capability.ECHO,
                params={
                    "text": (
                        f"Language model error ({exc}). "
                        "You can still use short commands like: time, help, open notepad"
                    )
                },
                confidence=0.1,
                planner_level=PlannerLevel.L2,
            )
