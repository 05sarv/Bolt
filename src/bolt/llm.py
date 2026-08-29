"""Optional LLM backends. Ollama CLI/API — no desktop GUI required.

Uses the local Ollama HTTP API (same engine as `ollama` in a terminal).
If the API is down, starts `ollama serve` in the background.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from typing import Any


DEFAULT_MODEL = os.environ.get("BOLT_OLLAMA_MODEL", "phi4-mini")
DEFAULT_HOST = os.environ.get("BOLT_OLLAMA_HOST", "http://127.0.0.1:11434")


class LLMBackend(ABC):
    """Interface for L2 understanding / planning."""

    @abstractmethod
    def complete(self, prompt: str, **kwargs: Any) -> str:
        """Return model text for a prompt."""

    def is_available(self) -> bool:
        return True

    def unload(self) -> str:
        """Unload model from memory/VRAM. Return a short status message."""
        return "No LLM loaded."

    def loaded_models(self) -> list[str]:
        """Names of models currently resident in the server (if known)."""
        return []

    @property
    def name(self) -> str:
        return self.__class__.__name__


class NullLLM(LLMBackend):
    def complete(self, prompt: str, **kwargs: Any) -> str:
        raise RuntimeError("No LLM configured.")

    def is_available(self) -> bool:
        return False

    @property
    def name(self) -> str:
        return "none"


class OllamaLLM(LLMBackend):
    """Talk to Ollama over HTTP (what the terminal `ollama` client uses).

    No Ollama tray/GUI required — only the `ollama` binary + a model pull.
    """

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        host: str = DEFAULT_HOST,
        *,
        timeout: float = 120.0,
        auto_serve: bool = True,
        temperature: float = 0.1,
    ) -> None:
        self.model = model
        self.host = host.rstrip("/")
        self.timeout = timeout
        self.auto_serve = auto_serve
        self.temperature = temperature
        self._serve_proc: subprocess.Popen[str] | None = None

    @property
    def name(self) -> str:
        return f"ollama:{self.model}"

    def is_available(self) -> bool:
        try:
            self._ensure_server()
            return self._tags() is not None
        except Exception:  # noqa: BLE001
            return False

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        format: str | dict[str, Any] | None = "json",
        **kwargs: Any,
    ) -> str:
        self._ensure_server()
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": kwargs.get("temperature", self.temperature),
            },
        }
        if system:
            payload["system"] = system
        if format is not None:
            payload["format"] = format

        data = self._post("/api/generate", payload)
        text = data.get("response", "")
        if not isinstance(text, str):
            text = str(text)
        return text.strip()

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        format: str | dict[str, Any] | None = "json",
        **kwargs: Any,
    ) -> str:
        self._ensure_server()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": kwargs.get("temperature", self.temperature),
            },
        }
        if format is not None:
            payload["format"] = format
        data = self._post("/api/chat", payload)
        msg = data.get("message") or {}
        return str(msg.get("content", "")).strip()

    def close(self) -> None:
        """Stop a serve process we started (does not kill a pre-existing server)."""
        if self._serve_proc is not None and self._serve_proc.poll() is None:
            self._serve_proc.terminate()
            try:
                self._serve_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._serve_proc.kill()
            self._serve_proc = None

    def loaded_models(self) -> list[str]:
        """Models currently loaded in Ollama (from /api/ps)."""
        if not self._ping():
            return []
        try:
            data = self._get("/api/ps")
        except Exception:  # noqa: BLE001
            return []
        models = data.get("models") or []
        names: list[str] = []
        for m in models:
            if not isinstance(m, dict):
                continue
            name = m.get("name") or m.get("model") or ""
            if name:
                names.append(str(name))
        return names

    def unload(self, model: str | None = None) -> str:
        """Unload model(s) from VRAM via keep_alive=0.

        If *model* is None, unloads this backend's model and any other
        currently loaded models (frees GPU for STT etc.).
        """
        if not self._ping():
            return "Ollama is not running — nothing to unload."

        targets: list[str] = []
        if model:
            targets = [model]
        else:
            # Prefer configured model first, then anything still resident
            seen: set[str] = set()
            for name in [self.model, *self.loaded_models()]:
                key = name.split(":")[0].lower()
                if not name or key in seen:
                    continue
                seen.add(key)
                targets.append(name)
            if not targets:
                targets = [self.model]

        unloaded: list[str] = []
        errors: list[str] = []
        for name in targets:
            try:
                # Empty generate with keep_alive=0 drops the model from memory.
                self._post(
                    "/api/generate",
                    {
                        "model": name,
                        "prompt": "",
                        "keep_alive": 0,
                        "stream": False,
                    },
                )
                unloaded.append(name)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{name}: {e}")

        # Also try CLI `ollama stop` when available (covers runner edge cases)
        ollama = shutil.which("ollama")
        if not ollama:
            candidate = os.path.expandvars(
                r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
            )
            if os.path.isfile(candidate):
                ollama = candidate
        if ollama:
            for name in targets:
                try:
                    subprocess.run(
                        [ollama, "stop", name],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=15,
                        check=False,
                    )
                except Exception:  # noqa: BLE001
                    pass

        still = self.loaded_models()
        if unloaded and not still:
            return f"Stopped {', '.join(unloaded)} — VRAM freed."
        if unloaded and still:
            return (
                f"Unloaded {', '.join(unloaded)}. "
                f"Still loaded: {', '.join(still)}"
            )
        if still:
            return f"Could not unload. Still loaded: {', '.join(still)}"
        if errors:
            return f"Unload failed: {'; '.join(errors)}"
        return f"Stopped {self.model} (nothing was loaded)."

    # --- internals ---

    def _ensure_server(self) -> None:
        if self._ping():
            return
        if not self.auto_serve:
            raise RuntimeError(
                f"Ollama API not reachable at {self.host}. "
                "Start it with: ollama serve"
            )
        ollama = shutil.which("ollama")
        if not ollama:
            # Common Windows install path
            candidate = os.path.expandvars(
                r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
            )
            if os.path.isfile(candidate):
                ollama = candidate
        if not ollama:
            raise RuntimeError(
                "ollama binary not found. Install from https://ollama.com "
                "or add ollama to PATH, then: ollama pull phi4-mini"
            )
        self._serve_proc = subprocess.Popen(
            [ollama, "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        deadline = time.time() + 30
        while time.time() < deadline:
            if self._ping():
                return
            if self._serve_proc.poll() is not None:
                break
            time.sleep(0.25)
        raise RuntimeError(
            "Started `ollama serve` but API did not become ready. "
            "Try running `ollama serve` in a terminal."
        )

    def _ping(self) -> bool:
        try:
            req = urllib.request.Request(f"{self.host}/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=2) as resp:
                return 200 <= resp.status < 300
        except Exception:  # noqa: BLE001
            return False

    def _tags(self) -> dict[str, Any] | None:
        try:
            return self._get("/api/tags")
        except Exception:  # noqa: BLE001
            return None

    def _get(self, path: str) -> dict[str, Any]:
        req = urllib.request.Request(f"{self.host}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.host}{path}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Ollama HTTP {exc.code}: {err}") from exc


def create_default_llm(
    *,
    model: str | None = None,
    host: str | None = None,
    enabled: bool = True,
) -> LLMBackend:
    """Factory used by CLI/assistant. Falls back to NullLLM if Ollama missing."""
    if not enabled:
        return NullLLM()
    llm = OllamaLLM(
        model=model or DEFAULT_MODEL,
        host=host or DEFAULT_HOST,
    )
    if llm.is_available():
        return llm
    return NullLLM()
