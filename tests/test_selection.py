from bolt.assistant import Bolt
from bolt.selection import (
    parse_selection_action,
    parse_selection_index,
    selection_to_concrete_intent,
)
from bolt.state import BoltState, ConversationState
from bolt.types import Capability, Intent, PlannerLevel


def test_parse_selection_index():
    assert parse_selection_index("2") == 2
    assert parse_selection_index("select 3") == 3
    assert parse_selection_index("the second one") == 2
    assert parse_selection_index("first") == 1
    assert parse_selection_index("last") == -1
    assert parse_selection_index("hello") is None


def test_parse_selection_action_basic():
    assert parse_selection_action("close 2") == ("close", 2, None)
    assert parse_selection_action("focus last") == ("focus", -1, None)
    assert parse_selection_action("open the first pdf") == ("open", 1, "pdf")


def test_selection_expands_to_focus_window():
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
        raw="2",
        capability=Capability.SELECT_ITEM,
        params={"index": 2},
        planner_level=PlannerLevel.L1,
    )
    concrete = selection_to_concrete_intent(intent, state)
    assert concrete.capability == Capability.FOCUS_WINDOW
    assert concrete.params["title"] == "Chrome"


def test_list_then_select_flow():
    b = Bolt(use_llm=False)
    try:
        # Seed a list via state (avoid depending on real windows)
        b.state.conversation.last_list = [
            {"title": "Alpha Window", "hwnd": 10},
            {"title": "Beta Window", "hwnd": 20},
        ]
        b.state.conversation.last_list_kind = "windows"
        b.state.conversation.awaiting_selection = True

        intent = b.understanding.understand("2", b.state)
        assert intent.capability == Capability.SELECT_ITEM
        plan = b.planner.plan(intent, b.state)
        assert plan.steps[0].capability == Capability.FOCUS_WINDOW
        assert plan.steps[0].params["title"] == "Beta Window"
    finally:
        b.shutdown()


def test_disk_and_network_rules():
    from bolt.understanding import parse_intent

    assert parse_intent("disk space").capability == Capability.GET_DISK_SPACE
    assert parse_intent("my ip").capability == Capability.GET_NETWORK_INFO
    assert parse_intent("open downloads").capability == Capability.OPEN_KNOWN_FOLDER
    assert parse_intent("next track").capability == Capability.PLAY_MEDIA
    assert parse_intent("next track").params["action"] == "next"


def test_new_capabilities_registered():
    b = Bolt(use_llm=False)
    try:
        caps = set(b.registry.list_capabilities())
        assert Capability.GET_DISK_SPACE in caps
        assert Capability.GET_NETWORK_INFO in caps
        assert Capability.OPEN_KNOWN_FOLDER in caps
        assert Capability.CLOSE_WINDOW in caps
        # SelectItem is planner-only (no tool) — not required in registry
    finally:
        b.shutdown()


def test_disk_tool_runs():
    b = Bolt(use_llm=False)
    try:
        r = b.handle("disk space")
        assert r.success
        assert "GB" in r.response or "free" in r.response.lower()
    finally:
        b.shutdown()
