"""Hybrid session: type anytime + hotkey / wake to toggle voice.

Default hotkey: **F2** (console-focused). Also: type ``/voice`` or ``/v``.
Voice phrases still work when mic is on: ``voice wakeup`` / ``voice standby``.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from queue import Empty, Queue
from typing import Callable

from bolt.voice.loop import (
    DEFAULT_DEACTIVATE_PHRASES,
    DEFAULT_WAKE_PHRASES,
    VoiceConfig,
    _contains_phrase,
    _norm,
    _strip_wake_prefix,
)
from bolt.voice.models import has_voice_deps
from bolt.voice.stt import WindowsSpeechSTT, safe_print

# Virtual-key codes (Windows)
_VK_BY_NAME = {
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f6": 0x75,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
}


def _hotkey_vk() -> int:
    raw = (os.environ.get("BOLT_VOICE_HOTKEY") or "F2").strip().lower()
    return _VK_BY_NAME.get(raw, 0x71)


def _hotkey_label() -> str:
    raw = (os.environ.get("BOLT_VOICE_HOTKEY") or "F2").strip().upper()
    return raw if raw else "F2"


def _win32_focus_api():
    """Win32 handles with correct 64-bit restypes for focus polling."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetForegroundWindow.restype = wintypes.HWND
    kernel32.GetConsoleWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetAsyncKeyState.argtypes = [wintypes.INT]
    user32.GetAsyncKeyState.restype = wintypes.SHORT
    return user32, kernel32


def _host_pids() -> frozenset[int]:
    """PIDs of our own process tree; the terminal hosting us is an ancestor."""
    pids = {os.getpid()}
    try:
        import psutil

        pids.update(p.pid for p in psutil.Process().parents())
    except Exception:  # noqa: BLE001
        pass
    return frozenset(pids)


def _console_focused(user32, kernel32, host_pids: frozenset[int]) -> bool:
    """True when our console session effectively has keyboard focus.

    Classic conhost: foreground window == our console window.
    Windows Terminal / VS Code / ConPTY hosts: the real console window is a
    hidden conhost that is never foreground, so also accept the foreground
    window when its process is us or an ancestor (the terminal hosting us).
    ponytail: sibling windows of the same terminal share its PID, so F2 can
    toggle while another window of that terminal is focused; precision there
    needs UI Automation — not worth it for a mic toggle.
    """
    import ctypes
    from ctypes import wintypes

    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    con = kernel32.GetConsoleWindow()
    if con and con == fg:
        return True
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    return pid.value in host_pids


