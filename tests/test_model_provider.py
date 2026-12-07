import json

import httpx
import pytest


def test_exported_factory_prompts_override_builtin_prompts(tmp_path, monkeypatch):
    from agent_factory import model_provider

    package = tmp_path / "backend" / "agent_factory"
    package.mkdir(parents=True)
    prompts = tmp_path / "backend" / "prompts"
    prompts.mkdir()
    (prompts / "analyze.md").write_text("可修改的需求提示词", encoding="utf-8")
    monkeypatch.setattr(model_provider, "__file__", str(package / "model_provider.py"))
    assert model_provider.read_prompt("requirements.md") == "可修改的需求提示词"


def response_for(content):
    return {
        "id": "response-1",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 24, "completion_tokens": 12, "total_tokens": 36},
    }


@pytest.mark.asyncio
async def test_deepseek_assessment_uses_structured_request_and_preserves_sources():
    from agent_factory.model_provider import DeepSeekProvider
    from agent_factory.models import Message

    seen = []
    content = {
        "summary": "工作流生成器",
        "items": [
            {"id": "goal", "label": "目标", "status": "confirmed", "required": True,
             "value": "生成工作流", "source": "user", "reason": ""},
            {"id": "model", "label": "模型", "status": "accepted", "required": True,
             "value": "DeepSeek", "source": "user_accepted", "reason": ""},
            {"id": "tools", "label": "工具", "status": "pending", "required": True,
             "value": None, "source": "agent", "reason": "尚未说明"},
        ],
        "question": "需要接入哪些工具？",
    }

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=response_for(json.dumps(content, ensure_ascii=False)))

    provider = DeepSeekProvider(
        "sample-provider-key", "https://provider.example", "deepseek-flash",
        transport=httpx.MockTransport(handler),
    )
    assessment = await provider.analyze([Message(role="user", content="做一个工作流生成器")])

    assert assessment.summary == "工作流生成器"
    assert assessment.question == "需要接入哪些工具？"
    assert assessment.items[1].status == "accepted"
    assert assessment.items[1].source == "user_accepted"
    request = seen[0]
    assert request.url.path == "/chat/completions"
    payload = json.loads(request.content)
    assert payload["model"] == "deepseek-flash"
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["thinking"] == {"type": "disabled"}


@pytest.mark.asyncio
async def test_model_cannot_label_its_own_assumption_as_confirmed():
    from agent_factory.model_provider import DeepSeekProvider
    from agent_factory.models import Message

    content = {
        "summary": "示例",
        "items": [{"id": "tool", "label": "工具", "status": "confirmed", "required": True,
                   "value": "邮件", "source": "agent", "reason": "推测"}],
        "question": "需要邮件工具吗？",
    }
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=response_for(json.dumps(content)))
    )
    provider = DeepSeekProvider("example-key", "https://provider.example", "deepseek-flash", transport=transport)

    assessment = await provider.analyze([Message(role="user", content="做个工具")])

    assert assessment.items[0].status == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["not-json", '{"summary": "missing items"}'])
async def test_invalid_structured_model_output_is_recoverable(body):
    from agent_factory.model_provider import DeepSeekProvider, ModelResponseError
    from agent_factory.models import Message

    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=response_for(body)))
    provider = DeepSeekProvider("example-key", "https://provider.example", "deepseek-flash", transport=transport)

    with pytest.raises(ModelResponseError):
        await provider.analyze([Message(role="user", content="测试")])


@pytest.mark.asyncio
async def test_authentication_failure_does_not_leak_key_from_provider_error():
    from agent_factory.model_provider import DeepSeekProvider, ModelAuthenticationError
    from agent_factory.models import Message

    key = "fake-private-key-for-test"
    transport = httpx.MockTransport(lambda request: httpx.Response(401, text=f"bad token: {key}"))
    provider = DeepSeekProvider(key, "https://provider.example", "deepseek-flash", transport=transport)

    with pytest.raises(ModelAuthenticationError) as exc:
        await provider.analyze([Message(role="user", content="测试")])
    assert key not in str(exc.value)


