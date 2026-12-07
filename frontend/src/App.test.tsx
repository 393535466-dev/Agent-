import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import App from "./App";

const waiting = {
  project_id: "abc123", phase: "waiting", question: "谁会使用它？", error: null, spec: null,
  messages: [{ role: "user", content: "生成工作流" }, { role: "assistant", content: "谁会使用它？" }],
  assessment: { summary: "工作流生成器", items: [
    { id: "goal", label: "产品目标", status: "confirmed", required: true, value: "生成工作流", source: "user", reason: "" },
    { id: "audience", label: "目标用户", status: "pending", required: true, value: null, source: "agent", reason: "尚未说明" },
  ] },
  progress: { done: 1, total: 2, pending: [{ id: "audience", label: "目标用户" }] },
  artifact_available: false, validation: null, generation_stage: null, actual_mermaid: null, events: [], usage: {},
};

const designed = {
  ...waiting, phase: "designed", question: null,
  messages: [...waiting.messages, { role: "user", content: "产品经理" }],
  progress: { done: 2, total: 2, pending: [] },
  spec: {
    name: "需求工作流", description: "设计 Agent", kind: "workflow", ui: "对话", sample_input: "示例",
    nodes: [
      { id: "analyze", label: "分析需求", kind: "input", responsibility: "检查需求", prompt: "分析提示词", tool: null, inputs: ["原始需求"], outputs: ["结构化需求"] },
      { id: "result", label: "交付结果", kind: "output", responsibility: "输出结果", prompt: "", tool: null, inputs: [], outputs: [] },
    ],
    edges: [{ source: "analyze", target: "result", condition: null }],
  },
};

function reply(data: unknown, ok = true): Promise<Response> {
  return Promise.resolve({ ok, json: async () => data } as Response);
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("fetch", vi.fn((url: string, options?: RequestInit) => {
    if (url === "/api/health") return reply({ model_configured: true, sandbox_available: false });
    if (url === "/api/projects" && options?.method === "POST") return reply(waiting);
    if (url.endsWith("/messages")) return reply(designed);
    if (url === "/api/projects/abc123") return reply(waiting);
    return reply({ detail: "不存在" }, false);
  }));
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Agent 工厂工作台", () => {
  it("通过对话展示追问和需求完整度明细", async () => {
    render(<App />);
    fireEvent.change(screen.getByRole("textbox", { name: "产品需求" }), { target: { value: "生成工作流" } });
    fireEvent.click(screen.getByRole("button", { name: "开始分析" }));
    expect(await screen.findByText("谁会使用它？")).toBeTruthy();
    expect(screen.getByText("1 / 2")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "查看明细" }));
    expect(screen.getAllByText("目标用户")).toHaveLength(2);
    expect(screen.getByText("尚未说明")).toBeTruthy();
  });

  it("回答后展示图节点和对应职责", async () => {
    render(<App />);
    fireEvent.change(screen.getByRole("textbox", { name: "产品需求" }), { target: { value: "生成工作流" } });
    fireEvent.click(screen.getByRole("button", { name: "开始分析" }));
    await screen.findByText("谁会使用它？");
    fireEvent.change(screen.getByRole("textbox", { name: "产品需求" }), { target: { value: "产品经理" } });
    fireEvent.click(screen.getByRole("button", { name: "发送回答" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "生成并验证项目" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "分析需求" }));
    expect(screen.getByText("检查需求")).toBeTruthy();
    expect(screen.getByText("分析提示词")).toBeTruthy();
    expect(screen.getByText("原始需求")).toBeTruthy();
    expect(screen.getByText("结构化需求")).toBeTruthy();
  });

  it("新建项目后不会被先前的慢请求覆盖", async () => {
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    vi.stubGlobal("fetch", vi.fn((url: string) => url === "/api/health"
      ? reply({ model_configured: true, sandbox_available: false }) : pending));
    render(<App />);
    fireEvent.change(screen.getByRole("textbox", { name: "产品需求" }), { target: { value: "旧项目" } });
    fireEvent.click(screen.getByRole("button", { name: "开始分析" }));
    fireEvent.click(screen.getByRole("button", { name: "＋ 新建项目" }));
    await act(async () => { finish(await reply(waiting)); await pending; });
    expect(screen.queryByText("谁会使用它？")).toBeNull();
    expect(screen.getByText("把你的想法告诉我")).toBeTruthy();
  });

  it("实际图展示验证后的设计，而不是修复前的草图", async () => {
    const actual = { ...designed.spec, nodes: designed.spec.nodes.map((node, index) => index === 0
      ? { ...node, label: "修复后的节点", responsibility: "修复后的职责" } : node) };
    const done = { ...designed, phase: "passed", actual_mermaid: "flowchart TD", actual_spec: actual,
      validation: { overall: "passed", graph: { status: "passed", detail: "一致" } } };
    localStorage.setItem("agent-factory-project", "abc123");
    vi.stubGlobal("fetch", vi.fn((url: string) => url === "/api/health"
      ? reply({ model_configured: true, sandbox_available: true }) : reply(done)));
    render(<App />);
    await screen.findByRole("button", { name: "分析需求" });
    fireEvent.click(screen.getByRole("button", { name: "实际工作流" }));
    expect(screen.getByRole("button", { name: "修复后的节点" })).toBeTruthy();
    expect(screen.getByText("修复后的职责")).toBeTruthy();
  });
});

