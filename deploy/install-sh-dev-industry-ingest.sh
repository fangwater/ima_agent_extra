#!/usr/bin/env bash
set -euo pipefail

cd /opt/industry-ingest
/usr/bin/python3 -c 'import psycopg2; from PIL import Image'
if ! id -u fundamentals_ingest >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin fundamentals_ingest
fi
runuser -u postgres -- psql -X --set=ON_ERROR_STOP=1 -h /var/run/postgresql -p 5435 -d fundamentals \
    -f db/sh_dev_industry_ingest_v1.sql
runuser -u postgres -- psql -X --set=ON_ERROR_STOP=1 -h /var/run/postgresql -p 5435 -d fundamentals \
    -f db/sh_dev_industry_ingest_images_v1.sql
runuser -u postgres -- psql -X --set=ON_ERROR_STOP=1 -h /var/run/postgresql -p 5435 -d fundamentals \
    -f db/sh_dev_industry_ingest_channels_v1.sql

hba=/etc/postgresql/16/fundamentals/pg_hba.conf
if ! awk '$1=="local" && $2=="fundamentals" && $3=="fundamentals_ingest" && $4=="peer" {found=1} END {exit !found}' "$hba"; then
    printf '\nlocal   fundamentals   fundamentals_ingest   peer\n' >> "$hba"
    pg_ctlcluster 16 fundamentals reload
fi
runuser -u fundamentals_ingest -- psql -X --set=ON_ERROR_STOP=1 -h /var/run/postgresql -p 5435 \
    -U fundamentals_ingest -d fundamentals -qAtc 'SELECT current_user' >/dev/null

install -m 0644 deploy/sh-dev-industry-ingest.service /etc/systemd/system/sh-dev-industry-ingest.service
systemctl daemon-reload
systemctl enable sh-dev-industry-ingest.service
systemctl restart sh-dev-industry-ingest.service
