"""Debug / meta tools."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bolt.tool import Tool
from bolt.types import Capability, StateDelta, ToolResult

if TYPE_CHECKING:
    from bolt.registry import ToolRegistry


class EchoTool(Tool):
    name = "echo"
    provider_id = "core"
    capabilities = [Capability.ECHO]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        text = str(params.get("text", ""))
        return ToolResult(
            success=True,
            data={"message": text, "text": text},
            confidence=1.0,
        )


class ListCapabilitiesTool(Tool):
    name = "list_capabilities"
    provider_id = "core"
    capabilities = [Capability.LIST_ITEMS]

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    def can_execute(self, params: dict[str, Any]) -> bool:
        return params.get("kind") in (None, "capabilities", "items")

    def execute(self, params: dict[str, Any]) -> ToolResult:
        caps = [c.value for c in self._registry.list_capabilities()]
        items = [{"name": c} for c in caps]
        return ToolResult(
            success=True,
            data={
                "kind": "capabilities",
                "items": items,
                "message": "Available capabilities:\n"
                + "\n".join(f"  - {c}" for c in caps),
            },
            confidence=1.0,
            state_delta=StateDelta(
                conversation={
                    "last_list": items,
                    "last_list_kind": "capabilities",
                    "awaiting_selection": False,
                }
            ),
        )
