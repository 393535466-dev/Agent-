import json
import pytest
from pydantic import ValidationError


def write_tool():
    from agent_factory.business_tools import BusinessToolSpec
    return BusinessToolSpec(id="create_ticket", name="创建工单", description="向测试系统创建工单", effect="write",
                            method="POST", endpoint_env="TICKET_API_URL", credential_env="TICKET_API_TOKEN",
                            test_environment=True, user_authorization=True)


def test_write_tool_is_blocked_without_authorization():
    from agent_factory.business_tools import simulate_business_tool
    calls = []
    result = simulate_business_tool(write_tool(), {"title": "test"}, connector=lambda *_: calls.append(True))
    assert result["status"] == "simulated" and result["write_performed"] is False
    assert calls == []


def test_read_contract_cannot_describe_a_write_method():
    from agent_factory.business_tools import BusinessToolSpec
    with pytest.raises(ValidationError):
        BusinessToolSpec(id="read_ticket", name="查询", description="查询", effect="read", method="POST", endpoint_env="TICKET_URL")


@pytest.mark.asyncio
async def test_write_workflow_is_simulated_and_exported_for_editing(tmp_path):
    from agent_factory.models import GraphEdge, GraphNode, ProjectSpec
    from agent_factory.generation import materialize_project
    from agent_factory.workflow_compiler import build_workflow
    spec = ProjectSpec(name="工单", description="创建工单", business_tools=[write_tool()],
        nodes=[GraphNode(id="start", label="输入", kind="input", responsibility="输入"),
               GraphNode(id="create", label="创建工单", kind="tool", responsibility="模拟写入", tool="business_write", tool_parameters={"business_tool_id": "create_ticket"}),
               GraphNode(id="end", label="结果", kind="output", responsibility="输出")],
        edges=[GraphEdge(source="start", target="create"), GraphEdge(source="create", target="end")])
    result = await build_workflow(spec).ainvoke({"input": "测试工单", "history": []})
    assert '"write_performed": false' in result["output"]
    project = materialize_project(spec, tmp_path / "project")
    assert json.loads((project.root / "backend" / "business_tools.json").read_text())[0]["effect"] == "write"
    assert (project.root / "backend" / "connectors" / "business.py").is_file()


def test_simulated_write_cannot_be_reported_as_verified_even_if_read_succeeded(tmp_path):
    from agent_factory.models import GraphEdge, GraphNode, ProjectSpec
    from agent_factory.generation import materialize_project
    from agent_factory.runner import SandboxEvidence, SandboxRunner, ValidationPolicy
    spec = ProjectSpec(name="工单", description="创建工单", business_tools=[write_tool()],
        nodes=[GraphNode(id="a", label="输入", kind="input", responsibility="输入"),
               GraphNode(id="b", label="写入", kind="tool", responsibility="模拟写入", tool="business_write", tool_parameters={"business_tool_id": "create_ticket"}),
               GraphNode(id="c", label="输出", kind="output", responsibility="输出")],
        edges=[GraphEdge(source="a", target="b"), GraphEdge(source="b", target="c")])
    class Runtime:
        def available(self): return True
        def run(self, archive, timeout_seconds):
            return SandboxEvidence(nodes=[node.id for node in spec.nodes], edges=[edge.model_dump() for edge in spec.edges], offline_passed=True, live_tools_passed=True)
    project = materialize_project(spec, tmp_path / "project")
    report = SandboxRunner(Runtime()).validate(project.root, ValidationPolicy(require_live_model=False, require_live_tools=True))
    assert report.live_tools.status == "blocked" and "模拟" in report.live_tools.detail
    assert report.overall == "partial"
