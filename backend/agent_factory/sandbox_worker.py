"""Trusted fixed checks executed inside a disposable, networkless container.

The project is supplied as a ZIP on stdin. This file is loaded by the host
launcher, never from the project being checked.
"""

import base64
import io
import json
import os
import resource
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path, PurePosixPath


FACTORY_INSPECT = r'''
import asyncio, json, tempfile
from pathlib import Path
from agent_factory.graph import FactoryRuntime
async def main():
    with tempfile.TemporaryDirectory() as temp:
        runtime = await FactoryRuntime.open(Path(temp) / "state.sqlite", object())
        graph = runtime.graph.get_graph()
        value = {"nodes": list(graph.nodes), "edges": [
            {"source": edge.source, "target": edge.target, "condition": edge.data} for edge in graph.edges],
            "mermaid": graph.draw_mermaid()}
        await runtime.close()
        print(json.dumps(value, ensure_ascii=False))
asyncio.run(main())
'''

WORKFLOW_INSPECT = r'''
import json
from workflow.graph import get_graph
graph = get_graph().get_graph()
print(json.dumps({"nodes": [node for node in graph.nodes if node not in {"__start__", "__end__"}],
    "edges": [{"source": edge.source, "target": edge.target, "condition": edge.data} for edge in graph.edges
              if edge.source not in {"__start__", "__end__"} and edge.target not in {"__start__", "__end__"}],
    "mermaid": graph.draw_mermaid()}, ensure_ascii=False))
'''

WORKFLOW_SMOKE = r'''
import asyncio, json
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
import agent_factory.workflow_compiler as compiler
from workflow.graph import load_spec

original_gateway = compiler.request_gateway
def simulated_gateway(action, payload):
    return {"body": "模拟业务工具结果"} if action == "business" else original_gateway(action, payload)
compiler.request_gateway = simulated_gateway
covered = set()
async def fake_model(prompt, value):
    return "模拟结果：" + value
async def run_case(spec, value, ident):
    graph = compiler.build_workflow(spec, model_call=fake_model, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": ident}, "recursion_limit": 40}
    result = await graph.ainvoke({"input": value, "history": []}, config)
    for _ in range(5):
        if not result.get("__interrupt__"):
            break
        result = await graph.ainvoke(Command(resume="示例回答"), config)
    if result.get("__interrupt__") or "output" not in result:
        raise RuntimeError("模拟运行未到达输出节点。")
    covered.update((entry["node"], entry["route"]) for entry in result.get("history", []) if "route" in entry)
    return result
async def main():
    spec = load_spec()
    result = await run_case(spec, spec.sample_input, "sample")
    checked = []
    deferred = []
    for case in spec.test_cases:
        result = await run_case(spec, case.input, "case-" + str(len(checked)))
        visited = {entry["node"] for entry in result.get("history", [])}
        if not set(case.expected_nodes).issubset(visited):
            raise RuntimeError("验收样例未经过预期节点：" + ", ".join(case.expected_nodes))
        external_nodes = {node.id for node in spec.nodes if node.kind == "llm" or node.tool == "http_request"}
        if case.expected_output_contains and external_nodes.intersection(visited):
            deferred.append(case.name + " 的输出需真实服务验证")
        elif case.expected_output_contains and case.expected_output_contains not in result["output"]:
            raise RuntimeError("验收样例输出不符合预期。")
        checked.append(case.name)
    for edge in spec.edges:
        if edge.condition and edge.condition.startswith("length_gt:"):
            threshold = int(edge.condition.split(":", 1)[1])
            fallback = next((item for item in spec.edges if item.source == edge.source and item.condition == "otherwise"), None)
            if 0 <= threshold <= 1000 and fallback:
                high = await run_case(spec, "x" * (threshold + 1), "high-" + edge.source)
                low = await run_case(spec, "", "low-" + edge.source)
                high_nodes = {item["node"] for item in high.get("history", [])}
                low_nodes = {item["node"] for item in low.get("history", [])}
                if edge.target not in high_nodes or fallback.target not in low_nodes:
                    raise RuntimeError("长度分支的长短两条路径未通过。")
                checked.append("长度分支 " + edge.source)
    routers = {node.id for node in spec.nodes if node.kind == "router"}
    uncovered = [edge.source + ":" + str(edge.condition) for edge in spec.edges
                 if edge.source in routers and (edge.source, edge.condition) not in covered]
    print(json.dumps({"status": "passed", "mode": "simulated", "checked": checked, "deferred": deferred,
                      "branch_coverage_complete": not uncovered, "uncovered_branches": uncovered,
                      "history": result.get("history", []), "output": result["output"]}, ensure_ascii=False))
asyncio.run(main())
'''

