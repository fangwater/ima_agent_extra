#!/usr/bin/env bash
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
pg_programs=/mnt/nvme-raid0-28t/apps/pgsql16/bin
pg_data="$project_root/postgresql/data"
pg_log="$project_root/postgresql/logs/launcher.log"

if [[ "$project_root" != /mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra ]]; then
  echo 'Refusing to manage PostgreSQL outside the configured NVMe project directory.' >&2
  exit 1
fi
if [[ ! -f "$pg_data/PG_VERSION" ]]; then
  echo 'The project PostgreSQL cluster has not been initialized.' >&2
  exit 1
fi
case "${1:-status}" in
  start) exec "$pg_programs/pg_ctl" -D "$pg_data" -l "$pg_log" -w start ;;
  stop) exec "$pg_programs/pg_ctl" -D "$pg_data" -w -m fast stop ;;
  restart) exec "$pg_programs/pg_ctl" -D "$pg_data" -l "$pg_log" -w -m fast restart ;;
  reload) exec "$pg_programs/pg_ctl" -D "$pg_data" reload ;;
  status) exec "$pg_programs/pg_ctl" -D "$pg_data" status ;;
  *) echo 'Usage: db/pg_ctl.sh {start|stop|restart|reload|status}' >&2; exit 2 ;;
esac
