export type RequirementItem = {
  id: string; label: string; status: "confirmed" | "accepted" | "pending" | "not_applicable";
  required: boolean; value: string | null; source: string; reason: string;
};
export type GraphNode = {
  id: string; label: string; kind: string; responsibility: string; prompt: string; tool: string | null;
  inputs: string[]; outputs: string[];
  tool_parameters?: Record<string, string>;
};
export type GraphEdge = { source: string; target: string; condition: string | null; description?: string };
export type ProjectSpec = {
  name: string; description: string; kind: string; ui: string; sample_input: string;
  nodes: GraphNode[]; edges: GraphEdge[];
};
export type ValidationCheck = { status: string; detail: string };
export type ValidationReport = {
  overall: string; static: ValidationCheck; graph: ValidationCheck; sandbox: ValidationCheck;
  live_model: ValidationCheck; live_tools: ValidationCheck;
  coverage?: ValidationCheck;
  repairs: Array<{ round: number; summary: string; files: string[]; result: string; previous_error?: string }>;
};
export type Session = {
  project_id: string; phase: string; messages: Array<{ role: string; content: string }>;
  assessment: { summary: string; items: RequirementItem[]; question?: string | null } | null;
  progress: { done: number; total: number; pending: RequirementItem[] } | null;
  question: string | null; spec: ProjectSpec | null; error: string | null;
  events: Array<{ kind: string; message: string }>;
  artifact_available: boolean; validation: ValidationReport | null; generation_stage: string | null;
  generation_error: string | null; design_mermaid?: string | null; actual_mermaid: string | null;
  actual_spec?: ProjectSpec | null;
  usage?: Record<string, number>;
};
