"""Compile the supported declarative workflow into a real LangGraph."""

from __future__ import annotations

import ast
import asyncio
import json
import operator
import os
from collections import defaultdict, deque
from typing import Annotated, Any, Awaitable, Callable, TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agent_factory.models import GraphEdge, GraphNode, ProjectSpec
from agent_factory.business_tools import simulate_business_tool
from agent_factory.gateway import gateway_available, request_gateway


class WorkflowState(TypedDict, total=False):
    input: str
    value: str
    output: str
    route: str
    character_count: int
    history: Annotated[list[dict[str, Any]], operator.add]


ModelCall = Callable[[str, str], Awaitable[str]]
SAFE_BUILTINS = ("abs", "all", "any", "bool", "dict", "enumerate", "float", "int", "isinstance", "len", "list",
                 "max", "min", "range", "reversed", "round", "set", "sorted", "str", "sum", "tuple", "zip",
                 "Exception", "KeyError", "TypeError", "ValueError")


def validate_custom_code(source: str) -> None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        raise ValueError("自定义节点代码语法无效。") from None
    if (len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef)
            or tree.body[0].name != "process" or tree.body[0].decorator_list
            or [arg.arg for arg in tree.body[0].args.args] != ["value", "original_input"]
            or tree.body[0].args.vararg or tree.body[0].args.kwarg or tree.body[0].args.kwonlyargs
            or tree.body[0].args.defaults):
        raise ValueError("自定义节点必须提供 process(value, original_input) 函数。")
    forbidden = (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.ClassDef, ast.AsyncFunctionDef,
                 ast.With, ast.AsyncWith, ast.Lambda, ast.While)
    names = {"open", "exec", "eval", "compile", "globals", "locals", "input", "breakpoint", "getattr",
             "setattr", "delattr", "vars", "dir", "__import__", "help"}
    parts = list(ast.walk(tree))
    if len(parts) > 1000 or any(isinstance(part, forbidden) or
        (isinstance(part, ast.Name) and (part.id in names or part.id.startswith("__"))) or
        (isinstance(part, ast.Attribute) and part.attr.startswith("_")) for part in parts):
        raise ValueError("自定义节点只能进行受限的文本或数据处理。")
    defined = {arg.arg for part in parts if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) for arg in part.args.args}
    defined.update(part.id for part in parts if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store))
    defined.update(SAFE_BUILTINS)
    defined.add("process")
    unknown = sorted({part.id for part in parts if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Load)} - defined)
    if unknown:
        raise ValueError("自定义节点使用了不支持的名称：" + ", ".join(unknown[:5]))


def run_custom_code(source: str, value: str, original_input: str) -> str:
    validate_custom_code(source)
    builtins = __import__("builtins")
    scope = {"__builtins__": {name: getattr(builtins, name) for name in SAFE_BUILTINS}}
    exec(compile(source, "<custom-node>", "exec"), scope)
    result = scope["process"](value, original_input)
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    if len(text) > 20_000:
        raise ValueError("自定义节点输出过大。")
    return text


