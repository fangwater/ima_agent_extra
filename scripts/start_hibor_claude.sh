#!/usr/bin/env bash
# Usage: start_hibor_claude.sh MODEL EFFORT MAX_DOCS [runner options]
# Drain the 2024 history queue with a Claude model from the oldest report, beside the Gemini run. Run from a shell that has the gateway variables;
# they are handed to the transient user unit by name and are never written to disk or printed.
set -euo pipefail
root=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra
: "${ANTHROPIC_BASE_URL:?missing}" "${ANTHROPIC_AUTH_TOKEN:?missing}"
model=${1:?model} effort=${2:?effort} max_docs=${3:?max docs; 0 means the whole queue}
shift 3
exec systemd-run --user --unit=ima-digest-v2-hibor-history-claude --collect --working-directory="$root" \
  -p KillMode=mixed -p OOMScoreAdjust=800 -p TimeoutStopSec=420 \
  -p StandardOutput=append:$root/logs/digest-v2-hibor-history-claude.log \
  -p StandardError=append:$root/logs/digest-v2-hibor-history-claude.log \
  --setenv=ANTHROPIC_BASE_URL --setenv=ANTHROPIC_AUTH_TOKEN \
  --setenv=CLAUDE_MAX_CONCURRENCY="${CLAUDE_MAX_CONCURRENCY:-6}" \
  --setenv=TMPDIR=$root/tmp --setenv=PIP_CACHE_DIR=$root/.cache/pip \
  --setenv=PYTHONPYCACHEPREFIX=$root/tmp/digest-v2-hibor-history-claude-pycache \
  --setenv=PGSERVICEFILE=$root/postgresql/pg_service.conf --setenv=PGSERVICE=ima_reports \
  --setenv=DIGEST_OCR_BACKEND=rust --setenv=LUNA_OCRD_GRPC_TARGET=127.0.0.1:50051 \
  --setenv=LUNA_OCRD_TOKEN_FILE=$root/config/luna_ocrd_grpc.key \
  "$root/.venv-agent/bin/python" -m agent.luna_digest_v2_hibor --backend claude --model "$model" \
  --views-only --extract-effort "$effort" --report-years 2024 --oldest-first --stop-on-quota-exhausted --any-model-done \
  --defer-scale-sync --skip-near-duplicates --merge-reports 4 --workers 24 --stop-grace 300 \
  --lock-name digest-v2-hibor-history-claude.lock --status-name hibor-history-claude-status.json \
  --events-name hibor-history-claude-events.jsonl --rounds-name hibor-history-claude-rounds.json --max-docs "$max_docs" "$@"
