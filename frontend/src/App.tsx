import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import GraphCanvas from "./GraphCanvas";
import type { Evidence, Material, MaterialSources, RequirementItem, Session, ValidationCheck } from "./types";
import "./style.css";

const statusNames: Record<string, string> = {
  waiting: "等待补充", designing: "正在设计", designed: "设计已生成", generating: "正在生成",
  passed: "全部通过", partial: "部分通过", blocked: "等待配置", failed: "验证未通过",
  error: "需要处理", interrupted: "任务已中断", analyzing: "正在分析",
  not_run: "未运行", skipped: "不适用",
};
const itemNames: Record<string, string> = { confirmed: "已明确", accepted: "已采用建议", pending: "待补充", not_applicable: "不适用" };

async function getJson<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "请求失败，请重试。");
  return data as T;
}

function Completeness({ project, onEvidence }: { project: Session | null; onEvidence: (source: Evidence) => void }) {
  const [expanded, setExpanded] = useState(false);
  const progress = project?.progress;
  const pending = progress?.pending?.[0];
  const percent = progress && progress.total > 0 ? Math.round(progress.done * 100 / progress.total) : 0;
  return <div className="completeness">
    <div className="completeness-head"><span>需求完整度</span><strong>{progress ? `${progress.done} / ${progress.total}` : "尚未评估"}</strong>{progress && <small>项已明确</small>}</div>
    <div className="progress-track" aria-label={`需求完整度 ${percent}%`}><span style={{ width: `${percent}%` }} /></div>
    <div className="completeness-bottom"><span>{pending ? <><b>待补充</b>　{pending.label}</> : progress ? "关键需求已明确" : "输入需求后开始评估"}</span>
      <button type="button" className="text-button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? "收起明细" : "查看明细"}</button></div>
    {expanded && <div className="requirements-list">
      {project?.assessment?.items?.length ? project.assessment.items.map((item: RequirementItem) => <div className="requirement" key={item.id}>
        <span className={`requirement-icon ${item.status}`}>{item.status === "pending" ? "·" : "✓"}</span>
        <div><strong>{item.label}</strong><p>{item.value || item.reason || "等待补充"}</p>{item.reason && item.value && <p>{item.reason}</p>}{item.evidence?.map((source) => <button type="button" className="evidence evidence-link" onClick={() => onEvidence(source)} key={`${source.segment_id}-${source.quote}`}>{source.kind === "source_code" ? "源码现状 · " : source.kind === "ocr" ? "OCR 识别 · " : source.kind === "visual_inference" ? "图像推断 · " : "资料原文 · "}{source.filename}{source.path !== source.filename ? ` · ${source.path}` : ""} · {source.locator}：<q>{source.quote}</q></button>)}</div><small>{itemNames[item.status]}</small>
      </div>) : <p className="muted small">还没有可查看的需求项目。</p>}
    </div>}
  </div>;
}

function Check({ label, check }: { label: string; check: ValidationCheck }) {
  return <div className="check-row"><span className={`check-dot ${check.status}`} /><div><strong>{label}</strong><p>{check.detail}</p></div><span className={`check-status ${check.status}`}>{statusNames[check.status] ?? (check.status === "passed" ? "通过" : check.status)}</span></div>;
}

