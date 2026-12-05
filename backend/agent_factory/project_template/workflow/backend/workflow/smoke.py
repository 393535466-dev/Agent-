"""Run an explicitly simulated model check; this does not verify a live API."""

import asyncio
import json

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from agent_factory.workflow_compiler import build_workflow
from workflow.graph import load_spec


async def fake_model(prompt: str, value: str) -> str:
    return "模拟结果：" + value


async def main():
    spec = load_spec()
    graph = build_workflow(spec, model_call=fake_model, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "offline-smoke"}, "recursion_limit": 40}
    result = await graph.ainvoke({"input": spec.sample_input, "history": []}, config)
    for _ in range(5):
        if not result.get("__interrupt__"):
            break
        result = await graph.ainvoke(Command(resume="示例回答"), config)
    if result.get("__interrupt__") or "output" not in result:
        raise RuntimeError("模拟运行未到达输出节点。")
    print(json.dumps({"status": "passed", "mode": "simulated", "history": result.get("history", []),
                      "output": result["output"]}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
