"""Durable LangGraph conversation for clarifying and designing a project."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Callable, TypedDict

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent_factory.model_provider import ModelError, ModelProvider, read_prompt
from agent_factory.material_analysis import MaterialAnalysis, analyze_sources, apply_source_evidence
from agent_factory.material_parsing import SourceSegment
from agent_factory.models import GraphEdge, GraphNode, Message, ProjectSpec, RequirementAssessment, SessionView
from agent_factory.generation import materialize_project
from agent_factory.repair import _apply, _context
from agent_factory.requirements import compute_progress, validate_requested_capabilities
from agent_factory.runner import SandboxRunner, ValidationPolicy, ValidationReport, save_report
from agent_factory.storage import redact
from agent_factory.workflow_compiler import validate_workflow

ANALYSIS_TOTAL_TIMEOUT = 180.0
DESIGN_TOTAL_TIMEOUT = 180.0


class FactoryState(TypedDict, total=False):
    project_id: str
    messages: list[dict[str, str]]
    assessment: dict[str, Any] | None
    question: str | None
    phase: str
    spec: dict[str, Any] | None
    error: str | None
    events: list[dict[str, str]]
    output_path: str | None
    validation: dict[str, Any] | None
    repairs: list[dict[str, Any]]
    repair_count: int
    material_version: int
    material_analysis: dict[str, Any] | None




class FactoryRuntime:
    def __init__(self, connection: aiosqlite.Connection, provider: ModelProvider, secrets: list[str], runner: SandboxRunner | None, material_loader: Callable | None = None) -> None:
        self.connection = connection
        self.provider = provider
        self.material_loader = material_loader
        self.secrets = tuple(secrets)
        self.runner = runner or SandboxRunner()
        try:
            self.max_repairs = max(0, min(int(os.environ.get("AGENT_FACTORY_MAX_REPAIRS", "3")), 10))
        except ValueError:
            self.max_repairs = 3
        self._locks: dict[str, asyncio.Lock] = {}
        saver = AsyncSqliteSaver(connection)
        builder = StateGraph(FactoryState)
        builder.add_node("analyze", self._analyze)
        builder.add_node("clarify", self._clarify)
        builder.add_node("design", self._design)
        builder.add_node("ready", self._ready)
        builder.add_node("generate", self._generate)
        builder.add_node("validate", self._validate)
        builder.add_node("repair", self._repair)
        builder.add_node("deliver", self._deliver)
        builder.add_edge(START, "analyze")
        builder.add_conditional_edges("analyze", self._route_after_analysis, {
            "clarify": "clarify", "design": "design", "end": END,
        })
        builder.add_edge("clarify", "analyze")
        builder.add_conditional_edges("design", lambda state: "end" if state.get("phase") == "error" else "ready",
                                      {"end": END, "ready": "ready"})
        builder.add_conditional_edges("ready", lambda state: "revise" if state.get("phase") == "analyzing" else "generate",
                                      {"revise": "analyze", "generate": "generate"})
        builder.add_conditional_edges("generate", lambda state: "end" if state.get("phase") == "error" else "validate",
                                      {"end": END, "validate": "validate"})
        builder.add_conditional_edges("validate", self._route_after_validation, {"repair": "repair", "deliver": "deliver"})
        builder.add_conditional_edges("repair", lambda state: "deliver" if state.get("phase") == "repair_error" else "validate",
                                      {"deliver": "deliver", "validate": "validate"})
        builder.add_edge("deliver", END)
        self.graph = builder.compile(checkpointer=saver)

    @classmethod
    async def open(cls, path: Path, provider: ModelProvider, *, secrets: list[str] | None = None,
                   runner: SandboxRunner | None = None, material_loader: Callable | None = None) -> FactoryRuntime:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(path)
        await connection.execute("PRAGMA secure_delete=ON")
        return cls(connection, provider, secrets or [], runner, material_loader)

    async def close(self) -> None:
        await self.connection.close()

    def _config(self, project_id: str) -> dict:
        if not project_id or len(project_id) > 128:
            raise ValueError("项目标识无效")
        return {"configurable": {"thread_id": project_id}}

    def _event(self, state: FactoryState, kind: str, message: str) -> list[dict[str, str]]:
        return [*state.get("events", []), {"kind": kind, "message": redact(message, self.secrets)}]

    async def _analyze(self, state: FactoryState) -> dict[str, Any]:
        try:
            async with asyncio.timeout(ANALYSIS_TOTAL_TIMEOUT):
                messages = [Message.model_validate(message) for message in state["messages"]]
                material_version, sources, incomplete = (self.material_loader(state["project_id"]) if self.material_loader
                                                         else (0, [], []))
                cached = state.get("material_analysis") if state.get("material_version") == material_version else None
                analysis = MaterialAnalysis.model_validate(cached) if cached else await analyze_sources(
                    self.provider, sources, incomplete=incomplete)
                if (sources or incomplete) and hasattr(self.provider, "analyze_with_sources"):
                    assessment = await self.provider.analyze_with_sources(messages, analysis.claims)
                else:
                    assessment = await self.provider.analyze(messages)
                assessment = apply_source_evidence(assessment, analysis, user_messages=messages, strict_user=bool(sources or incomplete))
        except TimeoutError:
            return {"phase": "error", "error": "需求分析超时，请缩小资料范围后重试。", "spec": None,
                    "events": self._event(state, "error", "需求分析超时。")}
        except ModelError as exc:
            return {"phase": "error", "error": redact(str(exc), self.secrets), "spec": None,
                    "events": self._event(state, "error", str(exc))}
        assessment = RequirementAssessment.model_validate(redact(assessment.model_dump(), self.secrets))
        progress = compute_progress(assessment.items)
        question = assessment.question
        if progress is None:
            question = question or "请补充产品目标、输入和期望输出。"
        elif progress.pending:
            question = question or f"请补充「{progress.pending[0].label}」的要求。"
        else:
            question = None
        updates: dict[str, Any] = {
            "assessment": assessment.model_dump(), "question": question, "error": None,
            "material_version": material_version, "material_analysis": analysis.model_dump(),
            "phase": "waiting" if question else "designing", "spec": None,
            "events": self._event(state, "analysis", "需求已分析，等待补充。" if question else "关键需求已明确。"),
        }
        if question:
            updates["messages"] = [*state["messages"], {"role": "assistant", "content": question}]
        return updates

    @staticmethod
    def _route_after_analysis(state: FactoryState) -> str:
        if state.get("phase") == "error":
            return "end"
        return "clarify" if state.get("question") else "design"

    def _clarify(self, state: FactoryState) -> dict[str, Any]:
        answer = interrupt({"question": state["question"]})
        return {"messages": [*state["messages"], {"role": "user", "content": redact(str(answer), self.secrets)}],
                "question": None, "phase": "analyzing"}

    async def _design(self, state: FactoryState) -> dict[str, Any]:
        try:
            assessment = RequirementAssessment.model_validate(state["assessment"])
            deadline = asyncio.get_running_loop().time() + DESIGN_TOTAL_TIMEOUT
            for attempt in range(3):
                remaining = max(0.001, deadline - asyncio.get_running_loop().time())
                spec = await asyncio.wait_for(self.provider.design(assessment), timeout=remaining)
                try:
                    if spec.kind == "factory":
                        spec = self._factory_spec(spec)
                    else:
                        validate_workflow(spec)
                        documented = [{"role": "user", "content": item.value or ""} for item in assessment.items
                                      if item.status == "confirmed" and item.source == "document" and item.evidence]
                        validate_requested_capabilities(spec, [*state["messages"], *documented])
                    break
                except ValueError as exc:
                    if attempt == 2:
                        return {"phase": "error", "error": redact(f"工作流设计仍有问题：{exc}", self.secrets), "spec": None,
                                "events": self._event(state, "error", "工作流设计校验未通过。")}
                    assessment = assessment.model_copy(update={"summary": assessment.summary + "\n请修正上次设计的问题：" + str(exc)})
        except TimeoutError:
            return {"phase": "error", "error": "工作流设计超时，请稍后重试。", "spec": None,
                    "events": self._event(state, "error", "工作流设计超时。")}
        except ModelError as exc:
            return {"phase": "error", "error": redact(str(exc), self.secrets), "spec": None,
                    "events": self._event(state, "error", str(exc))}
        return {"phase": "designed", "spec": redact(spec.model_dump(), self.secrets), "error": None,
                "events": self._event(state, "design", "工作流设计已生成。")}

    def _factory_spec(self, spec: ProjectSpec) -> ProjectSpec:
        descriptions = {
            "__start__": ("开始", "input", "接收产品需求。", None, None),
            "analyze": ("分析需求", "llm", "识别关键需求和完整度。", "requirements.md", None),
            "clarify": ("需求追问", "human", "暂停并等待用户补充。", None, None),
            "design": ("结构化设计", "llm", "设计并校验工作流。", "design.md", None),
            "ready": ("准备生成", "human", "等待生成请求或需求修改。", None, None),
            "generate": ("生成项目", "tool", "生成可修改的项目文件。", None, "project_generator"),
            "validate": ("验证项目", "tool", "执行静态和隔离验证。", None, "sandbox_runner"),
            "repair": ("自动修复", "llm", "分析失败并有限次数地修复。", "repair.md", None),
            "deliver": ("整理交付", "tool", "保存报告和项目文件。", None, "report_writer"),
            "__end__": ("结束", "output", "结束当前流程。", None, None),
        }
        interfaces = {
            "__start__": (["产品需求"], ["初始对话"]),
            "analyze": (["对话历史"], ["需求清单", "待补充问题"]),
            "clarify": (["待补充问题", "用户回答"], ["更新后的对话"]),
            "design": (["已确认的需求清单"], ["结构化工作流设计"]),
            "ready": (["工作流设计", "用户决定"], ["生成请求或补充需求"]),
            "generate": (["工作流设计", "目标目录"], ["项目文件"]),
            "validate": (["项目文件"], ["分阶段验证报告"]),
            "repair": (["失败报告", "项目文件"], ["修复后的文件", "修复记录"]),
            "deliver": (["项目文件", "验证报告", "修复记录"], ["可下载项目", "最终报告"]),
            "__end__": (["最终状态"], ["流程结束"]),
        }
        conditions = {
            ("analyze", "__end__"): "分析失败",
            ("analyze", "clarify"): "关键需求待补充",
            ("analyze", "design"): "关键需求已明确",
            ("design", "__end__"): "设计校验失败",
            ("design", "ready"): "设计校验通过",
            ("ready", "analyze"): "用户修改需求",
            ("ready", "generate"): "用户请求生成",
            ("generate", "__end__"): "项目生成失败",
            ("generate", "validate"): "项目生成完成",
            ("validate", "repair"): "验证失败且未达到修复上限",
            ("validate", "deliver"): "验证通过、阻塞或达到修复上限",
            ("repair", "deliver"): "自动修复无法继续",
            ("repair", "validate"): "修复完成，重新验证",
        }
        graph = self.graph.get_graph()
        nodes = []
        for node_id in graph.nodes:
            label, kind, responsibility, prompt_file, tool = descriptions[node_id]
            prompt = read_prompt(prompt_file) if prompt_file else ""
            inputs, outputs = interfaces[node_id]
            nodes.append(GraphNode(id=node_id, label=label, kind=kind, responsibility=responsibility,
                                   prompt=prompt, tool=tool, inputs=inputs, outputs=outputs))
        edges = [GraphEdge(source=edge.source, target=edge.target, condition=edge.data,
                           description=conditions.get((edge.source, edge.target), "")) for edge in graph.edges]
        return spec.model_copy(update={"nodes": nodes, "edges": edges,
                                       "state_fields": ["messages", "assessment", "spec", "validation", "repairs"]})

    def _ready(self, state: FactoryState) -> dict[str, Any]:
        decision = interrupt({"kind": "design_ready", "message": "工作流设计已生成。"})
        if isinstance(decision, dict) and decision.get("action") == "generate":
            return {"phase": "generating", "output_path": str(decision["destination"]),
                    "validation": None, "repairs": [], "repair_count": 0}
        message = decision.get("message", "") if isinstance(decision, dict) else str(decision)
        return {"phase": "analyzing", "messages": [*state["messages"], {"role": "user", "content": redact(message, self.secrets)}],
                "spec": None, "validation": None, "output_path": None}

    async def _generate(self, state: FactoryState) -> dict[str, Any]:
        try:
            spec = ProjectSpec.model_validate(state["spec"])
            if spec.kind == "factory":
                spec = self._factory_spec(spec)
            await asyncio.to_thread(materialize_project, spec, Path(state["output_path"]),
                                    assessment=RequirementAssessment.model_validate(state["assessment"]),
                                    material_version=state.get("material_version", 0))
            return {"phase": "validating", "spec": spec.model_dump(),
                    "events": self._event(state, "generation", "项目文件已生成，开始验证。")}
        except (OSError, ValueError) as exc:
            return {"phase": "error", "error": redact(str(exc), self.secrets),
                    "events": self._event(state, "error", "项目生成失败。")}

    async def _validate(self, state: FactoryState) -> dict[str, Any]:
        spec = ProjectSpec.model_validate(state["spec"])
        needs_model = spec.kind == "factory" or any(node.kind == "llm" for node in spec.nodes)
        needs_model = needs_model or any(
            edge.condition and edge.condition not in {"always", "otherwise"}
            and not edge.condition.startswith(("length_gt:", "contains:")) for edge in spec.edges
        )
        needs_tools = any(node.tool in {"http_request", "business_write"} for node in spec.nodes)
        policy = ValidationPolicy(timeout_seconds=300 if spec.kind == "factory" else 180,
                                  require_live_model=bool(needs_model), require_live_tools=needs_tools)
        report = await asyncio.to_thread(self.runner.validate, Path(state["output_path"]), policy)
        repairs = list(state.get("repairs", []))
        if repairs and repairs[-1].get("result") == "pending":
            repairs[-1] = {**repairs[-1], "result": report.overall}
        return {"phase": "validating", "validation": report.model_dump(), "repairs": repairs,
                "events": self._event(state, "validation", f"验证结果：{report.overall}。")}

    def _route_after_validation(self, state: FactoryState) -> str:
        return "repair" if state["validation"]["overall"] == "failed" and state.get("repair_count", 0) < self.max_repairs else "deliver"

    async def _repair(self, state: FactoryState) -> dict[str, Any]:
        report = ValidationReport.model_validate(state["validation"])
        failure = {"static": report.static.model_dump(), "graph": report.graph.model_dump(),
                   "sandbox": report.sandbox.model_dump()}
        number = state.get("repair_count", 0) + 1
        try:
            patch = await self.provider.repair(_context(Path(state["output_path"])), failure)
            files = _apply(Path(state["output_path"]), patch)
            entry = {"round": number, "summary": redact(patch.summary, self.secrets), "files": files,
                     "result": "pending", "previous_error": redact(str(failure), self.secrets)}
            return {"phase": "validating", "repair_count": number, "repairs": [*state.get("repairs", []), entry],
                    "events": self._event(state, "repair", f"已执行第 {number} 轮修复。")}
        except Exception as exc:
            entry = {"round": number, "summary": redact(str(exc), self.secrets), "files": [], "result": "failed"}
            return {"phase": "repair_error", "repair_count": number, "repairs": [*state.get("repairs", []), entry],
                    "events": self._event(state, "error", "自动修复未完成。")}

    def _deliver(self, state: FactoryState) -> dict[str, Any]:
        report = ValidationReport.model_validate(state["validation"])
        report.repairs = state.get("repairs", [])
        save_report(Path(state["output_path"]), report)
        return {"phase": report.overall, "validation": report.model_dump(),
                "events": self._event(state, "delivery", f"项目已生成，验证状态：{report.overall}。")}

    def _view(self, values: dict[str, Any]) -> SessionView:
        assessment = RequirementAssessment.model_validate(values["assessment"]) if values.get("assessment") else None
        return SessionView(
            project_id=values["project_id"], phase=values.get("phase", "analyzing"),
            messages=[Message.model_validate(message) for message in values.get("messages", [])],
            assessment=assessment, progress=compute_progress(assessment.items) if assessment else None,
            question=values.get("question"), spec=values.get("spec"), error=values.get("error"),
            events=values.get("events", []), validation=values.get("validation"), output_path=values.get("output_path"),
            material_version=values.get("material_version", 0), material_analysis=values.get("material_analysis"),
        )

    async def start(self, project_id: str, request: str) -> SessionView:
        config = self._config(project_id)
        if not request.strip():
            _, sources, incomplete = self.material_loader(project_id) if self.material_loader else (0, [], [])
            if not sources and not incomplete:
                raise ValueError("请输入产品需求或上传资料")
        async with self._locks.setdefault(project_id, asyncio.Lock()):
            snapshot = await self.graph.aget_state(config)
            if snapshot.values:
                raise ValueError("项目已存在")
            initial = {"project_id": project_id, "messages": ([{"role": "user", "content": redact(request, self.secrets)}] if request.strip() else []),
                       "phase": "analyzing", "assessment": None, "question": None, "spec": None,
                       "error": None, "events": []}
            await self.graph.ainvoke(initial, config)
            return await self.get(project_id)

    async def get(self, project_id: str) -> SessionView:
        snapshot = await self.graph.aget_state(self._config(project_id))
        if not snapshot.values:
            raise KeyError(project_id)
        return self._view(snapshot.values)

    async def reply(self, project_id: str, message: str) -> SessionView:
        async with self._locks.setdefault(project_id, asyncio.Lock()):
            return await self._reply_locked(project_id, message)

    async def _reply_locked(self, project_id: str, message: str) -> SessionView:
        if not message.strip():
            raise ValueError("请输入回答")
        config = self._config(project_id)
        snapshot = await self.graph.aget_state(config)
        if not snapshot.values:
            raise KeyError(project_id)
        safe_message = redact(message, self.secrets)
        if snapshot.next and snapshot.values.get("phase") == "waiting":
            await self.graph.ainvoke(Command(resume=safe_message), config)
        elif snapshot.next and snapshot.values.get("phase") == "designed":
            await self.graph.ainvoke(Command(resume={"action": "revise", "message": safe_message}), config)
        else:
            messages = [*snapshot.values.get("messages", []), {"role": "user", "content": safe_message}]
            await self.graph.ainvoke({"messages": messages, "phase": "analyzing", "question": None,
                                      "error": None, "spec": None}, config)
        return await self.get(project_id)

    async def refresh_materials(self, project_id: str) -> SessionView:
        async with self._locks.setdefault(project_id, asyncio.Lock()):
            return await self._refresh_materials_locked(project_id)

    async def _refresh_materials_locked(self, project_id: str) -> SessionView:
        config = self._config(project_id)
        snapshot = await self.graph.aget_state(config)
        if not snapshot.values:
            raise KeyError(project_id)
        await self.graph.aupdate_state(config, {"phase": "analyzing", "assessment": None, "question": None,
                                               "spec": None, "validation": None, "output_path": None,
                                               "error": None, "material_analysis": None}, as_node="clarify")
        await self.graph.ainvoke(None, config)
        return await self.get(project_id)

    async def generate(self, project_id: str, destination: Path) -> SessionView:
        config = self._config(project_id)
        async with self._locks.setdefault(project_id, asyncio.Lock()):
            snapshot = await self.graph.aget_state(config)
            if not snapshot.values:
                raise KeyError(project_id)
            if not snapshot.values.get("spec"):
                raise ValueError("请先完成工作流设计。")
            if not snapshot.next:
                await self.graph.aupdate_state(config, {"phase": "designed"}, as_node="design")
                await self.graph.ainvoke(None, config)
            await self.graph.ainvoke(Command(resume={"action": "generate", "destination": str(destination)}), config)
            return await self.get(project_id)
