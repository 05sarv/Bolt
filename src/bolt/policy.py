"""Policy engine — confirmations and permissions before execution."""

from __future__ import annotations

from typing import Any

from bolt.types import Capability, PolicyDecision, PolicyVerdict

# Capabilities that always require confirmation in MVP
_CONFIRM: set[Capability] = {
    Capability.KILL_PROCESS,
    Capability.SHUTDOWN,
    Capability.RESTART,
    Capability.RUN_SHELL,
    Capability.EMPTY_RECYCLE_BIN,
}

# Capabilities denied unless explicitly allowed via prefs
_DENY_BY_DEFAULT: set[Capability] = set()


class PolicyEngine:
    def __init__(
        self,
        *,
        auto_confirm: bool = False,
        allowed_dangerous: set[Capability] | None = None,
    ) -> None:
        self.auto_confirm = auto_confirm
        self.allowed_dangerous = allowed_dangerous or set()

    def evaluate(
        self, capability: Capability, params: dict[str, Any]
    ) -> PolicyVerdict:
        if capability in _DENY_BY_DEFAULT and capability not in self.allowed_dangerous:
            return PolicyVerdict(
                decision=PolicyDecision.DENY,
                reason="Capability denied by default policy",
                capability=capability,
            )

        if capability in _CONFIRM and capability not in self.allowed_dangerous:
            if self.auto_confirm or params.get("confirmed") is True:
                return PolicyVerdict(
                    decision=PolicyDecision.ALLOW,
                    reason="Confirmed by user or auto_confirm",
                    capability=capability,
                )
            return PolicyVerdict(
                decision=PolicyDecision.CONFIRM,
                reason=f"{capability.value} requires confirmation (pass confirmed=true)",
                capability=capability,
            )

        return PolicyVerdict(
            decision=PolicyDecision.ALLOW,
            reason="Allowed",
            capability=capability,
        )