FACTORY_SMOKE = r'''
import json, os, tempfile, time
from pathlib import Path
from fastapi.testclient import TestClient
from agent_factory.api import create_app
from agent_factory.models import GraphEdge, GraphNode, ProjectSpec, RequirementAssessment, RequirementItem

class Provider:
    async def analyze(self, messages):
        answered = any("示例答案" in message.content for message in messages)
        items = [RequirementItem(id="goal", label="目标", status="confirmed", source="user", value="文本分类"),
                 RequirementItem(id="audience", label="用户", status="confirmed" if answered else "pending",
                                 source="user" if answered else "agent", value="产品经理" if answered else None)]
        return RequirementAssessment(summary="测试生成文本工作流", items=items,
                                     question=None if answered else "谁使用这个流程？")
    async def design(self, assessment):
        return ProjectSpec(name="文本处理示例", description="按长度处理文本", kind="workflow", sample_input="abcdef",
            nodes=[GraphNode(id="input", label="输入", kind="input", responsibility="接收文本"),
                   GraphNode(id="count", label="统计", kind="tool", responsibility="统计字符", tool="count_text"),
                   GraphNode(id="model", label="整理", kind="llm", responsibility="整理文本", prompt="整理输入"),
                   GraphNode(id="route", label="选择", kind="router", responsibility="按长度选择"),
                   GraphNode(id="long", label="长文本", kind="output", responsibility="输出长文本"),
                   GraphNode(id="short", label="短文本", kind="output", responsibility="输出短文本")],
            edges=[GraphEdge(source="input", target="count"), GraphEdge(source="count", target="model"),
                   GraphEdge(source="model", target="route"),
                   GraphEdge(source="route", target="long", condition="length_gt:5"),
                   GraphEdge(source="route", target="short", condition="otherwise")])

with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp), Provider())
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        response = client.post("/api/projects", json={"request": "做一个文本处理流程"})
        assert response.status_code == 200, response.text
        state = response.json()
        assert state["phase"] == "waiting" and state["question"]
        ident = state["project_id"]
        state = client.post(f"/api/projects/{ident}/messages", json={"message": "示例答案：产品经理"}).json()
        assert state["phase"] == "designed" and state["spec"]["kind"] == "workflow"
        if os.environ.get("AGENT_FACTORY_GATEWAY_MODEL_CONFIGURED") != "1":
            assert client.post(f"/api/projects/{ident}/generate").status_code == 202
            for _ in range(800):
                state = client.get(f"/api/projects/{ident}").json()
                if state["phase"] != "generating":
                    break
                time.sleep(.1)
            assert state["artifact_available"] and state["validation"] is not None, state
            assert state["validation"]["sandbox"]["status"] == "passed", state
            assert state["validation"]["graph"]["status"] == "passed", state
            assert client.get(f"/api/projects/{ident}/artifact").status_code == 200
            print(json.dumps({"phase": state["phase"], "nested_validation": state["validation"]["overall"]}))
        else:
            print("模拟追问和设计通过；生成与嵌套验证由真实模型链路继续检查。")
'''

FACTORY_LIVE = r'''
import tempfile, time
from pathlib import Path
from fastapi.testclient import TestClient
from agent_factory.api import create_app
from agent_factory.model_provider import DeepSeekProvider

with tempfile.TemporaryDirectory() as temp:
    app = create_app(Path(temp), DeepSeekProvider(""))
    with TestClient(app) as client:
        request = ("制作文本处理工作流，使用者是谁尚未确定，请先追问使用者，不要自行假设。网页接收一条文本，先统计字符数，再调用模型总结，"
                   "根据原文是否超过5个字符走长短两个分支，展示结果；本机运行，无外部业务服务。"
                   "模型密钥由用户在本机通过 DEEPSEEK_API_KEY 环境变量提供，不在对话输入，运行说明包含配置方法。"
                   "验收是两个分支都能运行，其他实现细节由你决定。")
        response = client.post("/api/projects", json={"request": request})
        assert response.status_code == 200, response.text
        state = response.json()
        assert state["phase"] == "waiting" and state.get("question"), state.get("error") or state["phase"]
        for _ in range(4):
            if state["phase"] != "waiting":
                break
            state = client.post(f"/api/projects/{state['project_id']}/messages", json={"message":
                "使用者是产品经理。输入是一条文本，先统计字符数，再调用 DeepSeek 模型总结原文；按原文是否超过5个字符走长短分支，网页显示结果和节点记录。"
                "单人在 Mac 本地运行，不接其他业务服务；DeepSeek 密钥由用户在本机配置 DEEPSEEK_API_KEY 环境变量，不写入项目。"
                "验收为网页能运行并展示两条分支，提供示例、运行说明和可修改源码。其他未指定细节我明确授权你采用合理默认值。"}).json()
        assert state["phase"] == "designed" and state["spec"]["kind"] == "workflow", state.get("error") or state.get("question") or state["phase"]
        spec = state["spec"]
        assert any(node["kind"] == "llm" for node in spec["nodes"])
        assert any(node.get("tool") == "count_text" for node in spec["nodes"])
        assert any(edge.get("condition", "").startswith("length_gt:") for edge in spec["edges"] if edge.get("condition"))
        ident = state["project_id"]
        assert client.post(f"/api/projects/{ident}/generate").status_code == 202
        for _ in range(1800):
            state = client.get(f"/api/projects/{ident}").json()
            if state["phase"] != "generating":
                break
            time.sleep(.1)
        report = state.get("validation") or {}
        assert state.get("artifact_available") and client.get(f"/api/projects/{ident}/artifact").status_code == 200
        assert all(report.get(key, {}).get("status") == "passed" for key in ("graph", "sandbox", "coverage", "live_model")), report
        print("真实模型完成追问、设计、生成；同一示例项目的两条长度分支、网页和真实模型调用已验证。")
'''

