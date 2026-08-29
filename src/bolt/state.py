"""Conversation and environment state — updated only after verification."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from pydantic import BaseModel, Field

from bolt.types import StateDelta


class ConversationState(BaseModel):
    last_list: list[Any] = Field(default_factory=list)
    last_list_kind: str | None = None
    awaiting_selection: bool = False
    # Last focused/opened item for "close that" / "open it"
    last_selected: dict[str, Any] | None = None
    last_capability: str | None = None
    # Light activity mode (B2): youtube | web | spotify | None — not full memory
    session_mode: str | None = None
    session_mode_at: float | None = None  # time.time() when mode was set
    # Policy: action waiting for yes/no in chat
    pending_capability: str | None = None
    pending_params: dict[str, Any] = Field(default_factory=dict)
    pending_prompt: str | None = None
    history: list[dict[str, Any]] = Field(default_factory=list)
    turn: int = 0

    def clear_pending(self) -> None:
        self.pending_capability = None
        self.pending_params = {}
        self.pending_prompt = None

    def clear_session_mode(self) -> None:
        self.session_mode = None
        self.session_mode_at = None


class BoltState(BaseModel):
    environment: dict[str, Any] = Field(default_factory=dict)
    applications: dict[str, Any] = Field(default_factory=dict)
    windows: dict[str, Any] = Field(default_factory=dict)
    conversation: ConversationState = Field(default_factory=ConversationState)
    preferences: dict[str, Any] = Field(default_factory=dict)
    memory: dict[str, Any] = Field(default_factory=dict)

    def apply(self, delta: StateDelta) -> None:
        """Apply verified state_delta. Call only after verification.ok."""
        if delta.environment:
            self.environment.update(delta.environment)
        if delta.applications:
            self.applications.update(delta.applications)
        if delta.windows:
            self.windows.update(delta.windows)
        if delta.preferences:
            self.preferences.update(delta.preferences)
        if delta.memory:
            self.memory.update(delta.memory)
        if delta.conversation:
            conv = self.conversation.model_dump()
            conv.update(delta.conversation)
            self.conversation = ConversationState.model_validate(conv)

    def snapshot(self) -> dict[str, Any]:
        return deepcopy(self.model_dump())
