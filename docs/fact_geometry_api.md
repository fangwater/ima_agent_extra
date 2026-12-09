# Fact geometry supplements

The Rust report gateway serves `GET /api/report-fact-geometry` alongside the existing gRPC-Web report detail. Supply `pdf_sha256`, `run_id`, and `item_id` from the latest report detail. The browser helper is `fetchFactGeometry` in `frontend-v2/src/api/factGeometry.ts`.

A successful response contains the original review metadata under `original_review` and the geometrical proof under `supplement`. `supplement.review_status` is `not_independently_reviewed`. Clients keep the original evidence and review fields from report detail and display the supplement with its own label.

| Response | Meaning |
| --- | --- |
| 200 | The sidecar proof matches the live fact and its original review. |
| 400 | At least one identity parameter is malformed. |
| 404 | Supplements are disabled, this identity has no proof, or the run is no longer current. |
| 409 | The fact or original review differs from the archive used by the proof. |
| 503 | The configured index, pinned files, replay, or database read failed. |

## Service configuration

The report gateway starts with supplements disabled. To enable the endpoint, configure both environment variables for `ima-analyst-db.service`.

```ini
[Service]
Environment=ANALYST_DB_FACT_GEOMETRY_INDEX=data/agent_improvements/historical-admitted-fact-geometry-v1/sidecars/index.json
Environment=ANALYST_DB_FACT_GEOMETRY_INDEX_SHA256=<verified index SHA-256>
```

Deploy the Rust binary and Python snapshot module together. The service account needs read access to the index, child packages, pinned archives and prepared files, and execute access to the project's `.venv-agent/bin/python`. The read-only SQL uses the existing local PostgreSQL service and requires no schema change. Before scheduling a restart, verify the index using `python -m agent.admitted_fact_geometry_sidecar verify INDEX SHA256` under the service account. Restart the web service to load a newly approved index.

The gateway builds an immutable in-process snapshot on the first configured request. It launches the Python replay once per process. Each matching request checks file identity and timestamps for dependencies, hashes the small index and child files, and selects one live fact by exact identity. It rechecks the pinned files before responding. Responses use `Cache-Control: no-store`. A stale snapshot remains unavailable until restart with a verified index.
