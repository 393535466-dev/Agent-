"""Fixed container launcher. Generated projects never choose commands or mounts."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from agent_factory.runner import SandboxEvidence
from agent_factory.storage import redact

IMAGE = "agent-factory-sandbox:0.2"
MAX_CAPTURE = 1024 * 1024


class ContainerRuntime:
    def __init__(self, prefix: list[str], *, image: str = IMAGE, environment: dict[str, str] | None = None,
                 provider=None, depth: int = 0, budget: dict | None = None):
        self.prefix = list(prefix)
        self.image = image
        self.environment = environment
        self.provider = provider
        self.depth = depth
        self.budget = budget if budget is not None else {"models": 0, "nested": 0, "lock": threading.Lock()}
        self._job_lock = threading.Lock()
        self._model_successes = 0
        self._business_successes = 0

    def available(self) -> bool:
        try:
            result = subprocess.run([*self.prefix, "image", "inspect", self.image], env=self.environment,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False)
            return result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def command(self, name: str) -> list[str]:
        worker = (Path(__file__).parent / "sandbox_worker.py").read_text(encoding="utf-8")
        return [*self.prefix, "run", "--rm", "-i", "--name", name, "--network", "none", "--read-only",
                "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit=128", "--memory=768m", "--cpus=1", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=256m,mode=1777",
                self.image, "python", "-I", "-c", worker]

    def _execute(self, command: list[str], archive: bytes, timeout_seconds: int, name: str) -> tuple[int, bytes, bytes]:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=self.environment)
        captured = [bytearray(), bytearray()]
        input_lock = threading.Lock()

        def read_bounded(stream, target):
            while chunk := stream.read(65536):
                remaining = MAX_CAPTURE - len(target)
                if remaining > 0:
                    target.extend(chunk[:remaining])

        def write_archive():
            try:
                data = json.dumps({"archive": base64.b64encode(archive).decode("ascii")}).encode() + b"\n"
                with input_lock:
                    process.stdin.write(data)
                    process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass

        def receive_messages():
            while line := process.stdout.readline(42 * 1024 * 1024 + 1):
                if len(line) > 42 * 1024 * 1024:
                    break
                if line.startswith(b"AFREQUEST:"):
                    try:
                        request = json.loads(line[len(b"AFREQUEST:"):])
                        response = {"ok": True, "result": self.handle_request(request)}
                    except Exception as exc:
                        secret = getattr(self.provider, "_api_key", "")
                        token = os.environ.get("AGENT_FACTORY_BUSINESS_TOKEN", "")
                        response = {"ok": False, "error": redact(str(exc), tuple(value for value in (secret, token) if value))}
                    try:
                        with input_lock:
                            process.stdin.write(json.dumps(response, ensure_ascii=False).encode() + b"\n")
                            process.stdin.flush()
                    except (BrokenPipeError, OSError):
                        break
                elif line.startswith(b"AFRESULT:"):
                    captured[0].extend(line[len(b"AFRESULT:"):MAX_CAPTURE])

        threads = [threading.Thread(target=receive_messages, daemon=True),
                   threading.Thread(target=read_bounded, args=(process.stderr, captured[1]), daemon=True),
                   threading.Thread(target=write_archive, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise TimeoutError("隔离运行超时。") from None
        finally:
            try:
                subprocess.run([*self.prefix, "rm", "--force", name], env=self.environment,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
            for thread in threads:
                thread.join(timeout=2)
        return process.returncode, bytes(captured[0]), bytes(captured[1])

    def handle_request(self, request: dict) -> dict:
        if not isinstance(request, dict) or not isinstance(request.get("payload"), dict):
            raise ValueError("受控请求格式无效。")
        action, payload = request.get("action"), request["payload"]
        if action == "capabilities":
            return {"model_configured": bool(self.provider and getattr(self.provider, "_api_key", "")),
                    "business_configured": bool(os.environ.get("AGENT_FACTORY_BUSINESS_URL"))}
        if action == "validate":
            if self.depth >= 1:
                raise ValueError("嵌套验证已达到深度限制。")
            with self.budget["lock"]:
                if self.budget["nested"] >= 1:
                    raise ValueError("嵌套验证次数已用完。")
                self.budget["nested"] += 1
            try:
                archive = base64.b64decode(payload.get("archive", ""), validate=True)
                timeout = max(1, min(int(payload.get("timeout_seconds", 60)), 150))
            except (ValueError, TypeError):
                raise ValueError("嵌套验证请求无效。") from None
            nested = ContainerRuntime(self.prefix, image=self.image, environment=self.environment, provider=self.provider,
                                      depth=self.depth + 1, budget=self.budget)
            return nested.run(archive, timeout).model_dump()
        if action == "business":
            if set(payload) != {"input"} or not isinstance(payload["input"], str) or len(payload["input"]) > 10000:
                raise ValueError("业务工具参数无效。")
            url = os.environ.get("AGENT_FACTORY_BUSINESS_URL", "")
            token = os.environ.get("AGENT_FACTORY_BUSINESS_TOKEN", "")
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("请配置允许的 HTTPS 只读业务接口。")
            if parsed.hostname in {"localhost", "localhost.localdomain"} or parsed.hostname.endswith(".local"):
                raise ValueError("业务接口不能指向本机地址。")
            try:
                address = ipaddress.ip_address(parsed.hostname)
            except ValueError:
                address = None
            if address is not None and not address.is_global:
                raise ValueError("业务接口不能指向内部地址。")
            with self.budget["lock"]:
                if self.budget.get("business", 0) >= 2:
                    raise ValueError("业务工具调用次数已用完。")
                self.budget["business"] = self.budget.get("business", 0) + 1
            body = self._fetch_business(url, payload["input"], token)
            self._business_successes += 1
            return {"body": redact(body, (token,) if token else ())}
        if action == "model":
            provider = self.provider
            if not provider or not getattr(provider, "_api_key", ""):
                raise ValueError("真实模型代理尚未配置。")
            messages = payload.get("messages")
            if not isinstance(messages, list) or not 1 <= len(messages) <= 20:
                raise ValueError("模型请求消息无效。")
            safe_messages = []
            for message in messages:
                if not isinstance(message, dict) or message.get("role") not in {"system", "user", "assistant"}:
                    raise ValueError("模型请求角色无效。")
                content = message.get("content")
                if not isinstance(content, str) or len(content) > 20000:
                    raise ValueError("模型请求内容过大。")
                safe_messages.append({"role": message["role"], "content": content.replace(provider._api_key, "[隐藏]")})
            if sum(len(message["content"]) for message in safe_messages) > 40000:
                raise ValueError("模型请求内容过大。")
            with self.budget["lock"]:
                if self.budget["models"] >= 12:
                    raise ValueError("真实模型调用次数已用完。")
                self.budget["models"] += 1
            body = {"model": provider.model, "messages": safe_messages, "max_tokens": 8192,
                    "thinking": {"type": "disabled"}}
            if payload.get("response_format") == {"type": "json_object"}:
                body["response_format"] = {"type": "json_object"}
            try:
                response = httpx.post(provider.base_url + "/chat/completions", json=body,
                                      headers={"Authorization": "Bearer " + provider._api_key},
                                      timeout=60, follow_redirects=False)
            except httpx.HTTPError:
                raise ValueError("真实模型代理无法连接服务。") from None
            if not response.is_success:
                raise ValueError(f"真实模型代理请求失败（HTTP {response.status_code}）。")
            try:
                data = response.json()
                content = data["choices"][0]["message"]["content"]
                if not isinstance(content, str) or len(content) > 30000:
                    raise ValueError
                self._model_successes += 1
                return {"choices": [{"message": {"content": content.replace(provider._api_key, "[隐藏]")},
                                      "finish_reason": data["choices"][0].get("finish_reason")}],
                        "usage": data.get("usage", {})}
            except (ValueError, KeyError, IndexError, TypeError):
                raise ValueError("真实模型代理返回格式无效。") from None
        raise ValueError("不支持该受控请求。")

    @staticmethod
    def _fetch_business(url: str, value: str, token: str) -> str:
        headers = {"Authorization": "Bearer " + token} if token else {}
        try:
            with httpx.stream("GET", url, params={"input": value}, headers=headers,
                              timeout=20, follow_redirects=False) as response:
                if not response.is_success:
                    raise ValueError(f"业务工具请求失败（HTTP {response.status_code}）。")
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 20_000:
                        raise ValueError("业务工具响应过大。")
                return data.decode("utf-8", "replace")
        except httpx.HTTPError:
            raise ValueError("无法连接已配置的业务工具。") from None

    def run(self, archive: bytes, timeout_seconds: int) -> SandboxEvidence:
        with self._job_lock:
            if self.depth == 0:
                self.budget = {"models": 0, "nested": 0, "lock": threading.Lock()}
            self._model_successes = 0
            self._business_successes = 0
            if len(archive) > 30 * 1024 * 1024:
                raise ValueError("待验证项目过大。")
            name = "agent-factory-" + uuid4().hex
            code, stdout, stderr = self._execute(self.command(name), archive, timeout_seconds, name)
            if code != 0:
                raise RuntimeError(redact(stderr.decode("utf-8", "replace")[-4000:]) or "隔离容器运行失败。")
            try:
                data = json.loads(stdout)
                evidence = SandboxEvidence.model_validate(data)
                evidence.live_model_passed = evidence.live_model_passed and self._model_successes > 0
                evidence.live_tools_passed = evidence.live_tools_passed and self._business_successes > 0
                return evidence
            except (ValueError, TypeError):
                raise RuntimeError("隔离容器返回了无效的验证结果。") from None


def local_runtime(root: Path, provider=None) -> ContainerRuntime | None:
    """Prefer the workspace's user-local Lima instance, then an installed Docker."""
    lima = root / ".agent-factory" / "tools" / "bin" / "limactl"
    lima_home = root / ".agent-factory" / "lima"
    if lima.is_file() and lima_home.is_dir():
        environment = {**os.environ, "LIMA_HOME": str(lima_home)}
        return ContainerRuntime([str(lima), "shell", "af", "--", "sudo", "nerdctl"], environment=environment,
                                provider=provider)
    docker = shutil.which("docker")
    return ContainerRuntime([docker], provider=provider) if docker else None
