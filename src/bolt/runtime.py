"""Tool runtime — CanExecute → Execute → Verify → Update State."""

from __future__ import annotations

import time
from typing import Any

from bolt.policy import PolicyEngine
from bolt.queue import SerialQueue
from bolt.resolver import CapabilityResolver
from bolt.state import BoltState
from bolt.types import (
    ExecutionPlan,
    ExecutionTrace,
    PolicyDecision,
    RunResult,
    StepOutcome,
    ToolResult,
    VerificationResult,
)


class ToolRuntime:
    def __init__(
        self,
        resolver: CapabilityResolver,
        state: BoltState,
        policy: PolicyEngine | None = None,
        queue: SerialQueue | None = None,
    ) -> None:
        self.resolver = resolver
        self.state = state
        self.policy = policy or PolicyEngine()
        self.queue = queue or SerialQueue()

    def run_plan(self, plan: ExecutionPlan) -> RunResult:
        trace = ExecutionTrace(plan_id=plan.id)
        trace.add("input", plan.intent.raw, {"level": plan.level.value})
        outcomes: list[StepOutcome] = []

        for step in plan.steps:
            outcome = self.queue.run(lambda s=step: self._run_step(s, plan, trace))
            outcomes.append(outcome)
            if not outcome.result.success or not outcome.verification.ok:
                break

        success = bool(outcomes) and all(
            o.result.success and o.verification.ok for o in outcomes
        )
        response = self._format_response(outcomes, success)
        trace.add("response", response, {"success": success})

        return RunResult(
            plan=plan,
            outcomes=outcomes,
            success=success,
            response=response,
            trace=trace,
        )

    def _run_step(
        self, step: Any, plan: ExecutionPlan, trace: ExecutionTrace
    ) -> StepOutcome:
        from bolt.types import PlanStep

        assert isinstance(step, PlanStep)

        trace.add("planner", f"step {step.id}", {"capability": step.capability.value})

        verdict = self.policy.evaluate(step.capability, step.params)
        trace.add("policy", verdict.decision.value, {"reason": verdict.reason})

        if verdict.decision == PolicyDecision.DENY:
            return StepOutcome(
                step=step,
                provider="none",
                result=ToolResult(success=False, error=verdict.reason),
                verification=VerificationResult(ok=False, message=verdict.reason),
                policy=verdict,
            )

        if verdict.decision == PolicyDecision.CONFIRM:
            # Conversation workflow: wait for yes/no (DESIGN: conversation temp state)
            prompt = (
                f"{step.capability.value} needs confirmation. "
                f"Reply yes to proceed, or no to cancel."
            )
            self.state.conversation.pending_capability = step.capability.value
            self.state.conversation.pending_params = dict(step.params)
            self.state.conversation.pending_prompt = prompt
            return StepOutcome(
                step=step,
                provider="none",
                result=ToolResult(
                    success=False,
                    error=prompt,
                    data={"message": prompt, "needs_confirmation": True},
                ),
                verification=VerificationResult(
                    ok=False, message=prompt, signals=["needs_confirmation"]
                ),
                policy=verdict,
            )

        if verdict.decision == PolicyDecision.ALLOW:
            if step.capability.value == self.state.conversation.pending_capability:
                self.state.conversation.clear_pending()

        tool = self.resolver.resolve(step, self.state)
        if tool is None:
            msg = f"No provider for {step.capability.value}"
            trace.add("resolver", msg)
            return StepOutcome(
                step=step,
                provider="none",
                result=ToolResult(success=False, error=msg),
                verification=VerificationResult(ok=False, message=msg),
                policy=verdict,
            )

        trace.add("resolver", f"selected {tool.name}")
        # Strip internal selection bookkeeping before tools see params
        exec_params = {
            k: v for k, v in step.params.items() if not str(k).startswith("_")
        }
        selected_meta = step.params.get("_selected")

        if not tool.can_execute(exec_params):
            msg = tool.cannot_execute_reason(exec_params)
            return StepOutcome(
                step=step,
                provider=tool.name,
                result=ToolResult(success=False, error=msg),
                verification=VerificationResult(ok=False, message=msg),
                policy=verdict,
            )

        t0 = time.perf_counter()
        result = tool.execute(exec_params)
        duration = (time.perf_counter() - t0) * 1000
        result.duration_ms = duration
        trace.add(
            "tool",
            tool.name,
            {"success": result.success, "error": result.error},
            duration_ms=duration,
        )

        verification = tool.verify(exec_params, result)
        trace.add(
            "verification",
            "ok" if verification.ok else "fail",
            {
                "confidence": verification.confidence,
                "signals": verification.signals,
                "unknown": verification.unknown,
            },
        )

        if verification.ok and result.success and not result.state_delta.is_empty():
            self.state.apply(result.state_delta)
            trace.add("state", "applied delta")

        if verification.ok and result.success:
            self.state.conversation.last_capability = step.capability.value
            self.state.conversation.clear_pending()
            if isinstance(selected_meta, dict):
                self.state.conversation.last_selected = dict(selected_meta)
            elif step.params.get("from_selection") and step.params.get("title"):
                self.state.conversation.last_selected = {
                    "title": step.params["title"],
                    "_kind": "windows",
                }
            elif step.params.get("from_selection") and step.params.get("path"):
                self.state.conversation.last_selected = {
                    "path": step.params["path"],
                    "_kind": "files",
                }
            prefs = dict(self.state.preferences)
            prefs["last_provider"] = tool.name
            self.state.preferences = prefs

        return StepOutcome(
            step=step,
            provider=tool.name,
            result=result,
            verification=verification,
            policy=verdict,
        )

    def _format_response(self, outcomes: list[StepOutcome], success: bool) -> str:
        if not outcomes:
            return "No steps executed."
        parts: list[str] = []
        for o in outcomes:
            if o.result.success and o.verification.ok:
                data = o.result.data
                if "message" in data:
                    parts.append(str(data["message"]))
                elif "items" in data:
                    items = data["items"]
                    kind = data.get("kind", "items")
                    lines = [f"{kind} ({len(items)}):"]
                    for i, item in enumerate(items[:20], 1):
                        if isinstance(item, dict):
                            label = item.get("title") or item.get("name") or str(item)
                        else:
                            label = str(item)
                        lines.append(f"  {i}. {label}")
                    if len(items) > 20:
                        lines.append(f"  ... and {len(items) - 20} more")
                    parts.append("\n".join(lines))
                else:
                    parts.append(f"{o.step.capability.value}: ok ({o.provider})")
            else:
                if o.result.data.get("needs_confirmation") and o.result.data.get(
                    "message"
                ):
                    parts.append(str(o.result.data["message"]))
                else:
                    err = o.result.error or o.verification.message or "failed"
                    parts.append(f"{o.step.capability.value}: {err}")
        return "\n".join(parts)
