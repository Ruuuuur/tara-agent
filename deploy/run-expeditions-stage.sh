#!/usr/bin/env bash
# 独立启动真实认证、网页和只读 MCP。只监听回环地址，数据库由维护者准备。
set -euo pipefail

project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
: "${TARA_STAGE_DATABASE_URL:?Set a dedicated loopback PostgreSQL URL}"
: "${TARA_STAGE_CORE_DIR:?Set the absolute Oceans processed data directory}"
: "${TARA_STAGE_EXPEDITIONS_DIR:?Set the absolute active expedition data directory}"

api_port=${TARA_STAGE_API_PORT:-8018}
mcp_port=${TARA_STAGE_MCP_PORT:-8019}
web_port=${TARA_STAGE_WEB_PORT:-3018}
backend="$project_dir/backend"
frontend="$project_dir/frontend"
python="$backend/.venv/bin/python"

"$python" - "$api_port" "$mcp_port" "$web_port" <<'PY'
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

database = urlsplit(os.environ["TARA_STAGE_DATABASE_URL"])
if database.scheme not in {"postgresql", "postgresql+asyncpg"}:
    sys.exit("Stage requires PostgreSQL.")
if database.hostname not in {"localhost", "127.0.0.1", "::1"}:
    sys.exit("Stage requires a dedicated loopback database.")
ports = [int(port) for port in sys.argv[1:]]
if len(set(ports)) != 3 or not all(1024 <= port <= 65535 for port in ports):
    sys.exit("Use three distinct unprivileged ports.")
for name in ("TARA_STAGE_CORE_DIR", "TARA_STAGE_EXPEDITIONS_DIR"):
    if not Path(os.environ[name]).is_absolute():
        sys.exit(f"{name} must be an absolute path.")
PY

export POLARS_MAX_THREADS=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2
export NEXT_TELEMETRY_DISABLED=1
export TARA_API_PROXY_ENABLED=true TARA_API_PROXY_TARGET="http://127.0.0.1:$api_port"
export TARA_ENVIRONMENT=development TARA_AUTH_GUEST_LOGIN_ENABLED=true
export TARA_CORS_ORIGINS="[\"http://127.0.0.1:$web_port\",\"http://localhost:$web_port\"]"
stage_database="$TARA_STAGE_DATABASE_URL"
unset DATABASE_URL TARA_DATABASE_URL TARA_STAGE_DATABASE_URL
export TARA_PROCESSED_DATA_DIR="$TARA_STAGE_CORE_DIR"
export TARA_EXPEDITIONS_DATA_DIR="$TARA_STAGE_EXPEDITIONS_DIR"
export TARA_MCP_PUBLIC_URL=https://127.0.0.1/mcp TARA_MCP_AUTH_MODE=none
export TARA_MCP_PROCESSED_DATA_DIR="$TARA_STAGE_CORE_DIR"
export TARA_MCP_EXPEDITIONS_DATA_DIR="$TARA_STAGE_EXPEDITIONS_DIR"

"$python" -m tara_agent.data.expedition_import --root "$TARA_STAGE_EXPEDITIONS_DIR" verify >/dev/null
(cd "$backend" && DATABASE_URL="$stage_database" TARA_DATABASE_URL="$stage_database" \
    "$python" -m alembic upgrade head)
(cd "$frontend" && node node_modules/next/dist/bin/next build)

limits=()
if [[ -n "${TARA_STAGE_CPUSET:-}" ]]; then
    limits=(taskset -c "$TARA_STAGE_CPUSET")
fi
pids=()
cleanup() {
    if (( ${#pids[@]} )); then
        kill "${pids[@]}" 2>/dev/null || true
        wait "${pids[@]}" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
DATABASE_URL="$stage_database" TARA_DATABASE_URL="$stage_database" \
    "${limits[@]}" prlimit --as=2147483648 -- \
    "$python" -m uvicorn tara_agent.api.app:app --host 127.0.0.1 --port "$api_port" &
pids+=("$!")
"${limits[@]}" prlimit --as=805306368 -- \
    "$python" -m uvicorn tara_agent.mcp.http:create_app --factory --host 127.0.0.1 --port "$mcp_port" &
pids+=("$!")
# standalone 目录需要单独拷入静态资源，和现有前端容器一致。
cp -a "$frontend/.next/static" "$frontend/.next/standalone/.next/"
if [[ -d "$frontend/public" ]]; then
    cp -a "$frontend/public" "$frontend/.next/standalone/"
fi
HOSTNAME=127.0.0.1 PORT="$web_port" node "$frontend/.next/standalone/server.js" &
pids+=("$!")
printf 'Website http://127.0.0.1:%s/expeditions\nMCP http://127.0.0.1:%s/mcp\n' "$web_port" "$mcp_port"
wait -n "${pids[@]}"
