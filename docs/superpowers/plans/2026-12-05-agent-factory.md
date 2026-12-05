# Agent 工厂 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans or superpowers:subagent-driven-development. Track steps with `- [ ]` and report actual verification, including blocked real-service checks.

**Goal:** 在 Mac 本地交付可通过对话、LangGraph、结构化生成、受限验证和自动修复生成可下载项目的 Agent 工厂，并验证一次有限深度的自举。

**Architecture:** React 网页通过本地 FastAPI 调用具备 SQLite 检查点的 LangGraph 工厂。DeepSeek 产生经 Pydantic 验证的需求及项目设计；可信基础框架生成独立项目，由独立受控执行器验证；模型根据真实失败报告进行有限修复，网页展示每层结果及源码导出。

**Tech Stack:** Python 3.12、FastAPI、LangGraph、SQLite、HTTPX、React、TypeScript、Vite、Mermaid、pytest；隔离执行需要可用容器运行环境。

**Spec:** `docs/superpowers/specs/2026-12-05-agent-factory-design.md`

## Global Constraints

- 单人、本机优先，服务默认仅监听 `127.0.0.1`；本机无容器运行环境时明确阻塞实际执行，禁止在宿主机回退运行生成代码。
- 核心模型 `deepseek-flash`，API Key 由环境提供；密钥不得进入任务状态、日志、提示词、项目包或测试数据。
- 进度按适用关键项计算；“已明确”和用户授权采纳的建议计入完成，不适用和非关键项不计入分母，未评估不显示 100%。
- 图须区分设计草图和从实际编译 LangGraph 导出的正式图；真实图与设计不一致不得显示验证通过。
- 自动修复默认最多三轮；无法自行解决的凭据、执行器和外部依赖缺失应立即阻塞并保留产物。
- 验证报告区分静态、模拟隔离运行和真实服务；未运行的项目不得标为通过。
- 生成项目必须可修改、含网页、运行说明、提示词、工具、分支、测试、图和不含密钥的配置示例。
- 自举为 A 生成可运行工厂 B，再由 B 接收新的不完整需求生成和验证小型业务应用 C；不进行无限递归。
- 当前工作区不是 Git 仓库；不创建提交或工件外工作树，不覆盖现有文件。

## Review Focus

1. 模型返回无效 JSON 或缺少字段时保持可恢复且不假报完整：任务 2、3 覆盖。
2. 会话重启后追问恢复，而非重新启动任务：任务 3、7 覆盖。
3. 项目路径遍历、敏感文件与密钥污染导出：任务 4、5、8 覆盖。
4. 验证器缺失、超时、外网不可用和写操作依赖：任务 5、6 覆盖。
5. 图分支实际代码与结构化描述不一致：任务 4、5、8 覆盖。

## File Structure

- `backend/agent_factory/models.py`, `requirements.py`: 共享 Pydantic 类型与需求完整度计算。
- `backend/agent_factory/model_provider.py`, `prompts/`: DeepSeek API、类型化输出与提示词。
- `backend/agent_factory/graph.py`, `storage.py`: LangGraph 编排、人工中断、SQLite 状态和事件。
- `backend/agent_factory/generation.py`, `project_template/`: 项目文件、实际工作流与图导出。
- `backend/agent_factory/runner.py`, `proxy.py`, `validation.py`: 有限权限的容器运行、代理和验证报告。
- `backend/agent_factory/repair.py`: 失败分类、修复与重试。
- `backend/agent_factory/api.py`: 本地任务 API 与静态网页服务。
- `frontend/src/`: 对话、需求完整度、图、节点详情及运行结果。
- `tests/`: 用户可观察的后端行为、生成物行为和必要的端到端路径。
- `README.md`, `.env.example`, `pyproject.toml`, `frontend/package.json`: 本机启动、依赖和无密钥配置。

---

### Task 1: 项目骨架与需求完整度

**Files:** Create `pyproject.toml`, `backend/agent_factory/models.py`, `backend/agent_factory/requirements.py`, `tests/test_requirements.py`.

