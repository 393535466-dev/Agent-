#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v uv >/dev/null || ! command -v npm >/dev/null; then
  printf '需要先安装 uv、Python 3.12 和 Node.js。请查看 README.md。\n'
  exit 1
fi
if [ -z "${DEEPSEEK_API_KEY:-}" ]; then
  printf '请输入 DeepSeek API Key（输入内容不会回显，仅用于当前进程）：'
  read -rs DEEPSEEK_API_KEY
  printf '\n'
  export DEEPSEEK_API_KEY
fi
uv sync --locked
if [ ! -d frontend/node_modules ]; then npm --prefix frontend ci; fi
if [ ! -f frontend/dist/index.html ]; then npm --prefix frontend run build; fi
server_port=$(uv run --locked python -c 'import socket,sys; s=socket.socket(); p=int(sys.argv[1]);
try: s.bind(("127.0.0.1",p))
except OSError: s.bind(("127.0.0.1",0))
print(s.getsockname()[1]); s.close()' "${AGENT_FACTORY_PORT:-8000}")
server_url="http://127.0.0.1:$server_port"
printf 'Agent 工厂地址：%s\n按 Control-C 停止服务。\n' "$server_url"
uv run --locked uvicorn agent_factory.api:app --host 127.0.0.1 --port "$server_port" &
server_pid=$!
trap 'kill "$server_pid" 2>/dev/null || true' EXIT INT TERM
for _ in {1..100}; do
  if curl -fsS "$server_url/api/health" >/dev/null 2>&1; then
    if [ "${AGENT_FACTORY_NO_BROWSER:-0}" != "1" ]; then open "$server_url" || true; fi
    break
  fi
  if ! kill -0 "$server_pid" 2>/dev/null; then
    printf '服务未能启动，请检查上方错误信息。\n'
    exit 1
  fi
  sleep 0.2
done
wait "$server_pid"
