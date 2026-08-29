"""Capability resolver — selects providers, never creates plans."""

from __future__ import annotations

from typing import Any

from bolt.registry import ToolRegistry
from bolt.state import BoltState
from bolt.tool import Tool
from bolt.types import Capability, PlanStep


class CapabilityResolver:
    """
    Selection priority (DESIGN.md):
    1. Explicit user request (provider_hint)
    2. CanExecute()
    3. User preferences
    4. Current context
    5. Reliability
    6. Speed
    7. Cost
    """

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    def resolve(self, step: PlanStep, state: BoltState) -> Tool | None:
        candidates = self.registry.providers_for(step.capability)
        if not candidates:
            return None

        if step.provider_hint:
            for t in candidates:
                if t.name == step.provider_hint or t.provider_id == step.provider_hint:
                    if t.can_execute(step.params):
                        return t

        preferred = state.preferences.get("providers", {})
        preferred_name = preferred.get(step.capability.value)

        scored: list[tuple[float, Tool]] = []
        for tool in candidates:
            if not tool.can_execute(step.params):
                continue
            score = self._score(tool, step, state, preferred_name)
            scored.append((score, tool))

        if not scored:
            return None
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[0][1]

    def _score(
        self,
        tool: Tool,
        step: PlanStep,
        state: BoltState,
        preferred_name: str | None,
    ) -> float:
        est = tool.estimate(step.params)
        score = 0.0

        # 3. User preferences
        if preferred_name and tool.name == preferred_name:
            score += 100.0

        # 4. Context: prefer last used provider for capability
        last = state.conversation.last_capability
        last_provider = state.preferences.get("last_provider")
        if last == step.capability.value and last_provider == tool.name:
            score += 20.0

        # 5. Reliability
        score += est.reliability * 10.0

        # 6. Speed (prefer faster)
        score += max(0.0, 5.0 - (est.duration_ms / 1000.0))

        # 7. Cost (prefer cheaper)
        score += max(0.0, 5.0 - est.cost)

        return score

    def can_any(self, capability: Capability, params: dict[str, Any]) -> bool:
        return any(
            t.can_execute(params) for t in self.registry.providers_for(capability)
        )