**Interfaces:** `RequirementItem(id, label, status, required, value, source, reason)`；`compute_progress(items: list[RequirementItem]) -> Progress | None`，返回 `done`, `total`, `pending`。

- [x] 先写失败测试：已明确一项、采纳建议一项、待补充一项、不适用一项、非关键一项时返回 `(done=2, total=3)`，待补充为第三项；空清单返回 `None`；同一条撤回后不再计入完成。
- [x] 运行 `uv run --python 3.12 pytest tests/test_requirements.py -q`，确认缺少目标行为导致失败。
- [x] 定义严格类型与计算函数，禁止将不适用或可选项计入分母。
- [x] 重跑测试并确认通过。

### Task 2: DeepSeek 模型接入和结构化需求

**Files:** Create `backend/agent_factory/model_provider.py`, `backend/agent_factory/prompts/requirements.md`, `tests/test_model_provider.py`.

**Interfaces:** `DeepSeekProvider(api_key: str, base_url: str, model: str)`；`async analyze(messages: list[Message]) -> RequirementAssessment`；`async design(assessment: RequirementAssessment) -> ProjectSpec`；外部 HTTP 注入 `httpx` transport 以测试错误响应。

- [x] 写失败测试：实际请求使用 `deepseek-flash` 和 JSON 输出；无效 JSON、缺字段、401、超时分别返回可区分错误；错误消息不包含 API Key；授权采纳的建议不被伪装成用户原话。
- [x] 运行 `uv run --python 3.12 pytest tests/test_model_provider.py -q`，确认失败。
- [x] 实现模型适配、超时、结构化解析和错误脱敏；当前结构化调用不使用模型工具调用，后续需要工具调用时按官方字段约定处理。
- [ ] 有密钥时另做真实 API 冒烟并记录实际结果。

### Task 3: LangGraph 会话、中断和持久化

**Files:** Create `backend/agent_factory/graph.py`, `backend/agent_factory/storage.py`, `tests/test_graph.py`.

**Interfaces:** `FactoryRuntime.start(project_id: str, request: str) -> SessionView`；`FactoryRuntime.reply(project_id: str, message: str) -> SessionView`；`FactoryRuntime.get(project_id: str) -> SessionView`。`SessionView` 含状态、消息、完整度、设计、事件和中断问题。

- [x] 写失败测试：不完整输入返回待补充问题；关闭并重新创建运行时、回答原问题后继续同一线程；模型返回错误时显示可恢复失败而非编造完整设计。
- [x] 运行 `uv run --python 3.12 pytest tests/test_graph.py -q`，确认失败。
- [x] 使用 `StateGraph`、`interrupt` 和 SQLite 检查点实现运行时；每次回答更新需求与完整度。
- [x] 重跑测试并确认通过。

### Task 4: 结构化设计、项目与图生成

**Files:** Create `backend/agent_factory/generation.py`, `backend/agent_factory/project_template/`, `tests/test_generation.py`.

**Interfaces:** `materialize_project(spec: ProjectSpec, destination: Path) -> GeneratedProject`；`GeneratedProject` 含根目录、设计图与正式图状态；`export_project(project: GeneratedProject) -> bytes` 返回 ZIP。

- [ ] 写失败测试：包含节点、提示词、工具、显式条件边的设计生成可修改项目，含网页与 README；拒绝 `../`、绝对路径和项目外符号链接；导出不含 `.env`、密钥或其他项目；图不一致时标为失败。
- [ ] 运行 `uv run --python 3.12 pytest tests/test_generation.py -q`，确认失败。
- [ ] 实现受校验的结构化设计、可执行 LangGraph 基础模板、可编辑提示词及网页模板；通过隔离环境从编译图导出 Mermaid 并比较节点/条件边；自举使用完整可继续生成其他需求的可信工厂基础框架，不返回固定演示答案。
- [ ] 重跑测试，确认导出包可由消费者读取且内容完整。

### Task 5: 隔离验证及真实服务代理

**Files:** Create `backend/agent_factory/runner.py`, `backend/agent_factory/proxy.py`, `backend/agent_factory/validation.py`, `tests/test_validation.py`.

