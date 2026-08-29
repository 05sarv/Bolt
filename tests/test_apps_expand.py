"""App resolution + expanded natural phrases (portable: optional apps may be missing)."""

import sys

import pytest

from bolt.discover import resolve_executable as _resolve_executable
from bolt.tools.apps import _resolve_target
from bolt.types import Capability
from bolt.understanding import parse_intent


def test_resolve_chrome_if_installed():
    """Chrome is optional — must not crash; assert only when present."""
    if sys.platform != "win32":
        pytest.skip("Windows only")
    key, target = _resolve_target("chrome")
    path = _resolve_executable(key, target)
    if path:
        assert "chrome" in path.lower()


def test_resolve_opera_aliases():
    for name in ("opera", "operagx", "opera gx"):
        key, target = _resolve_target(name)
        path = _resolve_executable(key, target)
        if path:
            assert "opera" in path.lower()


def test_resolve_edge():
    """Edge is built-in on modern Windows — should resolve on a normal PC."""
    if sys.platform != "win32":
        pytest.skip("Windows only")
    key, target = _resolve_target("edge")
    path = _resolve_executable(key, target)
    assert path is not None
    assert "msedge" in path.lower() or "edge" in path.lower()


def test_clock_is_protocol_not_exe():
    """Windows Clock is a Store app — portable via ms-clock: on any PC."""
    from bolt.discover import is_protocol_target

    for name in ("clock", "alarms", "timer", "stopwatch", "windows clock"):
        key, target = _resolve_target(name)
        assert target == "ms-clock:", name
        assert is_protocol_target(target)
        assert _resolve_executable(key, target) == "ms-clock:"


def test_resolve_code_if_present():
    key, target = _resolve_target("code")
    path = _resolve_executable(key, target)
    if path:
        assert "code" in path.lower()


def test_preferred_browser_defaults_to_opera(monkeypatch):
    """Shippable default: Opera/GX first; Chrome still works when Opera missing."""
    from bolt.tools import browser as br

    monkeypatch.delenv("BOLT_CDP_BROWSER", raising=False)
    monkeypatch.delenv("BOLT_CDP_BROWSER_PATH", raising=False)
    keys = br._preferred_browser_keys()
    assert keys[0] == "opera"
    assert "operagx" in keys
    assert "chrome" in keys
    # Env override still wins
    monkeypatch.setenv("BOLT_CDP_BROWSER", "chrome")
    keys2 = br._preferred_browser_keys()
    assert keys2[0] == "chrome"


def test_shared_launch_uses_real_chrome_user_data(monkeypatch, tmp_path):
    """Shared launch uses junction→real User Data + Profile 1 (not empty browser-cdp)."""
    from pathlib import Path

    from bolt.tools import browser as br

    fake = Path(r"C:\fake\chrome.exe")
    real = tmp_path / "Google" / "Chrome" / "User Data"
    real.mkdir(parents=True)
    (real / "Profile 1").mkdir()
    link = tmp_path / "Bolt" / "browser-profiles" / "chrome"
    link.mkdir(parents=True)
    # Pretend junction already points at real profile
    monkeypatch.setattr(br, "_default_user_data_dir", lambda _exe: real)
    monkeypatch.setattr(
        br,
        "_ensure_user_data_link",
        lambda _real, browser_key="chrome": link,
    )
    monkeypatch.delenv("BOLT_CDP_USER_DATA", raising=False)
    monkeypatch.delenv("BOLT_CDP_DIRECT_USER_DATA", raising=False)
    monkeypatch.delenv("BOLT_CDP_PROFILE", raising=False)
    args = br._launch_args_shared(fake, start_url="https://youtube.com")
    joined = " ".join(args)
    assert "--remote-debugging-port=" in joined
    assert "--remote-allow-origins=*" in args
    assert any(a.startswith("--user-data-dir=") for a in args)
    ud = next(a.split("=", 1)[1] for a in args if a.startswith("--user-data-dir="))
    assert str(link) == ud
    assert "browser-cdp" not in ud  # empty isolated profile path
    assert "--profile-directory=Profile 1" in args
    assert args[-1] == "https://youtube.com"


