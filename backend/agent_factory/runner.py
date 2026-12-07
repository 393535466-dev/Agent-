"""Validation policy and isolation boundary for generated projects."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from agent_factory.generation import GeneratedProject, design_mermaid, export_project, validate_project_spec
from agent_factory.models import ProjectSpec, RequirementItem
from agent_factory.requirements import validate_requested_capabilities
from agent_factory.storage import redact


CheckStatus = Literal["passed", "failed", "blocked", "not_run", "skipped"]


class CheckResult(BaseModel):
    status: CheckStatus
    detail: str = ""


class SandboxEvidence(BaseModel):
    nodes: list[str]
    edges: list[dict]
    offline_passed: bool
    output: str = ""
    mermaid: str = ""
    live_model_passed: bool = False
    live_tools_passed: bool = False
    branch_coverage_complete: bool | None = True
    uncovered_branches: list[str] = Field(default_factory=list)


class ValidationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout_seconds: int = Field(default=120, ge=1, le=300)
    require_live_model: bool = True
    require_live_tools: bool = False


class ValidationReport(BaseModel):
    overall: Literal["passed", "failed", "blocked", "partial"]
    static: CheckResult
    graph: CheckResult
    sandbox: CheckResult
    coverage: CheckResult = Field(default_factory=lambda: CheckResult(status="not_run", detail="尚未运行。"))
    requirements: CheckResult = Field(default_factory=lambda: CheckResult(status="skipped", detail="未提供确认需求快照。"))
    live_model: CheckResult
    live_tools: CheckResult
    repairs: list[dict] = Field(default_factory=list)


class RuntimeBackend(Protocol):
    def available(self) -> bool: ...

    def run(self, archive: bytes, timeout_seconds: int) -> SandboxEvidence: ...


class UnavailableRuntime:
    def available(self) -> bool:
        return False

    def run(self, archive: bytes, timeout_seconds: int) -> SandboxEvidence:
        raise RuntimeError("隔离运行环境不可用。")


def save_report(project: Path, report: ValidationReport) -> ValidationReport:
    directory = project / "validation"
    path = directory / "report.json"
    if project.is_symlink() or directory.is_symlink() or path.is_symlink():
        return report
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return report


def graph_matches(spec: ProjectSpec, nodes: list[str], edges: list[dict]) -> bool:
    expected_nodes = {node.id for node in spec.nodes}
    special = {"__start__", "__end__"} - expected_nodes
    actual_nodes = set(nodes) - special
    if actual_nodes != expected_nodes:
        return False
    node_kinds = {node.id: node.kind for node in spec.nodes}
    expected = {(edge.source, edge.target,
                 None if node_kinds.get(edge.source) != "router" and edge.condition == "always" else edge.condition)
                for edge in spec.edges}
    actual = {
        (edge.get("source"), edge.get("target"), edge.get("condition"))
        for edge in edges if edge.get("source") not in special and edge.get("target") not in special
    }
    return expected == actual


class SandboxRunner:
    def __init__(self, runtime: RuntimeBackend | None = None) -> None:
        self.runtime = runtime or UnavailableRuntime()

    @staticmethod
    def _static(project: Path) -> tuple[CheckResult, ProjectSpec | None]:
        try:
            design = project / "backend" / "design.json"
            required = [project / "README.md", project / ".env.example", design, project / "docs" / "workflow.mmd"]
            if project.is_symlink() or any(not path.is_file() or path.is_symlink() for path in required):
                raise ValueError("项目缺少必要文件，或必要文件是符号链接。")
            if design.stat().st_size > 2_000_000:
                raise ValueError("工作流设计文件过大。")
            spec = ProjectSpec.model_validate_json(design.read_text(encoding="utf-8"))
            validate_project_spec(spec)
            requirements = project / "docs" / "requirements.json"
            if requirements.is_symlink():
                raise ValueError("需求快照不能是符号链接。")
            if requirements.is_file():
                if requirements.stat().st_size > 2_000_000:
                    raise ValueError("需求快照过大。")
                snapshot = json.loads(requirements.read_text(encoding="utf-8"))
                if not isinstance(snapshot, dict) or not isinstance(snapshot.get("items"), list) or not isinstance(snapshot.get("material_version"), int):
                    raise ValueError("需求快照格式无效。")
                items = [RequirementItem.model_validate(item) for item in snapshot["items"]]
                if spec.kind != "factory":
                    messages = [{"role": "user", "content": item.value or ""} for item in items if item.status in {"confirmed", "accepted"}]
                    validate_requested_capabilities(spec, messages)
            for path in (project / "backend").rglob("*.py"):
                if path.is_symlink():
                    raise ValueError("项目包含不能验证的符号链接。")
                ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
            return CheckResult(status="passed", detail="项目结构、设计引用和 Python 语法检查通过。"), spec
        except (OSError, ValueError, SyntaxError) as exc:
            return CheckResult(status="failed", detail=redact(str(exc))), None

    def validate(self, project: Path, policy: ValidationPolicy) -> ValidationReport:
        static, spec = self._static(project)
        pending = CheckResult(status="not_run", detail="尚未运行。")
        if spec is None:
            return save_report(project, ValidationReport(overall="failed", static=static, graph=pending, sandbox=pending,
                                                         live_model=pending, live_tools=pending))
        if not self.runtime.available():
            blocked = CheckResult(status="blocked", detail="隔离运行环境不可用，未执行生成代码。")
            return save_report(project, ValidationReport(overall="blocked", static=static, graph=blocked, sandbox=blocked,
                                                         live_model=pending, live_tools=pending))
        try:
            archive = export_project(GeneratedProject(root=project, draft_mermaid=""))
            evidence = self.runtime.run(archive, policy.timeout_seconds)
        except TimeoutError:
            failed = CheckResult(status="failed", detail="隔离运行超时。")
            return save_report(project, ValidationReport(overall="failed", static=static, graph=pending, sandbox=failed,
                                                         live_model=pending, live_tools=pending))
        except (OSError, ValueError, RuntimeError) as exc:
            failed = CheckResult(status="failed", detail=redact(str(exc)))
            return save_report(project, ValidationReport(overall="failed", static=static, graph=pending, sandbox=failed,
                                                         live_model=pending, live_tools=pending))

        matches = graph_matches(spec, evidence.nodes, evidence.edges)
        graph = CheckResult(status="passed" if matches else "failed",
                            detail="实际编译图与设计一致。" if matches else "实际编译图与设计不一致。")
        sandbox = CheckResult(status="passed" if evidence.offline_passed else "failed",
                              detail=redact(evidence.output) or ("隔离运行通过。" if evidence.offline_passed else "隔离运行失败。"))
        coverage = CheckResult(status="skipped" if evidence.branch_coverage_complete is None else
                               ("passed" if evidence.branch_coverage_complete else "blocked"),
                               detail="工厂通过自举和修复用例验证；此项不统计全部错误分支。" if evidence.branch_coverage_complete is None else
                               ("适用的分支已覆盖。" if evidence.branch_coverage_complete else
                                "未覆盖的分支：" + "、".join(evidence.uncovered_branches) + "；请补充验收样例。"))
        live_model = CheckResult(
            status="passed" if evidence.live_model_passed else ("blocked" if policy.require_live_model else "skipped"),
            detail="真实模型调用已验证。" if evidence.live_model_passed else (
                "未完成真实模型调用；请查看隔离运行详情及模型代理配置。" if policy.require_live_model else "此工作流不需要真实模型调用。"),
        )
        simulated_write = any(node.kind == "tool" and node.tool == "business_write" for node in spec.nodes)
        if simulated_write:
            live_tools = CheckResult(status="blocked", detail="写入工具仅进行了模拟，真实连接器、测试环境与人工授权尚未验证。")
        else:
            live_tools = CheckResult(
                status="passed" if evidence.live_tools_passed else ("blocked" if policy.require_live_tools else "skipped"),
                detail="真实业务工具已验证。" if evidence.live_tools_passed else (
                    "未完成真实业务工具调用；请查看代理配置及隔离运行详情。" if policy.require_live_tools else "此工作流不需要真实业务工具。"),
            )
        snapshot_path = project / "docs" / "requirements.json"
        confirmed = []
        if snapshot_path.is_file():
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            confirmed = snapshot.get("items", [])
        requirements = CheckResult(status="blocked", detail="已保存确认需求；自动运行检查不能证明全部功能与约束均已实现，请逐项人工核对。") if confirmed else CheckResult(status="skipped", detail="未提供确认需求快照。")
        overall = "failed" if graph.status == "failed" or sandbox.status == "failed" else (
            "partial" if live_model.status == "blocked" or live_tools.status == "blocked" or coverage.status == "blocked" or requirements.status == "blocked" else "passed")
        report = ValidationReport(overall=overall, static=static, graph=graph, sandbox=sandbox,
                                  coverage=coverage, requirements=requirements, live_model=live_model, live_tools=live_tools)
        if matches and evidence.mermaid:
            diagram = design_mermaid(spec) if spec.kind == "factory" else evidence.mermaid
            (project / "docs" / "workflow.mmd").write_text(diagram, encoding="utf-8")
        return save_report(project, report)
