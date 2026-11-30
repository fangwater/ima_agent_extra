# Project storage and database rules

## Storage

- The physical project root is `/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra`.
- `/home/fanghaizhou/ima_agent_extra` is a compatibility symlink to that NVMe directory. Keep this link usable for existing tools and file links.
- All project data must stay on this NVMe filesystem: PDFs, archives, catalogs, ledgers, extracted text, indexes, caches, virtual environments, temporary files, and database data/logs.
- Reports remain under `商品期货研报/`, preserving exchange folders and original PDF bytes. Large files must not be stored on the system partition.
- Before a storage migration, verify the copied PDF SHA-256 values and archive checksum. Remove the old physical copies only after verification and link cutover succeed.

## PostgreSQL

- Reuse the PostgreSQL 16 programs at `/mnt/nvme-raid0-28t/apps/pgsql16/bin`.
- This project owns an independent cluster at `postgresql/data/` under the physical project root. Its WAL, logs, and runtime files must also stay under this root.
- Use database `ima_reports`, schema `ima_reports`, and the local Unix socket in `postgresql/run/` with port identifier `5435`.
- Connection settings are in `postgresql/pg_service.conf`; use `PGSERVICEFILE=<physical root>/postgresql/pg_service.conf PGSERVICE=ima_reports`.
- Local socket authentication uses the operating-system account. Do not expose the database on the network or add credentials to source files or logs.
- The user service `ima-reports-postgres.service` is enabled and starts this cluster automatically. Manage it with `systemctl --user {start|stop|restart|status} ima-reports-postgres.service`; `db/pg_ctl.sh` is its underlying helper.
- Do not change the machine's existing PostgreSQL instances on ports 5432–5434.
- Import using `.venv-db/bin/python db/import_manifest.py --apply`. With no explicit database overrides, the importer selects this project's service configuration automatically. The importer must remain transactional and repeatable, preserving manual tags, notes, and previously archived file references.
- Store PDF bytes as files; PostgreSQL stores metadata, relative paths, checksums, and synchronization status. Preserve missing-source records instead of deleting them.

## Verification

- Set `TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp` and `PIP_CACHE_DIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/.cache/pip` when running project tools.

- Run `python3 -m unittest discover -s db -p 'test_*.py'` for import validation changes.
- Before an import, run `db/import_manifest.py --dry-run`. After importing, read back counts, check that resolved file paths are on NVMe, and confirm repeated imports do not create duplicate records.
- Classifications are based on report titles and product keywords. Do not describe them as a full-text review.
- Do not print or persist IMA API keys, login headers, signed download URLs, or temporary COS credentials. Continue to follow the official IMA skill for uploads.

## Agent design and model preference

- The user's preferred direction is **deterministic code first, Luna only where interpretation is needed**. Minimize the number of AI interventions, not merely model size or price. Use Luna for unresolved semantic extraction, entity/role ambiguity, relationships and contextual review; do not default to repeated whole-document Terra/Sol rewrites.
- Code owns PDF/page/layout handling, stable identifiers, fixed/empty fields, Decimal handling, evidence coordinates and source hashes, diagnostic aggregation, duplicate counts, budgets, checkpoints and transactional imports. Code must not guess facts, comparison periods, source roles or precise chart values.
- Prefer compact structured decisions and bounded field-level patches. Preserve untouched claims and original raw responses; collect independent validation errors together instead of repeatedly asking a model to rewrite a full payload after the first error.
- Model tools should be narrow, bounded PDF inspection tools. The host controls file scope and database writes; do not give the normal extraction agent unrestricted shell or database authority.
- Use separate review contexts and complete evidence/coverage checks. Two Luna passes do not constitute independent models or independent original sources. Unresolved substantive problems stay pending rather than being passed by format validation alone.
- Do not automatically escalate failed jobs to Terra/Sol or add unbounded retries. Record any justified exception and the actual model/call usage. Existing in-flight jobs retain their original provenance and artifacts; do not rewrite them as Luna runs.
- A preference/design change is not a production migration. Preserve historical payloads and review hashes, verify actual runtime model/tool compatibility, and test the new route before switching defaults. Continue imports already authorized by the user after validation; do not introduce routine per-report approval prompts.
- Migration design: `docs/luna_code_digest_design.md`.

## Minimize AI in routine operation

- Code owns orchestration as well as execution: queue selection, incremental updates, routing, validation, retries within declared policy, checkpoints and result publication. Do not use an AI conversation to decide routine next steps that a state machine can determine.
- Try deterministic tools and previously verified, version-compatible results first. Reuse results only when source content, evidence and relevant rule/prompt/schema dependencies still match; a similar title or institution alone is not sufficient.
- Each model call must have a concrete unresolved semantic question and the smallest sufficient source context. Do not ask Luna to reformat JSON, calculate values, repeat successful extraction or re-review unchanged evidence without a reason.
- After resolving a recurring case, move its deterministic parts into reusable code or supported mappings with regression examples. Keep genuinely contextual judgment with Luna; never replace ambiguity with guessed facts or reduce evidence requirements just to reduce calls.
- Track document-processing calls, AI-assisted routing/repair interventions, token usage, zero-call reuse and unresolved coverage separately. Development-time AI calls are separate from recurring production cost. Prefer improvements that reduce recurring interventions while retaining extraction quality.
- Existing semantic review and admission requirements remain until a replacement route is implemented and validated; this preference is not itself permission to declare unreviewed content complete.

## Improve the agent while processing reports

- Report processing and agent improvement are one continuing workflow. Use real failures, omissions, review disagreements and repeated manual steps to improve the reusable agent during authorized work; do not stop at recording a failure when its general cause can be fixed.
- For each substantive recurring issue, retain the source PDF and original result, identify whether the cause is parsing, evidence binding, validation, semantic interpretation or orchestration, then implement the smallest reusable correction. Prefer code tools for deterministic work; use Luna and scoped prompts for interpretation.
- Add a regression example from the actual failure and counterexamples that should still be rejected. Re-run the affected source through the corrected version and check semantic fidelity, evidence coverage, model calls and token usage. A validator passing is not a semantic success.
- Do not hardcode report IDs, claim IDs or sample-specific answers. Correct faulty validators rather than prompting Luna to change a supported fact to satisfy them. Keep source roles, observations, estimates and forecasts distinct.
- Version changed rules/prompts and retain old job artifacts and review decisions. Verify new behavior separately from historical replay; do not rewrite an earlier rejected run as accepted or invalidate replay silently.
- Record the problem, reusable change, regression evidence, actual reprocessing outcome and remaining gap in PLAN.md. Feed the improvement into subsequent relevant reports; a standalone pilot is an intermediate result, not the end of agent development.