WORKFLOW_WEB = r'''
from fastapi.testclient import TestClient
import agent_factory.workflow_compiler as compiler
original_gateway = compiler.request_gateway
def simulated_gateway(action, payload):
    return {"body": "模拟业务工具结果"} if action == "business" else original_gateway(action, payload)
compiler.request_gateway = simulated_gateway
async def fake_model(prompt, value):
    return "模拟结果：" + value
compiler._call_model = fake_model
from workflow.main import app
with TestClient(app) as client:
    assert client.get("/").status_code == 200
    assert client.get("/api/design").status_code == 200
    response = client.post("/api/run", json={"input": "示例输入"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] in {"waiting", "complete"}
print("网页接口模拟运行通过。")
'''

WORKFLOW_LIVE = r'''
import asyncio
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from workflow.graph import get_graph, load_spec
async def main():
    spec = load_spec()
    cases = spec.test_cases or [None]
    for index, case in enumerate(cases):
        graph = get_graph(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "live-check-" + str(index)}, "recursion_limit": 40}
        result = await graph.ainvoke({"input": case.input if case else spec.sample_input, "history": []}, config)
        for _ in range(5):
            if not result.get("__interrupt__"):
                break
            result = await graph.ainvoke(Command(resume="示例回答"), config)
        if result.get("__interrupt__") or "output" not in result:
            raise RuntimeError("真实服务运行未到达输出节点。")
        if case:
            visited = {entry["node"] for entry in result.get("history", [])}
            if not set(case.expected_nodes).issubset(visited):
                raise RuntimeError("真实服务验收未经过预期节点：" + case.name)
            if case.expected_output_contains and case.expected_output_contains not in result["output"]:
                raise RuntimeError("真实服务验收输出不符合预期：" + case.name)
    print("真实服务工作流及适用验收样例已到达输出节点。")
asyncio.run(main())
'''


def start_gateway():
    path = f"/tmp/agent-factory-{os.getpid()}.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(4)
    os.environ["AGENT_FACTORY_GATEWAY_SOCKET"] = path
    lock = threading.Lock()

    def serve():
        while True:
            connection, _ = server.accept()
            with connection:
                try:
                    with connection.makefile("rb") as stream:
                        line = stream.readline(42 * 1024 * 1024 + 1)
                    if len(line) > 42 * 1024 * 1024:
                        raise ValueError("受控请求过大")
                    request = json.loads(line)
                    with lock:
                        print("AFREQUEST:" + json.dumps(request, ensure_ascii=False), flush=True)
                        response = sys.stdin.buffer.readline(42 * 1024 * 1024 + 1)
                    if not response:
                        raise RuntimeError("受控网关已关闭")
                    connection.sendall(response)
                except Exception as exc:
                    connection.sendall(json.dumps({"ok": False, "error": str(exc)}).encode() + b"\n")
    threading.Thread(target=serve, daemon=True).start()


def unpack(data, directory):
    if len(data) > 30 * 1024 * 1024:
        raise ValueError("项目压缩包过大")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 5000 or sum(item.file_size for item in entries) > 128 * 1024 * 1024:
            raise ValueError("项目文件数量或大小超限")
        for item in entries:
            path = PurePosixPath(item.filename)
            mode = item.external_attr >> 16
            if path.is_absolute() or ".." in path.parts or stat.S_ISLNK(mode):
                raise ValueError("项目包含不安全的路径")
        archive.extractall(directory)