@pytest.mark.asyncio
async def test_network_timeout_is_reported_as_unavailable():
    from agent_factory.model_provider import DeepSeekProvider, ModelUnavailableError
    from agent_factory.models import Message

    def timeout(request):
        raise httpx.ConnectTimeout("connection timed out", request=request)

    provider = DeepSeekProvider("example-key", "https://provider.example", "deepseek-flash", transport=httpx.MockTransport(timeout))

    with pytest.raises(ModelUnavailableError):
        await provider.analyze([Message(role="user", content="测试")])


@pytest.mark.asyncio
async def test_model_design_returns_typed_nodes_and_conditions():
    from agent_factory.model_provider import DeepSeekProvider
    from agent_factory.models import RequirementAssessment

    content = {
        "name": "文本分析", "description": "根据文本长度选择路径", "kind": "workflow",
        "ui": "输入文本并查看分析结果", "sample_input": "这是一段测试文字",
        "nodes": [
            {"id": "start", "label": "接收输入", "kind": "input", "responsibility": "接收文本", "inputs": ["原始文本"], "outputs": ["待分析文本"]},
            {"id": "count", "label": "统计长度", "kind": "tool", "responsibility": "统计字符", "tool": "count_text"},
            {"id": "finish", "label": "输出", "kind": "output", "responsibility": "显示结果"},
        ],
        "edges": [{"source": "start", "target": "count"}, {"source": "count", "target": "finish", "condition": "always"}],
    }
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=response_for(json.dumps(content, ensure_ascii=False)))
    )
    provider = DeepSeekProvider("example-key", "https://provider.example", "deepseek-flash", transport=transport)
    assessment = RequirementAssessment(summary="文本分析", items=[], question=None)

    result = await provider.design(assessment)

    assert result.name == "文本分析"
    assert result.nodes[0].inputs == ["原始文本"]
    assert result.nodes[0].outputs == ["待分析文本"]
    assert result.nodes[1].tool == "count_text"
    assert result.edges[1].condition == "always"


@pytest.mark.asyncio
async def test_invalid_json_is_retried_before_showing_failure():
    from agent_factory.model_provider import DeepSeekProvider
    from agent_factory.models import Message

    attempts = []
    valid = {"summary": "文本摘要", "items": [{"id": "goal", "label": "目标", "status": "confirmed",
              "required": True, "value": "摘要", "source": "user", "reason": ""}], "question": None}

    def handler(request):
        attempts.append(request)
        content = "{" if len(attempts) == 1 else json.dumps(valid, ensure_ascii=False)
        return httpx.Response(200, json=response_for(content))

    provider = DeepSeekProvider("example-key", "https://provider.example", "deepseek-flash", transport=httpx.MockTransport(handler))
    result = await provider.analyze([Message(role="user", content="做个摘要")])

    assert result.summary == "文本摘要"
    assert len(attempts) == 2
    assert provider.last_usage["total_tokens"] == 72


@pytest.mark.asyncio
async def test_repeated_invalid_json_stops_after_three_attempts():
    from agent_factory.model_provider import DeepSeekProvider, ModelResponseError
    from agent_factory.models import Message

    attempts = []

    def handler(request):
        attempts.append(request)
        return httpx.Response(200, json=response_for("{"))

    provider = DeepSeekProvider("example-key", "https://provider.example", "deepseek-flash", transport=httpx.MockTransport(handler))
    with pytest.raises(ModelResponseError):
        await provider.analyze([Message(role="user", content="做个摘要")])
    assert len(attempts) == 3


@pytest.mark.asyncio
async def test_gateway_reports_safe_budget_error_instead_of_generic_failure(monkeypatch):
    from agent_factory import model_provider
    from agent_factory.models import Message
    monkeypatch.setattr(model_provider, 'gateway_available', lambda: True)
    def rejected(*args): raise RuntimeError('真实模型调用次数已用完。')
    monkeypatch.setattr(model_provider, 'request_gateway', rejected)
    provider = model_provider.DeepSeekProvider('')
    with pytest.raises(model_provider.ModelUnavailableError, match='次数'):
        await provider.analyze([Message(role='user', content='测试')])
