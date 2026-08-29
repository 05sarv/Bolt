"""Tool contract — every Windows interaction is a deterministic tool."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from bolt.types import (
    Capability,
    ToolEstimate,
    ToolRequirements,
    ToolResult,
    VerificationResult,
)


class Tool(ABC):
    """Base tool. Subclasses implement can_execute / execute / verify."""

    name: str = "tool"
    capabilities: list[Capability] = []
    provider_id: str = "default"

    def requirements(self) -> ToolRequirements:
        return ToolRequirements()

    def estimate(self, params: dict[str, Any]) -> ToolEstimate:
        return ToolEstimate(duration_ms=50.0, reliability=0.95)

    @abstractmethod
    def can_execute(self, params: dict[str, Any]) -> bool:
        ...

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        """Human-readable reason when can_execute is False."""
        return f"{self.name} cannot run with the given parameters. Check the path or name and try again."

    @abstractmethod
    def execute(self, params: dict[str, Any]) -> ToolResult:
        ...

    def verify(
        self, params: dict[str, Any], result: ToolResult
    ) -> VerificationResult:
        """Default: trust structured success flag; tools may override."""
        if result.success:
            return VerificationResult(
                ok=True,
                confidence=result.confidence,
                signals=["tool_reported_success"],
            )
        return VerificationResult(
            ok=False,
            confidence=result.confidence,
            signals=["tool_reported_failure"],
            message=result.error,
        )

    def cancel(self) -> None:
        """Optional cooperative cancel for long-running tools."""
        return None
