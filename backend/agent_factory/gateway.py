"""Narrow validation and model gateway exposed only inside a sandbox."""

from __future__ import annotations

import base64
import json
import os
import socket
from pathlib import Path


def gateway_available() -> bool:
    path = os.environ.get("AGENT_FACTORY_GATEWAY_SOCKET", "")
    return bool(path and Path(path).is_socket())


def request_gateway(action: str, payload: dict) -> dict:
    path = os.environ.get("AGENT_FACTORY_GATEWAY_SOCKET", "")
    if not path or not Path(path).is_socket():
        raise RuntimeError("受控执行网关不可用。")
    data = json.dumps({"action": action, "payload": payload}, ensure_ascii=False).encode() + b"\n"
    if len(data) > 42 * 1024 * 1024:
        raise ValueError("受控请求过大。")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(180)
        connection.connect(path)
        connection.sendall(data)
        with connection.makefile("rb") as stream:
            line = stream.readline(42 * 1024 * 1024 + 1)
    if len(line) > 42 * 1024 * 1024:
        raise ValueError("受控网关响应过大。")
    response = json.loads(line)
    if not response.get("ok"):
        raise RuntimeError(str(response.get("error", "受控请求失败。")))
    return response["result"]


class GatewayRuntime:
    def available(self) -> bool:
        return gateway_available()

    def run(self, archive: bytes, timeout_seconds: int):
        from agent_factory.runner import SandboxEvidence

        result = request_gateway("validate", {"archive": base64.b64encode(archive).decode("ascii"),
                                               "timeout_seconds": timeout_seconds})
        return SandboxEvidence.model_validate(result)
