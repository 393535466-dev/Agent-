"""Shared, validated data types for the factory."""

from typing import Literal

from pydantic import BaseModel, Field

from agent_factory.business_tools import BusinessToolSpec


RequirementStatus = Literal["confirmed", "accepted", "pending", "not_applicable"]


class EvidenceReference(BaseModel):
    material_id: str = ""
    segment_id: str
    filename: str
    path: str
    locator: str
    quote: str = Field(default="", max_length=500)
    kind: str = "text"


class RequirementItem(BaseModel):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    status: RequirementStatus
    required: bool = True
    value: str | None = None
    source: str = "agent"
    reason: str = ""
    evidence: list[EvidenceReference] = Field(default_factory=list)
    user_quote: str = Field(default="", max_length=500)


class Progress(BaseModel):
    done: int
    total: int
    pending: list[RequirementItem]


class Message(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str


class RequirementAssessment(BaseModel):
    summary: str
    items: list[RequirementItem]
    question: str | None = None


class GraphNode(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    label: str = Field(min_length=1)
    kind: Literal["input", "llm", "tool", "router", "human", "output"]
    responsibility: str = Field(min_length=1)
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    prompt: str = ""
    tool: str | None = None
    tool_parameters: dict[str, str] = Field(default_factory=dict)
    code: str = Field(default="", max_length=20_000)


class GraphEdge(BaseModel):
    source: str
    target: str
    condition: str | None = None
    description: str = ""


class WorkflowTestCase(BaseModel):
    name: str = Field(min_length=1)
    input: str
    expected_nodes: list[str] = Field(default_factory=list)
    expected_output_contains: str | None = None


class ProjectSpec(BaseModel):
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    kind: Literal["workflow", "factory"] = "workflow"
    ui: str = "对话、工作流与运行结果"
    sample_input: str = "示例输入"
    state_fields: list[str] = Field(default_factory=list)
    test_cases: list[WorkflowTestCase] = Field(default_factory=list, max_length=4)
    business_tools: list[BusinessToolSpec] = Field(default_factory=list, max_length=30)
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class SessionEvent(BaseModel):
    kind: str
    message: str


class SessionView(BaseModel):
    project_id: str
    phase: str
    messages: list[Message] = Field(default_factory=list)
    assessment: RequirementAssessment | None = None
    progress: Progress | None = None
    question: str | None = None
    spec: ProjectSpec | None = None
    error: str | None = None
    events: list[SessionEvent] = Field(default_factory=list)
    validation: dict | None = None
    output_path: str | None = None
    material_version: int = 0
    material_analysis: dict | None = None