it("上传资料后可以不输入文字直接开始分析，并展示引用来源", async () => {
  const id = "a".repeat(32);
  const material = { id: "b".repeat(32), filename: "prd.md", size: 10, status: "ready", message: "", segment_count: 1 };
  const sourced = { ...waiting, project_id: id, materials: [material], assessment: { ...waiting.assessment,
    items: [{ ...waiting.assessment.items[0], source: "document", evidence: [{ segment_id: "x", filename: "prd.md", path: "prd.md", locator: "第 1 行", quote: "生成日报" }] }] } };
  vi.stubGlobal("fetch", vi.fn((url: string, options?: RequestInit) => {
    if (url === "/api/health") return reply({ model_configured: true, sandbox_available: true });
    if (url === "/api/materials/drafts") return reply({ project_id: id });
    if (url === `/api/materials/${id}/files/batch`) return reply({ project_id: id, materials: [material], project: null });
    if (url === "/api/projects" && options?.method === "POST") return reply(sourced);
    return reply({ detail: "不存在" }, false);
  }));
  render(<App />);
  fireEvent.change(screen.getByLabelText("上传资料"), { target: { files: [new File(["生成日报"], "prd.md", { type: "text/markdown" })] } });
  await screen.findByText("prd.md");
  fireEvent.click(screen.getByRole("button", { name: "开始分析" }));
  await screen.findByText("谁会使用它？");
  fireEvent.click(screen.getByRole("button", { name: "查看明细" }));
  expect(screen.getByText(/第 1 行/)).toBeTruthy();
  expect(screen.getByText(/生成日报/)).toBeTruthy();
});

it("在线识别前需要明确确认发送原文件", async () => {
  const id = "c".repeat(32); const fileId = "d".repeat(32);
  const material = { id: fileId, filename: "scan.pdf", size: 10, status: "needs_ocr", message: "需要识别", segment_count: 0 };
  const fetchMock = vi.fn((url: string, options?: RequestInit) => {
    if (url === "/api/health") return reply({ model_configured: true, sandbox_available: true });
    if (url === "/api/materials/drafts") return reply({ project_id: id });
    if (url === `/api/materials/${id}/files/batch`) return reply({ materials: [material], project: null });
    if (url.endsWith("/online") && options?.method === "POST") return reply({ status: "processing" });
    if (url === `/api/materials/${id}`) return reply({ materials: [material], processing: false });
    return reply({ detail: "不存在" }, false);
  });
  vi.stubGlobal("fetch", fetchMock);
  const confirmation = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(<App />);
  fireEvent.change(screen.getByLabelText("上传资料"), { target: { files: [new File(["x"], "scan.pdf")] } });
  await screen.findByText("scan.pdf");
  fireEvent.click(screen.getByRole("button", { name: "在线识别文字" }));
  expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/online"))).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "在线识别文字" }));
  await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/online"))).toBe(true));
  confirmation.mockRestore();
});

