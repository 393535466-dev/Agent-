"""Local HTTP interface for the Agent Factory workspace."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import re
import shutil
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from agent_factory.generation import GeneratedProject, design_mermaid, export_project
from agent_factory.graph import FactoryRuntime
from agent_factory.model_provider import DeepSeekProvider, ModelProvider
from agent_factory.material_store import ALLOWED, MaterialStore
from agent_factory.material_parsing import MaterialParseError, ParseResult, SourceSegment, _segment, parse_material
from agent_factory.online_materials import DeepSeekMaterialClient, OnlineMaterialError
from agent_factory.models import ProjectSpec
from agent_factory.runner import CheckResult, SandboxRunner, ValidationReport, save_report
from agent_factory.container_runtime import local_runtime
from agent_factory.gateway import GatewayRuntime, gateway_available
from agent_factory.storage import redact

ROOT = Path(__file__).resolve().parents[2]
ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")


@contextmanager
def exclusive_data_lock(directory: Path):
    handle = os.open(directory / ".server.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("该工作空间的服务已运行，请先关闭它。") from None
        yield
    finally:
        os.close(handle)


class StartRequest(BaseModel):
    request: str = Field(default="", max_length=30_000)
    project_id: str | None = None


class AcceptanceRequest(BaseModel):
    confirm_reviewed: bool = False


class CoverageRequest(BaseModel):
    acknowledge: bool


class InclusionRequest(BaseModel):
    included: bool


class OnlineRequest(BaseModel):
    mode: str
    confirm_upload: bool = False


class MessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=30_000)


def create_app(data_dir: Path, provider: ModelProvider, runner: SandboxRunner | None = None, *, online_client=None) -> FastAPI:
    data_dir = data_dir.resolve()
    runner = runner or SandboxRunner(GatewayRuntime() if gateway_available() else None)
    known_key = getattr(provider, "_api_key", "")
    secrets = [known_key] if known_key else []

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        data_dir.mkdir(parents=True, exist_ok=True)
        with exclusive_data_lock(data_dir):
            app.state.materials = MaterialStore(data_dir / "materials")
            app.state.materials.recover_interrupted()

            def load_materials(project_id: str):
                try:
                    version = app.state.materials.version(project_id)
                    materials = app.state.materials.list(project_id)
                except (KeyError, ValueError):
                    return 0, [], []
                sources, incomplete = [], []
                for material in materials:
                    if not material.included:
                        continue
                    if not material.acknowledged_missing and material.online_status in {"processing", "failed", "interrupted"}:
                        incomplete.append(material.filename + " · " + (material.online_message or "在线识别尚未完成"))
                    raw = app.state.materials.parse_result(project_id, material.id)
                    if not raw:
                        if not material.acknowledged_missing:
                            incomplete.append(material.filename + " · 尚未解析")
                        continue
                    result = ParseResult.model_validate(raw)
                    for segment in result.segments:
                        segment.id = hashlib.sha256((material.id + ":" + segment.id).encode()).hexdigest()[:32]
                        segment.material_id = material.id
                        segment.filename = material.filename
                        sources.append(segment)
                    if result.status != "ready" and not material.acknowledged_missing:
                        locations = result.missing_locations or [result.message or "解析未完成"]
                        incomplete.extend(material.filename + " · " + location for location in locations)
                return version, sources, incomplete

            app.state.runtime = await FactoryRuntime.open(data_dir / "sessions.sqlite", provider, secrets=secrets,
                                                           runner=runner, material_loader=load_materials)
            app.state.jobs = {}
            app.state.material_jobs = {}
            try:
                yield
            finally:
                pending = [task for task in [*app.state.jobs.values(), *app.state.material_jobs.values()] if not task.done()]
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
        try:
            material_version = app.state.materials.version(project_id)
            materials = app.state.materials.list(project_id)
        except (KeyError, ValueError):
            material_version, materials = 0, []
        stale = session.material_version != material_version
        if stale:
            view.update(phase="waiting", spec=None, assessment=None, progress=None, validation=None,
                        question="资料已变化，请重新分析。")
            metadata = {}
        view["materials"] = [item.model_dump() for item in materials]
        view["online_processing"] = project_id in app.state.material_jobs and not app.state.material_jobs[project_id].done()
        view["material_version"] = material_version
        phase = metadata.get("phase")
        if phase == "generating" and project_id not in app.state.jobs:
            phase = "interrupted"
            metadata["error"] = "服务重启，生成任务已中断，可重新生成。"
        if phase:
            view["phase"] = phase
        view["artifact_available"] = bool(metadata.get("path"))
        view["validation"] = None if stale else (metadata.get("validation") or session.validation)
        stage = metadata.get("stage")
        if phase == "generating" and session.phase == "validating":
            stage = "正在隔离验证项目"
            if session.events and session.events[-1].kind == "repair":
                stage = session.events[-1].message + "正在重新验证。"
        view["generation_stage"] = stage
        view["generation_error"] = metadata.get("error")
        view["design_mermaid"] = design_mermaid(session.spec) if session.spec and not stale else None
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
        if body.project_id:
            try:
                app.state.materials.list(body.project_id)
            except (KeyError, ValueError):
                raise HTTPException(status_code=404, detail="资料草稿不存在。") from None
            project_id = body.project_id
        else:
            project_id = app.state.materials.create_draft()
        reject_busy(project_id)
        try:
            await app.state.runtime.start(project_id, body.request)
            return await project_view(project_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact(str(exc), tuple(secrets))) from None

    @app.post("/api/materials/drafts")
    async def material_draft():
        return {"project_id": app.state.materials.create_draft()}

    @app.get("/api/materials/{project_id}")
    async def list_materials(project_id: str):
        try:
            return {"project_id": project_id, "version": app.state.materials.version(project_id),
                    "processing": project_id in app.state.material_jobs and not app.state.material_jobs[project_id].done(),
                    "materials": [item.model_dump() for item in app.state.materials.list(project_id)]}
        except (KeyError, ValueError):
            raise HTTPException(status_code=404, detail="资料任务不存在。") from None

    async def prepare_material_project(project_id: str):
        try:
            app.state.materials.list(project_id)
        except KeyError:
            try:
                await app.state.runtime.get(project_id)
                app.state.materials.ensure_project(project_id)
            except (KeyError, ValueError):
                raise HTTPException(status_code=404, detail="资料任务不存在。") from None
        except ValueError:
            raise HTTPException(status_code=404, detail="资料任务不存在。") from None

    def reject_busy(project_id: str):
        if project_id in app.state.jobs and not app.state.jobs[project_id].done():
            raise HTTPException(status_code=409, detail="项目正在生成，请稍后再修改资料。")
        if project_id in app.state.material_jobs and not app.state.material_jobs[project_id].done():
            raise HTTPException(status_code=409, detail="资料正在进行在线识别，请稍后再操作。")

    async def changed_materials(project_id: str):
        save_metadata(project_id, {})
        try:
            await app.state.runtime._refresh_materials_locked(project_id)
        except KeyError:
            return None
        return await project_view(project_id)

    async def upload_materials(project_id: str, files: list[UploadFile]):
        await prepare_material_project(project_id)
        reject_busy(project_id)
        if not files or len(files) > app.state.materials.max_files:
            raise HTTPException(status_code=400, detail="资料数量超过限制。")
        incoming = []
        total = 0
        for file in files:
            filename = file.filename or ""
            if Path(filename.replace("\\", "/").rsplit("/", 1)[-1]).suffix.lower() not in ALLOWED:
                raise HTTPException(status_code=400, detail="不支持该文件类型。")
            chunks, size = [], 0
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                total += len(chunk)
                if size > app.state.materials.max_file_bytes or total > app.state.materials.max_total_bytes:
                    raise HTTPException(status_code=413, detail="文件或任务资料超过大小限制。")
                chunks.append(chunk)
            incoming.append((filename, b"".join(chunks)))
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            existing = app.state.materials.list(project_id)
            if len(existing) + len(incoming) > app.state.materials.max_files or sum(item.size for item in existing) + total > app.state.materials.max_total_bytes:
                raise HTTPException(status_code=400, detail="任务资料数量或总大小超过限制。")
            try:
                async with asyncio.timeout(180):
                    parsed = [(name, content, (await asyncio.to_thread(parse_material, name, content)).model_dump())
                              for name, content in incoming]
                version = app.state.materials.add_batch(project_id, parsed)
                project = await changed_materials(project_id)
            except TimeoutError:
                raise HTTPException(status_code=408, detail="资料本地解析超时，请缩小范围后重试。") from None
            except (ValueError, MaterialParseError) as exc:
                raise HTTPException(status_code=400, detail=redact(str(exc), tuple(secrets))) from None
        return {"project_id": project_id, "version": version,
                "materials": [entry.model_dump() for entry in app.state.materials.list(project_id)], "project": project}

    @app.post("/api/materials/{project_id}/files")
    async def upload_material(project_id: str, file: UploadFile = File(...)):
        return await upload_materials(project_id, [file])

    @app.post("/api/materials/{project_id}/files/batch")
    async def upload_material_batch(project_id: str, files: list[UploadFile] = File(...)):
        return await upload_materials(project_id, files)

    @app.delete("/api/materials/{project_id}/files/{material_id}")
    async def delete_material(project_id: str, material_id: str):
        await prepare_material_project(project_id)
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                version = app.state.materials.remove(project_id, material_id)
                project = await changed_materials(project_id)
            except (KeyError, ValueError):
                raise HTTPException(status_code=404, detail="资料不存在。") from None
        return {"project_id": project_id, "version": version,
                "materials": [entry.model_dump() for entry in app.state.materials.list(project_id)], "project": project}

    async def run_online_material(project_id: str, material_id: str, filename: str, mode: str, version: int):
        previous = app.state.materials.parse_result(project_id, material_id) or ParseResult(status="failed", message="原文件未解析。").model_dump()
        result = ParseResult.model_validate(previous)
        status, message = "completed", "在线识别已完成。"
        try:
            content = app.state.materials.read(project_id, material_id)
            client = online_client or DeepSeekMaterialClient(getattr(provider, "_api_key", ""),
                         getattr(provider, "base_url", "https://api.deepseek.com"),
                         transport=getattr(provider, "transport", None), model=getattr(provider, "model", "deepseek-flash"))
            if mode == "ocr":
                recognized = await client.ocr(filename, content)
                # OCR can find image text even on pages with extractable local text.
                missing = list(result.missing_locations)
                if not result.segments and not missing:
                    result = recognized
                else:
                    for location in list(missing):
                        page = next((part for part in recognized.segments if part.locator.startswith(location + "（")), None)
                        if page and location not in recognized.missing_locations:
                            missing.remove(location)
                    result.segments = [part for part in result.segments if part.kind != "ocr"] + recognized.segments
                    result.missing_locations = list(dict.fromkeys([*missing, *recognized.missing_locations]))
                    result.status = "partial" if result.missing_locations or recognized.status != "ready" else "ready"
                    result.message = "识别文字需对照原文确认。" if result.status == "ready" else "部分页面仍未完整识别。"
                if result.status != "ready":
                    status, message = "failed", "部分页面未完整识别，可重试或跳过。"
                else:
                    message = "在线 OCR 已完成；识别文字需对照原文确认。"
            else:
                visual = await client.interpret_visual(filename, content)
                if visual.error or not visual.text:
                    warning = " 远端文件删除未确认；如上传成功，已设置一小时过期。" if not visual.deletion_confirmed else ""
                    raise OnlineMaterialError((visual.error or "图文识别没有可用结果。") + warning)
                result.segments = [part for part in result.segments if part.kind != "visual_inference"]
                result.segments.append(_segment(filename, "文件整体（图像推断）", visual.text, "visual_inference"))
                if visual.truncated:
                    status, message = "failed", "图文推断可能被截断，请重试或跳过。"
                else:
                    message = "图像内容是模型推断，需要用户确认。"
                if not visual.deletion_confirmed:
                    message += " 远端文件删除未确认，已设置一小时过期。"
        except asyncio.CancelledError:
            raise
        except (OnlineMaterialError, ValueError, KeyError) as exc:
            status, message = "failed", redact(str(exc), tuple(secrets))
        except Exception:
            status, message = "failed", "在线识别失败，请检查网络后重试。"
        try:
            async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
                app.state.materials.finish_online(project_id, material_id, version, result.model_dump(), status, message)
                await changed_materials(project_id)
        finally:
            app.state.material_jobs.pop(project_id, None)

    @app.post("/api/materials/{project_id}/files/{material_id}/online", status_code=202)
    async def online_material(project_id: str, material_id: str, body: OnlineRequest):
        if not body.confirm_upload:
            raise HTTPException(status_code=400, detail="请明确确认将原文件发送到 DeepSeek。")
        if body.mode not in {"ocr", "visual"}:
            raise HTTPException(status_code=400, detail="识别方式无效。")
        await prepare_material_project(project_id)
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                material = next(item for item in app.state.materials.list(project_id) if item.id == material_id)
            except StopIteration:
                raise HTTPException(status_code=404, detail="资料不存在。") from None
            if Path(material.filename).suffix.lower() not in {".pdf", ".doc", ".docx"}:
                raise HTTPException(status_code=400, detail="在线识别仅支持 PDF 和 Word 文档。")
            if online_client is None and not getattr(provider, "_api_key", ""):
                raise HTTPException(status_code=400, detail="尚未配置 DeepSeek API Key。")
            version = app.state.materials.begin_online(project_id, material_id, body.mode)
            save_metadata(project_id, {})
            app.state.material_jobs[project_id] = asyncio.create_task(
                run_online_material(project_id, material_id, material.filename, body.mode, version))
        return {"project_id": project_id, "version": version, "status": "processing"}

    @app.post("/api/materials/{project_id}/files/{material_id}/coverage")
    async def acknowledge_coverage(project_id: str, material_id: str, body: CoverageRequest):
        await prepare_material_project(project_id)
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                version = app.state.materials.acknowledge_missing(project_id, material_id, body.acknowledge)
                project = await changed_materials(project_id)
            except (KeyError, ValueError):
                raise HTTPException(status_code=404, detail="资料不存在。") from None
        return {"project_id": project_id, "version": version,
                "materials": [entry.model_dump() for entry in app.state.materials.list(project_id)], "project": project}

    @app.post("/api/materials/{project_id}/files/{material_id}/inclusion")
    async def include_material(project_id: str, material_id: str, body: InclusionRequest):
        await prepare_material_project(project_id)
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                version = app.state.materials.set_included(project_id, material_id, body.included)
                project = await changed_materials(project_id)
            except (KeyError, ValueError):
                raise HTTPException(status_code=404, detail="资料不存在。") from None
        return {"project_id": project_id, "version": version,
                "materials": [entry.model_dump() for entry in app.state.materials.list(project_id)], "project": project}

    @app.post("/api/materials/{project_id}/files/{material_id}/online/skip")
    async def skip_online(project_id: str, material_id: str):
        await prepare_material_project(project_id)
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                version = app.state.materials.skip_online(project_id, material_id)
                project = await changed_materials(project_id)
            except (KeyError, ValueError):
                raise HTTPException(status_code=404, detail="资料不存在。") from None
        return {"project_id": project_id, "version": version,
                "materials": [entry.model_dump() for entry in app.state.materials.list(project_id)], "project": project}

    @app.get("/api/materials/{project_id}/files/{material_id}/sources")
    async def material_sources(project_id: str, material_id: str):
        try:
            result = app.state.materials.parse_result(project_id, material_id)
        except (KeyError, ValueError):
            raise HTTPException(status_code=404, detail="资料不存在。") from None
        if result is None:
            raise HTTPException(status_code=404, detail="资料尚未解析。")
        material = next(item for item in app.state.materials.list(project_id) if item.id == material_id)
        for segment in result.get("segments", []):
            segment["id"] = hashlib.sha256((material.id + ":" + segment["id"]).encode()).hexdigest()[:32]
            segment["material_id"] = material.id
            segment["filename"] = material.filename
        return result

    @app.get("/api/projects/{project_id}")
    async def get_project(project_id: str):
        return await project_view(project_id)

    @app.delete("/api/projects/{project_id}")
    async def delete_project(project_id: str):
        if not ID_PATTERN.fullmatch(project_id):
            raise HTTPException(status_code=404, detail="项目不存在。")
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                app.state.materials.list(project_id)
                has_materials = True
            except KeyError:
                has_materials = False
            try:
                await app.state.runtime.get(project_id)
                has_session = True
            except KeyError:
                has_session = False
            if not has_materials and not has_session:
                raise HTTPException(status_code=404, detail="项目不存在。")
            if has_session:
                await app.state.runtime.graph.checkpointer.adelete_thread(project_id)
            if has_materials:
                app.state.materials.delete_project(project_id)
            for parent in ("tasks", "outputs"):
                path = data_dir / parent / project_id
                if path.is_symlink():
                    path.unlink()
                elif path.is_dir():
                    shutil.rmtree(path)
        return {"deleted": True}

    @app.post("/api/projects/{project_id}/messages")
    async def reply(project_id: str, body: MessageRequest):
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                await app.state.runtime._reply_locked(project_id, body.message)
                save_metadata(project_id, {})
                return await project_view(project_id)
            except KeyError:
                raise HTTPException(status_code=404, detail="项目不存在。") from None
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=redact(str(exc), tuple(secrets))) from None

    async def generate_job(project_id: str, spec) -> None:
        destination = data_dir / "outputs" / project_id / uuid4().hex
        metadata = {"phase": "generating", "stage": "正在生成项目", "path": None,
                    "material_version": app.state.materials.version(project_id)}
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
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                view = await app.state.runtime.get(project_id)
                try:
                    version = app.state.materials.version(project_id)
                except KeyError:
                    app.state.materials.ensure_project(project_id)
                    version = 0
            except (KeyError, ValueError):
                raise HTTPException(status_code=404, detail="项目不存在。") from None
            if view.material_version != version:
                raise HTTPException(status_code=409, detail="资料已变化，请重新分析。")
            if view.spec is None:
                raise HTTPException(status_code=409, detail="请先补齐需求并生成工作流设计。")
            save_metadata(project_id, {"phase": "generating", "stage": "准备生成", "path": None,
                                       "material_version": version})
            app.state.jobs[project_id] = asyncio.create_task(generate_job(project_id, view.spec))
        return {"project_id": project_id, "phase": "generating"}

    @app.post("/api/projects/{project_id}/acceptance")
    async def confirm_acceptance(project_id: str, body: AcceptanceRequest):
        if not body.confirm_reviewed:
            raise HTTPException(status_code=400, detail="请明确确认已逐项人工核对需求。")
        async with app.state.runtime._locks.setdefault(project_id, asyncio.Lock()):
            reject_busy(project_id)
            try:
                session = await app.state.runtime.get(project_id)
                version = app.state.materials.version(project_id)
            except (KeyError, ValueError):
                raise HTTPException(status_code=404, detail="项目不存在。") from None
            metadata = load_metadata(project_id)
            if session.material_version != version or metadata.get("material_version", 0) != version or not metadata.get("path"):
                raise HTTPException(status_code=409, detail="当前资料版本没有可确认的验证报告。")
            try:
                report = ValidationReport.model_validate(metadata.get("validation"))
            except ValueError:
                raise HTTPException(status_code=409, detail="当前没有可确认的验证报告。") from None
            if report.requirements.status != "blocked":
                raise HTTPException(status_code=409, detail="当前报告没有待人工核对的需求。")
            project = (data_dir / metadata["path"]).resolve()
            if not project.is_relative_to(data_dir / "outputs") or not project.is_dir() or (project / "validation").is_symlink() or (project / "validation" / "report.json").is_symlink():
                raise HTTPException(status_code=404, detail="项目文件不可用。")
            report.requirements = CheckResult(status="passed", detail="用户声明已逐项人工核对需求；此结论不由自动检查证明。")
            core = [report.static.status, report.graph.status, report.sandbox.status]
            supplemental = [report.coverage.status, report.live_model.status, report.live_tools.status]
            report.overall = "failed" if "failed" in core else ("blocked" if any(status in {"blocked", "not_run"} for status in core) else
                             "partial" if any(status in {"blocked", "not_run", "failed"} for status in supplemental) else "passed")
            save_report(project, report)
            metadata.update(phase=report.overall, validation=report.model_dump())
            save_metadata(project_id, metadata)
            await app.state.runtime.graph.aupdate_state(app.state.runtime._config(project_id),
                {"phase": report.overall, "validation": report.model_dump()}, as_node="deliver")
            return await project_view(project_id)

    @app.get("/api/projects/{project_id}/artifact")
    async def artifact(project_id: str):
        metadata = load_metadata(project_id)
        try:
            version = app.state.materials.version(project_id)
        except (KeyError, ValueError):
            version = 0
        if not metadata.get("path") or metadata.get("material_version", 0) != version:
            raise HTTPException(status_code=404, detail="项目还未生成，或资料版本已变化。")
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
