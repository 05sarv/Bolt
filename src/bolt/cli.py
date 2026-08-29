"""Bolt CLI — chat / voice by default. Just run bolt."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from bolt import __version__
from bolt.assistant import Bolt
from bolt.llm import DEFAULT_MODEL

# Persist history
history_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Bolt"
try:
    history_dir.mkdir(parents=True, exist_ok=True)
    history_file = history_dir / "history.txt"
except OSError:
    history_file = None

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.completion import WordCompleter
    from prompt_toolkit.formatted_text import HTML
    from prompt_toolkit.history import FileHistory
except ImportError:
    PromptSession = None
    WordCompleter = None
    HTML = None
    FileHistory = None


def _enable_ansi() -> None:
    if sys.platform != "win32":
        return
    import ctypes
    kernel32 = ctypes.windll.kernel32
    STD_OUTPUT_HANDLE = -11
    h_out = kernel32.GetStdHandle(STD_OUTPUT_HANDLE)
    if h_out == -1 or h_out is None:
        return
    mode = ctypes.c_ulong()
    if kernel32.GetConsoleMode(h_out, ctypes.byref(mode)):
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        kernel32.SetConsoleMode(h_out, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING)


def main(argv: list[str] | None = None) -> int:
    _enable_ansi()
    # Windows consoles: avoid silent Unicode failures on live STT lines
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass

    parser = argparse.ArgumentParser(
        prog="bolt",
        description="Bolt — speak or type. Tools execute deterministically.",
    )
    parser.add_argument(
        "subcommand",
        nargs="?",
        choices=["doctor"],
        help="Optional: doctor = readiness check",
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help="With doctor: also run live probes",
    )
    parser.add_argument(
        "-c",
        "--command",
        metavar="TEXT",
        help="Run one prompt and exit",
    )
    parser.add_argument(
        "--trace",
        action="store_true",
        help="Print execution traces",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit JSON (with -c)",
    )
    parser.add_argument(
        "--auto-confirm",
        action="store_true",
        help="Auto-confirm policy-gated actions (dangerous)",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Ollama model name (default: {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Disable Ollama; rules-only mode",
    )
    parser.add_argument(
        "--prefer-llm",
        action="store_true",
        help="Always ask the model (even for exact command patterns)",
    )
    voice_group = parser.add_mutually_exclusive_group()
    voice_group.add_argument(
        "--voice",
        action="store_true",
        help="Enable voice loop (mic + wake word; default when deps installed)",
    )
    voice_group.add_argument(
        "--no-voice",
        "--text",
        action="store_true",
        dest="no_voice",
        help="Disable voice — text chat only (alias: --text)",
    )
    parser.add_argument(
        "--active",
        action="store_true",
        help="Start with mic already ON (F2 / /voice still toggles)",
    )
    parser.add_argument(
        "--cpu",
        action="store_true",
        help="Accepted for compatibility (Windows speech engine ignores it)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"bolt {__version__}",
    )
    args = parser.parse_args(argv)

    if args.subcommand == "doctor":
        from bolt.doctor import main as doctor_main

        return doctor_main(["--probe"] if args.probe else [])

    bolt = Bolt(
        auto_confirm=args.auto_confirm,
        use_llm=not args.no_llm,
        model=args.model,
        prefer_llm=args.prefer_llm,
    )
    try:
        # Piped / one-shot — never force voice
        if args.command is None and not sys.stdin.isatty():
            piped = sys.stdin.read().strip()
            if piped:
                return _run_once(
                    bolt, piped, trace=args.trace, as_json=args.as_json, quiet_meta=True
                )

        if args.command is not None:
            return _run_once(
                bolt,
                args.command,
                trace=args.trace,
                as_json=args.as_json,
                quiet_meta=True,
            )

        # --no-voice / --text → text only
        # --voice → force on (fails if deps missing)
        # default → voice when deps available (BOLT_NO_VOICE=1 still disables)
        if args.no_voice:
            use_voice = False
        elif args.voice:
            if os.environ.get("BOLT_NO_VOICE", "").strip().lower() in {
                "1",
                "true",
                "yes",
            }:
                print(
                    "Voice blocked by BOLT_NO_VOICE=1. Unset it to use --voice.",
                    file=sys.stderr,
                )
                return 2
            if not _voice_deps_ok():
                print(
                    'Voice deps missing. Install: pip install -e ".[voice]"',
                    file=sys.stderr,
                )
                return 2
            use_voice = True
        else:
            use_voice = _voice_available()

        if use_voice:
            return _session_voice(
                bolt,
                trace=args.trace,
                start_active=args.active,
            )
        return _chat_loop(bolt, trace=args.trace, as_json=args.as_json)
    finally:
        bolt.shutdown()


def _voice_deps_ok() -> bool:
    try:
        from bolt.voice.models import has_voice_deps

        return has_voice_deps()
    except Exception:  # noqa: BLE001
        return False


def _voice_available(*, ignore_env: bool = False) -> bool:
    if not ignore_env and os.environ.get("BOLT_NO_VOICE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }:
        return False
    return _voice_deps_ok()


def _session_voice(
    bolt: Bolt,
    *,
    trace: bool,
    start_active: bool = False,
) -> int:
    """Hybrid: always type + F2//voice to open/close mic."""
    from bolt.voice.hybrid import HybridSession, default_config
    from bolt.voice.loop import DEFAULT_STOP_PHRASES, DEFAULT_WAKE_PHRASES
    from bolt.voice.stt import WindowsSpeechSTT

    env_wake = os.environ.get("BOLT_WAKE", "").strip()
    env_stop = os.environ.get("BOLT_STOP_VOICE", "").strip()
    wake = list(DEFAULT_WAKE_PHRASES)
    stop = list(DEFAULT_STOP_PHRASES)
    if env_wake:
        wake.extend(p.strip() for p in env_wake.split("|") if p.strip())
    if env_stop:
        stop.extend(p.strip() for p in env_stop.split("|") if p.strip())

    def handle(text: str) -> str:
        result = bolt.handle(text)
        if trace and result.trace:
            for ev in result.trace.events:
                print(f"  [{ev.stage}] {ev.message}", file=sys.stderr)
        return result.response or ("OK." if result.success else "That failed.")

    stt = WindowsSpeechSTT()
    try:
        stt.load()
    except Exception as e:  # noqa: BLE001
        print(f"(voice unavailable: {e})")
        print("(falling back to text chat)\n")
        return _chat_loop(bolt, trace=trace, as_json=False)
    session = HybridSession(
        handle=handle,
        config=default_config(
            start_active=start_active,
            wake=tuple(dict.fromkeys(wake)),
            stop=tuple(dict.fromkeys(stop)),
        ),
        stt=stt,
        banner_printed=True,
        stop_llm=bolt.stop_llm,
        llm_status=bolt.llm_status,
        reset_llm_memory=bolt.reset_llm_memory,
    )
    print(f"Bolt {__version__}  ·  {bolt.llm_name}")
    for line in session.hints():
        print(line)
    print(session.status_line(stt, voice_on=start_active), flush=True)
    print()
    return session.run()


