"""Planner — produces immutable execution plans. Always shallowest level."""

from __future__ import annotations

from bolt.selection import selection_to_concrete_intent
from bolt.state import BoltState
from bolt.types import (
    Capability,
    ExecutionPlan,
    Intent,
    PlanStep,
    PlannerLevel,
)


class Planner:
    def plan(self, intent: Intent, state: BoltState | None = None) -> ExecutionPlan:
        state = state or BoltState()

        # L1: expand SelectItem against conversation.last_list
        if intent.capability == Capability.SELECT_ITEM:
            concrete = selection_to_concrete_intent(intent, state)
            return self._single_step(concrete)

        if intent.capability is None or intent.confidence <= 0:
            return ExecutionPlan(
                level=PlannerLevel.L0,
                intent=intent,
                steps=[
                    PlanStep(
                        capability=Capability.ECHO,
                        params={
                            "text": (
                                f"I didn't understand: {intent.raw!r}. "
                                "Try 'help' for examples."
                            )
                        },
                    )
                ],
            )

        # L2 multi-step (rules or LLM): params["_plan_steps"]
        multi = intent.params.get("_plan_steps")
        if isinstance(multi, list) and multi:
            return self._multi_step(intent, multi)

        return self._single_step(intent)

    def _multi_step(self, intent: Intent, multi: list) -> ExecutionPlan:
        steps: list[PlanStep] = []
        for raw_step in multi:
            if not isinstance(raw_step, dict):
                continue
            cap = _cap(raw_step.get("capability"))
            if cap is None:
                continue
            params = raw_step.get("params") or {}
            if not isinstance(params, dict):
                params = {}
            # Never auto-confirm dangerous from multi-step payload
            if cap in {
                Capability.KILL_PROCESS,
                Capability.RUN_SHELL,
                Capability.SHUTDOWN,
                Capability.RESTART,
                Capability.EMPTY_RECYCLE_BIN,
            }:
                params = {**params, "confirmed": bool(params.get("confirmed"))}
            steps.append(PlanStep(capability=cap, params=params))

        if not steps:
            return self._single_step(intent)

        return ExecutionPlan(
            level=PlannerLevel.L2,
            intent=intent,
            steps=steps,
        )

    def _single_step(self, intent: Intent) -> ExecutionPlan:
        assert intent.capability is not None
        level = intent.planner_level
        if level == PlannerLevel.L2:
            # Single capability from LLM still runs as L0/L1 step
            level = PlannerLevel.L0
        if intent.capability in {
            Capability.LIST_WINDOWS,
            Capability.LIST_PROCESSES,
            Capability.LIST_ITEMS,
            Capability.SEARCH_FILES,
            Capability.SELECT_ITEM,
        } or intent.params.get("from_selection"):
            level = PlannerLevel.L1

        provider_hint = intent.params.get("provider")
        # Keep _selected for runtime bookkeeping; strip planner multi + provider
        params = {
            k: v
            for k, v in intent.params.items()
            if k not in {"provider", "_plan_steps"}
        }

        return ExecutionPlan(
            level=level,
            intent=intent,
            steps=[
                PlanStep(
                    capability=intent.capability,
                    params=params,
                    provider_hint=provider_hint if isinstance(provider_hint, str) else None,
                )
            ],
        )


def _cap(name: object) -> Capability | None:
    if name is None:
        return None
    key = str(name).strip()
    for c in Capability:
        if c.value == key or c.name == key or c.value.lower() == key.lower():
            return c
    return None
