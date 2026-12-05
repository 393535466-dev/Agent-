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

手动命令启动时在浏览器打开 http://127.0.0.1:8000。双击启动脚本时，如果 8000 已被占用，脚本会自动选择空闲端口并在终端显示实际地址。停止服务使用 Control-C。对话和生成结果保存在项目的 `.agent-factory/` 中；请勿把密钥写入需求、项目文件或下载包。`.env.example` 仅展示环境变量名称，程序不会自动读取它。

## 隔离验证

验证生成代码需要容器环境。安装并启动 Docker Desktop 后，在本项目目录准备固定基础镜像：

```bash
docker build -t agent-factory-sandbox:0.1 sandbox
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
- 下载的工作流项目：修改 `backend/design.json`、`backend/prompts/`、`backend/nodes/` 中的专用处理代码和相应 Python 文件，按其 README 运行；`docs/workflow.mmd` 是验证时从实际编译图导出的 Mermaid 图。专用代码只支持受限的纯文本或数据处理；在本机运行下载代码前应先阅读其内容。
- 本项目测试：`uv run --locked pytest -q` 和 `npm --prefix frontend test`。

当前内置无凭据示例工具和 HTTP 工具入口。若要验证已授权的只读业务服务，在启动工厂前设置 `AGENT_FACTORY_BUSINESS_URL`（指定唯一的 HTTPS GET 接口）和可选的 `AGENT_FACTORY_BUSINESS_TOKEN`。受控代理只接受输入值、不接受生成项目指定目标或方法，凭据由宿主注入；不要将写入类接口配置为自动验证目标。没有真实服务证据时不会显示真实工具调用通过。生成的项目属于可修改的起点，自动修复默认最多三轮，错误和未完成的检查会保留在报告中。

可通过环境变量 `AGENT_FACTORY_MAX_REPAIRS` 设置修复次数，允许 0 到 10；未设置时为 3。