_SLASH_COMMANDS = [
    "/stop",
    "/unload",
    "/llm",
    "/llm stop",
    "/llm status",
    "/reset",
    "/reset memory",
    "/reset llm",
    "/trace",
    "/help",
    "/doctor",
    "/clear",
    "/history",
    "/quit",
    "/voice",
]

_AUTOCOMPLETE_TEMPLATES = [
    "help",
    "quit",
    "exit",
    "doctor",
    "time",
    "system info",
    "battery",
    "disk space",
    "my ip",
    "open notepad",
    "open calculator",
    "open edge",
    "open chrome",
    "open settings",
    "open downloads",
    "open documents",
    "open desktop",
    "list windows",
    "list processes",
    "list drives",
    "list downloads",
    "list desktop",
    "close window",
    "minimize window",
    "maximize window",
    "show desktop",
    "search files for ",
    "search inside files for ",
    "search web for ",
    "search media for ",
    "adjust volume up",
    "adjust volume down",
    "adjust volume mute",
    "adjust brightness up",
    "adjust brightness down",
    "empty recycle bin",
    "kill process ",
    "lock workstation",
    "what's on my clipboard",
    "copy ",
]


def _chat_loop(bolt: Bolt, *, trace: bool, as_json: bool) -> int:
    print(f"Bolt {__version__}  ·  {bolt.llm_name}")
    print("Type anything.  help  ·  /stop  ·  /reset  ·  /trace  ·  quit")
    print()

    show_trace = trace

    session = None
    if PromptSession is not None:
        try:
            session = PromptSession(
                history=FileHistory(str(history_file)) if history_file else None,
                completer=WordCompleter(
                    _AUTOCOMPLETE_TEMPLATES + _SLASH_COMMANDS,
                    ignore_case=True,
                ),
            )
        except Exception:  # noqa: BLE001
            pass

    while True:
        try:
            if session is not None:
                line = session.prompt(HTML("<cyan>bolt</cyan> <yellow>&gt;</yellow> ")).strip()
            else:
                line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not line:
            continue

        lower = line.lower()
        if lower in {"quit", "exit", "q", "/quit", "/exit"}:
            break
        if lower in {"/trace", "trace on", "trace off"}:
            if lower == "trace off":
                show_trace = False
            elif lower == "trace on":
                show_trace = True
            else:
                show_trace = not show_trace
            print(f"(trace {'on' if show_trace else 'off'})")
            continue
        if lower in {"/help"}:
            line = "help"
        if lower in {"/doctor", "doctor"}:
            from bolt.doctor import format_report

            print(format_report())
            print()
            continue
        if lower in {"/clear", "clear", "cls"}:
            os.system("cls" if os.name == "nt" else "clear")
            continue
        if lower == "/history":
            if history_file and history_file.is_file():
                try:
                    lines = history_file.read_text(encoding="utf-8").splitlines()
                    print("Command history:")
                    for i, h in enumerate(lines[-20:], 1):
                        print(f"  {i}. {h}")
                except Exception:  # noqa: BLE001
                    print("Couldn't read history.")
            else:
                print("No history recorded.")
            continue
        # Unload phi4-mini (or current Ollama model) from VRAM
        if lower in {
            "/stop",
            "/unload",
            "/llm stop",
            "/llm unload",
            "stop llm",
            "unload llm",
            "stop model",
        }:
            print(bolt.stop_llm())
            print()
            continue
        if lower in {"/llm", "/llm status", "llm status"}:
            print(bolt.llm_status())
            print()
            continue
        # Clear multi-turn LLM context (auto-clears after 3 LLM turns too)
        if lower in {
            "/reset",
            "/reset memory",
            "/reset llm",
            "reset memory",
            "reset llm",
            "reset conversation",
            "reset mode",
            "/reset mode",
        }:
            reset_fn = getattr(bolt, "reset_session", None)
            if callable(reset_fn):
                print(reset_fn())
            else:
                print(bolt.reset_llm_memory())
            print()
            continue

        _run_once(
            bolt,
            line,
            trace=show_trace,
            as_json=as_json,
            quiet_meta=False,
        )
        print()

    return 0


