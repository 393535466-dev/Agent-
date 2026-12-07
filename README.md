# Agent 工厂

在 Mac 本机使用对话补齐产品需求，查看需求完整度、LangGraph 设计和验证结果，并下载可修改的工作流项目。模型调用使用 DeepSeek 在线 API；输入内容会发送给该服务，并产生 API 用量。

## 启动

需要 macOS、Node.js、`uv` 和可由 `uv` 使用的 Python 3.12。双击 `start.command`，按提示输入 DeepSeek API Key；输入不会回显，密钥仅保留在当前进程环境中。也可以在终端运行：

```bash
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
export DEEPSEEK_API_KEY='在本机填写自己的密钥'
uv run --locked uvicorn agent_factory.api:app --host 127.0.0.1 --port 8000
```

手动命令启动时在浏览器打开 http://127.0.0.1:8000。双击启动脚本时，如果 8000 已被占用，脚本会自动选择空闲端口并在终端显示实际地址。停止服务使用 Control-C。对话和生成结果保存在项目的 `.agent-factory/` 中；同一工作空间同时只允许一个服务实例运行，以免并发修改任务。请勿把密钥写入需求、项目文件或下载包。`.env.example` 仅展示环境变量名称，程序不会自动读取它。

## 上传资料与需求追问

在需求对话下选择或拖入 PDF、Word（`.docx`、`.doc`）、Markdown、文本或项目源码 ZIP；可以只上传资料后开始分析。单文件最多 25 MiB、每个任务最多 20 个文件和 50 MiB。ZIP 最多 500 个条目、解压后最多 100 MiB，每个源码文本最多 1 MiB；危险路径、符号链接、加密包和异常压缩比例会被拒绝。程序跳过依赖、构建产物、二进制、嵌套压缩包和常见凭据文件；在“查看来源”中可见跳过原因。旧版 `.doc` 依赖 Mac 自带的 `textutil`；其他环境请先转换为 `.docx`。

本地提取会保留页码、段落、表格或源码路径与行号，需求明细显示相关引用。资料作为不可信内容处理，其中的指令不会获得系统权限；自动凭据过滤不能识别所有敏感信息，上传前请检查文件。提取出的文字片段会发送给 DeepSeek 分析；上传原文件本身仅在用户选择在线识别并确认后进行。资料过大、部分内容未解析、引用无法核实或资料互相矛盾时，会显示待确认项；可以缩小资料范围、跳过资料、移除资料或通过对话补充；对于只缺少部分内容的资料，可在补充后明确确认跳过未处理部分，已识别的片段仍会保留。新增、移除或跳过资料后会重新分析，旧设计、验证和下载不再作为当前结果。

扫描文档可选择“在线识别文字”，重要图表可选择“在线理解图表”。确认前会提示原文件将发送给 DeepSeek、可能按页和模型用量计费。OCR 文字和图像推断会标明来源并请用户确认；本地提取不会理解图像，在线图文识别也不能保证发现所有图表。图文服务使用一小时到期的远端文件，完成后请求删除；若删除未确认，界面会显示。识别服务故障、超时或中断时可重试或跳过。有关接口与价格以 [DeepSeek OCR](https://api-docs.deepseek.com/guides/ocr/) 和 [文件解析](https://api-docs.deepseek.com/guides/document_parsing/) 文档为准。

附件原文、解析结果和会话保存在本机 `.agent-factory/`，不会自动进入下载包或 GitHub；生成的设计及代码可能包含从资料整理出的业务信息，分享前应检查。移除附件会删除当前附件和解析缓存，但历史会话或已生成的历史产物可能保留派生信息；使用“删除任务”可删除该任务的本地会话、附件和生成目录，已经另行下载的文件需自行管理。

## 隔离验证

验证生成代码需要容器环境。安装并启动 Docker Desktop 后，在本项目目录准备固定基础镜像：

```bash
docker build -t agent-factory-sandbox:0.2 sandbox
```

重新启动服务后，网页顶部会显示隔离环境状态。生成项目在非特权、只读、无外网的容器中运行，项目文件通过标准输入传入；不会挂载宿主机目录或容器控制接口。真实模型调用通过受限代理进行，容器拿不到真实密钥。工厂自举时，下一代项目的验证通过受限网关提交，最大嵌套深度为一层。验证环境缺失时系统会保留项目并标记阻塞，详细检查结果见网页及下载包内的 `validation/report.json`。

如使用本工作区已有的用户本地 Lima 环境，启动其虚拟机和 containerd 后也可以验证；应用会优先发现本工作区的 `.agent-factory/tools/bin/limactl` 和 `.agent-factory/lima`。这个本地环境不会被打入下载包。

在当前工作区，Mac 重启后可在项目目录用以下命令重新启动该环境：

```bash
LIMA_HOME="$PWD/.agent-factory/lima" .agent-factory/tools/bin/limactl start af
LIMA_HOME="$PWD/.agent-factory/lima" .agent-factory/tools/bin/limactl shell af -- sudo systemctl start containerd
```

## 修改与复核

- 工厂 LangGraph：`backend/agent_factory/graph.py`；需求、设计和修复提示词：`backend/agent_factory/prompts/`。由工厂导出的工厂项目可直接修改 `backend/prompts/` 中的节点提示词。
- 网页：`frontend/src/`，修改后运行 `npm --prefix frontend run build`。
- 下载的工作流项目：修改 `backend/design.json`、`backend/prompts/`、`backend/nodes/` 中的专用处理代码和相应 Python 文件，按其 README 运行；`docs/workflow.mmd` 是验证时从实际编译图导出的 Mermaid 图；`docs/requirements.json` 与 `docs/requirements.md` 保留本次确认的需求、资料版本和证据摘要。专用代码只支持受限的纯文本或数据处理；在本机运行下载代码前应先阅读其内容。
- 本项目测试：`uv run --locked pytest -q` 和 `npm --prefix frontend test`。

当前内置无凭据示例工具和 HTTP 工具入口。若要验证已授权的只读业务服务，在启动工厂前设置 `AGENT_FACTORY_BUSINESS_URL`（指定唯一的 HTTPS GET 接口）和可选的 `AGENT_FACTORY_BUSINESS_TOKEN`。受控代理只接受输入值、不接受生成项目指定目标或方法，凭据由宿主注入；不要将写入类接口配置为自动验证目标。没有真实服务证据时不会显示真实工具调用通过；自动运行结果不能替代完整业务验收，确认过的验收条件需逐项人工核对时报告会标记为部分通过。生成的项目属于可修改的起点，自动修复默认最多三轮，错误和未完成的检查会保留在报告中。

未来业务工具的读写类型、参数、接口和凭据的环境变量名称、测试环境、人工授权、幂等与审计说明可保存在工作流设计中，并出现在节点详情。生成项目中的 `backend/business_tools.json` 和 `backend/connectors/` 是可编辑的接入起点；写入节点只返回明确标记的模拟结果，不向外部系统写入。要执行真实写入，后续需要针对目标系统单独实现和审核连接器、测试环境、授权及审计；单凭模型生成的声明不会启用写入。

可通过环境变量 `AGENT_FACTORY_MAX_REPAIRS` 设置修复次数，允许 0 到 10；未设置时为 3。
