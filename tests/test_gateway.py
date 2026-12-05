import os

import pytest


def test_gateway_is_unavailable_without_a_socket(monkeypatch):
    from agent_factory.gateway import GatewayRuntime, gateway_available

    monkeypatch.delenv("AGENT_FACTORY_GATEWAY_SOCKET", raising=False)
    assert not gateway_available()
    assert not GatewayRuntime().available()


def test_gateway_runtime_accepts_only_validated_evidence(monkeypatch):
    from agent_factory.gateway import GatewayRuntime

    monkeypatch.setattr("agent_factory.gateway.request_gateway", lambda action, payload: {"offline_passed": True})
    with pytest.raises(ValueError):
        GatewayRuntime().run(b"example", 10)


@pytest.mark.asyncio
async def test_model_uses_gateway_without_exposing_real_key(monkeypatch):
    from agent_factory import model_provider
    from agent_factory.models import Message

    seen = []
    monkeypatch.setattr(model_provider, "gateway_available", lambda: True)
    monkeypatch.setattr(model_provider, "request_gateway", lambda action, payload: seen.append((action, payload)) or {
        "choices": [{"message": {"content": '{"answer": "ok"}'}}], "usage": {"total_tokens": 3}
    })
    provider = model_provider.DeepSeekProvider("")
    result = await provider._json_call("design.md", [Message(role="user", content="示例")])
    assert result == {"answer": "ok"}
    assert seen[0][0] == "model"
    assert "Authorization" not in str(seen)
