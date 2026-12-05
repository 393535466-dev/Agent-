import pytest

from test_generation import branch_spec
from test_graph import ClarifyingProvider
from test_repair import report


@pytest.mark.asyncio
async def test_factory_graph_generates_validates_repairs_and_delivers(tmp_path):
    from agent_factory.graph import FactoryRuntime
    from agent_factory.repair import FileEdit, RepairPatch

    class Provider(ClarifyingProvider):
        async def design(self, assessment):
            return branch_spec()

        async def repair(self, context, failure):
            return RepairPatch(summary="补全示例文件", edits=[FileEdit(path="backend/repaired.py", content="fixed = True\n")])

    class Runner:
        def validate(self, project, policy):
            return report("passed", "修复后通过") if (project / "backend" / "repaired.py").exists() else report("failed", "需要修复")

    runtime = await FactoryRuntime.open(tmp_path / "tasks.sqlite", Provider(), runner=Runner())
    try:
        designed = await runtime.start("pipeline", "产品经理需要一个文本工作流")
        assert designed.phase == "designed"
        result = await runtime.generate("pipeline", tmp_path / "output")
        assert result.phase == "passed"
        assert (tmp_path / "output" / "backend" / "repaired.py").read_text() == "fixed = True\n"
        assert result.validation["repairs"][0]["result"] == "passed"
        assert {"analyze", "clarify", "design", "generate", "validate", "repair", "deliver"}.issubset(runtime.graph.get_graph().nodes)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_factory_graph_delivers_blocked_project_without_unneeded_repair(tmp_path):
    from agent_factory.graph import FactoryRuntime

    class Provider(ClarifyingProvider):
        async def design(self, assessment):
            return branch_spec()

        async def repair(self, context, failure):
            raise AssertionError("blocked environment must not trigger repair")

    class Runner:
        def validate(self, project, policy):
            return report("blocked", "缺少容器运行环境")

    runtime = await FactoryRuntime.open(tmp_path / "tasks.sqlite", Provider(), runner=Runner())
    try:
        await runtime.start("pipeline", "产品经理需要一个文本工作流")
        result = await runtime.generate("pipeline", tmp_path / "output")
        assert result.phase == "blocked"
        assert (tmp_path / "output" / "README.md").exists()
        assert result.validation["repairs"] == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_self_factory_design_matches_actual_factory_graph(tmp_path):
    from agent_factory.graph import FactoryRuntime
    from agent_factory.runner import graph_matches

    runtime = await FactoryRuntime.open(tmp_path / "tasks.sqlite", ClarifyingProvider())
    try:
        view = await runtime.start("self-factory", "产品经理需要一个工作流工厂")
        actual = runtime.graph.get_graph()
        edges = [{"source": edge.source, "target": edge.target, "condition": edge.data} for edge in actual.edges]
        assert graph_matches(view.spec, list(actual.nodes), edges)
        assert {"generate", "validate", "repair", "deliver"}.issubset({node.id for node in view.spec.nodes})
        validate = next(node for node in view.spec.nodes if node.id == "validate")
        assert validate.inputs and validate.outputs
        branches = {edge.target: edge.description for edge in view.spec.edges if edge.source == "validate"}
        assert "失败" in branches["repair"]
        assert "修复" in branches["deliver"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_repair_limit_can_be_configured_without_editing_code(tmp_path, monkeypatch):
    from agent_factory.graph import FactoryRuntime

    monkeypatch.setenv("AGENT_FACTORY_MAX_REPAIRS", "1")
    runtime = await FactoryRuntime.open(tmp_path / "tasks.sqlite", ClarifyingProvider())
    try:
        assert runtime._route_after_validation({"validation": {"overall": "failed"}, "repair_count": 0}) == "repair"
        assert runtime._route_after_validation({"validation": {"overall": "failed"}, "repair_count": 1}) == "deliver"
    finally:
        await runtime.close()
