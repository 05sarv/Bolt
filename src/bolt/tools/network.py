"""Network / IP info."""

from __future__ import annotations

import socket
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, StateDelta, ToolResult


class GetNetworkInfoTool(Tool):
    name = "get_network_info"
    provider_id = "core"
    capabilities = [Capability.GET_NETWORK_INFO]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        hostname = socket.gethostname()
        local_ip = "unknown"
        try:
            # UDP connect doesn't send packets; reveals preferred outbound IP
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                local_ip = s.getsockname()[0]
        except OSError:
            try:
                local_ip = socket.gethostbyname(hostname)
            except OSError:
                pass

        online = _can_resolve("one.one.one.one")
        msg = (
            f"Host: {hostname}\n"
            f"Local IP: {local_ip}\n"
            f"DNS: {'ok' if online else 'unreachable / offline?'}"
        )
        data = {
            "message": msg,
            "hostname": hostname,
            "local_ip": local_ip,
            "dns_ok": online,
        }
        return ToolResult(
            success=True,
            data=data,
            confidence=0.95,
            state_delta=StateDelta(environment={"network": data}),
        )


def _can_resolve(host: str) -> bool:
    try:
        socket.getaddrinfo(host, 80, proto=socket.IPPROTO_TCP)
        return True
    except OSError:
        return False
