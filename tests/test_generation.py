import io
import zipfile

import pytest

from agent_factory.models import GraphEdge, GraphNode, ProjectSpec


def branch_spec():
    return ProjectSpec(
        name="文本分类", description="按输入长度分支", kind="workflow", ui="输入并显示结果", sample_input="abcdef",
        nodes=[
            GraphNode(id="receive", label="输入", kind="input", responsibility="接收输入"),
            GraphNode(id="count", label="统计", kind="tool", responsibility="统计字符", tool="count_text"),
            GraphNode(id="route", label="分支", kind="router", responsibility="按长度选择"),
            GraphNode(id="long_result", label="长文本", kind="output", responsibility="显示长文本结果"),
            GraphNode(id="short_result", label="短文本", kind="output", responsibility="显示短文本结果"),
        ],
        edges=[
            GraphEdge(source="receive", target="count"), GraphEdge(source="count", target="route"),
            GraphEdge(source="route", target="long_result", condition="length_gt:5"),
            GraphEdge(source="route", target="short_result", condition="otherwise"),
        ],
    )


def test_materializes_editable_project_and_marks_actual_graph_pending(tmp_path):
    from agent_factory.generation import materialize_project

    project = materialize_project(branch_spec(), tmp_path / "generated")

    assert (project.root / "README.md").is_file()
    assert (project.root / ".env.example").is_file()
    assert (project.root / "backend" / "workflow" / "graph.py").is_file()
    assert (project.root / "frontend" / "index.html").is_file()
    assert (project.root / "docs" / "workflow.mmd").is_file()
    assert (project.root / "backend" / "prompts" / "route.md").is_file()
    assert project.graph_status == "pending"
    assert "route" in project.draft_mermaid


@pytest.mark.asyncio
async def test_generated_graph_executes_real_conditional_route():
    from agent_factory.workflow_compiler import build_workflow

    graph = build_workflow(branch_spec())
    result = await graph.ainvoke({"input": "abcdef", "history": []})

    assert result["output"] == "长文本：6"
    assert "long_result" in [entry["node"] for entry in result["history"]]
    assert "short_result" not in [entry["node"] for entry in result["history"]]


@pytest.mark.asyncio
async def test_model_after_count_receives_original_text_as_well_as_count():
    from agent_factory.workflow_compiler import build_workflow

    spec = branch_spec().model_copy(deep=True)
    spec.nodes.insert(2, GraphNode(id="summarize", label="总结", kind="llm", responsibility="总结原文", prompt="总结"))
    spec.edges[1] = GraphEdge(source="count", target="summarize")
    spec.edges.insert(2, GraphEdge(source="summarize", target="route"))
    received = []
    async def fake_model(prompt, value):
        received.append(value)
        return "摘要"
    await build_workflow(spec, model_call=fake_model).ainvoke({"input": "客户建议", "history": []})
    assert "客户建议" in received[0]
    assert "4" in received[0]


