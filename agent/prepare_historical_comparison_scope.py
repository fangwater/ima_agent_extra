"""Prepare pending-only comparison revisions from a PostgreSQL read-only snapshot."""

import argparse
from collections import Counter, defaultdict

import psycopg
from psycopg.rows import dict_row

from . import paired_comparison_columns as panels, paired_comparison_sign as panel_sign
from .history_claim_readback import columns_match
from .historical_comparison_scope_fields import DIAGNOSTIC
from .historical_comparison_scope_revision import (
    PANELS_VERSION, SIGN_VERSION, REVIEW_VERSION, VERSION, plausible, project_comparison_scope, replay_comparison_scope, screen,
)
from .historical_comparison_table_continuation import SCREEN_METRICS
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def prepare(directory, *, include_reviewed=False, paired_columns=False, signs=False):
    directory.mkdir(parents=True, exist_ok=False)
    revision_version = PANELS_VERSION if paired_columns else VERSION
    if signs:
        revision_version = SIGN_VERSION
    if include_reviewed:
        revision_version = REVIEW_VERSION
    counts, grouped = Counter(), defaultdict(list)
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = db.execute("""
            SELECT current_database() db, current_setting('port') port, inet_server_addr() ip,
                   transaction_timestamp()::text AS captured
        """).fetchone()
        if (source["db"], source["port"], source["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the dedicated local project socket")
        records = db.execute("""
            SELECT to_jsonb(f) AS fact, f.value, f.value_std, l.products, r.bundle_path
            FROM ima_reports.digest_v2_facts f
            JOIN ima_reports.digest_v2_latest_runs l USING (pdf_sha256,run_id)
            JOIN ima_reports.digest_v2_runs r USING (pdf_sha256,run_id)
            WHERE (%s AND f.review_status='needs_code_repair' AND f.measure_type='absolute_change'
                          AND f.kind='observed' AND f.value<>0 AND f.metric=ANY(%s)
                          AND f.evidence->>'source_kind'='visual_table_image')
               OR (NOT %s AND f.review_status = 'needs_code_repair' AND (f.diagnostics = jsonb_build_array(%s::text)
                   OR (%s AND f.diagnostics ? %s)))
               OR (%s AND f.review_status IN ('verified','needs_revision') AND f.metric = ANY(%s)
                   AND f.evidence->>'source_kind' = 'visual_table_image' AND f.page_number > 1
                   AND f.asof IS NOT NULL AND f.period_text = f.asof::text
                   AND jsonb_array_length(f.evidence->'bboxes') = 1
                   AND (f.evidence->'bboxes'->0->>1)::float < 0.15)
            ORDER BY f.pdf_sha256, f.item_id
        """, (signs, list(panels.FREQUENCIES), signs, DIAGNOSTIC, paired_columns, DIAGNOSTIC,
              include_reviewed, list(SCREEN_METRICS)))
        for record in records:
            fact = record["fact"]
            counter = "frequency_diagnostic" if paired_columns else "single_frequency_diagnostic"
            if signs:
                counter = "nonzero_visual_comparison"
            counts[counter if fact["review_status"] == "needs_code_repair" else "reviewed_table_surface"] += 1
            matches = panels.plausible(fact) if paired_columns else plausible(fact, include_reviewed=include_reviewed)
            if signs:
                matches = panel_sign.plausible(fact)
            if matches:
                grouped[record["bundle_path"]].append(record)
                counts["surface"] += 1
    manifest, rejected = [], []
    for path, candidates in sorted(grouped.items()):
        archive = read_json(local_path(path))
        by_id = {r["item_id"]: r for r in archive["facts"]}
        parent_run = candidates[0]["fact"]["run_id"]
        product_scope = candidates[0]["products"]
        selected = []
        for candidate in candidates:
            fact = candidate["fact"]
            key = fact["item_id"]
            if key in by_id and all(by_id[key].get(field) == fact.get(field) for field in (
                "evidence", "diagnostics", "review_status", "quote", "statement", "asof",
                "period_text", "comparison_kind", "comparison_basis_text", "review_reason",
            )):
                if paired_columns or signs:
                    columns_match({**fact, "value": candidate["value"], "value_std": candidate["value_std"]}, by_id[key])
                selected.append(key)
            else:
                rejected.append({"parent_run": parent_run, "item_id": key, "reason": "archived_fact_drift"})
        if not selected:
            continue
        try:
            proved, blocked = screen(path, parent_run, selected, revision_version=revision_version)
        except ValueError as error:
            blocked = dict.fromkeys(selected, str(error))
            proved = []
        rejected.extend({"parent_run": parent_run, "item_id": key, "reason": why} for key, why in blocked.items())
        if not proved:
            continue
        child = project_comparison_scope(path, parent_run, product_scope, proved, revision_version=revision_version)
        child_run = compute_run_id(child)
        child_path = directory / "bundles" / child_run / "bundle.json"
        write_json(child_path, child)
        replay_comparison_scope(read_json(child_path))
        manifest.append({"parent_run": parent_run, "child_run": child_run, "pdf_sha256": child["pdf_sha256"],
                         "bundle_path": relative(child_path), "bundle_sha256": sha256(child_path),
                         "fact_ids": proved, "item_ids": [], "report_date": child.get("report_date")})
        for proposal in child["revision_projection"]["proofs"].values():
            proof = proposal["source_proof"]
            counts[proof.get("rule") or "table_continuation_date"] += 1
            old_status = proposal["original_review"]["review_status"]
            if old_status in {"verified", "needs_revision"}:
                counts[f"reopened_{old_status}"] += 1
    counts.update(staged_runs=len(manifest), staged_facts=sum(len(r["fact_ids"]) for r in manifest),
                  rejected=len(rejected))
    write_json(directory / "screening.json", {"source": source, "counts": dict(counts), "rejected": rejected})
    write_json(directory / "manifest.json", {"pending_only": True, "runs": manifest})
    print(dict(counts), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="New directory inside the project root")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--paired-signs", action="store_true", help="Check visual table signs against printed numbers")
    scope.add_argument("--include-reviewed-continuations", action="store_true",
                        help="Require and pin any earlier review when reopening a wrong table date")
    scope.add_argument("--paired-columns", action="store_true", help="Bind same-side headings of repeated PDF tables")
    args = parser.parse_args()
    prepare(local_path(args.out, must_exist=False), include_reviewed=args.include_reviewed_continuations,
            paired_columns=args.paired_columns, signs=args.paired_signs)


if __name__ == "__main__":
    main()
