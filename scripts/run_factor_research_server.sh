#!/usr/bin/env bash
set -euo pipefail
PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
export TMPDIR="$PROJECT_ROOT/tmp"
export PIP_CACHE_DIR="$PROJECT_ROOT/.cache/pip"
export PGSERVICEFILE="$PROJECT_ROOT/postgresql/pg_service.conf"
export TZ="Asia/Shanghai"
mkdir -p "$PROJECT_ROOT/run" "$PROJECT_ROOT/logs"
cd "$PROJECT_ROOT"
exec /mnt/nvme-raid0-28t/fanghaizhou/miniforge3/bin/python -m factor_harness.research_server --host 0.0.0.0 --port "${FACTOR_RESEARCH_PORT:-18788}"
