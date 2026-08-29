from bolt.assistant import Bolt
from bolt.types import Capability, PolicyDecision


def _bolt(**kwargs) -> Bolt:
    # Unit tests stay offline; natural-language uses Ollama in integration tests.
    kwargs.setdefault("use_llm", False)
    return Bolt(**kwargs)


def test_echo_roundtrip():
    b = _bolt()
    try:
        r = b.handle("echo hello bolt")
        assert r.success
        assert "hello bolt" in r.response
        assert r.trace is not None
        assert any(e.stage == "verification" for e in r.trace.events)
    finally:
        b.shutdown()


def test_help_lists_capabilities():
    b = _bolt()
    try:
        r = b.handle("help")
        assert r.success
        assert "LaunchApplication" in r.response or "capabilities" in r.response.lower()
    finally:
        b.shutdown()


def test_time():
    b = _bolt()
    try:
        r = b.handle("time")
        assert r.success
        assert r.response
    finally:
        b.shutdown()


def test_policy_blocks_kill_without_confirm():
    b = _bolt(auto_confirm=False)
    try:
        r = b.handle("kill notepad")
        assert not r.success
        assert r.outcomes
        assert r.outcomes[0].policy is not None
        assert r.outcomes[0].policy.decision == PolicyDecision.CONFIRM
    finally:
        b.shutdown()


def test_state_updates_after_success():
    b = _bolt()
    try:
        r = b.handle("system info")
        assert r.success
        assert b.state.environment.get("system_info") or "system" in r.response.lower()
    finally:
        b.shutdown()


def test_unknown_command_graceful():
    b = _bolt()
    try:
        r = b.handle("blargle fizz")
        assert r.success  # echo of help message
        assert "didn't understand" in r.response.lower() or "help" in r.response.lower()
    finally:
        b.shutdown()


def test_registry_has_many_capabilities():
    b = _bolt()
    try:
        caps = b.registry.list_capabilities()
        assert len(caps) >= 15
        assert Capability.LAUNCH_APPLICATION in caps
        assert Capability.ADJUST_VOLUME in caps
    finally:
        b.shutdown()