def run_check(directory, script, timeout=45):
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"}
    env["AGENT_FACTORY_GATEWAY_SOCKET"] = os.environ["AGENT_FACTORY_GATEWAY_SOCKET"]
    env["AGENT_FACTORY_GATEWAY_MODEL_CONFIGURED"] = os.environ.get("AGENT_FACTORY_GATEWAY_MODEL_CONFIGURED", "0")
    wrapped = "import sys; sys.path.insert(0, 'backend'); exec(" + repr(script) + ")"
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as error:
        def limit_files():
            resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))
        try:
            result = subprocess.run([sys.executable, "-I", "-c", wrapped], cwd=directory, env=env,
                                    stdout=output, stderr=error, timeout=timeout, preexec_fn=limit_files)
        except subprocess.TimeoutExpired:
            return 124, "", "当前检查超过时间限制，未完成验证。"
        output.seek(0)
        error.seek(0)
        return result.returncode, output.read(1024 * 1024).decode("utf-8", "replace"), error.read(1024 * 1024).decode("utf-8", "replace")


def main():
    request = json.loads(sys.stdin.buffer.readline(42 * 1024 * 1024 + 1))
    data = base64.b64decode(request["archive"], validate=True)
    start_gateway()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(os.environ["AGENT_FACTORY_GATEWAY_SOCKET"])
        connection.sendall(b'{"action":"capabilities","payload":{}}\n')
        with connection.makefile("rb") as stream:
            capabilities = json.loads(stream.readline()).get("result", {})
    os.environ["AGENT_FACTORY_GATEWAY_MODEL_CONFIGURED"] = "1" if capabilities.get("model_configured") else "0"
    with tempfile.TemporaryDirectory(prefix="project-", dir="/tmp") as temporary:
        directory = Path(temporary)
        unpack(data, directory)
        spec = json.loads((directory / "backend" / "design.json").read_text(encoding="utf-8"))
        factory = spec.get("kind") == "factory"
        inspect = FACTORY_INSPECT if factory else WORKFLOW_INSPECT
        code, output, error = run_check(directory, inspect)
        if code:
            raise RuntimeError("无法提取实际工作流图：" + error[-4000:])
        graph = json.loads(output)
        smoke = FACTORY_SMOKE if factory else WORKFLOW_SMOKE
        code, output, error = run_check(directory, smoke, timeout=100 if factory else 45)
        details = (output + "\n" + error)[-4000:]
        passed = code == 0
        coverage_complete, uncovered = (None if factory else True), []
        if passed and not factory:
            try:
                smoke_data = json.loads(output)
                coverage_complete = bool(smoke_data["branch_coverage_complete"])
                uncovered = smoke_data["uncovered_branches"]
            except (ValueError, KeyError, TypeError):
                passed, details = False, "无法读取受信任的分支覆盖检查结果。"
        if passed and not factory:
            web_code, web_output, web_error = run_check(directory, WORKFLOW_WEB)
            passed = web_code == 0
            details += "\n" + (web_output + web_error)[-2000:]
        if factory and passed:
            details += "\n已模拟需求追问和设计。"
        live_passed = False
        live_tools_passed = False
        if factory and capabilities.get("model_configured"):
            live_code, live_output, live_error = run_check(directory, FACTORY_LIVE, timeout=240)
            live_passed = live_code == 0
            details += "\n工厂真实模型检查：" + (live_output + live_error)[-1200:]
        elif not factory and (any(node.get("kind") == "llm" or node.get("tool") == "http_request" for node in spec.get("nodes", [])) or any(
                edge.get("condition") and edge["condition"] not in {"always", "otherwise"}
                and not edge["condition"].startswith(("length_gt:", "contains:")) for edge in spec.get("edges", []))):
            live_code, live_output, live_error = run_check(directory, WORKFLOW_LIVE, timeout=110)
            live_passed = live_code == 0
            live_tools_passed = live_code == 0 and any(node.get("tool") == "http_request" for node in spec.get("nodes", []))
            details += "\n真实模型检查：" + (live_output + live_error)[-1200:]
        print("AFRESULT:" + json.dumps({"nodes": graph["nodes"], "edges": graph["edges"], "mermaid": graph.get("mermaid", ""),
                          "offline_passed": passed, "output": details,
                          "live_model_passed": live_passed, "live_tools_passed": live_tools_passed,
                          "branch_coverage_complete": coverage_complete, "uncovered_branches": uncovered}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