@dataclass
class HybridSession:
    """Text chat + optional voice (toggle with hotkey)."""

    handle: Callable[[str], str]
    config: VoiceConfig = field(default_factory=VoiceConfig)
    stt: WindowsSpeechSTT | None = None
    banner_printed: bool = False
    # Optional: unload Ollama model (/stop), status (/llm), memory (/reset)
    stop_llm: Callable[[], str] | None = None
    llm_status: Callable[[], str] | None = None
    reset_llm_memory: Callable[[], str] | None = None

    def status_line(self, stt: WindowsSpeechSTT, *, voice_on: bool) -> str:
        name = stt.model_name or "windows speech"
        mode = "VOICE ON" if voice_on else "voice off"
        return f"voice {name} | {mode}"

    def hints(self) -> list[str]:
        hk = _hotkey_label()
        return [
            f"Type anytime.  {hk} = voice on/off  ·  /voice  ·  /stop  ·  /reset  ·  help  ·  quit",
            f'Wake phrase: "voice wakeup"  ·  standby: "voice standby"',
        ]

    def run(self) -> int:
        if not has_voice_deps():
            return 2

        cfg = self.config
        stt = self.stt or WindowsSpeechSTT(model_name=cfg.model_name)
        stt.load()

        stop = threading.Event()
        voice_on = threading.Event()
        if cfg.start_active:
            voice_on.set()

        events: Queue[tuple[str, str]] = Queue()

        if not self.banner_printed:
            safe_print(self.status_line(stt, voice_on=voice_on.is_set()))
            for line in self.hints():
                safe_print(line)

        if voice_on.is_set():
            safe_print(f"[voice ON] mic live  ·  {_hotkey_label()} or /voice to close")
        else:
            safe_print(f"[voice off] type below  ·  {_hotkey_label()} or /voice to open mic")

        def stdin_worker() -> None:
            try:
                while not stop.is_set():
                    line = sys.stdin.readline()
                    if line == "":
                        # EOF
                        events.put(("quit", ""))
                        break
                    events.put(("text", line.rstrip("\r\n")))
            except Exception:  # noqa: BLE001
                events.put(("quit", ""))

        def hotkey_worker() -> None:
            if sys.platform != "win32":
                return
            try:
                user32, kernel32 = _win32_focus_api()
            except Exception:  # noqa: BLE001
                return
            vk = _hotkey_vk()
            host_pids = _host_pids()
            was_down = False
            while not stop.is_set():
                try:
                    down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                    if (
                        down
                        and not was_down
                        and _console_focused(user32, kernel32, host_pids)
                    ):
                        events.put(("toggle", "hotkey"))
                    was_down = down
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.05)

        def voice_worker() -> None:
            while not stop.is_set():
                # Idle until voice enabled
                if not voice_on.wait(timeout=0.25):
                    continue
                if stop.is_set() or not voice_on.is_set():
                    continue
                try:
                    if cfg.live_transcription:
                        result = stt.listen_live()
                    else:
                        result = stt.listen()
                except Exception as e:  # noqa: BLE001
                    if voice_on.is_set():
                        safe_print(f"(mic error: {e})")
                    time.sleep(0.5)
                    continue
                if stop.is_set() or not voice_on.is_set():
                    continue
                text = (result.text or "").strip()
                if text:
                    events.put(("voice", text))
                # brief pause so a failed/empty capture doesn't spin the GPU nonstop
                elif result.duration_seconds < 0.2:
                    time.sleep(0.15)

        threads = [
            threading.Thread(target=stdin_worker, name="bolt-stdin", daemon=True),
            threading.Thread(target=hotkey_worker, name="bolt-hotkey", daemon=True),
            threading.Thread(target=voice_worker, name="bolt-voice", daemon=True),
        ]
        for t in threads:
            t.start()

        # Prompt for typing (non-blocking reads happen in stdin thread)
        try:
            sys.stdout.write("> ")
            sys.stdout.flush()
        except Exception:  # noqa: BLE001
            pass

        try:
            while not stop.is_set():
                try:
                    kind, payload = events.get(timeout=0.2)
                except Empty:
                    continue

                if kind == "quit":
                    break

                if kind == "toggle":
                    if voice_on.is_set():
                        voice_on.clear()
                        safe_print(f"\n[voice OFF]  ·  {_hotkey_label()} or /voice to open")
                    else:
                        voice_on.set()
                        safe_print(
                            f"\n[voice ON] mic live  ·  {_hotkey_label()} or /voice to close"
                        )
                    try:
                        sys.stdout.write("> ")
                        sys.stdout.flush()
                    except Exception:  # noqa: BLE001
                        pass
                    continue

                if kind == "text":
                    line = (payload or "").strip()
                    if not line:
                        try:
                            sys.stdout.write("> ")
                            sys.stdout.flush()
                        except Exception:  # noqa: BLE001
                            pass
                        continue
                    lower = line.lower()
                    if lower in {"quit", "exit", "q", "/quit", "/exit"}:
                        break
                    if lower in {"/voice", "/v", "voice on", "voice off", "voice toggle"}:
                        events.put(("toggle", "cmd"))
                        continue
                    if lower in {"/trace", "trace on", "trace off"}:
                        safe_print("(use bolt --trace for session traces)")
                        try:
                            sys.stdout.write("> ")
                            sys.stdout.flush()
                        except Exception:  # noqa: BLE001
                            pass
                        continue
                    if lower in {
                        "/stop",
                        "/unload",
                        "/llm stop",
                        "/llm unload",
                        "stop llm",
                        "unload llm",
                        "stop model",
                    }:
                        if self.stop_llm is not None:
                            safe_print(self.stop_llm())
                        else:
                            safe_print("No LLM loaded.")
                        try:
                            sys.stdout.write("> ")
                            sys.stdout.flush()
                        except Exception:  # noqa: BLE001
                            pass
                        continue
                    if lower in {"/llm", "/llm status", "llm status"}:
                        if self.llm_status is not None:
                            safe_print(self.llm_status())
                        else:
                            safe_print("(no LLM status)")
                        try:
                            sys.stdout.write("> ")
                            sys.stdout.flush()
                        except Exception:  # noqa: BLE001
                            pass
                        continue
                    if lower in {
                        "/reset",
                        "/reset memory",
                        "/reset llm",
                        "reset memory",
                        "reset llm",
                        "reset conversation",
                    }:
                        if self.reset_llm_memory is not None:
                            safe_print(self.reset_llm_memory())
                        else:
                            safe_print("LLM memory reset unavailable.")
                        try:
                            sys.stdout.write("> ")
                            sys.stdout.flush()
                        except Exception:  # noqa: BLE001
                            pass
                        continue
                    if lower in {"/help"}:
                        line = "help"
                    self._run_command(line)
                    try:
                        sys.stdout.write("> ")
                        sys.stdout.flush()
                    except Exception:  # noqa: BLE001
                        pass
                    continue

                if kind == "voice":
                    text = (payload or "").strip()
                    if not text:
                        continue
                    safe_print(f"> {text}")

                    # Standby phrase turns mic off (same as hotkey close)
                    if _contains_phrase(text, cfg.stop_phrases):
                        voice_on.clear()
                        safe_print(
                            f'[voice OFF] said standby  ·  {_hotkey_label()} to open again'
                        )
                        try:
                            sys.stdout.write("> ")
                            sys.stdout.flush()
                        except Exception:  # noqa: BLE001
                            pass
                        continue

                    # Wake phrase alone: ensure on (already on if we heard it)
                    if _norm(text) in {_norm(p) for p in cfg.wake_phrases}:
                        if not voice_on.is_set():
                            voice_on.set()
                        continue

                    # "voice wakeup open notepad" → strip wake, run rest
                    cmd = _strip_wake_prefix(text, cfg.wake_phrases)
                    if not cmd:
                        continue
                    if _contains_phrase(cmd, cfg.stop_phrases):
                        voice_on.clear()
                        safe_print("[voice OFF]")
                        continue
                    self._run_command(cmd)
                    try:
                        sys.stdout.write("> ")
                        sys.stdout.flush()
                    except Exception:  # noqa: BLE001
                        pass
                    continue
        except KeyboardInterrupt:
            safe_print("")
        finally:
            stop.set()
            voice_on.set()  # unblock waiters
            voice_on.clear()
        return 0

    def _run_command(self, text: str) -> None:
        try:
            reply = self.handle(text)
        except Exception as e:  # noqa: BLE001
            reply = f"Error: {e}"
        safe_print(reply)


def default_config(
    *,
    start_active: bool = False,
    wake: tuple[str, ...] | None = None,
    stop: tuple[str, ...] | None = None,
) -> VoiceConfig:
    return VoiceConfig(
        wake_phrases=wake or DEFAULT_WAKE_PHRASES,
        stop_phrases=stop or DEFAULT_DEACTIVATE_PHRASES,
        start_active=start_active,
        quiet=True,
    )
