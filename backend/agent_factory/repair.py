"""Bounded repair loop for failures that can be fixed in project files."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path, PurePosixPath
from typing import Protocol

from pydantic import BaseModel, Field

from agent_factory.generation import EXCLUDED, GeneratedProject
from agent_factory.runner import SandboxRunner, ValidationPolicy, ValidationReport, save_report
from agent_factory.storage import redact


class FileEdit(BaseModel):
    path: str
    content: str = Field(max_length=200_000)


class RepairPatch(BaseModel):
    summary: str
    edits: list[FileEdit] = Field(min_length=1, max_length=20)


class RepairProvider(Protocol):
    async def repair(self, context: dict, failure: dict) -> RepairPatch: ...


def _context(root: Path) -> dict[str, str]:
    contents: dict[str, str] = {}
    remaining = 100_000
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in EXCLUDED or part.startswith(".env") for part in relative.parts):
            continue
        if path.is_symlink() or not path.is_file() or path.suffix not in {".py", ".json", ".toml", ".md", ".ts", ".tsx", ".js", ".html", ".css"}:
            continue
        if remaining <= 0:
            break
        text = path.read_text(encoding="utf-8", errors="replace")[:min(20_000, remaining)]
        contents[relative.as_posix()] = redact(text)
        remaining -= len(text)
    return contents


def _edit_targets(root: Path, patch: RepairPatch) -> list[tuple[Path, str]]:
    root = root.resolve()
    targets: list[tuple[Path, str]] = []
    for edit in patch.edits:
        relative = PurePosixPath(edit.path)
        if relative.is_absolute() or ".." in relative.parts or "\\" in edit.path or not relative.parts:
            raise ValueError("修复路径必须位于项目目录内。")
        if any(part in EXCLUDED or part.startswith(".env") for part in relative.parts):
            raise ValueError("修复路径不能访问密钥或运行环境。")
        if relative.as_posix() in {"docs/requirements.json", "docs/requirements.md"}:
            raise ValueError("自动修复不能修改已确认的需求快照。")
        if relative.as_posix() in {"backend/agent_factory/runner.py", "backend/agent_factory/container_runtime.py",
                                  "backend/agent_factory/sandbox_worker.py", "backend/agent_factory/gateway.py",
                                  "backend/agent_factory/proxy.py"}:
            raise ValueError("不能由模型修改受信任的验证执行器。")
        target = root.joinpath(*relative.parts)
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("修复路径不能包含符号链接。")
        if not target.resolve().is_relative_to(root):
            raise ValueError("修复路径必须位于项目目录内。")
        targets.append((target, redact(edit.content)))
    return targets


def _apply(root: Path, patch: RepairPatch) -> list[str]:
    targets = _edit_targets(root, patch)
    edited = []
    for target, content in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as handle:
            handle.write(content)
            temporary = Path(handle.name)
        os.replace(temporary, target)
        edited.append(target.relative_to(root.resolve()).as_posix())
    return edited


async def repair_until_done(
    project: GeneratedProject,
    runner: SandboxRunner,
    provider: RepairProvider,
    max_repairs: int = 3,
    *,
    policy: ValidationPolicy | None = None,
) -> ValidationReport:
    policy = policy or ValidationPolicy()
    report = await asyncio.to_thread(runner.validate, project.root, policy)
    records: list[dict] = []
    for attempt in range(max(0, min(max_repairs, 10))):
        if report.overall != "failed":
            break
        failure = {"static": report.static.model_dump(), "graph": report.graph.model_dump(),
                   "sandbox": report.sandbox.model_dump()}
        try:
            patch = await provider.repair(_context(project.root), failure)
            files = _apply(project.root, patch)
            next_report = await asyncio.to_thread(runner.validate, project.root, policy)
            records.append({"round": attempt + 1, "summary": redact(patch.summary), "files": files,
                            "result": next_report.overall, "previous_error": redact(str(failure))})
            report = next_report
        except Exception as exc:
            records.append({"round": attempt + 1, "summary": redact(str(exc)), "files": [], "result": "failed"})
            break
    report.repairs = records
    return save_report(project.root, report)
