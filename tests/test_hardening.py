"""Golden tests for stress-test priorities: NL, selection actions, ambiguity, confirm, recovery, parser."""

from bolt.assistant import Bolt
from bolt.selection import parse_selection_action, selection_to_concrete_intent
from bolt.state import BoltState, ConversationState
from bolt.types import Capability, Intent, PlannerLevel, PolicyDecision
from bolt.understanding import normalize_command, parse_intent, try_clarify_intent


def _bolt(**kwargs) -> Bolt:
    kwargs.setdefault("use_llm", False)
    return Bolt(**kwargs)


# --- Parser robustness ---


def test_normalize_strips_punctuation_and_case():
    assert normalize_command("PLEASE OPEN CHROME!!!!") == "please open chrome"
    assert normalize_command("Open chrome???") == "open chrome"
    assert normalize_command("Open     chrome") == "open chrome"


def test_parser_launch_synonyms():
    for phrase in (
        "open chrome",
        "launch chrome",
        "start chrome",
        "run chrome",
        "fire up chrome",
        "bring up chrome",
        "OPEN chrome",
        "PLEASE OPEN CHROME!!!!",
        "Open chrome???",
        "Open     chrome",
    ):
        i = parse_intent(phrase)
        assert i.capability == Capability.LAUNCH_APPLICATION, phrase
        assert "chrome" in i.params["name"].lower(), phrase


def test_parser_volume_natural():
    assert parse_intent("mute everything").params["action"] == "mute"
    assert parse_intent("make it quieter").params["action"] == "down"
    assert parse_intent("volume up").params["action"] == "up"


def test_parser_system_phrases():
    assert parse_intent("battery level").capability == Capability.GET_BATTERY
    assert parse_intent("my ip").capability == Capability.GET_NETWORK_INFO
    assert parse_intent("disk space").capability == Capability.GET_DISK_SPACE


def test_parser_file_content_phrases():
    i = parse_intent("search inside files for 'TODO'")
    assert i.capability == Capability.SEARCH_FILE_CONTENT
    assert i.params["query"] == "todo"

    i2 = parse_intent("find files containing 'secret_key' on d drive")
    assert i2.capability == Capability.SEARCH_FILE_CONTENT
    assert i2.params["query"] == "secret_key"
    assert i2.params["root"] == "d drive"

    i3 = parse_intent("find text 'error' in files")
    assert i3.capability == Capability.SEARCH_FILE_CONTENT
    assert i3.params["query"] == "error"


# --- Selection actions ---


def test_parse_selection_action_close_n():
    assert parse_selection_action("close 2") == ("close", 2, None)
    assert parse_selection_action("minimize the second one") == ("minimize", 2, None)
    assert parse_selection_action("maximize last") == ("maximize", -1, None)
    assert parse_selection_action("close that") == ("close", -2, None)
    assert parse_selection_action("open the first one") == ("open", 1, None)
    assert parse_selection_action("open that pdf") == ("open", -2, "pdf")
    assert parse_selection_action("open first folder") == ("open", 1, "folder")


def test_selection_close_second_window():
    state = BoltState(
        conversation=ConversationState(
            last_list=[
                {"title": "Notepad", "hwnd": 1},
                {"title": "Chrome", "hwnd": 2},
            ],
            last_list_kind="windows",
            awaiting_selection=True,
        )
    )
    intent = Intent(
        raw="close 2",
        capability=Capability.SELECT_ITEM,
        params={"index": 2, "action": "close"},
        planner_level=PlannerLevel.L1,
    )
    concrete = selection_to_concrete_intent(intent, state)
    assert concrete.capability == Capability.CLOSE_WINDOW
    assert concrete.params["title"] == "Chrome"


def test_selection_minimize_first():
    state = BoltState(
        conversation=ConversationState(
            last_list=[{"title": "A"}, {"title": "B"}],
            last_list_kind="windows",
        )
    )
    intent = Intent(
        raw="minimize the first one",
        capability=Capability.SELECT_ITEM,
        params={"index": 1, "action": "minimize"},
        planner_level=PlannerLevel.L1,
    )
    concrete = selection_to_concrete_intent(intent, state)
    assert concrete.capability == Capability.MINIMIZE_WINDOW
    assert concrete.params["title"] == "A"


