# 上传资料、追问与业务工具准备实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 在现有 Agent 工厂中支持上传 PDF、Word、文本、Markdown 和源码 ZIP，追溯证据、补问并生成项目，同时为未来真实业务查询与写入提供受限扩展描述。

**Architecture:** 附件原文、分段和状态由本地任务资料仓库保存；LangGraph 通过带版本的来源和模型提取结果完成需求分析与追问。在线 OCR/图文解析由显式选择触发，业务工具声明与实际安全执行分离，生成与验证沿用现有可信容器边界。

**Tech Stack:** Python 3.12、FastAPI、LangGraph、SQLite、Pydantic、React/TypeScript、pypdf、python-docx、python-multipart、DeepSeek OCR/Files API。

**Spec:** `docs/superpowers/specs/2026-12-05-uploaded-materials-design.md`

## Global Constraints

- 输入支持 PDF、`.docx`、`.doc`、`.md`、`.txt`、源码 ZIP；上传资料与密钥不得自动进入 GitHub 或下载产物。
- 本地解析优先；仅用户选择后发送原文件至在线 OCR/图文识别。在线文件设置过期、请求删除并如实报告。
- 来源使用文件、页码/段落/路径和行号；模型推断不能伪装成已核实原文。
- 默认单文件 25 MiB、任务合计 50 MiB、20 个上传文件；ZIP 500 条目、100 MiB 解压总量、单源码文件 1 MiB。
- 不执行上传源码；拒绝路径穿越、符号链接、加密、超限和压缩炸弹；过滤 `.env`、私钥、依赖和构建产物。
- 用户可新增、删除资料；版本过期的分析/设计/验证不能成为当前结果。历史数据保留范围必须明确。
- 写入业务工具只能声明与模拟；未配置测试系统及授权时保持阻塞，本次不执行真实写入。
- 用户已明确要求开始实施；沿用本会话此前选择的 native 执行方式，不再重复询问计划执行授权。

## Review Focus

1. 恶意 ZIP 路径、符号链接、压缩炸弹与混入凭据：`tests/test_material_parsing.py::test_zip_safety_and_secret_exclusion`。
2. 扫描 PDF、损坏/加密文档和 OCR 长度截断：`tests/test_material_parsing.py::test_scan_and_broken_documents_report_incomplete`、`tests/test_online_materials.py::test_ocr_incomplete_page_is_not_success`。
3. 多资料冲突、伪造引用和资料变更后旧结果：`tests/test_material_analysis.py::test_invalid_citation_cannot_confirm_requirement`、`tests/test_material_api.py::test_attachment_change_invalidates_design`。
4. 重启恢复、并发删除和过期异步结果：`tests/test_material_store.py::test_versions_survive_reopen_and_reject_stale_results`。
5. 真实写入未经授权或未提供测试环境：`tests/test_business_tools.py::test_write_tool_is_blocked_without_authorization`。

## 文件与接口

- `backend/agent_factory/material_store.py`：`MaterialStore(root: Path)`、`create_draft() -> str`、`add(project_id, filename, content) -> Material`、`list(project_id) -> list[Material]`、`remove(project_id, material_id) -> int`、`version(project_id) -> int`。
- `backend/agent_factory/material_parsing.py`：`parse_material(filename: str, content: bytes) -> ParseResult`，返回带来源定位的 `SourceSegment`、覆盖状态和跳过清单。
- `backend/agent_factory/material_analysis.py`：`analyze_sources(provider, segments, messages) -> MaterialAnalysis`，分段调用并验证引用与覆盖，返回带来源的需求与未处理范围。
- `backend/agent_factory/online_materials.py`：`DeepSeekMaterialClient.ocr(...)` 和 `interpret_visual(...)`，实现显式在线调用、文件期限与删除结果。
- `backend/agent_factory/business_tools.py`：`BusinessToolSpec`、`validate_business_tool(...)` 和安全的写入阻塞/模拟边界。
- 修改 `models.py`、`requirements.py`、`model_provider.py`、`graph.py`、`api.py`、`generation.py`、提示词、React 工作台及运行说明；在生成工厂项目中保留新增能力。

### Task 1: 安全资料存储与本地解析

**Files:** Create `material_store.py`, `material_parsing.py`, `tests/test_material_store.py`, `tests/test_material_parsing.py`; modify `pyproject.toml`, `uv.lock`, `sandbox/requirements.txt`。

