"""Private, versioned local storage for uploaded task materials."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel

ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
ALLOWED = {".pdf", ".docx", ".doc", ".md", ".txt", ".zip"}


class StaleMaterialVersion(ValueError):
    pass


class Material(BaseModel):
    id: str
    filename: str
    size: int
    sha256: str
    status: str = "uploaded"
    version: int
    message: str = ""
    segment_count: int = 0
    included: bool = True
    acknowledged_missing: bool = False
    online_mode: str | None = None
    online_status: str | None = None
    online_message: str = ""


class MaterialStore:
    def __init__(self, root: Path, *, max_file_bytes: int = 25 * 1024 * 1024,
                 max_total_bytes: int = 50 * 1024 * 1024, max_files: int = 20):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.max_files = max_files

    def _directory(self, project_id: str) -> Path:
        if not ID_PATTERN.fullmatch(project_id):
            raise ValueError("任务标识无效。")
        directory = self.root / project_id
        if directory.is_symlink():
            raise ValueError("资料目录无效。")
        return directory

    @contextmanager
    def _locked(self, project_id: str):
        directory = self._directory(project_id)
        if not directory.is_dir():
            raise KeyError(project_id)
        with (directory / ".lock").open("a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield directory
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _load(directory: Path) -> dict:
        return json.loads((directory / "manifest.json").read_text(encoding="utf-8"))

    @staticmethod
    def _write_json(path: Path, value: dict) -> None:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            os.chmod(handle.name, 0o600)
            json.dump(value, handle, ensure_ascii=False)
            temporary = Path(handle.name)
        os.replace(temporary, path)

    def create_draft(self) -> str:
        project_id = uuid4().hex
        directory = self._directory(project_id)
        directory.mkdir(mode=0o700)
        self._write_json(directory / "manifest.json", {"version": 0, "materials": []})
        return project_id

    def ensure_project(self, project_id: str) -> None:
        directory = self._directory(project_id)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            if not (directory / "manifest.json").is_file():
                raise ValueError("资料目录无效。")
            return
        self._write_json(directory / "manifest.json", {"version": 0, "materials": []})

    def list(self, project_id: str) -> list[Material]:
        with self._locked(project_id) as directory:
            return [Material.model_validate(item) for item in self._load(directory)["materials"]]

    def version(self, project_id: str) -> int:
        with self._locked(project_id) as directory:
            return int(self._load(directory)["version"])

    def add(self, project_id: str, filename: str, content: bytes) -> Material:
        name = filename.replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(char for char in name if char.isprintable())[:180]
        if not name or Path(name).suffix.lower() not in ALLOWED:
            raise ValueError("不支持该文件类型。")
        if len(content) > self.max_file_bytes:
            raise ValueError("文件超过大小限制。")
        if not content:
            raise ValueError("文件为空。")
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            existing = manifest["materials"]
            if len(existing) >= self.max_files or sum(item["size"] for item in existing) + len(content) > self.max_total_bytes:
                raise ValueError("任务资料数量或总大小超过限制。")
            version = int(manifest["version"]) + 1
            item = Material(id=uuid4().hex, filename=name, size=len(content),
                            sha256=hashlib.sha256(content).hexdigest(), version=version)
            file_path = directory / (item.id + ".bin")
            descriptor = os.open(file_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(content)
                manifest["version"] = version
                existing.append(item.model_dump())
                self._write_json(directory / "manifest.json", manifest)
            except Exception:
                file_path.unlink(missing_ok=True)
                raise
            return item

    def add_batch(self, project_id: str, entries: list[tuple[str, bytes, dict]]) -> int:
        normalized = []
        for filename, content, result in entries:
            name = filename.replace("\\", "/").rsplit("/", 1)[-1]
            name = "".join(char for char in name if char.isprintable())[:180]
            if not name or Path(name).suffix.lower() not in ALLOWED:
                raise ValueError("不支持该文件类型。")
            if not content or len(content) > self.max_file_bytes:
                raise ValueError("文件为空或超过大小限制。")
            normalized.append((name, content, result))
        if not normalized:
            raise ValueError("请选择资料文件。")
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            existing = manifest["materials"]
            if len(existing) + len(normalized) > self.max_files or sum(item["size"] for item in existing) + sum(len(content) for _, content, _ in normalized) > self.max_total_bytes:
                raise ValueError("任务资料数量或总大小超过限制。")
            version = int(manifest["version"]) + 1
            created = []
            try:
                for name, content, result in normalized:
                    item = Material(id=uuid4().hex, filename=name, size=len(content),
                                    sha256=hashlib.sha256(content).hexdigest(), version=version,
                                    status=result.get("status", "failed"), message=result.get("message", ""),
                                    segment_count=len(result.get("segments", [])))
                    file_path = directory / (item.id + ".bin")
                    descriptor = os.open(file_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    created.append(file_path)
                    with os.fdopen(descriptor, "wb") as handle:
                        handle.write(content)
                    parse_path = directory / (item.id + ".json")
                    self._write_json(parse_path, result)
                    created.append(parse_path)
                    existing.append(item.model_dump())
                manifest["version"] = version
                self._write_json(directory / "manifest.json", manifest)
            except Exception:
                for path in created:
                    path.unlink(missing_ok=True)
                raise
            return version

    def read(self, project_id: str, material_id: str) -> bytes:
        if not ID_PATTERN.fullmatch(material_id):
            raise ValueError("资料标识无效。")
        with self._locked(project_id) as directory:
            if not any(item["id"] == material_id for item in self._load(directory)["materials"]):
                raise KeyError(material_id)
            return (directory / (material_id + ".bin")).read_bytes()

    def save_parse(self, project_id: str, material_id: str, expected_version: int, result: dict) -> None:
        if not ID_PATTERN.fullmatch(material_id):
            raise ValueError("资料标识无效。")
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            if manifest["version"] != expected_version:
                raise StaleMaterialVersion("资料已变化，请重新分析。")
            item = next((entry for entry in manifest["materials"] if entry["id"] == material_id), None)
            if item is None:
                raise KeyError(material_id)
            self._write_json(directory / (material_id + ".json"), result)
            item.update(status=result.get("status", "failed"), message=result.get("message", ""),
                        segment_count=len(result.get("segments", [])))
            self._write_json(directory / "manifest.json", manifest)

    def parse_result(self, project_id: str, material_id: str) -> dict | None:
        if not ID_PATTERN.fullmatch(material_id):
            raise ValueError("资料标识无效。")
        with self._locked(project_id) as directory:
            if not any(item["id"] == material_id for item in self._load(directory)["materials"]):
                raise KeyError(material_id)
            path = directory / (material_id + ".json")
            return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def acknowledge_missing(self, project_id: str, material_id: str, acknowledge: bool) -> int:
        if not ID_PATTERN.fullmatch(material_id):
            raise ValueError("资料标识无效。")
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            item = next((entry for entry in manifest["materials"] if entry["id"] == material_id), None)
            if item is None:
                raise KeyError(material_id)
            manifest["version"] += 1
            item.update(acknowledged_missing=acknowledge, version=manifest["version"])
            self._write_json(directory / "manifest.json", manifest)
            return manifest["version"]

    def set_included(self, project_id: str, material_id: str, included: bool) -> int:
        if not ID_PATTERN.fullmatch(material_id):
            raise ValueError("资料标识无效。")
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            item = next((entry for entry in manifest["materials"] if entry["id"] == material_id), None)
            if item is None:
                raise KeyError(material_id)
            manifest["version"] += 1
            item.update(included=included, version=manifest["version"])
            self._write_json(directory / "manifest.json", manifest)
            return manifest["version"]

    def begin_online(self, project_id: str, material_id: str, mode: str) -> int:
        if not ID_PATTERN.fullmatch(material_id) or mode not in {"ocr", "visual"}:
            raise ValueError("识别参数无效。")
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            item = next((entry for entry in manifest["materials"] if entry["id"] == material_id), None)
            if item is None:
                raise KeyError(material_id)
            manifest["version"] += 1
            item.update(status="processing", version=manifest["version"], online_mode=mode,
                        acknowledged_missing=False, online_status="processing", online_message="正在进行在线识别。")
            self._write_json(directory / "manifest.json", manifest)
            return manifest["version"]

    def finish_online(self, project_id: str, material_id: str, expected_version: int, result: dict,
                      online_status: str, message: str) -> None:
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            if manifest["version"] != expected_version:
                raise StaleMaterialVersion("资料已变化，识别结果未被应用。")
            item = next((entry for entry in manifest["materials"] if entry["id"] == material_id), None)
            if item is None:
                raise KeyError(material_id)
            self._write_json(directory / (material_id + ".json"), result)
            item.update(status=result.get("status", "failed"), message=result.get("message", ""),
                        segment_count=len(result.get("segments", [])), online_status=online_status,
                        online_message=message)
            self._write_json(directory / "manifest.json", manifest)

    def skip_online(self, project_id: str, material_id: str) -> int:
        if not ID_PATTERN.fullmatch(material_id):
            raise ValueError("资料标识无效。")
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            item = next((entry for entry in manifest["materials"] if entry["id"] == material_id), None)
            if item is None:
                raise KeyError(material_id)
            manifest["version"] += 1
            item.update(version=manifest["version"], online_status="skipped", online_message="已跳过此次在线识别。")
            self._write_json(directory / "manifest.json", manifest)
            return manifest["version"]

    def recover_interrupted(self) -> None:
        for directory in self.root.iterdir():
            if not directory.is_dir() or directory.is_symlink() or not ID_PATTERN.fullmatch(directory.name):
                continue
            with self._locked(directory.name) as locked:
                manifest = self._load(locked)
                changed = False
                for item in manifest["materials"]:
                    if item.get("online_status") == "processing":
                        path = locked / (item["id"] + ".json")
                        previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
                        item.update(status=previous.get("status", "failed"), online_status="interrupted",
                                    online_message="服务重启，在线识别已中断；可重试或跳过。")
                        changed = True
                if changed:
                    self._write_json(locked / "manifest.json", manifest)

    def delete_project(self, project_id: str) -> None:
        with self._locked(project_id) as directory:
            shutil.rmtree(directory)

    def remove(self, project_id: str, material_id: str) -> int:
        if not ID_PATTERN.fullmatch(material_id):
            raise ValueError("资料标识无效。")
        with self._locked(project_id) as directory:
            manifest = self._load(directory)
            before = len(manifest["materials"])
            manifest["materials"] = [item for item in manifest["materials"] if item["id"] != material_id]
            if len(manifest["materials"]) == before:
                raise KeyError(material_id)
            manifest["version"] += 1
            self._write_json(directory / "manifest.json", manifest)
            (directory / (material_id + ".bin")).unlink(missing_ok=True)
            (directory / (material_id + ".json")).unlink(missing_ok=True)
            return manifest["version"]
