from bolt.registry import ToolRegistry
from bolt.resolver import CapabilityResolver
from bolt.state import BoltState
from bolt.tool import Tool
from bolt.types import Capability, PlanStep, ToolResult


class DummyA(Tool):
    name = "dummy_a"
    provider_id = "a"
    capabilities = [Capability.ECHO]

    def can_execute(self, params):
        return True

    def execute(self, params):
        return ToolResult(success=True, data={"who": "a"})

    def estimate(self, params):
        from bolt.types import ToolEstimate

        return ToolEstimate(reliability=0.5, duration_ms=100)


class DummyB(Tool):
    name = "dummy_b"
    provider_id = "b"
    capabilities = [Capability.ECHO]

    def can_execute(self, params):
        return params.get("ok", True)

    def execute(self, params):
        return ToolResult(success=True, data={"who": "b"})

    def estimate(self, params):
        from bolt.types import ToolEstimate

        return ToolEstimate(reliability=0.99, duration_ms=10)


def test_prefers_higher_reliability():
    reg = ToolRegistry()
    reg.register(DummyA())
    reg.register(DummyB())
    resolver = CapabilityResolver(reg)
    state = BoltState()
    tool = resolver.resolve(
        PlanStep(capability=Capability.ECHO, params={}), state
    )
    assert tool is not None
    assert tool.name == "dummy_b"


def test_provider_hint():
    reg = ToolRegistry()
    reg.register(DummyA())
    reg.register(DummyB())
    resolver = CapabilityResolver(reg)
    tool = resolver.resolve(
        PlanStep(capability=Capability.ECHO, params={}, provider_hint="dummy_a"),
        BoltState(),
    )
    assert tool is not None
    assert tool.name == "dummy_a"


def test_can_execute_filters():
    reg = ToolRegistry()
    reg.register(DummyB())
    resolver = CapabilityResolver(reg)
    tool = resolver.resolve(
        PlanStep(capability=Capability.ECHO, params={"ok": False}),
        BoltState(),
    )
    assert tool is None
