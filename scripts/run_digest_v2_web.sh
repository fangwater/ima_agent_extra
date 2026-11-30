#!/usr/bin/env bash
set -euo pipefail
PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
export TMPDIR="$PROJECT_ROOT/tmp"
export PIP_CACHE_DIR="$PROJECT_ROOT/.cache/pip"
mkdir -p "$PROJECT_ROOT/run" "$PROJECT_ROOT/logs"
printf '%s\n' "$$" > "$PROJECT_ROOT/run/digest_v2_web.pid"
cd "$PROJECT_ROOT"
exec "$PROJECT_ROOT/.venv-agent/bin/python" -m agent.luna_digest_v2_web --host 0.0.0.0 --port "${DIGEST_V2_WEB_PORT:-8790}"
