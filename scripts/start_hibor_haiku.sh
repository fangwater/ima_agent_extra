#!/usr/bin/env bash
# Take over the 2024 history queue with Haiku from the oldest report. Run from a shell that has the gateway variables;
# they are handed to the transient user unit by name and are never written to disk or printed.
set -euo pipefail
root=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra
: "${ANTHROPIC_BASE_URL:?missing}" "${ANTHROPIC_AUTH_TOKEN:?missing}"
extra=("$@")
exec systemd-run --user --unit=ima-digest-v2-hibor-history-haiku --collect --working-directory="$root" \
  -p KillMode=mixed -p TimeoutStopSec=420 \
  -p StandardOutput=append:$root/logs/digest-v2-hibor-history-haiku.log \
  -p StandardError=append:$root/logs/digest-v2-hibor-history-haiku.log \
  --setenv=ANTHROPIC_BASE_URL --setenv=ANTHROPIC_AUTH_TOKEN \
  --setenv=CLAUDE_MAX_CONCURRENCY="${CLAUDE_MAX_CONCURRENCY:-8}" \
  --setenv=TMPDIR=$root/tmp --setenv=PIP_CACHE_DIR=$root/.cache/pip \
  --setenv=PYTHONPYCACHEPREFIX=$root/tmp/digest-v2-hibor-history-haiku-pycache \
  --setenv=PGSERVICEFILE=$root/postgresql/pg_service.conf --setenv=PGSERVICE=ima_reports \
  --setenv=DIGEST_OCR_BACKEND=rust --setenv=LUNA_OCRD_GRPC_TARGET=127.0.0.1:50051 \
  --setenv=LUNA_OCRD_TOKEN_FILE=$root/config/luna_ocrd_grpc.key \
  "$root/.venv-agent/bin/python" -m agent.luna_digest_v2_hibor --backend claude --model claude-haiku-5-5 \
  --views-only --extract-effort high --report-years 2024 --oldest-first --stop-on-quota-exhausted --any-model-done \
  --defer-scale-sync --skip-near-duplicates --workers 12 --stop-grace 300 \
  --lock-name digest-v2-hibor-history-haiku.lock --status-name hibor-history-haiku-status.json \
  --events-name hibor-history-haiku-events.jsonl --rounds-name hibor-history-haiku-rounds.json "${extra[@]}"
