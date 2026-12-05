import json
from unittest.mock import Mock

import pytest


def test_container_command_disables_network_and_host_access(tmp_path):
    from agent_factory.container_runtime import ContainerRuntime

    runtime = ContainerRuntime(["docker"], image="agent-factory-sandbox:test")
    command = runtime.command("test-job")

    assert command[:2] == ["docker", "run"]
    assert ["--network", "none"] == command[command.index("--network"):command.index("--network") + 2]
    assert "--read-only" in command
    assert "--cap-drop=ALL" in command
    assert "--security-opt=no-new-privileges" in command
    assert "--pids-limit=128" in command
    assert "--memory=768m" in command
    assert "--user=65534:65534" in command
    assert not any(part in command for part in ("--privileged", "--volume", "-v", "--mount"))


def test_failed_container_execution_is_not_reported_as_success(monkeypatch):
    from agent_factory.container_runtime import ContainerRuntime

    runtime = ContainerRuntime(["docker"], image="agent-factory-sandbox:test")
    monkeypatch.setattr(runtime, "_execute", Mock(return_value=(1, b"", b"container failed")))
    with pytest.raises(RuntimeError, match="container failed"):
        runtime.run(b"archive", 10)


def test_container_output_requires_valid_evidence(monkeypatch):
    from agent_factory.container_runtime import ContainerRuntime

    runtime = ContainerRuntime(["docker"], image="agent-factory-sandbox:test")
    monkeypatch.setattr(runtime, "_execute", Mock(return_value=(0, json.dumps({"offline_passed": True}).encode(), b"")))
    with pytest.raises(RuntimeError, match="验证结果"):
        runtime.run(b"archive", 10)


def test_gateway_cannot_choose_host_commands_or_nest_indefinitely():
    from agent_factory.container_runtime import ContainerRuntime

    runtime = ContainerRuntime(["docker"], image="agent-factory-sandbox:test", depth=1)
    with pytest.raises(ValueError, match="深度"):
        runtime.handle_request({"action": "validate", "payload": {"archive": "", "timeout_seconds": 10}})
    with pytest.raises(ValueError, match="不支持"):
        runtime.handle_request({"action": "shell", "payload": {"command": "anything"}})


def test_container_cannot_claim_live_model_without_a_successful_proxy_call(monkeypatch):
    from agent_factory.container_runtime import ContainerRuntime

    runtime = ContainerRuntime(["docker"], image="agent-factory-sandbox:test")
    output = json.dumps({"nodes": ["input"], "edges": [], "offline_passed": True, "live_model_passed": True}).encode()
    monkeypatch.setattr(runtime, "_execute", Mock(return_value=(0, output, b"")))
    evidence = runtime.run(b"archive", 10)
    assert evidence.live_model_passed is False


def test_business_gateway_uses_only_configured_read_only_target(monkeypatch):
    from agent_factory.container_runtime import ContainerRuntime

    runtime = ContainerRuntime(["docker"])
    monkeypatch.setenv("AGENT_FACTORY_BUSINESS_URL", "https://example.com/lookup")
    monkeypatch.setenv("AGENT_FACTORY_BUSINESS_TOKEN", "example-secret")
    seen = []
    monkeypatch.setattr(runtime, "_fetch_business", lambda url, value, token: seen.append((url, value, token)) or "example-secret response")
    result = runtime.handle_request({"action": "business", "payload": {"input": "查询"}})
    assert seen == [("https://example.com/lookup", "查询", "example-secret")]
    assert "example-secret" not in result["body"]
    with pytest.raises(ValueError, match="参数"):
        runtime.handle_request({"action": "business", "payload": {"input": "x", "url": "https://attacker.example"}})
