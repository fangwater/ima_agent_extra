# Refreshing historical price reads

The read policy keeps extracted directions, implications, evidence, and review status in the source records. Views with unresolved non-price direction, a source conflict, or a pending physical-only direction correction produce a null price score. They can still be inspected in the raw view API. An explicit accepted price judgement remains eligible under the existing rules.

Deploy the Rust API, browser bundle, and Python date publisher from the same change before enqueuing a refresh. The regular API and publisher do not need new PostgreSQL tables or a migration. Use the project Unix-socket service and NVMe temporary directory for all commands.

```sh
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export PGSERVICEFILE="$PWD/postgresql/pg_service.conf"
export PGSERVICE=ima_reports
.venv-agent/bin/python -m agent.refresh_price_read_history --dry-run
.venv-agent/bin/python -m agent.refresh_price_read_history --apply
.venv-agent/bin/python -m agent.publish_digest_days --wait
.venv-agent/bin/python -m agent.refresh_price_read_history --verify
```

The enqueue command selects both current product-day links and previous date buckets which still reference affected reports. It takes the shared scale lock and uses a separate generation key on the existing queue. Repeating it before publication does not duplicate entries. A new generation from another import still triggers the normal reread before the date is committed. Repeating it after publication finds the current policy marker and does not queue already refreshed buckets.

The date publisher rebuilds both `all` and `verified` rows in `digest_v2_product_day_summary` and `digest_v2_product_day_events`, along with normal coverage for those dates. Its product queue recalculates chronological institution stance changes and product coverage. The special refresh key prevents reading original PDFs for identity during these date publications. The date selection uses registered effective dates, including `未知日期`. If an affected report has an eligible calculated product and lacks its normal day link, the enqueue command stops with a diagnostic.

Verification checks the current derived marker, expected event rows, outstanding refresh keys, and numeric compact event entries with an exact diagnosed source run and item ID. The raw archival `digest_v2_views` rows are read only in this workflow. If offline downloads are in use, regenerate the bounded and monthly exports after the queue has drained.

```sh
.venv-agent/bin/python -m agent.luna_digest_v2_scale_sync --export
```
