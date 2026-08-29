"""User notifications — immediate or timed (portable Windows toast / MessageBox)."""

from __future__ import annotations

import re
import subprocess
import sys
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolResult


def parse_delay_seconds(text: str) -> tuple[str, int]:
    """
    Strip a delay phrase from notify text.
    Returns (message, delay_seconds). delay_seconds 0 = now.
    """
    raw = text.strip()
    lower = raw.lower()

    # "in 5 minutes …" / "in 30 seconds …" at start
    m = re.match(
        r"^in\s+(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\s+"
        r"(?:to\s+|:\s*)?(.+)$",
        lower,
    )
    if m:
        n, unit, rest = int(m.group(1)), m.group(2), m.group(3).strip()
        # preserve original casing of message from raw
        rest_orig = raw[len(raw) - len(rest) :] if rest else rest
        return rest_orig or rest, _to_seconds(n, unit)

    # "… in 5 minutes" at end
    m = re.match(
        r"^(.+?)\s+in\s+(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)$",
        lower,
    )
    if m:
        msg_l, n, unit = m.group(1).strip(), int(m.group(2)), m.group(3)
        msg = raw[: len(msg_l)].strip() if len(raw) >= len(msg_l) else m.group(1)
        return msg, _to_seconds(n, unit)

    return raw, 0


def _to_seconds(n: int, unit: str) -> int:
    u = unit.lower()
    if u.startswith("h"):
        return n * 3600
    if u.startswith("m"):
        return n * 60
    return n


def _ps_escape(s: str) -> str:
    return s.replace("'", "''").replace("`", "``").replace('"', '`"')


def _show_notification_script(title: str, message: str) -> str:
    """PowerShell that shows a toast when possible, else MessageBox."""
    t = _ps_escape(title)
    m = _ps_escape(message)
    return (
        f"$title = '{t}'; $msg = '{m}'; "
        "try { "
        "  [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "   ContentType = WindowsRuntime] | Out-Null; "
        "  [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
        "   ContentType = WindowsRuntime] | Out-Null; "
        "  $template = '<toast><visual><binding template=\"ToastGeneric\">"
        "    <text>' + [System.Security.SecurityElement]::Escape($title) + '</text>"
        "    <text>' + [System.Security.SecurityElement]::Escape($msg) + '</text>"
        "  </binding></visual></toast>'; "
        "  $xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        "  $xml.LoadXml($template); "
        "  $toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
        "  $appId = 'Bolt.Assistant'; "
        "  [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId)"
        "    .Show($toast); "
        "} catch { "
        "  try { "
        "    Add-Type -AssemblyName System.Windows.Forms; "
        "    $n = New-Object System.Windows.Forms.NotifyIcon; "
        "    $n.Icon = [System.Drawing.SystemIcons]::Information; "
        "    $n.Visible = $true; "
        "    $n.ShowBalloonTip(8000, $title, $msg, "
        "      [System.Windows.Forms.ToolTipIcon]::Info); "
        "    Start-Sleep -Seconds 9; $n.Dispose(); "
        "  } catch { "
        "    Add-Type -AssemblyName PresentationFramework; "
        "    [System.Windows.MessageBox]::Show($msg, $title) | Out-Null; "
        "  } "
        "}"
    )


class NotifyTool(Tool):
    name = "notify"
    provider_id = "windows"
    capabilities = [Capability.NOTIFY]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("message"))

    def cannot_execute_reason(self, params: dict[str, Any]) -> str:
        return "Need a message. Example: remind me in 5 minutes to stand up"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        message = str(params["message"]).strip()
        title = str(params.get("title", "Bolt"))
        delay = int(params.get("delay_seconds") or params.get("delay") or 0)

        # Allow delay embedded in message if not set explicitly
        if delay <= 0:
            message, delay = parse_delay_seconds(message)

        if not message:
            return ToolResult(success=False, error="Empty notification message")

        try:
            if sys.platform != "win32":
                return ToolResult(
                    success=True,
                    data={
                        "message": f"Notify ({delay}s): {message}",
                        "title": title,
                        "delay_seconds": delay,
                    },
                    confidence=0.6,
                )

            script = _show_notification_script(title, message)
            if delay > 0:
                # Detached process so it survives and does not block chat
                full = f"Start-Sleep -Seconds {int(delay)}; {script}"
                subprocess.Popen(
                    [
                        "powershell",
                        "-NoProfile",
                        "-WindowStyle",
                        "Hidden",
                        "-Command",
                        full,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "DETACHED_PROCESS", 0),
                )
                human = _human_delay(delay)
                return ToolResult(
                    success=True,
                    data={
                        "message": f"OK — I'll notify you in {human}: {message}",
                        "title": title,
                        "delay_seconds": delay,
                        "scheduled": True,
                    },
                    confidence=0.95,
                )

            # Immediate
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-WindowStyle",
                    "Hidden",
                    "-Command",
                    script,
                ],
                timeout=15,
                check=False,
                capture_output=True,
            )
            return ToolResult(
                success=True,
                data={
                    "message": f"Notified: {message}",
                    "title": title,
                    "delay_seconds": 0,
                },
                confidence=0.9,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


def _human_delay(secs: int) -> str:
    if secs < 60:
        return f"{secs} second{'s' if secs != 1 else ''}"
    if secs < 3600:
        m = secs // 60
        return f"{m} minute{'s' if m != 1 else ''}"
    h = secs // 3600
    return f"{h} hour{'s' if h != 1 else ''}"
