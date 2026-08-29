"""Screenshot capture."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolResult


class TakeScreenshotTool(Tool):
    name = "take_screenshot"
    provider_id = "windows"
    capabilities = [Capability.TAKE_SCREENSHOT]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        out = params.get("path")
        if not out:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out = str(Path(tempfile.gettempdir()) / f"bolt_screenshot_{stamp}.png")
        path = Path(out)
        try:
            if sys.platform == "win32":
                # PowerShell + System.Drawing
                ps = f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
$bmp.Save('{str(path).replace("'", "''")}')
$g.Dispose(); $bmp.Dispose()
"""
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if r.returncode != 0 or not path.exists():
                    return ToolResult(
                        success=False,
                        error=r.stderr.strip() or "Screenshot failed",
                    )
            else:
                return ToolResult(success=False, error="Screenshot is Windows-only in MVP")
            return ToolResult(
                success=True,
                data={"message": f"Screenshot saved to {path}", "path": str(path)},
                confidence=1.0,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))
