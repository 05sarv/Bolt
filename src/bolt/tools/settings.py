"""Open Windows Settings pages via ms-settings: URIs."""

from __future__ import annotations

import os
import sys
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolResult

# Common friendly name → ms-settings URI
_SETTINGS: dict[str, str] = {
    "settings": "ms-settings:",
    "home": "ms-settings:",
    "system": "ms-settings:about",
    "about": "ms-settings:about",
    "display": "ms-settings:display",
    "screen": "ms-settings:display",
    "sound": "ms-settings:sound",
    "audio": "ms-settings:sound",
    "volume": "ms-settings:sound",
    "notifications": "ms-settings:notifications",
    "power": "ms-settings:powersleep",
    "sleep": "ms-settings:powersleep",
    "battery": "ms-settings:batterysaver",
    "storage": "ms-settings:storagesense",
    "network": "ms-settings:network",
    "wifi": "ms-settings:network-wifi",
    "wi-fi": "ms-settings:network-wifi",
    "wi fi": "ms-settings:network-wifi",
    "bluetooth": "ms-settings:bluetooth",
    "bt": "ms-settings:bluetooth",
    "apps": "ms-settings:appsfeatures",
    "apps features": "ms-settings:appsfeatures",
    "default apps": "ms-settings:defaultapps",
    "privacy": "ms-settings:privacy",
    "update": "ms-settings:windowsupdate",
    "windows update": "ms-settings:windowsupdate",
    "time": "ms-settings:dateandtime",
    "date": "ms-settings:dateandtime",
    "language": "ms-settings:regionlanguage",
    "accounts": "ms-settings:yourinfo",
    "personalization": "ms-settings:personalization",
    "theme": "ms-settings:personalization-background",
    "background": "ms-settings:personalization-background",
    "wallpaper": "ms-settings:personalization-background",
    "keyboard": "ms-settings:easeofaccess-keyboard",
    "mouse": "ms-settings:mousetouchpad",
    "printers": "ms-settings:printers",
    "vpn": "ms-settings:network-vpn",
    "proxy": "ms-settings:network-proxy",
    "focus assist": "ms-settings:quiethours",
    "night light": "ms-settings:nightlight",
}


class OpenSettingsTool(Tool):
    name = "open_settings"
    provider_id = "windows"
    capabilities = [Capability.OPEN_SETTINGS]

    def can_execute(self, params: dict[str, Any]) -> bool:
        name = str(params.get("name", "settings")).strip().lower()
        return name in _SETTINGS or name.startswith("ms-settings:")

    def execute(self, params: dict[str, Any]) -> ToolResult:
        name = str(params.get("name", "settings")).strip().lower()
        if name.startswith("ms-settings:"):
            uri = name
        else:
            uri = _SETTINGS.get(name)
        if not uri:
            return ToolResult(
                success=False,
                error=f"Unknown settings page {name!r}. Try: display, wifi, bluetooth, update…",
            )
        if sys.platform != "win32":
            return ToolResult(success=False, error="OpenSettings is Windows-only")
        try:
            os.startfile(uri)  # type: ignore[attr-defined]
            return ToolResult(
                success=True,
                data={"message": f"Opened settings: {name}", "uri": uri, "name": name},
                confidence=0.95,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))
