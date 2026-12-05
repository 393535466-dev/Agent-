"""Local HTTP interface for the Agent Factory workspace."""

from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from agent_factory.generation import GeneratedProject, design_mermaid, export_project
from agent_factory.graph import FactoryRuntime
from agent_factory.model_provider import DeepSeekProvider, ModelProvider
from agent_factory.models import ProjectSpec
from agent_factory.runner import SandboxRunner
from agent_factory.container_runtime import local_runtime
from agent_factory.gateway import GatewayRuntime, gateway_available
from agent_factory.storage import redact

ROOT = Path(__file__).resolve().parents[2]
ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")


class StartRequest(BaseModel):
    request: str = Field(min_length=1, max_length=30_000)


class MessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=30_000)


def create_app(data_dir: Path, provider: ModelProvider, runner: SandboxRunner | None = None) -> FastAPI:
    data_dir = data_dir.resolve()
    runner = runner or SandboxRunner(GatewayRuntime() if gateway_available() else None)
    known_key = getattr(provider, "_api_key", "")
    secrets = [known_key] if known_key else []

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        data_dir.mkdir(parents=True, exist_ok=True)
        app.state.runtime = await FactoryRuntime.open(data_dir / "sessions.sqlite", provider, secrets=secrets, runner=runner)
        app.state.jobs = {}
        yield
        pending = [task for task in app.state.jobs.values() if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await app.state.runtime.close()

    app = FastAPI(title="Agent 工厂", lifespan=lifespan)

    @app.middleware("http")
    async def local_origin_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin:
            parsed = urlparse(origin)
            if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
                return JSONResponse(status_code=403, content={"detail": "仅允许本机网页访问。"})
        return await call_next(request)

    def metadata_file(project_id: str) -> Path:
        if not ID_PATTERN.fullmatch(project_id):
            raise HTTPException(status_code=404, detail="项目不存在。")
        return data_dir / "tasks" / project_id / "meta.json"

    def load_metadata(project_id: str) -> dict:
        path = metadata_file(project_id)
        if not path.is_file():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"phase": "error", "error": "无法读取任务状态。"}

    def save_metadata(project_id: str, metadata: dict) -> None:
        path = metadata_file(project_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(redact(metadata, tuple(secrets)), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    async def project_view(project_id: str) -> dict:
        try:
            session = await app.state.runtime.get(project_id)
            view = session.model_dump()
        except (KeyError, ValueError):
            raise HTTPException(status_code=404, detail="项目不存在。") from None
        metadata = load_metadata(project_id)
        phase = metadata.get("phase")
        if phase == "generating" and project_id not in app.state.jobs:
            phase = "interrupted"
            metadata["error"] = "服务重启，生成任务已中断，可重新生成。"
        if phase:
            view["phase"] = phase
        view["artifact_available"] = bool(metadata.get("path"))
        view["validation"] = metadata.get("validation") or session.validation
        stage = metadata.get("stage")
        if phase == "generating" and session.phase == "validating":
            stage = "正在隔离验证项目"
            if session.events and session.events[-1].kind == "repair":
                stage = session.events[-1].message + "正在重新验证。"
        view["generation_stage"] = stage
        view["generation_error"] = metadata.get("error")
        view["design_mermaid"] = design_mermaid(session.spec) if session.spec else None
        view["actual_mermaid"] = metadata.get("actual_mermaid")
        view["actual_spec"] = metadata.get("actual_spec")
        view["usage"] = getattr(provider, "last_usage", {})
        return view

    @app.get("/api/health")
    async def health():
        return {"model_configured": bool(getattr(provider, "_api_key", True)) or gateway_available(),
                "sandbox_available": runner.runtime.available(), "model": getattr(provider, "model", "deepseek-flash"),
                "service": "DeepSeek"}

    @app.post("/api/projects")
    async def create_project(body: StartRequest):
        project_id = uuid4().hex
        try:
            await app.state.runtime.start(project_id, body.request)
            return await project_view(project_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact(str(exc), tuple(secrets))) from None

    @app.get("/api/projects/{project_id}")
    async def get_project(project_id: str):
        return await project_view(project_id)

    @app.post("/api/projects/{project_id}/messages")
    async def reply(project_id: str, body: MessageRequest):
        if project_id in app.state.jobs and not app.state.jobs[project_id].done():
            raise HTTPException(status_code=409, detail="项目正在生成，请稍后再修改需求。")
        try:
            await app.state.runtime.reply(project_id, body.message)
            save_metadata(project_id, {})
            return await project_view(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="项目不存在。") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact(str(exc), tuple(secrets))) from None

    async def generate_job(project_id: str, spec) -> None:
        destination = data_dir / "outputs" / project_id / uuid4().hex
        metadata = {"phase": "generating", "stage": "正在生成项目", "path": None}
        save_metadata(project_id, metadata)
        try:
            result = await app.state.runtime.generate(project_id, destination)
            if destination.is_dir():
                metadata["path"] = str(destination.relative_to(data_dir))
            if result.validation:
                metadata.update(phase=result.phase, stage="验证结束", validation=result.validation)
                if result.validation.get("graph", {}).get("status") == "passed":
                    metadata["actual_mermaid"] = (destination / "docs" / "workflow.mmd").read_text(encoding="utf-8")
                    actual = ProjectSpec.model_validate_json((destination / "backend" / "design.json").read_text(encoding="utf-8"))
                    for node in actual.nodes:
                        prompt = destination / "backend" / "prompts" / f"{node.id}.md"
                        if prompt.is_file() and not prompt.is_symlink() and prompt.stat().st_size <= 200_000:
                            node.prompt = prompt.read_text(encoding="utf-8")
                    metadata["actual_spec"] = actual.model_dump()
            else:
                metadata.update(phase="failed", stage="生成失败", error=result.error or "项目未能生成。")
            save_metadata(project_id, metadata)
        except asyncio.CancelledError:
            metadata.update(phase="interrupted", error="服务停止，生成任务已中断。")
            save_metadata(project_id, metadata)
            raise
        except Exception as exc:
            metadata.update(phase="failed", stage="生成或验证失败", error=redact(str(exc), tuple(secrets)))
            save_metadata(project_id, metadata)
        finally:
            app.state.jobs.pop(project_id, None)

    @app.post("/api/projects/{project_id}/generate", status_code=202)
    async def generate(project_id: str):
        if project_id in app.state.jobs and not app.state.jobs[project_id].done():
            raise HTTPException(status_code=409, detail="该项目正在生成。")
        try:
            view = await app.state.runtime.get(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="项目不存在。") from None
        if view.spec is None:
            raise HTTPException(status_code=409, detail="请先补齐需求并生成工作流设计。")
        save_metadata(project_id, {"phase": "generating", "stage": "准备生成", "path": None})
        app.state.jobs[project_id] = asyncio.create_task(generate_job(project_id, view.spec))
        return {"project_id": project_id, "phase": "generating"}

    @app.get("/api/projects/{project_id}/artifact")
    async def artifact(project_id: str):
        metadata = load_metadata(project_id)
        if not metadata.get("path"):
            raise HTTPException(status_code=404, detail="项目还未生成。")
        project = (data_dir / metadata["path"]).resolve()
        if not project.is_relative_to(data_dir / "outputs") or not project.is_dir():
            raise HTTPException(status_code=404, detail="项目文件不可用。")
        try:
            content = await asyncio.to_thread(export_project, GeneratedProject(project, ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact(str(exc), tuple(secrets))) from None
        return Response(content, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="agent-project.zip"'})

    @app.get("/")
    async def index():
        path = ROOT / "frontend" / "dist" / "index.html"
        if not path.is_file():
            return JSONResponse(status_code=503, content={"detail": "网页尚未构建，请按 README 安装并构建前端。"})
        return FileResponse(path)

    @app.get("/assets/{asset_path:path}")
    async def asset(asset_path: str):
        base = (ROOT / "frontend" / "dist" / "assets").resolve()
        path = (base / asset_path).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            raise HTTPException(status_code=404, detail="文件不存在。")
        return FileResponse(path)

    return app


default_provider = DeepSeekProvider(os.environ.get("DEEPSEEK_API_KEY", ""),
                                    os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                                    os.environ.get("DEEPSEEK_MODEL", "deepseek-flash"))
default_runtime = GatewayRuntime() if gateway_available() else local_runtime(ROOT, default_provider)
app = create_app(Path(os.environ.get("AGENT_FACTORY_DATA", str(ROOT / ".agent-factory"))),
                 default_provider, SandboxRunner(default_runtime))