- [x] 写失败测试：草稿创建、添加/删除后版本递增、重启恢复和过期结果不能覆盖；PDF 页码、Word 段落/表格、文本行号和 ZIP 路径可定位。
- [x] 写失败测试：非法扩展名、加密 PDF/ZIP、扫描 PDF、坏文档、危险路径/符号链接、超限 ZIP 和 `.env` 均给出真实结果。
- [x] 实现带大小/数量限制的流式本地仓库与解析器；`.doc` 使用 Mac `textutil` 安全参数和超时，失败时明确报告；不执行源码。
- [x] 运行 `uv run --python 3.12 pytest -q tests/test_material_store.py tests/test_material_parsing.py`，确认全部通过。

### Task 2: 分段分析、证据与 LangGraph 会话

**Files:** Create `material_analysis.py`, `tests/test_material_analysis.py`; modify `models.py`, `requirements.py`, `model_provider.py`, `graph.py`, `prompts/requirements.md`, `tests/test_graph.py`。

- [x] 写失败测试：仅资料无文字启动、带来源的明确需求、缺口追问、冲突待确认、伪造引用不得计入完整度及资料版本变更后的重新分析。
- [x] 实现分段限额和结构化提取，验证引用确实属于来源；原文作为不可信数据，分离源码现状、文档事实、用户确认与模型推断。
- [x] 在 LangGraph 保存材料版本与来源引用，不将原文永久复制到每条对话；确保同一证据版本贯穿设计和生成。
- [x] 运行相关测试及完整 Python 测试，确认全部通过。

### Task 3: 上传 API 与网页交互

**Files:** Modify `api.py`, `frontend/src/App.tsx`, `frontend/src/types.ts`, `frontend/src/style.css`; create `tests/test_material_api.py`, update `frontend/src/App.test.tsx`。

- [x] 写失败测试：草稿上传、仅附件开始、文件状态/来源展示、移除附件、重新分析及重启恢复；生成期间禁止修改、版本变化使旧设计和下载失效。
- [x] 实现多文件上传接口及拖放/选择、文件状态列表、来源详情和错误显示；输出中区分跳过/部分处理，长资料不静默截断。
- [x] 运行 API 与前端测试、`npm --prefix frontend run build`，确认全部通过。

### Task 4: 可选在线 OCR 与图文识别

**Files:** Create `online_materials.py`, `tests/test_online_materials.py`; modify `api.py`, `material_store.py`, `material_analysis.py`, frontend and docs。

- [x] 写失败测试：未选择时绝不上传原文件；OCR 页码/截断、认证/余额/网络错误、图像推断待确认、远端文件过期与删除失败状态均真实可见。
- [x] 实现 DeepSeek OCR 分页及 Files API 图文解析（显式选择、短时过期、尽力删除），保留用户确认与来源边界。
- [x] 用模拟服务测试失败分支，使用合成扫描文档做一次经授权的真实 OCR 冒烟测试；不将凭据写入源码、日志或产物。

### Task 5: 未来业务工具描述与安全边界

**Files:** Create `business_tools.py`, `tests/test_business_tools.py`; modify `models.py`, `prompts/design.md`, `graph.py`, `generation.py`, `runner.py`, frontend and README。

- [x] 写失败测试：只读与写入工具的声明、参数和验证状态可见；未经测试环境与用户授权的写入永不调用真实服务。
- [x] 实现工具声明/验证与可修改连接器骨架；沿用现有只读 HTTPS GET 代理，写入只模拟并显示未接入或阻塞。
- [x] 运行单测和下载包检查，确认不会把凭据或真实业务数据写入生成项目。

### Task 6: 完整验收与 GitHub 更新

**Files:** Update `README.md`, `sandbox/requirements.txt`, tests and design status; use existing repository `393535466-dev/Agent-`。

- [x] 生成合成 PDF/Word/Markdown/ZIP 样例，覆盖来源、追问、冲突、移除与刷新恢复；执行实际上传→分析→补问→设计→生成→隔离验证→下载。
- [ ] 检查 ZIP 与 GitHub 文件列表排除附件、数据库、`.env`、模型密钥、沙箱镜像和本机缓存；保留必要源码、锁文件和运行说明。
- [ ] 运行 Python 全量测试、前端测试和构建，进行浏览器检查与独立代码审查，修复重要问题。
- [ ] 在用户授权的仓库更新 `main`，使用非强制方式并核验远端提交、文件和安全边界。
