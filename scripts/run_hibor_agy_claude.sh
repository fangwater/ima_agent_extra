#!/usr/bin/env bash
# Spend agy's separate Claude allowance on the oldest 2024 reports; ends when the week is used up.
# Usage: run_hibor_agy_claude.sh MODEL EFFORT   (at most 8 rounds, one per 5-hour window)
set -uo pipefail
root=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra; cd "$root"
model=${1:?model} effort=${2:?effort}; status=data/digest_v2/hibor-history-agy-claude-status.json
left() { .venv-agent/bin/python -c 'from agent.agy_quota import *
q = query_agy_usage(group=CLAUDE_GPT)
print(q["weekly_pct"], q["five_hour_pct"]) if q else print("? ?")'; }
for round in 1 2 3 4 5 6 7 8; do
  .venv-agent/bin/python -m agent.luna_digest_v2_hibor --backend agy --model "$model" --views-only \
    --extract-effort "$effort" --report-years 2024 --oldest-first --stop-on-quota-exhausted --any-model-done \
    --defer-scale-sync --skip-near-duplicates --workers 16 --stop-grace 300 \
    --lock-name digest-v2-hibor-history-agy-claude.lock --status-name "$(basename $status)" \
    --events-name hibor-history-agy-claude-events.jsonl --rounds-name hibor-history-agy-claude-rounds.json
  state=$(python3 -c "import json;print(json.load(open('$status'))['state'])")
  echo "round $round state=$state $(date -u)"
  [ "$state" = stopped_quota_exhausted ] || exit 1
  for wait in $(seq 40); do
    read -r week hours <<<"$(left)"
    if [ "$week" != "?" ]; then
      [ "$week" -lt 2 ] && { echo "weekly allowance used up"; exit 0; }
      [ "$hours" -ge 5 ] && break
    fi
    sleep 600
  done
done