export default function App() {
  const [project, setProject] = useState<Session | null>(null);
  const [input, setInput] = useState("");
  const [draftId, setDraftId] = useState<string | null>(null);
  const [materials, setMaterials] = useState<Material[]>([]);
  const [sourceDetails, setSourceDetails] = useState<Record<string, MaterialSources>>({});
  const [openSource, setOpenSource] = useState<string | null>(null);
  const [sourceFocus, setSourceFocus] = useState<string | null>(null);
  const sourceRef = useRef<HTMLDivElement | null>(null);
  const [onlineBusy, setOnlineBusy] = useState(false);
  const [busy, setBusy] = useState(false);
  const [clientError, setClientError] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [graphMode, setGraphMode] = useState<"design" | "actual">("design");
  const [showRuns, setShowRuns] = useState(false);
  const [health, setHealth] = useState<{ model_configured: boolean; sandbox_available: boolean; model?: string; service?: string } | null>(null);
  const requestEpoch = useRef(0);

  useEffect(() => {
    let active = true;
    const epoch = requestEpoch.current;
    getJson<{ model_configured: boolean; sandbox_available: boolean; model?: string; service?: string }>("/api/health").then((result) => { if (active) setHealth(result); }).catch(() => {});
    const requested = new URLSearchParams(window.location.search).get("project");
    const existing = requested && /^[a-f0-9]{32}$/.test(requested) ? requested : localStorage.getItem("agent-factory-project");
    if (existing) getJson<Session>(`/api/projects/${existing}`).then((result) => {
      if (active && epoch === requestEpoch.current) { setProject(result); setMaterials(result.materials || []); setOnlineBusy(!!result.online_processing); localStorage.setItem("agent-factory-project", existing); }
    }).catch(() => { if (epoch === requestEpoch.current) localStorage.removeItem("agent-factory-project"); });
    if (!existing) {
      const draft = localStorage.getItem("agent-factory-draft");
      if (draft && /^[a-f0-9]{32}$/.test(draft)) getJson<{ materials: Material[]; processing: boolean }>(`/api/materials/${draft}`).then((result) => {
        if (active && epoch === requestEpoch.current) { setDraftId(draft); setMaterials(result.materials); setOnlineBusy(result.processing); }
      }).catch(() => { localStorage.removeItem("agent-factory-draft"); });
    }
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!project || project.phase !== "generating") return;
    const id = project.project_id;
    let active = true;
    const timer = window.setInterval(() => {
      getJson<Session>(`/api/projects/${id}`).then((result) => { if (active) setProject(result); }).catch((error: Error) => { if (active) setClientError(error.message); });
    }, 1200);
    return () => { active = false; window.clearInterval(timer); };
  }, [project?.phase, project?.project_id]);

  useEffect(() => {
    if (!onlineBusy) return;
    const id = project?.project_id || draftId;
    if (!id) return;
    let active = true;
    const poll = async () => {
      try {
        if (project) {
          const next = await getJson<Session>(`/api/projects/${id}`);
          if (active) { setProject(next); setMaterials(next.materials || []); setOnlineBusy(!!next.online_processing); }
        } else {
          const next = await getJson<{materials: Material[]; processing: boolean}>(`/api/materials/${id}`);
          if (active) { setMaterials(next.materials); setOnlineBusy(next.processing); }
        }
      } catch (error) { if (active) { setOnlineBusy(false); setClientError(error instanceof Error ? error.message : "读取识别状态失败。"); } }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 1400);
    return () => { active = false; window.clearInterval(timer); };
  }, [onlineBusy, project?.project_id, draftId]);

  async function send(event: FormEvent) {
    event.preventDefault();
    if ((!input.trim() && (project || !materials.length)) || busy || onlineBusy || project?.phase === "generating") return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try {
      const url = project ? `/api/projects/${project.project_id}/messages` : "/api/projects";
      const body = project ? { message: input.trim() } : { request: input.trim(), project_id: draftId };
      const next = await getJson<Session>(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (epoch !== requestEpoch.current) return;
      setProject(next); setMaterials(next.materials || []); setDraftId(null); localStorage.removeItem("agent-factory-draft"); setInput(""); setGraphMode("design"); setSelectedId(null);
      localStorage.setItem("agent-factory-project", next.project_id);
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "请求失败。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  async function uploadFiles(files: FileList | File[]) {
    if (!files.length || busy || onlineBusy || project?.phase === "generating") return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try {
      let id = project?.project_id || draftId;
      if (!id) {
        id = (await getJson<{project_id: string}>("/api/materials/drafts", { method: "POST" })).project_id;
        if (epoch !== requestEpoch.current) return;
        setDraftId(id); localStorage.setItem("agent-factory-draft", id);
      }
      const form = new FormData();
      for (const file of Array.from(files)) form.append("files", file);
      const result = await getJson<{ materials: Material[]; project: Session | null }>(`/api/materials/${id}/files/batch`, { method: "POST", body: form });
      if (epoch !== requestEpoch.current) return;
      setMaterials(result.materials);
      if (result.project) { setProject(result.project); setGraphMode("design"); setSelectedId(null); }
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "上传失败。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  async function removeMaterial(material: Material) {
    const id = project?.project_id || draftId;
    if (!id || busy || onlineBusy) return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try {
      const result = await getJson<{ materials: Material[]; project: Session | null }>(`/api/materials/${id}/files/${material.id}`, { method: "DELETE" });
      if (epoch !== requestEpoch.current) return;
      setMaterials(result.materials); setOpenSource(null);
      if (result.project) { setProject(result.project); setGraphMode("design"); setSelectedId(null); }
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "移除失败。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  async function showSources(material: Material, focus?: string) {
    if (openSource === material.id && !focus) { setOpenSource(null); setSourceFocus(null); return; }
    const id = project?.project_id || draftId;
    if (!id) return;
    const epoch = requestEpoch.current;
    try {
      const result = await getJson<MaterialSources>(`/api/materials/${id}/files/${material.id}/sources`);
      if (epoch !== requestEpoch.current) return;
      setSourceDetails((previous) => ({ ...previous, [material.id]: result })); setOpenSource(material.id); setSourceFocus(focus || null);
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "无法读取来源。"); }
  }

  function showEvidence(source: Evidence) {
    const matches = materials.filter((item) => source.material_id ? item.id === source.material_id : item.filename === source.filename);
    if (matches.length === 1) void showSources(matches[0], source.segment_id);
    else setClientError("无法定位该引用对应的资料，请重新分析。");
  }

  useEffect(() => { if (sourceFocus) sourceRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" }); }, [sourceFocus, openSource]);

  async function toggleInclusion(material: Material) {
    const id = project?.project_id || draftId;
    if (!id || busy || onlineBusy) return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try {
      const result = await getJson<{ materials: Material[]; project: Session | null }>(`/api/materials/${id}/files/${material.id}/inclusion`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ included: material.included === false }) });
      if (epoch !== requestEpoch.current) return;
      setMaterials(result.materials); if (result.project) { setProject(result.project); setGraphMode("design"); }
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "无法修改资料范围。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  async function acknowledgeMissing(material: Material) {
    const id = project?.project_id || draftId;
    if (!id || busy || onlineBusy) return;
    const acknowledge = !material.acknowledged_missing;
    if (acknowledge && !window.confirm("未处理部分不会参与资料分析。请先在对话中补充所需信息，或确认本次跳过这些内容。继续吗？")) return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try {
      const result = await getJson<{ materials: Material[]; project: Session | null }>(`/api/materials/${id}/files/${material.id}/coverage`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ acknowledge }) });
      if (epoch !== requestEpoch.current) return;
      setMaterials(result.materials); if (result.project) setProject(result.project);
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "无法更新资料覆盖状态。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  async function startOnline(material: Material, mode: "ocr" | "visual") {
    const id = project?.project_id || draftId;
    if (!id || busy || onlineBusy) return;
    const epoch = requestEpoch.current;
    const purpose = mode === "ocr" ? "在线识别文字" : "在线理解图表";
    if (!window.confirm(`${purpose}会把「${material.filename}」的原文件发送至 DeepSeek，可能产生按页及模型用量费用。图文识别文件设置一小时过期，并在完成后请求删除。确认继续吗？`)) return;
    setBusy(true); setClientError("");
    try {
      await getJson(`/api/materials/${id}/files/${material.id}/online`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode, confirm_upload: true }) });
      if (epoch !== requestEpoch.current) return;
      setMaterials((previous) => previous.map((item) => item.id === material.id ? { ...item, status: "processing", online_status: "processing" } : item));
      if (project) setProject({ ...project, phase: "waiting", spec: null, artifact_available: false, validation: null });
      setOnlineBusy(true); setOpenSource(null);
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "在线识别启动失败。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  async function skipOnline(material: Material) {
    const id = project?.project_id || draftId;
    if (!id || busy || onlineBusy) return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try {
      const result = await getJson<{ materials: Material[]; project: Session | null }>(`/api/materials/${id}/files/${material.id}/online/skip`, { method: "POST" });
      if (epoch !== requestEpoch.current) return;
      setMaterials(result.materials); if (result.project) setProject(result.project);
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "无法跳过识别。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  async function deleteProject() {
    const id = project?.project_id || draftId;
    if (!id || busy || onlineBusy || project?.phase === "generating") return;
    if (!window.confirm("删除当前任务及本地附件、对话和生成结果？已经下载的项目不会被删除。")) return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try { await getJson(`/api/projects/${id}`, { method: "DELETE" }); if (epoch === requestEpoch.current) newProject(); }
    catch (error) { if (epoch === requestEpoch.current) { setClientError(error instanceof Error ? error.message : "删除失败。"); setBusy(false); } }
  }

  async function confirmAcceptance() {
    if (!project || busy || onlineBusy) return;
    if (!window.confirm("请确认你已逐项人工核对需求和验收结果。此确认不是自动验证。")) return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try {
      const next = await getJson<Session>(`/api/projects/${project.project_id}/acceptance`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ confirm_reviewed: true }) });
      if (epoch === requestEpoch.current) setProject(next);
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "确认失败。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  async function generate() {
    if (!project || busy || onlineBusy) return;
    const epoch = requestEpoch.current;
    setBusy(true); setClientError("");
    try {
      await getJson(`/api/projects/${project.project_id}/generate`, { method: "POST" });
      if (epoch !== requestEpoch.current) return;
      setProject({ ...project, phase: "generating", generation_stage: "准备生成" });
      setShowRuns(true);
    } catch (error) { if (epoch === requestEpoch.current) setClientError(error instanceof Error ? error.message : "生成失败。"); }
    finally { if (epoch === requestEpoch.current) setBusy(false); }
  }

  function newProject() { requestEpoch.current += 1; localStorage.removeItem("agent-factory-project"); localStorage.removeItem("agent-factory-draft"); setDraftId(null); setMaterials([]); setOnlineBusy(false); setOpenSource(null); setSourceFocus(null); setSourceDetails({}); window.history.replaceState(null, "", window.location.pathname); setProject(null); setInput(""); setBusy(false); setClientError(""); setSelectedId(null); setGraphMode("design"); }
  const actualAvailable = project?.validation?.graph.status === "passed" && !!project.actual_mermaid && !!project.actual_spec;
  const spec = graphMode === "actual" && actualAvailable ? project?.actual_spec : project?.spec;
  const selected = spec?.nodes.find((node) => node.id === selectedId) ?? spec?.nodes[0] ?? null;
  const businessTool = spec?.business_tools?.find((tool) => tool.id === selected?.tool_parameters?.business_tool_id);
  const canGenerate = !!spec && project?.phase !== "generating" && !onlineBusy;
  const title = project?.assessment?.summary || spec?.name || "未命名项目";

  return <div className="app-shell">
    <header className="topbar">
      <div className="brand"><span className="brand-mark">✦</span><span>Agent 工厂</span></div>
      <div className="top-divider" /><div className="project-heading"><small>当前项目</small><strong>{title}</strong></div>
      <div className="top-actions"><span className="local-indicator"><i />本地工作空间 · {health?.service || "DeepSeek"} / {health?.model || "deepseek-flash"}{project?.usage?.total_tokens != null ? ` · 最近阶段 ${project.usage.total_tokens} tokens` : ""}</span>{(project || draftId) && <button type="button" className="quiet-button" disabled={busy || onlineBusy || project?.phase === "generating"} onClick={() => void deleteProject()}>删除任务</button>}<button type="button" className="quiet-button" onClick={newProject}>＋ 新建项目</button>
        {project?.artifact_available ? <a className="button button-dark" href={`/api/projects/${project.project_id}/artifact`}>下载项目 <span>↓</span></a> : <span className="button button-disabled">下载项目 <span>↓</span></span>}</div>
    </header>

    {(health && (!health.model_configured || !health.sandbox_available)) && <div className="environment-note"><span>◌</span>
      {!health.model_configured ? "模型尚未配置，请在本机设置 DeepSeek API Key。" : "模型已配置。"}
      {!health.sandbox_available && " 隔离运行环境尚未就绪，运行验证会显示为阻塞。"}
    </div>}
    {clientError && <div className="error-banner" role="alert">{clientError}</div>}

    <main className="workspace">
      <section className="panel conversation-panel">
        <div className="panel-heading"><div><span className="eyebrow">01 / DISCOVER</span><h2>需求对话</h2></div><span className="stage-label">{project ? statusNames[project.phase] ?? project.phase : "从想法开始"}</span></div>
        <Completeness project={project} onEvidence={showEvidence} />
        <div className="conversation" aria-live="polite">
          {!project && <div className="welcome"><div className="welcome-icon">✦</div><h3>把你的想法告诉我</h3><p>从产品类型或一句需求开始。我会帮你补齐信息，再设计可运行的 Agent 工作流。</p><div className="example-chip">例如：做一个自动整理客户反馈的工作流</div></div>}
          {project?.messages.map((message, index) => <div className={`message ${message.role === "user" ? "user-message" : "agent-message"}`} key={`${message.role}-${index}`}>
            {message.role !== "user" && <div className="message-author"><span>✦</span> Agent 工厂</div>}<p>{message.content}</p>
          </div>)}
          {project?.error && <div className="inline-error">{project.error}</div>}
          {busy && <div className="typing"><span>●</span> 正在分析，请稍候…</div>}
        </div>
        <div className="materials" onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); void uploadFiles(event.dataTransfer.files); }}>
          <div className="materials-header"><strong>项目资料</strong><label className="upload-button">＋ 添加资料<input aria-label="上传资料" type="file" multiple accept=".pdf,.doc,.docx,.md,.txt,.zip" disabled={busy || onlineBusy || project?.phase === "generating"} onChange={(event) => { if (event.target.files) void uploadFiles(event.target.files); event.target.value = ""; }} /></label></div>
          <p>支持 PDF、Word、Markdown、文本和源码 ZIP，可拖放至此。单个文件最多 25 MiB。</p>
          <p>文字分段会发送给模型分析；生成的项目可能包含由资料整理出的内容。</p><p>移除附件后历史对话或产物可能保留派生信息；删除任务可清除本地记录。</p>
          {materials.map((material) => <div className="material-entry" key={material.id}>
            <div className="material-line"><div><strong>{material.filename}</strong><small>{material.included === false ? "已跳过" : material.status === "processing" ? "在线识别中" : material.status === "ready" ? `已解析 · ${material.segment_count} 段` : material.status === "needs_ocr" ? "需要识别" : material.status === "partial" ? "部分解析" : material.status === "failed" ? "解析失败" : "等待解析"}</small></div><button type="button" onClick={() => void showSources(material)}>查看来源</button><button type="button" disabled={busy || onlineBusy || project?.phase === "generating"} onClick={() => void removeMaterial(material)} aria-label={`移除 ${material.filename}`}>移除</button></div>
            {material.message && <p className="material-warning">{material.message}</p>}
            {material.online_message && <p className="material-warning">{material.online_message}</p>}
            <div className="online-actions"><button type="button" disabled={busy || onlineBusy || project?.phase === "generating"} onClick={() => void toggleInclusion(material)}>{material.included === false ? "重新纳入分析" : "跳过此资料"}</button>{material.included !== false && (material.status !== "ready" || material.acknowledged_missing || ["failed", "interrupted"].includes(material.online_status || "")) && <button type="button" disabled={busy || onlineBusy} onClick={() => void acknowledgeMissing(material)}>{material.acknowledged_missing ? "重新要求处理缺失内容" : "确认缺失内容已补充或跳过"}</button>}</div>
            {material.acknowledged_missing && <p className="material-warning">未处理部分已由用户确认跳过或另行补充。</p>}
            {/\.(pdf|docx?)$/i.test(material.filename) && <div className="online-actions"><button type="button" disabled={busy || onlineBusy || project?.phase === "generating"} onClick={() => void startOnline(material, "ocr")}>在线识别文字</button><button type="button" disabled={busy || onlineBusy || project?.phase === "generating"} onClick={() => void startOnline(material, "visual")}>在线理解图表</button>{["failed", "interrupted"].includes(material.online_status || "") && <button type="button" disabled={busy || onlineBusy} onClick={() => void skipOnline(material)}>跳过此次识别</button>}</div>}
            {openSource === material.id && sourceDetails[material.id] && <div className="source-list" ref={sourceRef}>
              {(sourceFocus ? [...sourceDetails[material.id].segments.filter((source) => source.id === sourceFocus), ...sourceDetails[material.id].segments.filter((source) => source.id !== sourceFocus).slice(0, 19)] : sourceDetails[material.id].segments.slice(0, 20)).map((source) => <div key={source.id}><b>{source.path} · {source.locator}</b><p>{source.id === sourceFocus ? source.text : source.text.slice(0, 400)}{source.id !== sourceFocus && source.text.length > 400 ? "…" : ""}</p></div>)}
              {sourceDetails[material.id].segments.length > 20 && <p>仅预览前 20 段，分析覆盖情况以需求明细为准。</p>}
              {sourceDetails[material.id].skipped.map((entry) => <p key={entry.path}>已跳过 {entry.path}：{entry.reason}</p>)}
              {sourceDetails[material.id].missing_locations.map((location) => <p key={location}>未处理：{location}</p>)}
            </div>}
          </div>)}
          {project?.material_analysis?.invalid_citations ? <p className="material-warning">有 {project.material_analysis.invalid_citations} 处引用无法核实，请在需求明细中确认。</p> : null}
          {project?.material_analysis?.unprocessed?.length ? <p className="material-warning">还有 {project.material_analysis.unprocessed.length} 处资料未处理，需缩小范围或移除后继续。</p> : null}
        </div>
        <form className="composer" onSubmit={send}><textarea aria-label="产品需求" placeholder={project ? "输入回答或补充需求…" : "描述你想做的产品或工作流…"} value={input} onChange={(event) => setInput(event.target.value)} />
          <div className="composer-footer"><span>需求可以逐步完善</span><button type="submit" disabled={busy || onlineBusy || (!input.trim() && (!!project || !materials.length)) || project?.phase === "generating"}>{busy ? "处理中…" : project ? "发送回答" : "开始分析"} <span aria-hidden="true">↗</span></button></div></form>
      </section>

      <section className="panel graph-panel">
        <div className="panel-heading"><div><span className="eyebrow">02 / DESIGN</span><h2>工作流</h2></div><span className="stage-label">{spec ? `${spec.nodes.length} 个节点` : "等待需求"}</span></div>
        <div className="graph-toolbar"><div className="tabs"><button type="button" className={graphMode === "design" ? "active" : ""} onClick={() => setGraphMode("design")}>设计草图</button><button type="button" className={graphMode === "actual" ? "active" : ""} disabled={!actualAvailable} onClick={() => setGraphMode("actual")}>实际工作流</button></div><span>{graphMode === "actual" ? "已与代码核对" : "基于当前需求"}</span></div>
        {spec ? <GraphCanvas spec={spec} selectedId={selected?.id ?? null} onSelect={(node) => setSelectedId(node.id)} /> : <div className="graph-empty"><div className="empty-graph-icon">◇</div><h3>工作流将在这里展开</h3><p>完成关键需求后，查看节点、工具和分支。</p></div>}
        <div className="graph-hint"><span>✧</span> {spec ? "选择节点可查看职责、提示词和分支" : "Agent 会根据你的回答整理工作流"}</div>
        {canGenerate && <button type="button" className="generate-button" onClick={generate} disabled={busy}>生成并验证项目 <span aria-hidden="true">→</span></button>}
      </section>

      <aside className="panel detail-panel">
        <div className="panel-heading"><div><span className="eyebrow">03 / INSPECT</span><h2>节点详情</h2></div><span className="stage-label">{selected ? selected.kind.toUpperCase() : "未选择"}</span></div>
        {selected && spec ? <div className="node-detail"><div className="detail-icon">◇</div><h3>{selected.label}</h3><p className="detail-description">{selected.responsibility}</p>
          <div className="detail-section"><span className="detail-label">输入</span><div className="detail-box">{selected.inputs?.join("、") || "未定义"}</div></div>
          <div className="detail-section"><span className="detail-label">输出</span><div className="detail-box">{selected.outputs?.join("、") || "未定义"}</div></div>
          <div className="detail-section"><span className="detail-label">节点提示词</span><div className="detail-box">{selected.prompt || "此节点无需单独提示词。"}</div></div>
          <div className="detail-section"><span className="detail-label">工具调用</span><div className="detail-box">{selected.tool || "无"}{selected.tool_parameters && Object.keys(selected.tool_parameters).length > 0 ? ` · ${JSON.stringify(selected.tool_parameters)}` : ""}</div></div>
          {businessTool && <div className="detail-section"><span className="detail-label">业务工具声明</span><div className="detail-box"><strong>{businessTool.name}</strong><br />{businessTool.effect === "write" ? "写入 · 仅模拟，尚未连接真实服务" : "只读查询"} · {businessTool.method}<br />接口配置：{businessTool.endpoint_env}<br />凭据配置：{businessTool.credential_env || "无"}<br />状态：{businessTool.status}；测试环境与授权需单独核实。<br />参数：{JSON.stringify(businessTool.parameter_schema || {})}</div></div>}
          <div className="detail-section"><span className="detail-label">后续路径</span><div className="detail-box paths">{spec.edges.filter((edge) => edge.source === selected.id).length ? spec.edges.filter((edge) => edge.source === selected.id).map((edge, index) => <div key={`${edge.target}-${index}`}><span>{edge.description || edge.condition || "直接连接"}</span><b>→</b>{spec.nodes.find((node) => node.id === edge.target)?.label || edge.target}</div>) : "流程结束"}</div></div>
        </div> : <div className="detail-empty"><div>▧</div><p>选择流程图中的节点，查看它的具体职责。</p></div>}
      </aside>
    </main>

    <section className={`run-panel ${showRuns ? "expanded" : ""}`}>
      <button type="button" className="run-toggle" onClick={() => setShowRuns(!showRuns)} aria-expanded={showRuns}><span className="run-label"><i className={`run-dot ${project?.phase || "idle"}`} /><strong>运行与验证</strong><small>{project?.generation_stage || (project?.validation ? statusNames[project.validation.overall] : "验证尚未开始")}</small></span><span>{showRuns ? "收起 ↑" : "查看运行记录 ↗"}</span></button>
      {showRuns && <div className="run-content">{project?.validation ? <><div className="run-summary"><span className={`overall ${project.validation.overall}`}>{statusNames[project.validation.overall]}</span><p>以下结果区分结构检查、隔离运行与真实服务调用。</p></div><div className="check-list"><Check label="结构检查" check={project.validation.static} /><Check label="流程图一致性" check={project.validation.graph} /><Check label="隔离运行" check={project.validation.sandbox} />{project.validation.coverage && <Check label="分支覆盖" check={project.validation.coverage} />}{project.validation.requirements && <Check label="需求覆盖与验收" check={project.validation.requirements} />}<Check label="真实模型调用" check={project.validation.live_model} /><Check label="真实业务工具" check={project.validation.live_tools} /></div>{project.validation.requirements?.status === "blocked" && <button type="button" disabled={busy || onlineBusy} onClick={() => void confirmAcceptance()}>确认已人工核对需求</button>}{project.validation.repairs?.map((repair) => <div className="repair-entry" key={repair.round}><strong>修复第 {repair.round} 轮</strong><span>{repair.summary}</span><small>{repair.files?.join("、") || "无文件修改"} · {statusNames[repair.result] || repair.result}</small></div>)}</> : <p className="muted">{project?.generation_error || project?.generation_stage || "生成项目后，这里会显示运行、错误和自动修复记录。"}</p>}</div>}
    </section>
  </div>;
}
