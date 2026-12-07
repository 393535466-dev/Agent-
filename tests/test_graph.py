import pytest

from agent_factory.models import GraphEdge, GraphNode, ProjectSpec, RequirementAssessment, RequirementItem


class ClarifyingProvider:
    async def analyze(self, messages):
        answered = any("产品经理" in message.content for message in messages if message.role == "user")
        items = [
            RequirementItem(id="goal", label="目标", status="confirmed", source="user", value="生成工作流"),
            RequirementItem(id="audience", label="用户", status="confirmed" if answered else "pending",
                            source="user" if answered else "agent", value="产品经理" if answered else None),
        ]
        return RequirementAssessment(summary="工作流生成器", items=items, question=None if answered else "谁会使用它？")

    async def design(self, assessment):
        return ProjectSpec(
            name="工作流生成器", description="生成工作流", kind="factory", ui="对话界面",
            nodes=[GraphNode(id="start", label="输入", kind="input", responsibility="接收需求"),
                   GraphNode(id="finish", label="输出", kind="output", responsibility="交付项目")],
            edges=[GraphEdge(source="start", target="finish")],
        )


@pytest.mark.asyncio
async def test_clarification_resumes_from_sqlite_after_restart(tmp_path):
    from agent_factory.graph import FactoryRuntime

    path = tmp_path / "tasks.sqlite"
    runtime = await FactoryRuntime.open(path, ClarifyingProvider())
    waiting = await runtime.start("project-1", "我想生成工作流")

    assert waiting.phase == "waiting"
    assert waiting.question == "谁会使用它？"
    assert (waiting.progress.done, waiting.progress.total) == (1, 2)
    await runtime.close()

    reopened = await FactoryRuntime.open(path, ClarifyingProvider())
    restored = await reopened.get("project-1")
    assert restored.question == "谁会使用它？"
    result = await reopened.reply("project-1", "产品经理会使用")

    assert result.phase == "designed"
    assert result.spec.name == "工作流生成器"
    assert result.progress.done == 2
    assert any(message.content == "产品经理会使用" for message in result.messages)
    await reopened.close()


@pytest.mark.asyncio
async def test_bad_model_response_is_recoverable_without_claiming_complete(tmp_path):
    from agent_factory.graph import FactoryRuntime
    from agent_factory.model_provider import ModelResponseError

    class FlakyProvider(ClarifyingProvider):
        def __init__(self):
            self.calls = 0

        async def analyze(self, messages):
            self.calls += 1
            if self.calls == 1:
                raise ModelResponseError("模型输出无法解析")
            return await super().analyze(messages)

    runtime = await FactoryRuntime.open(tmp_path / "tasks.sqlite", FlakyProvider())
    failed = await runtime.start("project-2", "做个工作流")
    assert failed.phase == "error"
    assert failed.spec is None
    assert "无法解析" in failed.error

    retry = await runtime.reply("project-2", "重试")
    assert retry.phase == "waiting"
    assert retry.question == "谁会使用它？"
    await runtime.close()


@pytest.mark.asyncio
async def test_conversation_secrets_are_redacted_before_persistence(tmp_path):
    from agent_factory.graph import FactoryRuntime

    secret = "fake-sensitive-token-for-test"
    path = tmp_path / "tasks.sqlite"
    runtime = await FactoryRuntime.open(path, ClarifyingProvider(), secrets=[secret])
    view = await runtime.start("project-3", f"请使用 {secret} 创建工作流")
    assert secret not in view.model_dump_json()
    await runtime.close()
    assert secret.encode() not in path.read_bytes()


@pytest.mark.asyncio
async def test_invalid_workflow_design_is_corrected_before_display(tmp_path):
    from agent_factory.graph import FactoryRuntime

    class RepairingDesigner(ClarifyingProvider):
        def __init__(self):
            self.design_calls = 0

        async def design(self, assessment):
            self.design_calls += 1
            spec = await super().design(assessment)
            spec.kind = "workflow"
            if self.design_calls == 1:
                spec.edges[0].target = "missing"
            return spec

    provider = RepairingDesigner()
    runtime = await FactoryRuntime.open(tmp_path / "tasks.sqlite", provider)
    try:
        result = await runtime.start("project-4", "产品经理需要生成工作流")
        assert result.phase == "designed"
        assert result.spec.edges[0].target == "finish"
        assert provider.design_calls == 2
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_design_retries_when_required_model_node_is_missing(tmp_path):
    from agent_factory.graph import FactoryRuntime
    from test_generation import branch_spec

    class Provider(ClarifyingProvider):
        def __init__(self):
            self.calls = 0
        async def design(self, assessment):
            self.calls += 1
            spec = branch_spec()
            if self.calls > 1:
                spec.nodes.insert(2, GraphNode(id="summarize", label="摘要", kind="llm", responsibility="总结文本"))
                spec.edges[1] = GraphEdge(source="count", target="summarize")
                spec.edges.insert(2, GraphEdge(source="summarize", target="route"))
            return spec

    provider = Provider()
    runtime = await FactoryRuntime.open(tmp_path / "tasks.sqlite", provider)
    try:
        view = await runtime.start("model-required", "产品经理需要调用 DeepSeek 模型总结文本")
        assert provider.calls == 2
        assert any(node.kind == "llm" for node in view.spec.nodes)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_overall_analysis_and_design_have_bounded_duration(tmp_path, monkeypatch):
    import asyncio
    import agent_factory.graph as module
    class SlowAnalysis(ClarifyingProvider):
        async def analyze(self, messages):
            await asyncio.sleep(1)
    monkeypatch.setattr(module, 'ANALYSIS_TOTAL_TIMEOUT', .01, raising=False)
    runtime = await module.FactoryRuntime.open(tmp_path / 'slow.sqlite', SlowAnalysis())
    try:
        result = await runtime.start('slow', '做一个工作流')
        assert result.phase == 'error' and '超时' in result.error
    finally:
        await runtime.close()