def validate_workflow(spec: ProjectSpec) -> None:
    nodes = {node.id: node for node in spec.nodes}
    if len(nodes) != len(spec.nodes) or not nodes:
        raise ValueError("工作流节点必须存在且标识不能重复。")
    if any(set(case.expected_nodes) - set(nodes) for case in spec.test_cases):
        raise ValueError("验收样例引用了不存在的节点。")
    if len([node for node in spec.nodes if node.kind == "input"]) != 1:
        raise ValueError("工作流必须有且只有一个输入节点。")
    if not any(node.kind == "output" for node in spec.nodes):
        raise ValueError("工作流至少需要一个输出节点。")
    tools = {tool.id: tool for tool in spec.business_tools}
    if len(tools) != len(spec.business_tools):
        raise ValueError("业务工具标识不能重复。")
    for node in spec.nodes:
        if node.kind == "tool" and node.tool == "business_write":
            contract = tools.get(node.tool_parameters.get("business_tool_id", ""))
            if not contract or contract.effect != "write":
                raise ValueError("模拟写入节点必须引用写入类业务工具声明。")
    outgoing: dict[str, list[GraphEdge]] = defaultdict(list)
    for edge in spec.edges:
        if edge.source not in nodes or edge.target not in nodes:
            raise ValueError("工作流边引用了不存在的节点。")
        outgoing[edge.source].append(edge)
    for node in spec.nodes:
        if node.kind == "tool" and node.tool == "custom_python":
            validate_custom_code(node.code)
        edges = outgoing[node.id]
        if node.kind == "output" and edges:
            raise ValueError("输出节点不能继续连接其他节点。")
        if node.kind != "output" and not edges:
            raise ValueError(f"节点 {node.id} 没有后续连接。")
        if node.kind == "router":
            conditions = [edge.condition for edge in edges]
            if len(edges) < 2 or any(not condition for condition in conditions) or len(set(conditions)) != len(conditions):
                raise ValueError(f"分支节点 {node.id} 需要不同的明确条件。")
        elif len(edges) > 1:
            raise ValueError(f"多条出口需要使用分支节点：{node.id}。")
        elif edges and edges[0].condition not in (None, "always"):
            raise ValueError(f"有条件的连线需要使用分支节点：{node.id}。")
    start = next(node.id for node in spec.nodes if node.kind == "input")
    seen = {start}
    queue = deque([start])
    while queue:
        for edge in outgoing[queue.popleft()]:
            if edge.target not in seen:
                seen.add(edge.target)
                queue.append(edge.target)
    if seen != set(nodes):
        raise ValueError("存在无法从输入节点到达的工作流节点。")


