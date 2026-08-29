"""Tool registry — maps capabilities to provider tools."""

from __future__ import annotations

from bolt.tool import Tool
from bolt.types import Capability


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._by_capability: dict[Capability, list[str]] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        self._tools[tool.name] = tool
        for cap in tool.capabilities:
            self._by_capability.setdefault(cap, []).append(tool.name)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def providers_for(self, capability: Capability) -> list[Tool]:
        names = self._by_capability.get(capability, [])
        return [self._tools[n] for n in names if n in self._tools]

    def list_tools(self) -> list[Tool]:
        return list(self._tools.values())

    def list_capabilities(self) -> list[Capability]:
        return sorted(self._by_capability.keys(), key=lambda c: c.value)