def _format_bold_ansi(text: str) -> str:
    if not sys.stdout.isatty():
        return text
    if "needs confirmation" in text.lower() or "reply yes" in text.lower():
        return f"\033[93m\033[1m{text}\033[0m"
    if "couldn't" in text.lower() or "failed" in text.lower() or "error" in text.lower():
        return f"\033[91m{text}\033[0m"
    return f"\033[92m{text}\033[0m"


def _run_once(
    bolt: Bolt,
    text: str,
    *,
    trace: bool,
    as_json: bool,
    quiet_meta: bool,
) -> int:
    t0 = time.perf_counter()
    if not as_json and not quiet_meta and sys.stdout.isatty():
        print("…", end="\r", flush=True)

    result = bolt.handle(text)
    elapsed = time.perf_counter() - t0

    if as_json:
        print(
            json.dumps(
                {
                    "success": result.success,
                    "response": result.response,
                    "plan_id": result.plan.id,
                    "level": result.plan.level.value,
                    "understanding": bolt.understanding.last_source,
                    "llm": bolt.llm_name,
                    "outcomes": [
                        {
                            "capability": o.step.capability.value,
                            "provider": o.provider,
                            "success": o.result.success,
                            "error": o.result.error,
                            "data": o.result.data,
                            "verification": o.verification.model_dump(),
                        }
                        for o in result.outcomes
                    ],
                },
                indent=2,
                default=str,
            )
        )
    else:
        if not quiet_meta and sys.stdout.isatty():
            print(" " * 4, end="\r")
        print(_format_bold_ansi(result.response))
        if trace and result.trace:
            src = bolt.understanding.last_source
            is_tty = sys.stderr.isatty()
            trace_header = f"\n  [{src} · {elapsed:.1f}s]"
            if is_tty:
                trace_header = f"\n  \033[1m\033[95m[{src} · {elapsed:.1f}s]\033[0m"
            print(trace_header, file=sys.stderr)
            
            stage_colors = {
                "input": "\033[90m",
                "understanding": "\033[96m",
                "planner": "\033[94m",
                "resolver": "\033[95m",
                "policy": "\033[93m",
                "tool": "\033[92m",
                "verification": "\033[92m" if result.success else "\033[91m",
                "state": "\033[90m",
                "response": "\033[90m",
            }
            for ev in result.trace.events:
                dur = f" ({ev.duration_ms:.1f}ms)" if ev.duration_ms is not None else ""
                extra = ""
                if ev.stage == "understanding" and ev.data:
                    extra = (
                        f" → {ev.data.get('capability')} "
                        f"conf={ev.data.get('confidence')}"
                    )
                prefix = f"  [{ev.stage}]"
                message = f" {ev.message}{extra}{dur}"
                if is_tty:
                    color = stage_colors.get(ev.stage, "\033[0m")
                    print(f"{color}{prefix}\033[0m{message}", file=sys.stderr)
                else:
                    print(f"{prefix}{message}", file=sys.stderr)

    return 0 if result.success else 1


if __name__ == "__main__":
    raise SystemExit(main())
