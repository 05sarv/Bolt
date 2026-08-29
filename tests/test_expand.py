from bolt.assistant import Bolt
from bolt.types import Capability, PolicyDecision
from bolt.understanding import parse_intent


def test_new_rule_intents():
    assert parse_intent("show desktop").capability == Capability.SHOW_DESKTOP
    assert parse_intent("list downloads").capability == Capability.LIST_DIRECTORY
    assert parse_intent("wifi settings").capability == Capability.OPEN_SETTINGS
    assert parse_intent("minimize notepad").capability == Capability.MINIMIZE_WINDOW
    assert parse_intent("maximize chrome").capability == Capability.MAXIMIZE_WINDOW


def test_list_directory_tool():
    b = Bolt(use_llm=False)
    try:
        r = b.handle("list home")
        assert r.success
        assert b.state.conversation.last_list_kind == "files"
        assert b.state.conversation.awaiting_selection
    finally:
        b.shutdown()


def test_policy_confirm_in_chat():
    b = Bolt(use_llm=False, auto_confirm=False)
    try:
        r = b.handle("kill notepad")
        assert not r.success
        assert b.state.conversation.pending_capability == "KillProcess"
        assert "confirmation" in r.response.lower() or "yes" in r.response.lower()

        # Cancel
        r2 = b.handle("no")
        assert r2.success
        assert "cancel" in r2.response.lower()
        assert b.state.conversation.pending_capability is None
    finally:
        b.shutdown()


def test_registry_has_new_caps():
    b = Bolt(use_llm=False)
    try:
        caps = set(b.registry.list_capabilities())
        for c in (
            Capability.SHOW_DESKTOP,
            Capability.LIST_DIRECTORY,
            Capability.OPEN_SETTINGS,
            Capability.MINIMIZE_WINDOW,
            Capability.MAXIMIZE_WINDOW,
        ):
            assert c in caps
    finally:
        b.shutdown()
