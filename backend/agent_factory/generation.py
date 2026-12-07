"""Materialize editable project files from a validated workflow design."""

from __future__ import annotations

import io
import json
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

from agent_factory.models import ProjectSpec, RequirementAssessment
from agent_factory.storage import redact
from agent_factory.workflow_compiler import validate_workflow

PACKAGE = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE.parents[1]
EXCLUDED = {".env", ".git", ".venv", ".agent-factory", ".superpowers", "node_modules", "__pycache__", ".pytest_cache"}


@dataclass(frozen=True)
class GeneratedProject:
    root: Path
    draft_mermaid: str
    graph_status: str = "pending"


def _label(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("\n", " ").replace("\r", " ")


def design_mermaid(spec: ProjectSpec) -> str:
    lines = ["flowchart TD"]
    for node in spec.nodes:
        lines.append(f'    {node.id}["{_label(node.label)}"]')
    for edge in spec.edges:
        description = edge.description or edge.condition
        label = f'|"{_label(description)}"|' if description else ""
        lines.append(f"    {edge.source} -->{label} {edge.target}")
    return "\n".join(lines) + "\n"


def _copy_factory_seed(destination: Path) -> None:
    for name in ("backend", "frontend", "tests", "sandbox"):
        source = PROJECT_ROOT / name
        if source.exists():
            shutil.copytree(source, destination / name, ignore=shutil.ignore_patterns(*EXCLUDED, "*.pyc"))
    for name in ("pyproject.toml", "uv.lock", "README.md", ".env.example", ".gitignore", "start.command"):
        source = PROJECT_ROOT / name
        if source.is_file() and not source.is_symlink():
            shutil.copy2(source, destination / name)


def validate_project_spec(spec: ProjectSpec) -> None:
    if spec.kind != "factory":
        validate_workflow(spec)
        return
    ids = {node.id for node in spec.nodes}
    if len(ids) != len(spec.nodes) or not {"__start__", "__end__", "generate", "validate", "repair", "deliver"}.issubset(ids):
        raise ValueError("工厂工作流缺少必要节点。")
    if any(edge.source not in ids or edge.target not in ids for edge in spec.edges):
        raise ValueError("工厂工作流边引用了不存在的节点。")


def materialize_project(spec: ProjectSpec, destination: Path, *, assessment: RequirementAssessment | None = None,
                        material_version: int = 0) -> GeneratedProject:
    safe_spec = ProjectSpec.model_validate(redact(spec.model_dump()))
    validate_project_spec(safe_spec)
    if destination.is_symlink() or destination.exists():
        raise ValueError("项目目标目录已存在或是符号链接。")
    destination.mkdir(parents=True)
    if safe_spec.kind == "factory":
        _copy_factory_seed(destination)
    else:
        template = PACKAGE / "project_template" / "workflow"
        shutil.copytree(template, destination, dirs_exist_ok=True)
        core = destination / "backend" / "agent_factory"
        core.mkdir(parents=True, exist_ok=True)
        for name in ("__init__.py", "models.py", "business_tools.py", "workflow_compiler.py", "gateway.py", "storage.py"):
            shutil.copy2(PACKAGE / name, core / name)
    backend = destination / "backend"
    if safe_spec.business_tools:
        (backend / "business_tools.json").write_text(json.dumps([tool.model_dump() for tool in safe_spec.business_tools], ensure_ascii=False, indent=2), encoding="utf-8")
        connectors = backend / "connectors"
        connectors.mkdir(exist_ok=True)
        (connectors / "business.py").write_text(
            '"""Implement and review a dedicated test connector before enabling real operations."""\n\n'
            'def execute_write(parameters):\n    raise NotImplementedError("Real business writes are not connected or authorized.")\n', encoding="utf-8")
    prompts = backend / "prompts"
    prompts.mkdir(parents=True, exist_ok=True)
    (backend / "design.json").write_text(safe_spec.model_dump_json(indent=2), encoding="utf-8")
    for node in safe_spec.nodes:
        (prompts / f"{node.id}.md").write_text(node.prompt, encoding="utf-8")
        if node.kind == "tool" and node.tool == "custom_python":
            nodes = backend / "nodes"
            nodes.mkdir(exist_ok=True)
            (nodes / f"{node.id}.py").write_text(node.code, encoding="utf-8")
    docs = destination / "docs"
    docs.mkdir(exist_ok=True)
    if assessment is not None:
        confirmed = []
        for item in assessment.items:
            if item.status not in {"confirmed", "accepted"}:
                continue
            saved = item.model_dump(exclude={"user_quote", "reason"})
            saved["evidence"] = [evidence.model_dump(exclude={"quote"}) for evidence in item.evidence]
            confirmed.append(saved)
        snapshot = redact({"material_version": material_version, "summary": assessment.summary, "items": confirmed})
        (docs / "requirements.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        requirement_lines = ["# 已确认需求和验收依据", "", f"资料版本：{material_version}", ""]
        for item in snapshot["items"]:
            requirement_lines.append(f"- {item['label']}：{item.get('value') or item.get('reason') or '已确认'}（来源：{item.get('source')}）")
            for evidence in item.get('evidence', []):
                requirement_lines.append(f"  - {evidence['filename']} · {evidence['locator']}（{evidence.get('kind', 'text')}）")
        requirement_lines.extend(["", "自动运行检查不等于完整业务验收，请逐项核对上述需求。"])
        (docs / "requirements.md").write_text("\n".join(requirement_lines) + "\n", encoding="utf-8")
    draft = design_mermaid(safe_spec)
    (docs / "workflow.mmd").write_text(draft, encoding="utf-8")
    lines = [f"# {safe_spec.name} 工作流", "", "当前图为设计草图；实际编译图需在隔离验证后确认。", ""]
    for node in safe_spec.nodes:
        lines.extend([f"## {node.label}", "", node.responsibility, "", f"输入：{'、'.join(node.inputs) or '未定义'}",
                      f"输出：{'、'.join(node.outputs) or '未定义'}", f"工具：{node.tool or '无'}",
                      f"工具参数：{json.dumps(node.tool_parameters, ensure_ascii=False)}", ""])
    lines.extend(["## 连线与条件", ""])
    lines.extend(f"- {edge.source} → {edge.target}：{edge.description or edge.condition or '直接连接'}" for edge in safe_spec.edges)
    lines.extend(["", "## 状态与验收样例", "", f"共享状态：{'、'.join(safe_spec.state_fields) or '以运行时状态为准'}"])
    lines.extend(f"- {case.name}：输入 {case.input}；预期经过 {', '.join(case.expected_nodes) or '输出节点'}"
                 for case in safe_spec.test_cases)
    (docs / "workflow.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    examples = destination / "examples"
    examples.mkdir(exist_ok=True)
    (examples / "input.txt").write_text(safe_spec.sample_input, encoding="utf-8")
    validation = destination / "validation"
    validation.mkdir(exist_ok=True)
    (validation / "report.json").write_text(json.dumps({
        "overall": "not_run", "graph": "pending", "static": "not_run", "sandbox": "not_run", "live_model": "not_run",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    if safe_spec.kind != "factory" or not (destination / "README.md").is_file():
        (destination / "README.md").write_text(
            f"# {safe_spec.name}\n\n{safe_spec.description}\n\n"
            "需要 Python 3.12 和 uv。配置模型凭据到本机环境变量后，在项目目录运行：\n\n"
            "```bash\nexport DEEPSEEK_API_KEY='你的密钥'\nuv run --python 3.12 uvicorn workflow.main:app --host 127.0.0.1 --port 8000\n```\n\n"
            "浏览器打开 http://127.0.0.1:8000。修改 `backend/design.json`、`backend/prompts/` 和 `backend/nodes/` 可调整工作流、提示词及自定义节点。\n"
            "如包含 HTTP 工具，本地运行需要单独配置只读 `BUSINESS_PROXY_URL`；未配置时工具调用会报错。\n"
            "业务工具声明位于 `backend/business_tools.json`，写入连接器骨架位于 `backend/connectors/`；写入节点目前只模拟，不会实际写入。\n"
            "`docs/workflow.mmd` 初始为设计草图，实际编译图和运行状态以验证报告为准。\n",
            encoding="utf-8",
        )
    return GeneratedProject(root=destination, draft_mermaid=draft)


def export_project(project: GeneratedProject) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(project.root.rglob("*")):
            relative = path.relative_to(project.root)
            if any(part in EXCLUDED or (part.startswith(".env") and part != ".env.example") for part in relative.parts):
                continue
            if path.is_symlink():
                raise ValueError("项目包含符号链接，不能安全导出。")
            if not path.is_file():
                continue
            content = path.read_bytes()
            content = re.sub(rb"\bsk-[A-Za-z0-9_-]{16,}\b", b"[REDACTED]", content)
            info = zipfile.ZipInfo.from_file(path, relative.as_posix())
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content)
    return output.getvalue()