it("节点详情显示写入工具声明与模拟状态", async () => {
  const business = { id: "ticket", name: "创建工单", effect: "write", method: "POST", endpoint_env: "TICKET_API_URL", credential_env: "TICKET_API_TOKEN", status: "planned", test_environment: false, requires_consent: true };
  const withTool = { ...designed, spec: { ...designed.spec, business_tools: [business], nodes: designed.spec.nodes.map((node, i) => i ? node : { ...node, tool: "business_write", tool_parameters: { business_tool_id: "ticket" } }) } };
  localStorage.setItem("agent-factory-project", "abc123");
  vi.stubGlobal("fetch", vi.fn((url: string) => url === "/api/health" ? reply({ model_configured: true, sandbox_available: true }) : reply(withTool)));
  render(<App />);
  await screen.findByRole("button", { name: "分析需求" });
  expect(screen.getByText(/TICKET_API_URL/)).toBeTruthy();
  expect(screen.getByText(/仅模拟/)).toBeTruthy();
});

it("切换新项目后，迟到的资料范围请求不会恢复旧任务", async () => {
  const id = "e".repeat(32), fileId = "f".repeat(32);
  const material = { id: fileId, filename: "prd.md", size: 10, status: "ready", message: "", segment_count: 1 };
  let finish!: (value: Response) => void;
  const pending = new Promise<Response>((resolve) => { finish = resolve; });
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    if (url === "/api/health") return reply({ model_configured: true, sandbox_available: true });
    if (url === "/api/materials/drafts") return reply({ project_id: id });
    if (url === `/api/materials/${id}/files/batch`) return reply({ materials: [material], project: null });
    if (url.endsWith("/inclusion")) return pending;
    return reply({ detail: "不存在" }, false);
  }));
  render(<App />);
  fireEvent.change(screen.getByLabelText("上传资料"), { target: { files: [new File(["x"], "prd.md")] } });
  await screen.findByText("prd.md");
  fireEvent.click(screen.getByRole("button", { name: "跳过此资料" }));
  fireEvent.click(screen.getByRole("button", { name: "＋ 新建项目" }));
  await act(async () => { finish(await reply({ materials: [material], project: waiting })); await pending; });
  expect(screen.queryByText("prd.md")).toBeNull();
  expect(screen.getByText("把你的想法告诉我")).toBeTruthy();
});

it("引用可打开超过前二十段的对应完整原文", async () => {
  const id = "a".repeat(32), fileId = "b".repeat(32);
  const material = { id: fileId, filename: "prd.md", size: 10, status: "ready", message: "", segment_count: 25 };
  const sourced = { ...waiting, project_id: id, materials: [material], assessment: { ...waiting.assessment,
    items: [{ ...waiting.assessment.items[0], source: "document", evidence: [{ material_id: fileId, segment_id: "deep", filename: "prd.md", path: "prd.md", locator: "第 25 行", quote: "关键验收" }] }] } };
  const segments = Array.from({ length: 24 }, (_, i) => ({ id: `s${i}`, path: "prd.md", locator: `第 ${i + 1} 行`, text: "普通片段" }));
  segments.push({ id: "deep", path: "prd.md", locator: "第 25 行", text: "前文".repeat(300) + "关键验收" });
  localStorage.setItem("agent-factory-project", id);
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    if (url === "/api/health") return reply({ model_configured: true, sandbox_available: true });
    if (url.endsWith("/sources")) return reply({ status: "ready", segments, skipped: [], missing_locations: [], message: "", visual_warning: false });
    return reply(sourced);
  }));
  render(<App />);
  await screen.findByText("prd.md");
  fireEvent.click(screen.getByRole("button", { name: "查看明细" }));
  fireEvent.click(screen.getByRole("button", { name: /第 25 行/ }));
  await waitFor(() => expect(screen.getByText(/前文前文前文/).textContent).toContain("关键验收"));
});