async def _call_model(prompt: str, value: str) -> str:
    if gateway_available():
        try:
            data = await asyncio.to_thread(request_gateway, "model", {"messages": [
                {"role": "system", "content": prompt}, {"role": "user", "content": value}]})
            return str(data["choices"][0]["message"]["content"])
        except (RuntimeError, OSError, ValueError, KeyError, IndexError, TypeError):
            raise RuntimeError("受控模型代理不可用或已达到调用限制。") from None
    proxy_url = os.environ.get("MODEL_PROXY_URL")
    base_url = (proxy_url or os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")).rstrip("/")
    credential = os.environ.get("MODEL_PROXY_TOKEN") if proxy_url else os.environ.get("DEEPSEEK_API_KEY")
    if not credential:
        raise RuntimeError("模型凭据未配置；请参照运行说明配置。")
    async with httpx.AsyncClient(base_url=base_url, timeout=90.0, follow_redirects=False) as client:
        response = await client.post(
            "/chat/completions", headers={"Authorization": f"Bearer {credential}"},
            json={"model": os.environ.get("DEEPSEEK_MODEL", "deepseek-flash"), "messages": [
                {"role": "system", "content": prompt}, {"role": "user", "content": value},
            ], "thinking": {"type": "disabled"}, "max_tokens": 8192},
        )
    if not response.is_success:
        raise RuntimeError(f"模型调用失败（HTTP {response.status_code}）。")
    try:
        return str(response.json()["choices"][0]["message"]["content"])
    except (ValueError, KeyError, IndexError, TypeError):
        raise RuntimeError("模型返回了无法读取的结果。") from None


async def _route_for(state: WorkflowState, edges: list[GraphEdge], model_call: ModelCall) -> str:
    fallback = None
    for edge in edges:
        condition = edge.condition or ""
        if condition == "otherwise":
            fallback = condition
        elif condition == "always":
            return condition
        elif condition.startswith("length_gt:"):
            try:
                if len(state.get("input", "")) > int(condition.split(":", 1)[1]):
                    return condition
            except ValueError:
                raise ValueError("长度分支条件无效。") from None
        elif condition.startswith("contains:") and condition.split(":", 1)[1] in state.get("value", ""):
            return condition
    explicit = [edge.condition for edge in edges if edge.condition and not edge.condition.startswith(("length_gt:", "contains:")) and edge.condition != "otherwise"]
    if explicit:
        choice = await model_call(
            "只输出一个最适合当前输入的分支名称，不要输出其他内容。可选分支：" + json.dumps(explicit, ensure_ascii=False),
            state.get("value", state.get("input", "")),
        )
        if choice.strip() in explicit:
            return choice.strip()
    if fallback is not None:
        return fallback
    raise ValueError("没有分支条件匹配当前输入。")


def build_workflow(spec: ProjectSpec, *, model_call: ModelCall | None = None, checkpointer: Any = None):
    validate_workflow(spec)
    use_model = model_call or _call_model
    outgoing: dict[str, list[GraphEdge]] = defaultdict(list)
    for edge in spec.edges:
        outgoing[edge.source].append(edge)
    builder = StateGraph(WorkflowState)

    def make_node(node: GraphNode):
        async def execute(state: WorkflowState) -> dict[str, Any]:
            event = {"node": node.id, "label": node.label}
            value = state.get("value", state.get("input", ""))
            if node.kind == "input":
                return {"value": state.get("input", ""), "history": [event]}
            if node.kind == "tool":
                if node.tool == "custom_python":
                    return {"value": run_custom_code(node.code, value, state.get("input", "")), "history": [event]}
                if node.tool == "count_text":
                    count = len(state.get("input", ""))
                    return {"value": str(count), "character_count": count, "history": [event]}
                if node.tool == "business_write":
                    contract = next(tool for tool in spec.business_tools if tool.id == node.tool_parameters["business_tool_id"])
                    simulated = simulate_business_tool(contract, {"input": value})
                    event["status"] = "simulated"
                    return {"value": json.dumps(simulated, ensure_ascii=False), "history": [event]}
                if node.tool == "http_request":
                    if gateway_available():
                        try:
                            response = await asyncio.to_thread(request_gateway, "business", {"input": value})
                            return {"value": str(response["body"]), "history": [event]}
                        except (RuntimeError, OSError, ValueError, KeyError, TypeError):
                            raise RuntimeError("业务工具代理未配置或调用失败。") from None
                    endpoint = os.environ.get("BUSINESS_PROXY_URL")
                    if not endpoint:
                        raise RuntimeError("业务工具尚未配置受控代理。")
                    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
                        response = await client.get(endpoint, params={"input": value})
                    if not response.is_success:
                        raise RuntimeError(f"业务工具请求失败（HTTP {response.status_code}）。")
                    return {"value": response.text, "history": [event]}
                raise RuntimeError(f"工具 {node.tool or node.label} 尚未实现或配置。")
            if node.kind == "llm":
                model_input = value
                if "character_count" in state:
                    model_input = json.dumps({"original_input": state.get("input", ""), "current_value": value,
                                              "character_count": state["character_count"]}, ensure_ascii=False)
                return {"value": await use_model(node.prompt or node.responsibility, model_input), "history": [event]}
            if node.kind == "router":
                route = await _route_for(state, outgoing[node.id], use_model)
                event["route"] = route
                return {"route": route, "history": [event]}
            if node.kind == "human":
                answer = interrupt({"question": node.prompt or node.responsibility})
                return {"value": str(answer), "history": [event]}
            return {"output": f"{node.label}：{value}", "history": [event]}
        return execute

    for node in spec.nodes:
        builder.add_node(node.id, make_node(node))
    first = next(node.id for node in spec.nodes if node.kind == "input")
    builder.add_edge(START, first)
    for node in spec.nodes:
        edges = outgoing[node.id]
        if node.kind == "output":
            builder.add_edge(node.id, END)
        elif node.kind == "router":
            builder.add_conditional_edges(node.id, lambda state: state["route"], {edge.condition: edge.target for edge in edges})
        else:
            builder.add_edge(node.id, edges[0].target)
    return builder.compile(checkpointer=checkpointer)
