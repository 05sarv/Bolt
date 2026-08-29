"""Voice availability checks for the Windows built-in speech engine."""

from __future__ import annotations

import os

# Optional BCP-47 override, e.g. en-US / en-IN. Empty = system default.
VOICE_LANG_ENV = "BOLT_VOICE_LANG"


def has_voice_deps() -> bool:
    """True when the winrt bridge packages are importable."""
    try:
        import winrt.windows.media.speechrecognition  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def default_speech_language() -> str:
    return (os.environ.get(VOICE_LANG_ENV) or "").strip()


def voice_ready_report():
    """Doctor checks: list of (name, ok, detail)."""
    checks: list[tuple[str, bool, str]] = []

    ok = has_voice_deps()
    checks.append(
        (
            "winrt bridge",
            ok,
            "installed"
            if ok
            else "missing — pip install winrt-Windows.Media.SpeechRecognition",
        )
    )

    if ok:
        try:
            from bolt.voice.stt import WindowsSpeechSTT

            stt = WindowsSpeechSTT()
            stt.load()
            checks.append(("Windows speech engine", True, stt.model_name))
        except Exception as e:  # noqa: BLE001
            checks.append(
                (
                    "Windows speech engine",
                    False,
                    f"{e} — install a speech language pack "
                    "(Settings > Time & Language > Speech)",
                )
            )
    else:
        checks.append(
            ("Windows speech engine", False, "skipped (winrt bridge missing)")
        )
    return checks