def test_profile_directory_uses_last_used(monkeypatch, tmp_path):
    """Opera-style Default last_used wins over Profile 1 when env unset."""
    import json
    from pathlib import Path

    from bolt.tools import browser as br

    fake = Path(r"C:\Software Files\OperaGX\opera.exe")
    ud = tmp_path / "Opera GX Stable"
    (ud / "Default").mkdir(parents=True)
    (ud / "Profile 1").mkdir()
    (ud / "Local State").write_text(
        json.dumps({"profile": {"last_used": "Default"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(br, "_default_user_data_dir", lambda _exe: ud)
    monkeypatch.delenv("BOLT_CDP_PROFILE", raising=False)
    assert br.profile_directory(fake) == "Default"
    monkeypatch.setenv("BOLT_CDP_PROFILE", "Profile 1")
    assert br.profile_directory(fake) == "Profile 1"


def test_resolved_user_data_custom_override(monkeypatch, tmp_path):
    from pathlib import Path

    from bolt.tools import browser as br

    custom = tmp_path / "custom-data"
    custom.mkdir()
    monkeypatch.setenv("BOLT_CDP_USER_DATA", str(custom))
    got = br._resolved_user_data_dir(Path(r"C:\fake\chrome.exe"))
    assert got == custom


def test_cdp_no_empty_profile_window_by_default(monkeypatch):
    """Chrome already open → do NOT open empty Bolt profile window (default)."""
    from pathlib import Path

    from bolt.tools import browser as br

    fake = Path(r"C:\fake\chrome.exe")
    launched: list[list[str]] = []

    monkeypatch.setattr(br, "_chromium_candidates", lambda: [fake])
    monkeypatch.setattr(br, "_browser_process_running", lambda _exe: True)
    monkeypatch.setattr(br, "_use_bolt_profile", lambda: False)
    monkeypatch.setattr(br, "cdp_available", lambda **_kw: False)
    monkeypatch.delenv("BOLT_CDP_USER_DATA", raising=False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_ISOLATED", raising=False)
    monkeypatch.delenv("BOLT_CDP_NO_ISOLATED_FALLBACK", raising=False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_BROWSER_FALLBACK", raising=False)

    def fake_popen(args, **_kw):
        launched.append(list(args))

        class _P:
            pid = 1

        return _P()

    monkeypatch.setattr(br.subprocess, "Popen", fake_popen)

    ok, msg = br.ensure_cdp(start_url="https://youtube.com")
    assert ok is False
    assert "already open" in msg.lower()
    assert not launched, f"empty-profile window must not launch: {launched}"


def test_cdp_isolated_opt_in_when_browser_already_open(monkeypatch):
    """BOLT_CDP_ALLOW_ISOLATED=1 restores empty controllable second window."""
    from pathlib import Path

    from bolt.tools import browser as br

    fake = Path(r"C:\fake\chrome.exe")
    launched: list[list[str]] = []

    monkeypatch.setattr(br, "_chromium_candidates", lambda: [fake])
    monkeypatch.setattr(br, "_browser_process_running", lambda _exe: True)
    monkeypatch.setattr(br, "_use_bolt_profile", lambda: False)
    monkeypatch.delenv("BOLT_CDP_USER_DATA", raising=False)
    monkeypatch.setenv("BOLT_CDP_ALLOW_ISOLATED", "1")
    monkeypatch.delenv("BOLT_CDP_NO_ISOLATED_FALLBACK", raising=False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_BROWSER_FALLBACK", raising=False)

    def fake_cdp(**_kw):
        return bool(launched) and any(
            "user-data-dir" in " ".join(a).lower() for a in launched
        )

    monkeypatch.setattr(br, "cdp_available", fake_cdp)

    def fake_popen(args, **_kw):
        launched.append(list(args))

        class _P:
            pid = 1

        return _P()

    monkeypatch.setattr(br.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(br.time, "sleep", lambda _s: None)

    ok, msg = br.ensure_cdp()
    assert ok is True, msg
    assert "bolt profile" in msg.lower() or "controllable" in msg.lower()
    assert launched
    joined = " ".join(launched[-1]).lower()
    assert "remote-debugging-port" in joined
    assert "user-data-dir" in joined


def test_cdp_does_not_cascade_to_second_browser(monkeypatch, tmp_path):
    """Slow/failed preferred browser must not open another product (dual-browser)."""
    from pathlib import Path

    from bolt.tools import browser as br

    opera = Path(r"C:\fake\opera.exe")
    chrome = Path(r"C:\fake\chrome.exe")
    launched: list[str] = []
    ud = tmp_path / "ud"
    ud.mkdir()

    # Preferred first in candidate list (Opera default order)
    monkeypatch.setattr(br, "_chromium_candidates", lambda: [opera, chrome])
    monkeypatch.setattr(br, "_browser_process_running", lambda exe: False)
    monkeypatch.setattr(br, "_use_bolt_profile", lambda: False)
    monkeypatch.setattr(br, "cdp_available", lambda **_kw: False)
    # Avoid mklink during unit test (Popen is faked below)
    monkeypatch.setattr(br, "_resolved_user_data_dir", lambda _exe: ud)
    monkeypatch.delenv("BOLT_CDP_USER_DATA", raising=False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_ISOLATED", raising=False)
    monkeypatch.delenv("BOLT_CDP_NO_ISOLATED_FALLBACK", raising=False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_BROWSER_FALLBACK", raising=False)
    br.set_session_cdp_browser(None)

    def fake_popen(args, **_kw):
        launched.append(str(args[0]).lower())

        class _P:
            pid = 1

        return _P()

    # After launch, process appears running (shared launched_no_cdp path)
    def fake_running(exe: Path) -> bool:
        return any("opera" in a for a in launched) and "opera" in str(exe).lower()

    monkeypatch.setattr(br, "_browser_process_running", fake_running)
    monkeypatch.setattr(br.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(br.time, "sleep", lambda _s: None)
    # Poll always false → shared fails; isolated must not run by default
    monkeypatch.setattr(br, "_poll_cdp_ready", lambda **_kw: False)

    ok, msg = br.ensure_cdp(start_url="https://youtube.com")
    assert ok is False
    assert "opera" in msg.lower() or "debugging" in msg.lower()
    assert not any("chrome" in a for a in launched), f"Chrome should not launch: {launched}"
    assert any("opera" in a for a in launched)
    assert len(launched) == 1


def test_cdp_falls_back_when_preferred_already_open(monkeypatch, tmp_path):
    """Opera already open without debug → launch free Chrome with CDP (not Opera message forever)."""
    from pathlib import Path

    from bolt.tools import browser as br

    opera = Path(r"C:\fake\OperaGX\opera.exe")
    chrome = Path(r"C:\fake\chrome.exe")
    launched: list[str] = []
    ud = tmp_path / "ud"
    ud.mkdir()

    monkeypatch.setattr(br, "_chromium_candidates", lambda: [opera, chrome])
    monkeypatch.setattr(br, "_use_bolt_profile", lambda: False)
    monkeypatch.setattr(br, "cdp_available", lambda **_kw: False)
    monkeypatch.setattr(br, "_resolved_user_data_dir", lambda _exe: ud)
    monkeypatch.delenv("BOLT_CDP_USER_DATA", raising=False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_ISOLATED", raising=False)
    monkeypatch.delenv("BOLT_CDP_NO_ISOLATED_FALLBACK", raising=False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_BROWSER_FALLBACK", raising=False)
    br.set_session_cdp_browser(None)

    def fake_running(exe: Path) -> bool:
        # Opera already open; Chrome free until we launch it
        name = str(exe).lower()
        if "opera" in name:
            return True
        if "chrome" in name:
            return any("chrome" in a for a in launched)
        return False

    def fake_popen(args, **_kw):
        launched.append(str(args[0]).lower())

        class _P:
            pid = 1

        return _P()

    def fake_poll(**_kw):
        return any("chrome" in a for a in launched)

    monkeypatch.setattr(br, "_browser_process_running", fake_running)
    monkeypatch.setattr(br.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(br.time, "sleep", lambda _s: None)
    monkeypatch.setattr(br, "_poll_cdp_ready", fake_poll)

    ok, msg = br.ensure_cdp(start_url="https://chatgpt.com")
    assert ok is True, msg
    assert "chrome" in msg.lower()
    assert any("chrome" in a for a in launched)
    assert not any("opera" in a for a in launched), "must not re-launch blocked Opera"
    assert br._session_cdp_browser == "chrome"


def test_session_cdp_browser_prefers_open_chrome(monkeypatch):
    from bolt.tools import browser as br

    monkeypatch.delenv("BOLT_CDP_BROWSER", raising=False)
    br.set_session_cdp_browser("chrome")
    keys = br._preferred_browser_keys()
    assert keys[0] == "chrome"
    br.set_session_cdp_browser(None)


def test_cdp_hard_fail_when_browser_already_open(monkeypatch):
    """Default: already-open Chrome without debug → fail CDP (soft-open handles URL)."""
    from pathlib import Path

    from bolt.tools import browser as br

    fake = Path(r"C:\fake\chrome.exe")
    monkeypatch.setattr(br, "_chromium_candidates", lambda: [fake])
    monkeypatch.setattr(br, "_browser_process_running", lambda _exe: True)
    monkeypatch.setattr(br, "cdp_available", lambda **_kw: False)
    monkeypatch.setattr(br, "_use_bolt_profile", lambda: False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_ISOLATED", raising=False)
    monkeypatch.delenv("BOLT_CDP_NO_ISOLATED_FALLBACK", raising=False)
    monkeypatch.delenv("BOLT_CDP_USER_DATA", raising=False)

    ok, msg = br.ensure_cdp()
    assert ok is False
    assert "already open" in msg.lower()


def test_navigate_soft_open_without_cdp(monkeypatch):
    """If CDP cannot start at all, open youtube still soft-opens the URL."""
    from pathlib import Path

    from bolt.tools import browser as br

    fake = Path(r"C:\fake\chrome.exe")
    launched: list[list[str]] = []

    monkeypatch.setattr(br, "_chromium_candidates", lambda: [fake])
    monkeypatch.setattr(br, "_browser_process_running", lambda _exe: True)
    monkeypatch.setattr(br, "cdp_available", lambda **_kw: False)
    monkeypatch.setattr(br, "_use_bolt_profile", lambda: False)
    monkeypatch.delenv("BOLT_CDP_ALLOW_ISOLATED", raising=False)
    monkeypatch.delenv("BOLT_CDP_NO_ISOLATED_FALLBACK", raising=False)
    monkeypatch.delenv("BOLT_CDP_USER_DATA", raising=False)

    def fake_popen(args, **_kw):
        launched.append(list(args))

        class _P:
            pid = 1

        return _P()

    monkeypatch.setattr(br.subprocess, "Popen", fake_popen)

    r = br.action_navigate("youtube.com")
    assert r.success
    assert r.data.get("via") == "soft-open"
    assert "youtube.com" in str(r.data.get("url") or "")
    assert launched, "expected browser launch"
    assert any("youtube" in a.lower() for a in launched[0])


def test_navigate_focuses_existing_youtube_tab(monkeypatch):
    """open youtube should focus an existing YT tab (no 20s Page.navigate hang)."""
    from bolt.tools import browser as br

    activated: list[str] = []
    monkeypatch.setattr(br, "ensure_cdp", lambda **_kw: (True, "CDP ready"))
    monkeypatch.setattr(
        br,
        "list_page_targets",
        lambda: [
            {
                "id": "tab-yt",
                "title": "YouTube",
                "url": "https://www.youtube.com/",
                "type": "page",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/x",
            }
        ],
    )
    monkeypatch.setattr(br, "_activate_target", lambda tid: activated.append(tid))
    monkeypatch.setattr(
        br,
        "_new_tab",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not new-tab")),
    )

    r = br.action_navigate("youtube.com")
    assert r.success
    assert r.data.get("via") == "cdp-focus"
    assert r.data.get("cdp") is True
    assert "YouTube" in str(r.data.get("message") or "")
    assert activated == ["tab-yt"]


def test_navigate_uses_http_new_tab_when_no_match(monkeypatch):
    """When no same-site tab exists, open via HTTP /json/new (not flaky WS)."""
    from bolt.tools import browser as br

    monkeypatch.setattr(br, "cdp_available", lambda **_kw: True)
    monkeypatch.setattr(br, "ensure_cdp", lambda **_kw: (True, "CDP ready"))
    monkeypatch.setattr(br, "list_page_targets", lambda: [])
    monkeypatch.setattr(br, "_activate_target", lambda _tid: None)
    monkeypatch.setattr(
        br,
        "_new_tab",
        lambda url: {
            "id": "new-1",
            "title": "",
            "url": url,
            "type": "page",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/new",
        },
    )
    monkeypatch.setattr(
        br,
        "_with_page",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("WS path not needed")),
    )

    r = br.action_navigate("youtube.com")
    assert r.success
    assert r.data.get("via") == "cdp-new"
    assert r.data.get("cdp") is True
    assert "youtube.com" in str(r.data.get("url") or "")


def test_navigate_cold_launch_does_not_open_second_window(monkeypatch):
    """Cold start already opens start_url — must not /json/new or soft-open again.

    Simulates the race where CDP is up before the start_url tab is listed yet;
    old code called /json/new and opened a second YouTube window.
    """
    from bolt.tools import browser as br

    new_tab_calls: list[str] = []
    soft_calls: list[str] = []
    activated: list[str] = []
    ensure_urls: list[str | None] = []
    polls = {"n": 0}
    yt_page = {
        "id": "launch-yt",
        "title": "YouTube",
        "url": "https://www.youtube.com/",
        "type": "page",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/y",
    }

    # CDP was down before ensure (cold launch path)
    monkeypatch.setattr(br, "cdp_available", lambda **_kw: False)
    monkeypatch.setattr(
        br,
        "ensure_cdp",
        lambda **kw: (
            ensure_urls.append(kw.get("start_url")),
            (True, "Launched Chrome"),
        )[1],
    )

    def fake_list_pages():
        # First checks empty (start_url still settling); then tab appears
        polls["n"] += 1
        if polls["n"] < 3:
            return []
        return [yt_page]

    monkeypatch.setattr(br, "list_page_targets", fake_list_pages)
    monkeypatch.setattr(br, "_activate_target", lambda tid: activated.append(tid))
    monkeypatch.setattr(
        br,
        "_new_tab",
        lambda url: new_tab_calls.append(url) or None,
    )
    monkeypatch.setattr(
        br,
        "_open_url_without_cdp",
        lambda url, **_k: soft_calls.append(url)
        or type("R", (), {"success": True, "data": {"via": "soft-open"}})(),
    )
    monkeypatch.setattr(br.time, "sleep", lambda _s: None)

    r = br.action_navigate("youtube.com")
    assert r.success
    assert r.data.get("via") == "cdp-launch"
    assert r.data.get("cdp") is True
    assert activated == ["launch-yt"]
    assert ensure_urls and ensure_urls[0] and "youtube" in ensure_urls[0].lower()
    assert not new_tab_calls, f"second tab/window: {new_tab_calls}"
    assert not soft_calls, f"soft-open second window: {soft_calls}"


def test_youtube_phrases():
    # "youtube/yt …" catalog shapes still hit SearchMedia (tool uses CDP for YT)
    media_cases = [
        ("search youtube for lo-fi beats", "lo-fi beats"),
        ("youtube interstellar soundtrack", "interstellar soundtrack"),
        ("yt jazz piano", "jazz piano"),
    ]
    for phrase, q in media_cases:
        i = parse_intent(phrase)
        assert i.capability == Capability.SEARCH_MEDIA, phrase
        assert q in i.params["query"], phrase

    # "search X on/in/inside youtube" and trailing "youtube" → ControlBrowser CDP
    browser_cases = [
        ("search abcd in youtube", "abcd"),
        ("look up cats on youtube", "cats"),
        ("search ken inside youtube", "ken"),
        ("search kenyan youtube", "kenyan"),
        ("search for cats on youtube", "cats"),
        ("search kin inside youtube", "kin"),
    ]
    for phrase, q in browser_cases:
        i = parse_intent(phrase)
        assert i.capability == Capability.CONTROL_BROWSER, phrase
        assert i.params.get("action") == "search", phrase
        assert i.params.get("site") == "youtube", phrase
        assert q in str(i.params.get("query") or ""), phrase


def test_browser_nav_and_click_phrases():
    """go back / reload / click imperfect video titles."""
    for phrase in (
        "go back",
        "back",
        "page back",
        "go back on youtube",
        "browser back",
    ):
        i = parse_intent(phrase)
        assert i.capability == Capability.CONTROL_BROWSER, phrase
        assert i.params.get("action") == "back", phrase

    for phrase in ("reload", "refresh", "reload the page", "reload youtube"):
        i = parse_intent(phrase)
        assert i.capability == Capability.CONTROL_BROWSER, phrase
        assert i.params.get("action") == "reload", phrase

    for phrase in ("go forward", "forward", "page forward"):
        i = parse_intent(phrase)
        assert i.capability == Capability.CONTROL_BROWSER, phrase
        assert i.params.get("action") == "forward", phrase

    # Click bare text → click action (fuzzy match in tool)
    i = parse_intent("click on never gonna give you up")
    assert i.capability == Capability.CONTROL_BROWSER
    assert i.params.get("action") == "click"
    assert "never gonna" in i.params.get("text", "")

    # Click video titled X → play_video (fuzzy title)
    i = parse_intent("click on the video titled cats")
    assert i.capability == Capability.CONTROL_BROWSER
    assert i.params.get("action") == "play_video"
    assert i.params.get("title") == "cats"

    i = parse_intent("click video called lo-fi hip hop")
    assert i.params.get("action") == "play_video"
    assert "lo-fi" in str(i.params.get("title") or "")

    # Click video N → index
    i = parse_intent("click video 3")
    assert i.params.get("action") == "play_video"
    assert i.params.get("index") == 3

    # open youtube stays navigate (not LaunchApp); open opera is LaunchApp
    i = parse_intent("open youtube")
    assert i.capability == Capability.CONTROL_BROWSER
    assert i.params.get("action") == "navigate"
    assert "youtube" in str(i.params.get("url") or "")
    i = parse_intent("open opera")
    assert i.capability == Capability.LAUNCH_APPLICATION
    assert "opera" in str(i.params.get("name") or "").lower()


def test_list_page_targets_does_not_prefer_youtube(monkeypatch):
    """Generic tab pick must not always jump to YouTube (broke click on X)."""
    from bolt.tools import browser as br

    monkeypatch.setattr(
        br,
        "list_targets",
        lambda: [
            {
                "id": "yt",
                "type": "page",
                "title": "YouTube",
                "url": "https://www.youtube.com/",
                "webSocketDebuggerUrl": "ws://x/yt",
            },
            {
                "id": "ntp",
                "type": "page",
                "title": "New Tab",
                "url": "chrome://newtab/",
                "webSocketDebuggerUrl": "ws://x/ntp",
            },
            {
                "id": "chat",
                "type": "page",
                "title": "ChatGPT",
                "url": "https://chatgpt.com/",
                "webSocketDebuggerUrl": "ws://x/chat",
            },
        ],
    )
    pages = br.list_page_targets()
    assert pages
    # First http tab should be stable order among http — not forced YouTube-only
    urls = [str(p.get("url") or "") for p in pages]
    assert any("chatgpt.com" in u for u in urls)
    # youtube must not always be index 0 solely because it is youtube
    # (http tabs rank before chrome://; among http, sort is by title)
    first_http = next(u for u in urls if u.startswith("http"))
    # With equal http rank, title sort: ChatGPT before YouTube
    assert "chatgpt.com" in first_http


def test_action_click_does_not_force_youtube_tab(monkeypatch):
    """click on X must not prefer_url_substr=youtube.com."""
    from bolt.tools import browser as br

    seen: dict = {}

    def fake_with_page(fn, **kw):
        seen.update(kw)
        return True, {
            "ok": True,
            "via": "text",
            "text": "Magenta",
            "href": "",
            "score": 80,
        }, ""

    monkeypatch.setattr(br, "_with_page", fake_with_page)
    r = br.action_click(text="magenta")
    assert r.success
    assert seen.get("prefer_url_substr") in (None, "")
    assert "Magenta" in str(r.data.get("message") or "")


def test_action_click_site_fallback_navigates(monkeypatch):
    """click on youtube with no DOM hit → navigate (open youtube path still separate)."""
    from bolt.tools import browser as br

    monkeypatch.setattr(
        br,
        "_with_page",
        lambda *_a, **_k: (
            True,
            {
                "ok": False,
                "error": "no matching clickable text",
                "tried": "youtube",
                "candidates": 0,
                "page": "chrome://newtab/",
                "samples": [],
            },
            "",
        ),
    )
    nav_urls: list[str] = []

    def fake_nav(url):
        nav_urls.append(url)
        return type(
            "R",
            (),
            {
                "success": True,
                "data": {"url": url, "via": "cdp"},
                "error": None,
            },
        )()

    monkeypatch.setattr(br, "action_navigate", fake_nav)
    r = br.action_click(text="youtube")
    assert r.success
    assert r.data.get("via") == "navigate-fallback"
    assert nav_urls and "youtube.com" in nav_urls[0]


def test_chromium_start_page_not_youtube():
    from pathlib import Path

    from bolt.tools import apps as apps_mod

    assert "youtube" not in apps_mod._chromium_start_page_url("opera").lower()
    assert "youtube" not in apps_mod._chromium_start_page_url("chrome").lower()
    assert "startpage" in apps_mod._chromium_start_page_url(
        "opera", Path(r"C:\Software Files\OperaGX\opera.exe")
    ).lower() or "opera" in apps_mod._chromium_start_page_url("opera").lower()
    assert "newtab" in apps_mod._chromium_start_page_url("chrome").lower()


def test_web_search_still_works():
    i = parse_intent("search python dataclasses")
    assert i.capability == Capability.SEARCH_WEB
    assert "python" in i.params["query"]

    # Bare "search X" stays SearchWeb without session mode
    i2 = parse_intent("search ken")
    assert i2.capability == Capability.SEARCH_WEB
    assert i2.params["query"] == "ken"


def test_session_mode_youtube_rewrites_bare_search():
    from bolt.state import BoltState
    from bolt.understanding import apply_session_mode
    import time

    state = BoltState()
    state.conversation.session_mode = "youtube"
    state.conversation.session_mode_at = time.time()
    bare = parse_intent("search ken")
    assert bare.capability == Capability.SEARCH_WEB
    rewritten = apply_session_mode(bare, "search ken", state)
    assert rewritten.capability == Capability.CONTROL_BROWSER
    assert rewritten.params.get("site") == "youtube"
    assert rewritten.params.get("query") == "ken"

    # Explicit google is not stolen
    g = parse_intent("google ken")
    assert apply_session_mode(g, "google ken", state).capability == Capability.SEARCH_WEB


def test_file_search_phrases():
    for phrase, q in (
        ("find budget.xlsx", "budget.xlsx"),
        ("locate my resume", "my resume"),
        ("do i have a file called notes.txt", "notes.txt"),
        ("look for anything named report", "report"),
    ):
        i = parse_intent(phrase)
        assert i.capability == Capability.SEARCH_FILES, phrase
        assert q in i.params["query"], (phrase, i.params)


def test_folder_need_phrase():
    i = parse_intent("i need the downloads folder")
    assert i.capability == Capability.OPEN_KNOWN_FOLDER
    assert "download" in i.params["name"]


def test_launch_synonyms_more():
    for phrase in (
        "open chrome",
        "fire up chrome",
        "i need notepad",
        "let's use calculator",
        "boot up edge",
    ):
        i = parse_intent(phrase)
        assert i.capability == Capability.LAUNCH_APPLICATION, phrase


def test_clipboard_phrases():
    assert parse_intent("what's on my clipboard").capability == Capability.CLIPBOARD_GET
    i = parse_intent("copy hello world")
    assert i.capability == Capability.CLIPBOARD_SET
    assert "hello world" in i.params["text"]


def test_notify_remind():
    i = parse_intent("remind me to stretch")
    assert i.capability == Capability.NOTIFY
    assert "stretch" in i.params["message"]


def test_screenshot_phrases():
    assert parse_intent("take a screenshot").capability == Capability.TAKE_SCREENSHOT
