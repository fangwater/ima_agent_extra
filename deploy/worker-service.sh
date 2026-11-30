#!/usr/bin/env bash
set -euo pipefail
root=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra
unit=ima-agent-worker.service
case "${1:-}" in
 install) systemctl --user link "$root/deploy/$unit"; systemctl --user daemon-reload ;;
 start) systemctl --user start "$unit" ;;
 status) systemctl --user status "$unit" ;;
 *) printf '%s\n' 'Usage: deploy/worker-service.sh install|start|status' >&2; exit 2 ;;
esac
