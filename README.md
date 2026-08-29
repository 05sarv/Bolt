# Bolt

Deterministic Windows assistant. Works on **any Windows PC** after a one-time setup — no machine-specific paths required.

The LLM (Ollama / Phi-4 Mini) is **optional**. Tools do all OS work.

See [DESIGN.md](DESIGN.md) for architecture. Session handoff: [AGENTS.md](AGENTS.md) · [CONTEXT.md](CONTEXT.md).

## Install on a random PC

**Requirements:** Windows 10/11 · [Python 3.10+](https://www.python.org/downloads/) (check *Add python.exe to PATH*)

```powershell
# Copy or clone the Bolt folder, then:
cd Bolt
.\setup.ps1
```

Or just **double-click `Bolt.cmd`** — first run runs setup automatically.

```
Bolt 0.1.0  ·  ollama:phi4-mini
Type anytime.  F2 = voice on/off  ·  /voice  ·  help  ·  quit
voice windows speech (en-IN) | voice off
```

Bolt is **hybrid**: type anytime, and toggle the mic with a key. Voice uses the
**Windows built-in speech engine** — offline, free, no model downloads.

| Control | Action |
|---------|--------|
| **F2** | Voice mic ON / OFF (console focused) |
| `/voice` or `/v` | Same toggle from the keyboard |
| `voice wakeup` | Voice phrase (when mic already on) |
| `voice standby` | Close mic by voice |

```text
bolt              # hybrid text + voice toggle (default on Windows)
bolt --voice      # force hybrid (error if engine missing)
bolt --no-voice   # text only (alias: --text)
bolt --active     # start with mic already ON
bolt -c "…"       # one-shot script
```

Hotkey override: `$env:BOLT_VOICE_HOTKEY="F4"`

| Command | Purpose |
|--------|---------|
| `Bolt.cmd` | Start Bolt (voice if available, else text) |
| `Bolt.cmd doctor` | Check this PC is ready |
| `Bolt.cmd doctor --probe` | Doctor + live open notepad/downloads |
| `Bolt.cmd setup` | Re-run install |
| `.\setup.ps1` | Same as setup |
| `.\start.ps1` | PowerShell entry |
| `--voice` | Force hybrid session (text + mic toggle) |
| `--no-voice` / `--text` | Text-only session |
| `--active` | Start with mic already ON |

One-shot: `.\.venv\Scripts\python.exe -m bolt -c "what time is it?"`

## Browser control (CDP) — your Opera / Chrome

Bolt can drive **your** Chromium browser (Opera/GX, Chrome, Edge, Brave) via remote debugging:

1. First browser command (e.g. `open youtube`) starts **your preferred browser only**
   (**Opera/GX first** if installed, else Chrome → Edge → Brave) with remote
   debugging on **your real profile** (last-used profile from Local State —
   e.g. Opera `Default`, multi-profile Chrome often `Profile 1`).
   Chrome 136+ blocks CDP on the stock User Data path, so Bolt launches via a
   small junction under `%LOCALAPPDATA%\Bolt\browser-profiles\` that still
   points at your real browser data (not an empty window).
2. It stays on **one** product — no dual-browser surprise if launch is slow.
   Pick another product only via env (or opt-in multi-browser fallback):

```powershell
$env:BOLT_CDP_BROWSER = "opera"          # default preference; or chrome, edge, brave
$env:BOLT_CDP_BROWSER_PATH = "D:\Apps\opera.exe"  # optional exact path
$env:BOLT_CDP_PORT = "9222"              # default
$env:BOLT_CDP_PROFILE = "Default"        # optional override — also "Profile 1", "1", …
# Optional: custom profile root (skips the junction)
# $env:BOLT_CDP_USER_DATA = "D:\BrowserData"
# Always use empty Bolt profile (not your logins) — usually not what you want:
$env:BOLT_CDP_USE_BOLT_PROFILE = "1"
# Opt-in: second empty-profile window when browser is already open (default: off):
$env:BOLT_CDP_ALLOW_ISOLATED = "1"
# Only if you want another product when the preferred one fails (default: off):
$env:BOLT_CDP_ALLOW_BROWSER_FALLBACK = "1"
```

Saying `open opera` / `open chrome` also passes `--profile-directory` (same logic).

**If the preferred browser is already open** without debugging, Bolt opens YouTube
in **your** profile without control — it does **not** open an empty second
window. Fully quit that browser first for play/scroll under CDP.
Opt-in empty controllable window: `$env:BOLT_CDP_ALLOW_ISOLATED=1`.

**Session mode (YouTube):** After `open youtube`, short commands like `search ken` stay on YouTube for ~15 minutes. Say `google ken` for web search, or `/reset` to clear mode.

## How apps are found (portable)

When you say `open chrome` / `open opera`, Bolt looks in this order:

1. **Your overrides** — `%LOCALAPPDATA%\Bolt\apps.json` or project `bolt-apps.json`
2. **PATH**
3. **Windows App Paths** (same as `start chrome`)
4. **Common install folders** (`%ProgramFiles%`, `%LocalAppData%`, … — not hard-coded `C:\…` only)
5. **Uninstall registry** (finds custom install directories)
6. **Start Menu shortcuts** (almost any desktop app)
7. Shell `start` as last resort

If an app isn’t installed, you get a clear message — Edge / Notepad / Calculator still work on stock Windows.

### Custom install path (any PC)

Create `%LOCALAPPDATA%\Bolt\apps.json`:

```json
{
  "opera": "D:\\WeirdFolder\\OperaGX\\opera.exe",
  "chrome": "E:\\Browsers\\chrome.exe"
}
```

See `bolt-apps.example.json`. Copy only what you need; missing paths are ignored.

## Natural language (optional)

```powershell
# one-time, if you want freer phrasing
ollama pull phi4-mini
```

Without Ollama, rules still handle: open apps, lists, volume, folders, time, kill (with confirm), etc.

```powershell
.\.venv\Scripts\python.exe -m bolt --no-llm
```

Env: `BOLT_OLLAMA_MODEL` (default `phi4-mini`), `BOLT_OLLAMA_HOST`.

## Voice (Windows built-in speech)

Voice ships with the standard install — the recognizer is the **on-device Windows
engine** (`Windows.Media.SpeechRecognition`): offline, free, no model downloads,
works on any Windows 10/11 PC with a speech language pack (default on English
installs). Nothing heavy: the Python bridge is ~600 KB of `winrt-*` packages.

| Control | Effect |
|--------|--------|
| **F2** or **/voice** | open / close mic |
| type anytime | text commands (mic can be off) |
| **voice wakeup** | keep mic active (when listening) |
| **voice standby** | close mic |

**Flow (mic on):** speak, pause — Windows endpoints on silence, Bolt runs the
transcript. Accuracy is Windows-dictation quality (punctuation/caps included).

**Language:** system speech language by default; override with
`BOLT_VOICE_LANG=en-US` (BCP-47). Missing pack → doctor tells you to install it
(Settings > Time & Language > Speech). **No TTS** (replies print only).

`--voice` · `--no-voice` / `--text` · `--active` · `BOLT_NO_VOICE=1` ·
`BOLT_VOICE_HOTKEY=F2` · `BOLT_VOICE_LANG=en-US` · `BOLT_STT_DEBUG=1` ·
`BOLT_VOICE_END_SILENCE_S=0.62`

## Tests

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,windows]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m bolt doctor
```

Tests do **not** require Chrome/Opera — only built-ins like Notepad/Edge when asserting presence.

## Architecture (short)

```
User → Understanding → Plan → Resolver → Tool Runtime → Verify → State → Response
```

Planner: L0 direct · L1 workflows · L2 optional LLM · L3 recovery.
