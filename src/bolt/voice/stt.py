"""Speech-to-text: Windows built-in recognizer (Windows.Media.SpeechRecognition).

Uses the on-device engine that ships with Windows 10/11 — offline, free,
no model download, no torch/NeMo. Windows handles mic capture, silence
endpointing, and recognition; Bolt only polls the result.

Requires the `winrt-*` pip packages (~600 KB). No TTS — replies print only.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable

# Empty-mic hallucinations only. Keep short real commands (yes/no/open/…) intact.
_JUNK_TRANSCRIPTS = frozenset(
    {
        "",
        "you",
        "i",
        "i.",
        "uh",
        "um",
        "hmm",
        "hm",
        "ah",
        "oh",
        "mm",
        "mmm",
        "mhm",
        "huh",
        "review",
        "review.",
        "thank you",
        "thanks for watching",
        "subscribe",
        ".",
        "?",
        "!",
    }
)


def _clean_transcript(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        t = t[1:-1].strip()
    low = t.lower().rstrip(".!?,;:")
    if low in _JUNK_TRANSCRIPTS or t.lower() in _JUNK_TRANSCRIPTS:
        return ""
    if not re.search(r"[a-zA-Z0-9]", t):
        return ""
    return t


def safe_print(msg: str, *, file: Any = None) -> None:
    """Print that never dies on Windows code-page / Unicode issues."""
    out = file if file is not None else sys.stdout
    text = str(msg).replace("\r", " ")
    try:
        print(text, flush=True, file=out)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        enc = getattr(out, "encoding", None) or "utf-8"
        data = (text + "\n").encode(enc, errors="replace")
        buf = getattr(out, "buffer", None)
        if buf is not None:
            buf.write(data)
            buf.flush()
        else:
            out.write(text + "\n")
            out.flush()
    except Exception:  # noqa: BLE001
        pass


def _debug() -> bool:
    return (os.environ.get("BOLT_STT_DEBUG") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass
class STTResult:
    text: str
    duration_seconds: float = 0.0
    language: str | None = "en"


def _import_engine():
    from winrt.windows.media.speechrecognition import (
        SpeechRecognizer,
        SpeechRecognitionResultStatus,
    )

    return SpeechRecognizer, SpeechRecognitionResultStatus


@dataclass
class WindowsSpeechSTT:
    """One utterance per listen(); Windows endpointing ends the capture."""

    model_name: str = "windows speech"
    # BCP-47 tag; empty = system speech language. Env: BOLT_VOICE_LANG
    language: str = ""
    max_seconds: float = 12.0
    end_silence_seconds: float = _env_float("BOLT_VOICE_END_SILENCE_S", 0.62)
    _recognizer: Any = field(default=None, init=False, repr=False)
    _status_success: Any = field(default=None, init=False, repr=False)
    _loop: Any = field(default=None, init=False, repr=False)

    def _ensure_loop(self):
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop

    def load(self) -> None:
        if self._recognizer is not None:
            return
        SpeechRecognizer, ResultStatus = _import_engine()

        lang = (self.language or (os.environ.get("BOLT_VOICE_LANG") or "")).strip()
        try:
            if lang:
                from winrt.windows.globalization import Language

                recognizer = SpeechRecognizer(Language(lang))
            else:
                recognizer = SpeechRecognizer()

            loop = self._ensure_loop()
            result = loop.run_until_complete(
                recognizer.compile_constraints_async()
            )
            if str(result.status) != str(ResultStatus.SUCCESS):
                raise RuntimeError(
                    f"constraint compile failed: {result.status}"
                )
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(
                f"Windows speech engine unavailable ({e}). "
                "Install the speech language pack: "
                "Settings > Time & Language > Speech."
            ) from e

        recognizer.timeouts.end_silence_timeout = timedelta(
            seconds=max(0.2, self.end_silence_seconds)
        )
        self._recognizer = recognizer
        self._status_success = ResultStatus.SUCCESS
        try:
            tag = getattr(recognizer.current_language, "language_tag", "") or ""
        except Exception:  # noqa: BLE001
            tag = ""
        if tag:
            self.language = tag
            self.model_name = f"windows speech ({tag})"

    def _drop_recognizer(self) -> None:
        if self._recognizer is not None:
            try:
                self._recognizer.close()
            except Exception:  # noqa: BLE001
                pass
        self._recognizer = None

    def listen(
        self,
        *,
        max_seconds: float | None = None,
        live: bool = False,  # noqa: ARG002 (kept for interface compat)
        on_partial: Callable[[str], None] | None = None,
        on_listening: Callable[[], None] | None = None,  # noqa: ARG002
        on_status: Callable[[str], None] | None = None,
    ) -> STTResult:
        """Capture one utterance; Windows ends it after trailing silence."""
        self.load()
        cap = self.max_seconds if max_seconds is None else max(1.0, max_seconds)
        recognizer = self._recognizer
        recognizer.timeouts.initial_silence_timeout = timedelta(seconds=cap)
        recognizer.timeouts.babble_timeout = timedelta(seconds=cap)

        if on_status is not None:
            try:
                on_status("listening")
            except Exception:  # noqa: BLE001
                pass

        t0 = time.monotonic()

        async def _recognize():
            return await recognizer.recognize_async()

        try:
            result = self._ensure_loop().run_until_complete(
                asyncio.wait_for(_recognize(), timeout=cap + 4.0)
            )
        except asyncio.TimeoutError:
            # Engine wedged (mic gone, driver hang) — rebuild next call
            self._drop_recognizer()
            return STTResult(text="", duration_seconds=0.0, language=self.language)

        duration = time.monotonic() - t0
        text = ""
        try:
            if result is not None and result.status == self._status_success:
                text = _clean_transcript(result.text or "")
        except Exception:  # noqa: BLE001
            pass

        if text and on_partial is not None:
            try:
                on_partial(text)
            except Exception:  # noqa: BLE001
                pass
        return STTResult(
            text=text, duration_seconds=duration, language=self.language
        )

    def listen_live(
        self,
        *,
        max_seconds: float | None = None,
        print_partials: bool = False,  # noqa: ARG002
        prefix: str = "... ",
    ) -> STTResult:
        """Capture one utterance quietly; final text returned (caller prints)."""
        if print_partials or _debug():
            safe_print(f"{prefix}listening")
        return self.listen(max_seconds=max_seconds)

    def transcribe(self, audio) -> STTResult:
        """Batch transcribe is not supported by the mic-oriented WinRT API."""
        raise NotImplementedError(
            "Windows speech engine listens to the mic; no file/batch input"
        )

    def listen_for_phrase(
        self,
        phrases: tuple[str, ...] | None = None,
        *,
        timeout: float = 30.0,
        max_seconds: float = 4.0,
        silence_seconds: float | None = None,  # noqa: ARG002
        live: bool = False,
        **_kwargs: Any,
    ) -> STTResult:
        """Listen until one of phrases appears (or timeout). Used by wake loop."""
        deadline = time.monotonic() + max(1.0, timeout)
        while time.monotonic() < deadline:
            result = self.listen(max_seconds=max_seconds, live=live)
            t = (result.text or "").strip()
            if not t:
                continue
            if not phrases:
                return result
            low = t.lower()
            for p in phrases:
                if p.lower() in low:
                    return result
        return STTResult(text="", duration_seconds=0.0, language=self.language)


# Back-compat aliases — all previous engine names now mean the Windows engine
ParakeetSTT = WindowsSpeechSTT
KyutaiSTT = WindowsSpeechSTT
ZipformerSTT = WindowsSpeechSTT
SenseVoiceSTT = WindowsSpeechSTT
WhisperSTT = WindowsSpeechSTT
