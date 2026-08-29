"""Optional voice I/O for Bolt — Windows built-in STT + hybrid text/voice (no TTS)."""

from __future__ import annotations

from bolt.voice.hybrid import HybridSession
from bolt.voice.loop import VoiceConfig, VoiceLoop
from bolt.voice.models import default_speech_language, voice_ready_report
from bolt.voice.stt import WindowsSpeechSTT

__all__ = [
    "HybridSession",
    "VoiceConfig",
    "VoiceLoop",
    "WindowsSpeechSTT",
    "default_speech_language",
    "voice_ready_report",
]
