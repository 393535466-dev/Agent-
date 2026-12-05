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
