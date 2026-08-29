"""Bolt assistant — wires understanding → planner → runtime."""

from __future__ import annotations

from bolt.llm import LLMBackend, NullLLM, create_default_llm
from bolt.planner import Planner
from bolt.policy import PolicyEngine
from bolt.queue import SerialQueue
from bolt.registry import ToolRegistry
from bolt.resolver import CapabilityResolver
from bolt.runtime import ToolRuntime
from bolt.state import BoltState
from bolt.tools import register_builtin_tools
from bolt.types import RunResult, TraceEvent
from bolt.understanding import Understanding


class Bolt:
    """Main entry. Natural language via Ollama (Phi-4 Mini); tools stay deterministic."""

    def __init__(
        self,
        *,
        auto_confirm: bool = False,
        llm: LLMBackend | None = None,
        use_llm: bool = True,
        model: str | None = None,
        prefer_llm: bool = False,
    ) -> None:
        self.state = BoltState()
        self.registry = ToolRegistry()
        register_builtin_tools(self.registry)

        if llm is not None:
            self.llm: LLMBackend = llm
        elif use_llm:
            self.llm = create_default_llm(model=model, enabled=True)
        else:
            self.llm = NullLLM()

        self.understanding = Understanding(llm=self.llm, prefer_llm=prefer_llm)
        self.planner = Planner()
        self.resolver = CapabilityResolver(self.registry)
        self.policy = PolicyEngine(auto_confirm=auto_confirm)
        self.queue = SerialQueue()
        self.runtime = ToolRuntime(
            resolver=self.resolver,
            state=self.state,
            policy=self.policy,
            queue=self.queue,
        )

    @property
    def llm_name(self) -> str:
        return getattr(self.llm, "name", "none")

    def stop_llm(self) -> str:
        """Unload the local model (phi4-mini etc.) from VRAM."""
        unload = getattr(self.llm, "unload", None)
        if callable(unload):
            return str(unload())
        return "No LLM loaded."

    def llm_status(self) -> str:
        """Short status: backend name + currently loaded models + memory."""
        name = self.llm_name
        loaded_fn = getattr(self.llm, "loaded_models", None)
        loaded: list[str] = []
        if callable(loaded_fn):
            try:
                loaded = list(loaded_fn() or [])
            except Exception:  # noqa: BLE001
                loaded = []
        mem = self.understanding.llm_memory_status()
        avail = getattr(self.llm, "is_available", None)
        if callable(avail) and not avail():
            return f"LLM: {name} (unavailable)  ·  {mem}"
        if loaded:
            return f"LLM: {name}  ·  loaded: {', '.join(loaded)}  ·  {mem}"
        return f"LLM: {name}  ·  loaded: (none — idle)  ·  {mem}"

    def reset_llm_memory(self) -> str:
        """Clear multi-turn LLM context (same as /reset)."""
        return self.understanding.reset_llm_memory()

    def reset_session(self) -> str:
        """Clear LLM memory + light session mode (YouTube/web activity)."""
        llm_msg = self.understanding.reset_llm_memory()
        self.state.conversation.clear_session_mode()
        self.state.conversation.clear_pending()
        return f"{llm_msg} Session mode cleared."

    def handle(self, text: str) -> RunResult:
        self.state.conversation.turn += 1
        intent = self.understanding.understand(text, self.state)
        plan = self.planner.plan(intent, self.state)
        result = self.runtime.run_plan(plan)
        if result.trace is not None:
            result.trace.events.insert(
                1,
                TraceEvent(
                    stage="understanding",
                    message=self.understanding.last_source,
                    data={
                        "capability": intent.capability.value
                        if intent.capability
                        else None,
                        "confidence": intent.confidence,
                        "level": intent.planner_level.value,
                        "llm": self.llm_name,
                        "params": intent.params,
                    },
                ),
            )
        self.state.conversation.history.append(
            {
                "input": text,
                "success": result.success,
                "response": result.response,
                "plan_id": plan.id,
                "understanding": self.understanding.last_source,
            }
        )
        return result

    def shutdown(self) -> None:
        close = getattr(self.llm, "close", None)
        if callable(close):
            close()
        self.queue.shutdown()
