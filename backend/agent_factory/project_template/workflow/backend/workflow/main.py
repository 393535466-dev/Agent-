"""Minimal local web interface for the generated workflow."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import aiosqlite
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from pydantic import BaseModel

from workflow.graph import get_graph, load_spec
from agent_factory.storage import redact

ROOT = Path(__file__).resolve().parents[2]


@asynccontextmanager
async def lifespan(app: FastAPI):
    data = ROOT / ".agent-factory"
    data.mkdir(exist_ok=True)
    connection = await aiosqlite.connect(data / "workflow.sqlite")
    app.state.graph = get_graph(checkpointer=AsyncSqliteSaver(connection))
    yield
    await connection.close()


app = FastAPI(lifespan=lifespan)


class RunInput(BaseModel):
    input: str


class ReplyInput(BaseModel):
    thread_id: str
    answer: str


@app.get("/")
async def index():
    return FileResponse(ROOT / "frontend" / "index.html")


@app.get("/api/design")
async def design():
    return load_spec().model_dump()


def result_view(result, thread_id):
    interruptions = result.get("__interrupt__", ())
    if interruptions:
        return {"status": "waiting", "thread_id": thread_id, "question": interruptions[0].value,
                "history": result.get("history", [])}
    return {"status": "complete", "thread_id": thread_id, "output": result.get("output", ""),
            "history": result.get("history", [])}


@app.post("/api/run")
async def run(body: RunInput):
    thread_id = uuid4().hex
    try:
        result = await app.state.graph.ainvoke({"input": body.input, "history": []},
                                               {"configurable": {"thread_id": thread_id}})
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact(str(exc), (os.environ.get("DEEPSEEK_API_KEY", ""),))) from None
    return result_view(result, thread_id)


@app.post("/api/reply")
async def reply(body: ReplyInput):
    try:
        result = await app.state.graph.ainvoke(Command(resume=body.answer),
                                               {"configurable": {"thread_id": body.thread_id}})
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact(str(exc), (os.environ.get("DEEPSEEK_API_KEY", ""),))) from None
    return result_view(result, body.thread_id)