**Interfaces:** `SandboxRunner.validate(project: Path, policy: ValidationPolicy) -> ValidationReport`；`ValidationReport` 分别列出 `static`, `sandbox`, `live_model`, `live_tools` 的状态、错误和验证证据。

- [ ] 写失败测试：运行环境不可用时 `sandbox=blocked`，不能执行生成代码；图不一致为失败；模拟通过但真实调用未执行时总体不为全部通过；用户输入不能指定宿主命令、卷或 Docker socket。
- [ ] 运行 `uv run --python 3.12 pytest tests/test_validation.py -q`，确认失败。
- [ ] 实现可信执行器、非特权临时容器、离线默认网络与资源/超时限制；模型及已配置业务服务只走分别受控的固定代理；对有副作用接口仅在测试环境下验证。实现受限的嵌套验证接口供 B 调用，拒绝无限递归和任意命令。
- [ ] 重跑测试；当容器运行环境可用时再执行真实隔离、密钥不进入容器及图导出检查，记录结果。

### Task 6: 自动修复和停止条件

**Files:** Create `backend/agent_factory/repair.py`, `tests/test_repair.py`; modify `graph.py` to connect validation and repair.

**Interfaces:** `async repair_until_done(project: GeneratedProject, runner: SandboxRunner, provider: ModelProvider, max_repairs: int = 3) -> ValidationReport`。

- [ ] 写失败测试：可修复故障修复后重测并成功；持续失败最多修复三次且保留每轮记录；缺凭据或执行器时不调用修复并返回阻塞；流程修改后重新检查图。
- [ ] 运行 `uv run --python 3.12 pytest tests/test_repair.py -q`，确认失败。
- [ ] 实现错误分类、限制次数、修复修改范围、验证循环、失败建议和记录；不覆盖前一轮的验证证据。
- [ ] 重跑测试并确认通过。

### Task 7: 本地 API 和并排网页

**Files:** Create `backend/agent_factory/api.py`, `frontend/`, `tests/test_api.py`, `frontend/src/App.test.tsx`, `README.md`, `.env.example`.

**Interfaces:** `POST /api/projects`, `GET /api/projects/{id}`, `POST /api/projects/{id}/messages`, `POST /api/projects/{id}/generate`, `GET /api/projects/{id}/artifact`；前端使用同源 API 展示 `SessionView` 与 `ValidationReport`。

- [ ] 写失败测试：创建任务、回答问题后 API 返回更新的完整度；刷新后能恢复；不存在的任务返回 404；未完成或阻塞任务不伪装成通过；无密钥配置不暴露秘密。前端测试以用户可见的对话、明细展开、节点详情和各验证状态为断言。
- [ ] 运行 `uv run --python 3.12 pytest tests/test_api.py -q` 与前端测试，确认失败。
- [ ] 实现本地 API 和 React A 布局：左侧对话及完整度，中间设计/实际流程图，右侧节点详情，另含运行记录和下载；窄屏按顺序堆叠，完整度明细可展开。
- [ ] 运行后端及前端测试、生产构建，实际打开浏览器检查主要交互与窄屏；README 给出安全启动、密钥配置和验证前提。

### Task 8: 全流程和有限自举验收

**Files:** Create `tests/test_end_to_end.py`, `tests/test_bootstrap.py`; update README and report fixtures as needed.

**Interfaces:** 通过用户可见 API 和网页完成会话、生成、验证和下载；子代通过受控执行器提交检查，不获得宿主控制权限。

- [ ] 写失败测试：在受控模型和真实隔离执行器下，A 经追问生成并启动 B；B 经追问生成具备模型、工具、分支的 C，执行器验证 C；B 的实际图与设计一致。缺少密钥或隔离环境必须显式阻塞，不将该测试计为真实通过。
- [ ] 执行先前测试，确认未实现的端到端行为失败。
- [ ] 完成集成，修复发现的真实问题；保留对话、图、报告和下载证据，核验未包含密钥。
- [ ] 执行 `uv run --python 3.12 pytest -q`、前端测试和生产构建；在浏览器复核主要流程；有可用凭据和隔离环境时执行真实 DeepSeek 一次自举，否则如实列明阻塞。
