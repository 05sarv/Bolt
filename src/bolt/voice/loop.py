"""Wake → ACTIVE (live STT + commands) → deactivate → STANDBY.

Built into default Bolt session. Quiet: no tutorial spam.
Replies are printed only (no TTS).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from bolt.voice.models import has_voice_deps
from bolt.voice.stt import WindowsSpeechSTT, safe_print


DEFAULT_WAKE_PHRASES = (
    "voice wakeup",
    "voice wake up",
    "voice wake-up",
)

DEFAULT_DEACTIVATE_PHRASES = (
    "voice standby",
)

DEFAULT_STOP_PHRASES = DEFAULT_DEACTIVATE_PHRASES


def _norm(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _contains_phrase(text: str, phrases: tuple[str, ...]) -> bool:
    n = _norm(text)
    if not n:
        return False
    for p in phrases:
        pn = _norm(p)
        if not pn:
            continue
        if n == pn or n.startswith(pn + " ") or f" {pn} " in f" {n} " or n.endswith(
            " " + pn
        ):
            return True
        if " " not in pn and re.search(rf"\b{re.escape(pn)}\b", n):
            return True
    return False


def _strip_wake_prefix(text: str, phrases: tuple[str, ...]) -> str:
    n = text.strip()
    lower = n.lower()
    for p in sorted(phrases, key=len, reverse=True):
        pl = p.lower()
        if lower.startswith(pl):
            return n[len(p) :].lstrip(" ,.-")
    return n


@dataclass
class VoiceConfig:
    wake_phrases: tuple[str, ...] = DEFAULT_WAKE_PHRASES
    stop_phrases: tuple[str, ...] = DEFAULT_DEACTIVATE_PHRASES
    model_name: str = "windows speech"
    stay_awake: bool = True
    stop_exits: bool = False
    live_transcription: bool = True
    quiet: bool = True
    # If True, skip standby and listen for commands immediately
    start_active: bool = False


@dataclass
class VoiceLoop:
    handle: Callable[[str], str]
    config: VoiceConfig = field(default_factory=VoiceConfig)
    stt: WindowsSpeechSTT | None = None
    # Optional one-line banner already printed by CLI
    banner_printed: bool = False

    def status_line(self, stt: WindowsSpeechSTT) -> str:
        """Single compact status: engine + mode."""
        name = stt.model_name or "windows speech"
        mode = "active" if self.config.start_active else "standby"
        return f"voice {name} | {mode}"

    def wake_hint(self) -> str:
        """Second status line: how to wake / sleep."""
        cfg = self.config
        primary = (
            cfg.wake_phrases[0] if cfg.wake_phrases else "voice wakeup"
        )
        sleep = (
            cfg.stop_phrases[0] if cfg.stop_phrases else "voice standby"
        )
        if cfg.start_active:
            return f'live STT on | say "{sleep}" to standby'
        return f'wake "{primary}" | then live STT | sleep "{sleep}"'

    def run(self) -> int:
        if not has_voice_deps():
            return 2

        cfg = self.config
        stt = self.stt or WindowsSpeechSTT(model_name=cfg.model_name)

        stt.load()
        if not self.banner_printed:
            safe_print(self.status_line(stt))
            safe_print(self.wake_hint())

        active = bool(cfg.start_active)
        if active:
            safe_print("[active] live transcription ON -- speak a command")
        try:
            while True:
                if not active:
                    result = stt.listen_for_phrase(
                        max_seconds=5.0,
                        silence_seconds=0.65,
                        live=False,  # quieter standby — no live spam waiting for wake
                    )
                    text = (result.text or "").strip()
                    if not text:
                        continue
                    if not _contains_phrase(text, cfg.wake_phrases):
                        continue
                    cmd = _strip_wake_prefix(text, cfg.wake_phrases)
                    active = True
                    safe_print("[active] live transcription ON -- speak a command")
                    if (
                        cmd
                        and len(cmd) > 1
                        and not _contains_phrase(cmd, cfg.wake_phrases)
                    ):
                        if _contains_phrase(cmd, cfg.stop_phrases):
                            active = False
                            safe_print("[standby]")
                            continue
                        self._run_command(cmd)
                    continue

                # ACTIVE — quiet capture; only final transcript is printed
                if cfg.live_transcription:
                    result = stt.listen_live()
                else:
                    result = stt.listen()
                text = (result.text or "").strip()
                if not text:
                    continue
                safe_print(f"> {text}")

                if _contains_phrase(text, cfg.stop_phrases):
                    if cfg.stop_exits:
                        break
                    active = False
                    safe_print('[standby] say "voice wakeup"')
                    continue

                if _norm(text) in {_norm(p) for p in cfg.wake_phrases}:
                    continue

                cmd = _strip_wake_prefix(text, cfg.wake_phrases)
                if not cmd:
                    continue
                self._run_command(cmd)

        except KeyboardInterrupt:
            print(flush=True)
        return 0

    def _run_command(self, text: str) -> None:
        try:
            reply = self.handle(text)
        except Exception as e:  # noqa: BLE001
            reply = f"Error: {e}"
        safe_print(reply)