def test_list_then_close_second_via_understand():
    b = _bolt()
    try:
        b.state.conversation.last_list = [
            {"title": "Alpha Window"},
            {"title": "Beta Window"},
        ]
        b.state.conversation.last_list_kind = "windows"
        b.state.conversation.awaiting_selection = True

        intent = b.understanding.understand("close the second one", b.state)
        assert intent.capability == Capability.SELECT_ITEM
        assert intent.params.get("action") == "close"
        plan = b.planner.plan(intent, b.state)
        assert plan.steps[0].capability == Capability.CLOSE_WINDOW
        assert plan.steps[0].params["title"] == "Beta Window"
    finally:
        b.shutdown()


def test_close_that_uses_last_selected():
    b = _bolt()
    try:
        b.state.conversation.last_selected = {
            "title": "Sticky Notes",
            "_kind": "windows",
        }
        intent = b.understanding.understand("close that", b.state)
        assert intent.capability == Capability.SELECT_ITEM
        plan = b.planner.plan(intent, b.state)
        assert plan.steps[0].capability == Capability.CLOSE_WINDOW
        assert plan.steps[0].params["title"] == "Sticky Notes"
    finally:
        b.shutdown()


# --- Ambiguity ---


def test_clarify_open_it_without_context():
    c = try_clarify_intent("open it")
    assert c is not None
    assert c.capability == Capability.ECHO
    assert "list" in c.params["text"].lower() or "which" in c.params["text"].lower()


def test_clarify_browser():
    c = try_clarify_intent("launch the browser")
    assert c is not None
    assert "chrome" in c.params["text"].lower() or "browser" in c.params["text"].lower()


def test_clarify_project():
    c = try_clarify_intent("open my project")
    assert c is not None
    assert c.capability == Capability.ECHO


def test_handle_ambiguous_graceful():
    b = _bolt()
    try:
        r = b.handle("open it")
        assert r.success
        assert "which" in r.response.lower() or "list" in r.response.lower()
    finally:
        b.shutdown()


# --- Confirm flow ---


def test_confirm_yes_no_flow():
    b = _bolt(auto_confirm=False)
    try:
        r = b.handle("kill notepad")
        assert not r.success
        assert r.outcomes[0].policy.decision == PolicyDecision.CONFIRM
        assert b.state.conversation.pending_capability

        cancel = b.handle("no")
        assert cancel.success
        assert "cancel" in cancel.response.lower()
        assert b.state.conversation.pending_capability is None

        r2 = b.handle("kill notepad")
        assert not r2.success
        yes = b.handle("yes")
        # should not still be pending confirm (must be cleared immediately)
        assert b.state.conversation.pending_capability is None
        assert "confirmation" not in (yes.response or "").lower() or yes.success
    finally:
        b.shutdown()


# --- Recovery ---


def test_missing_path_recovery():
    b = _bolt()
    try:
        r = b.handle(r"open C:\Definitely\Not\Real\Path")
        assert not r.success
        assert "exist" in r.response.lower() or "couldn" in r.response.lower()
    finally:
        b.shutdown()


def test_missing_app_hint():
    b = _bolt()
    try:
        r = b.handle("open photoshop")
        # may fail with not found, or succeed if somehow installed
        if not r.success:
            assert "photoshop" in r.response.lower() or "couldn" in r.response.lower()
            assert "paint" in r.response.lower() or "install" in r.response.lower()
    finally:
        b.shutdown()


# --- Unknown ---


def test_unknown_graceful():
    b = _bolt()
    try:
        for phrase in ("bake me a cake", "teleport me", "become self-aware"):
            r = b.handle(phrase)
            assert r.success
            assert (
                "didn't understand" in r.response.lower()
                or "help" in r.response.lower()
            )
    finally:
        b.shutdown()


# --- File open from list ---


def test_selection_open_file():
    state = BoltState(
        conversation=ConversationState(
            last_list=[
                {"name": "a.txt", "path": r"C:\tmp\a.txt", "type": "file"},
                {"name": "b.pdf", "path": r"C:\tmp\b.pdf", "type": "file"},
            ],
            last_list_kind="files",
        )
    )
    intent = Intent(
        raw="open 2",
        capability=Capability.SELECT_ITEM,
        params={"index": 2, "action": "open"},
        planner_level=PlannerLevel.L1,
    )
    concrete = selection_to_concrete_intent(intent, state)
    assert concrete.capability == Capability.OPEN_DOCUMENT
    assert concrete.params["path"].endswith("b.pdf")
