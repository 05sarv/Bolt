"""Power, process kill, shell — policy-gated tools."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolRequirements, ToolResult, VerificationResult


def _try_psutil():
    try:
        import psutil

        return psutil
    except ImportError:
        return None


class KillProcessTool(Tool):
    name = "kill_process"
    provider_id = "windows"
    capabilities = [Capability.KILL_PROCESS]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(dangerous=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("pid") or params.get("name"))

    def execute(self, params: dict[str, Any]) -> ToolResult:
        psutil = _try_psutil()
        if not psutil:
            return ToolResult(success=False, error="psutil not installed")
        try:
            if params.get("pid"):
                p = psutil.Process(int(params["pid"]))
                name = p.name()
                p.terminate()
                return ToolResult(
                    success=True,
                    data={"message": f"Terminated pid {params['pid']} ({name})"},
                    confidence=0.9,
                )
            name = str(params["name"])
            killed = 0
            for p in psutil.process_iter(["pid", "name"]):
                if (p.info["name"] or "").lower() == name.lower():
                    p.terminate()
                    killed += 1
            if killed == 0:
                return ToolResult(success=False, error=f"No process named {name}")
            return ToolResult(
                success=True,
                data={"message": f"Terminated {killed} process(es) named {name}"},
                confidence=0.9,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


class RunShellTool(Tool):
    name = "run_shell"
    provider_id = "windows"
    capabilities = [Capability.RUN_SHELL]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(dangerous=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        return bool(params.get("command"))

    def execute(self, params: dict[str, Any]) -> ToolResult:
        cmd = str(params["command"])
        timeout = float(params.get("timeout", 30))
        try:
            r = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            out = (r.stdout or "") + (r.stderr or "")
            return ToolResult(
                success=r.returncode == 0,
                data={
                    "message": out.strip() or f"exit {r.returncode}",
                    "returncode": r.returncode,
                    "stdout": r.stdout,
                    "stderr": r.stderr,
                },
                error=None if r.returncode == 0 else f"exit {r.returncode}",
                confidence=1.0,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


class LockWorkstationTool(Tool):
    name = "lock_workstation"
    provider_id = "windows"
    capabilities = [Capability.LOCK_WORKSTATION]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return sys.platform == "win32"

    def execute(self, params: dict[str, Any]) -> ToolResult:
        try:
            import ctypes

            ctypes.windll.user32.LockWorkStation()
            return ToolResult(
                success=True,
                data={"message": "Workstation lock requested"},
                confidence=0.95,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


class SleepTool(Tool):
    name = "sleep_system"
    provider_id = "windows"
    capabilities = [Capability.SLEEP]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(dangerous=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        # MVP: do not actually sleep unless force=true (safety)
        if not params.get("force"):
            return ToolResult(
                success=True,
                data={
                    "message": "Sleep not executed (pass force=true to actually suspend)"
                },
                confidence=1.0,
            )
        if sys.platform != "win32":
            return ToolResult(success=False, error="Windows only")
        try:
            subprocess.run(
                ["rundll32.exe", "powrprof.dll,SetSuspendState", "0", "1", "0"],
                check=False,
            )
            return ToolResult(success=True, data={"message": "Suspend requested"})
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


class ShutdownTool(Tool):
    name = "shutdown"
    provider_id = "windows"
    capabilities = [Capability.SHUTDOWN]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(dangerous=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if not params.get("force"):
            return ToolResult(
                success=True,
                data={
                    "message": "Shutdown not executed (policy: pass force=true after confirm)"
                },
                confidence=1.0,
            )
        if sys.platform != "win32":
            return ToolResult(success=False, error="Windows only")
        subprocess.run(["shutdown", "/s", "/t", "0"], check=False)
        return ToolResult(success=True, data={"message": "Shutdown requested"})


class RestartTool(Tool):
    name = "restart"
    provider_id = "windows"
    capabilities = [Capability.RESTART]

    def requirements(self) -> ToolRequirements:
        return ToolRequirements(dangerous=True)

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if not params.get("force"):
            return ToolResult(
                success=True,
                data={
                    "message": "Restart not executed (policy: pass force=true after confirm)"
                },
                confidence=1.0,
            )
        if sys.platform != "win32":
            return ToolResult(success=False, error="Windows only")
        subprocess.run(["shutdown", "/r", "/t", "0"], check=False)
        return ToolResult(success=True, data={"message": "Restart requested"})
