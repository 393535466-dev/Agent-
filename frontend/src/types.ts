export type Evidence = { material_id?: string; segment_id: string; filename: string; path: string; locator: string; quote: string; kind?: string };
export type Material = { id: string; filename: string; size: number; status: string; message: string; segment_count: number; included?: boolean; acknowledged_missing?: boolean; online_status?: string | null; online_message?: string; online_mode?: string | null };
export type MaterialSources = { status: string; segments: Array<{ id: string; path: string; locator: string; text: string }>; skipped: Array<{path: string; reason: string}>; missing_locations: string[]; message: string; visual_warning: boolean };
export type RequirementItem = {
  id: string; label: string; status: "confirmed" | "accepted" | "pending" | "not_applicable";
  required: boolean; value: string | null; source: string; reason: string; evidence?: Evidence[];
};
export type GraphNode = {
  id: string; label: string; kind: string; responsibility: string; prompt: string; tool: string | null;
  inputs: string[]; outputs: string[];
  tool_parameters?: Record<string, string>;
};
export type GraphEdge = { source: string; target: string; condition: string | null; description?: string };
export type BusinessTool = { id: string; name: string; description: string; effect: "read" | "write"; method: string;
  endpoint_env: string; credential_env: string | null; status: string; test_environment: boolean; requires_consent: boolean;
  parameter_schema?: Record<string, unknown>; idempotency_notes?: string; audit_notes?: string };
export type ProjectSpec = {
  name: string; description: string; kind: string; ui: string; sample_input: string;
  nodes: GraphNode[]; edges: GraphEdge[]; business_tools?: BusinessTool[];
};
export type ValidationCheck = { status: string; detail: string };
export type ValidationReport = {
  overall: string; static: ValidationCheck; graph: ValidationCheck; sandbox: ValidationCheck;
  live_model: ValidationCheck; live_tools: ValidationCheck;
  coverage?: ValidationCheck; requirements?: ValidationCheck;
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
  usage?: Record<string, number>; materials?: Material[]; material_version?: number; online_processing?: boolean;
  material_analysis?: { unprocessed: string[]; processed_segments: number; total_segments: number; invalid_citations: number } | null;
};