@pytest.mark.asyncio
async def test_generated_custom_node_code_is_editable_and_executes(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.workflow_compiler import build_workflow

    spec = branch_spec().model_copy(deep=True)
    spec.nodes[1].tool = "custom_python"
    spec.nodes[1].code = "def process(value, original_input):\n    return value.upper()\n"
    project = materialize_project(spec, tmp_path / "generated")
    assert (project.root / "backend" / "nodes" / "count.py").read_text() == spec.nodes[1].code
    result = await build_workflow(spec).ainvoke({"input": "abcdef", "history": []})
    assert result["output"] == "长文本：ABCDEF"


@pytest.mark.asyncio
async def test_custom_node_can_use_documented_type_checks():
    from agent_factory.workflow_compiler import build_workflow

    spec = branch_spec().model_copy(deep=True)
    spec.nodes[1].tool = "custom_python"
    spec.nodes[1].code = "def process(value, original_input):\n    return value.upper() if isinstance(value, str) else ''\n"
    result = await build_workflow(spec).ainvoke({"input": "abcdef", "history": []})
    assert result["output"] == "长文本：ABCDEF"


def test_custom_node_rejects_unsupported_builtin_before_generation(tmp_path):
    from agent_factory.generation import materialize_project

    spec = branch_spec().model_copy(deep=True)
    spec.nodes[1].tool = "custom_python"
    spec.nodes[1].code = "def process(value, original_input):\n    return hex(10)\n"
    with pytest.raises(ValueError, match="自定义"):
        materialize_project(spec, tmp_path / "invalid")


def test_custom_node_code_rejects_file_and_import_access(tmp_path):
    from agent_factory.generation import materialize_project

    spec = branch_spec().model_copy(deep=True)
    spec.nodes[1].tool = "custom_python"
    spec.nodes[1].code = "import os\ndef process(value, original_input):\n    return open('/etc/passwd').read()\n"
    with pytest.raises(ValueError, match="自定义"):
        materialize_project(spec, tmp_path / "generated")


def test_graph_design_rejects_unknown_edges_and_path_traversal(tmp_path):
    from agent_factory.generation import materialize_project

    invalid = branch_spec().model_copy(deep=True)
    invalid.edges.append(GraphEdge(source="receive", target="missing"))
    with pytest.raises(ValueError, match="节点"):
        materialize_project(invalid, tmp_path / "invalid")

    with pytest.raises(ValueError):
        GraphNode(id="../escape", label="坏路径", kind="input", responsibility="无")


def test_condition_on_non_router_is_not_silently_ignored(tmp_path):
    from agent_factory.generation import materialize_project

    invalid = branch_spec().model_copy(deep=True)
    invalid.edges[0].condition = "只有验证通过"
    with pytest.raises(ValueError, match="分支"):
        materialize_project(invalid, tmp_path / "invalid")


def test_acceptance_case_cannot_reference_missing_node(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.models import WorkflowTestCase

    invalid = branch_spec().model_copy(deep=True)
    invalid.test_cases = [WorkflowTestCase(name="长文本", input="abcdef", expected_nodes=["does_not_exist"])]
    with pytest.raises(ValueError, match="验收"):
        materialize_project(invalid, tmp_path / "invalid")


def test_export_omits_environment_and_secrets_and_rejects_symlinks(tmp_path):
    from agent_factory.generation import export_project, materialize_project

    project = materialize_project(branch_spec(), tmp_path / "generated")
    fake_key = "sk-" + "example-secret-for-test-123456"
    (project.root / ".env").write_text("DEEPSEEK_API_KEY=" + fake_key, encoding="utf-8")
    (project.root / "notes.txt").write_text("secret " + fake_key, encoding="utf-8")
    data = export_project(project)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert ".env" not in archive.namelist()
        assert fake_key.encode() not in archive.read("notes.txt")

    (project.root / "escape").symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError, match="链接"):
        export_project(project)


def test_export_preserves_executable_start_script(tmp_path):
    from agent_factory.generation import export_project, materialize_project

    project = materialize_project(branch_spec(), tmp_path / "generated")
    script = project.root / "start.command"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    with zipfile.ZipFile(io.BytesIO(export_project(project))) as archive:
        assert (archive.getinfo("start.command").external_attr >> 16) & 0o111


def test_exported_requirements_keep_location_without_user_conversation_or_source_quote(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.models import EvidenceReference, RequirementAssessment, RequirementItem
    assessment = RequirementAssessment(summary='日报', items=[RequirementItem(id='goal', label='目标', status='confirmed', source='document', value='生成日报',
        user_quote='PRIVATE_USER_CONVERSATION_SENTINEL', evidence=[EvidenceReference(material_id='m', segment_id='s', filename='prd.md', path='prd.md', locator='第 2 页', quote='PRIVATE_SOURCE_QUOTE_SENTINEL')])])
    project=materialize_project(branch_spec(),tmp_path/'generated',assessment=assessment,material_version=4)
    for path in (project.root/'docs'/'requirements.json',project.root/'docs'/'requirements.md'):
        text=path.read_text(); assert 'PRIVATE_USER_CONVERSATION_SENTINEL' not in text and 'PRIVATE_SOURCE_QUOTE_SENTINEL' not in text
        assert '第 2 页' in text
