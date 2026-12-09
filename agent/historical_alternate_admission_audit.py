"""Read-only census of alternate admitted claims on the exact same PDF."""

import argparse
from collections import Counter, defaultdict
import csv
import gzip
from functools import lru_cache

import psycopg
import pymupdf
from psycopg.rows import dict_row

from .historical_independent_review_audit import _FIELDS, _VERSIONS, _same, _sources
from .history_claim_projection import _archived_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, relative, sha256, write_json

VERSION = "historical-alternate-admission-audit-v1"
PENDING = ["needs_code_repair", "needs_revision"]
ADMITTED = ["verified", "code_validated"]


def valid_boxes(evidence, page):
    boxes = evidence.get("bboxes")
    return evidence.get("page_number") == page and bool(boxes) and all(
        isinstance(box, list) and len(box) == 4
        and all(type(value) in (int, float) and 0 <= value <= 1 for value in box)
        and box[0] < box[2] and box[1] < box[3]
        for box in boxes
    )


@lru_cache(maxsize=512)
def physical_pdf(path):
    checksum = sha256(path)
    with pymupdf.open(path) as pdf:
        return checksum, pdf.page_count


def verify_candidates(exact, runs):
    reasons = defaultdict(set)
    for row in exact:
        kind = row["kind"]
        digest = row["pdf_sha256"]
        target = row["run_id"], kind, row["item_id"]
        entries = [runs[row[prefix + "run_id"]] for prefix in ("", "alt_")]
        archive, ancestry, failures, _ = _sources(entries, digest, [])
        check = {"archive_failures": failures}
        blockers = set()
        bundles = []
        for prefix, entry in zip(("", "alt_"), entries):
            run_id, bundle_path, _, _, _, pdf_path = entry
            path = local_path(bundle_path, must_exist=False)
            status = check[prefix + "source"] = {}
            if run_id not in ancestry:
                blockers.add(prefix + "bundle_or_ancestry_unproved")
                continue
            bundle, status["bundle_sha256"] = archive[path]
            bundles.append(bundle)
            status["ancestry"] = [
                {"run_id": compute_run_id(archive[ancestor][0]), "bundle_path": relative(ancestor),
                 "sha256": archive[ancestor][1]}
                for ancestor in sorted(ancestry[run_id])
            ]
            claim = row[prefix + "claim"]
            matched = [item for item in bundle[kind] if item["item_id"] == claim["item_id"]]
            status["bundle_reproduces_db_claim"] = len(matched) == 1 and all(
                _same(field, matched[0].get(field), claim.get(field))
                for field in _FIELDS[kind] | {"page_number", "evidence", "review_status"}
            )
            if not status["bundle_reproduces_db_claim"]:
                blockers.add(prefix + "db_claim_differs_from_bundle")
            try:
                pdf, page_count = physical_pdf(local_path(pdf_path))
                status["pdf_sha256"] = pdf
                status["pdf_page_count"] = page_count
                if pdf != digest or page_count != bundle["page_count"] or claim["page_number"] > page_count:
                    blockers.add(prefix + "original_pdf_identity_differs")
            except (OSError, ValueError, RuntimeError):
                blockers.add(prefix + "original_pdf_unproved")
            try:
                route = _archived_route(path, bundle)
                if route:
                    status["route_path"], status["route_sha256"] = relative(route[0]), route[2]
                else:
                    blockers.add(prefix + "route_archive_missing")
            except (OSError, ValueError, KeyError, TypeError):
                blockers.add(prefix + "route_identity_unproved")
            status["archived_review_metadata"] = {
                key: bundle[key] for key in bundle if key in ("review_model", "review_backend", "transport_backend")
            }
            status["review_stage_requests"] = sorted({
                relative(request) for ancestor in ancestry[run_id]
                for request in ancestor.parent.glob("stages/*review*/request.json")
            })
        if len(bundles) == 2:
            policy = (*_VERSIONS, "version", "fact_contract_version", "model", "admission_mode")
            check["different_policy_fields"] = [field for field in policy if bundles[0].get(field) != bundles[1].get(field)]
            if check["different_policy_fields"]:
                blockers.add("extraction_runner_or_rule_identity_differs")
            if check["source"].get("route_sha256") != check["alt_source"].get("route_sha256"):
                blockers.add("route_identity_differs")
        if not row["evidence_equal"]:
            blockers.add("full_evidence_differs")
        if row["alt_status"] == "code_validated":
            blockers.add("alternate_admission_is_programmatic")
        if check.get("alt_source", {}).get("review_stage_requests"):
            blockers.add("independent_receipt_requires_full_replay")
        else:
            blockers.add("no_independent_review_request_in_alternate_ancestry")
        check["blockers"] = sorted(blockers)
        check["reusable_independent_approval"] = False
        row["verification"] = check
        for reason in blockers:
            reasons[reason].add(target)
    return {reason: len(items) for reason, items in sorted(reasons.items())}


def census(ledger):
    with gzip.open(ledger, "rt", encoding="utf-8-sig") as stream:
        rows = [(row["PDF_SHA256"], row["类型"], row["条目ID"])
                for row in csv.DictReader(stream) if row["最终状态"] == "review_required"]
    excluded = set(rows)
    if len(rows) != len(excluded) or len(excluded) != 1064:
        raise ValueError("Expected 1,064 unique corrected claims in the five-round ledger")

    totals = Counter()
    reports = defaultdict(set)
    targets = defaultdict(set)
    pairs = Counter()
    exact = []
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL search_path=ima_reports,pg_catalog")
        identity = db.execute("""SELECT current_database() AS db, current_setting('port') AS port,
                              inet_server_addr() AS ip, transaction_timestamp() AS at""").fetchone()
        if (identity["db"], identity["port"], identity["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the project local PostgreSQL cluster")
        for kind, fields in sorted(_FIELDS.items()):
            with db.cursor(name=f"targets_{kind}") as cursor:
                cursor.execute(f"""
                    SELECT p.pdf_sha256,p.run_id,p.item_id,p.review_status
                    FROM digest_v2_{kind} p JOIN digest_v2_latest_runs l USING(pdf_sha256,run_id)
                    WHERE p.review_status=ANY(%s)
                """, (PENDING,))
                for row in cursor:
                    key = (kind, row["review_status"])
                    if (row["pdf_sha256"], kind, row["item_id"]) in excluded:
                        totals[(*key, "excluded")] += 1
                        continue
                    totals[(*key, "items")] += 1
                    reports[key].add(row["pdf_sha256"])

            field_eq = " AND ".join(f"a.{field} IS NOT DISTINCT FROM p.{field}" for field in sorted(fields))
            with db.cursor(name=f"pairs_{kind}") as cursor:
                cursor.execute(f"""
                    SELECT p.pdf_sha256, p.run_id, p.item_id, p.review_status, p.page_number,
                           a.run_id AS alt_run_id, a.item_id AS alt_item_id,
                           a.review_status AS alt_status, a.page_number AS alt_page,
                           p.evidence, a.evidence AS alt_evidence, ({field_eq}) AS fields_equal,
                           p.evidence=a.evidence AS evidence_equal
                    FROM digest_v2_{kind} p JOIN digest_v2_latest_runs l USING(pdf_sha256,run_id)
                    JOIN digest_v2_{kind} a ON a.pdf_sha256=p.pdf_sha256 AND a.run_id<>p.run_id
                         AND (a.item_id=p.item_id OR a.quote=p.quote)
                    WHERE p.review_status=ANY(%s) AND a.review_status=ANY(%s)
                """, (PENDING, ADMITTED))
                for row in cursor:
                    if (row["pdf_sha256"], kind, row["item_id"]) in excluded:
                        continue
                    scope = kind, row["review_status"], row["alt_status"]
                    key = row["run_id"], row["item_id"]
                    labels = ["id_or_quote"]
                    same_id = row["item_id"] == row["alt_item_id"]
                    same_page = row["page_number"] == row["alt_page"]
                    if same_id:
                        labels.append("same_id")
                    if same_page:
                        labels.append("same_page")
                    if row["fields_equal"]:
                        labels.append("exact_fields")
                    if (same_page and valid_boxes(row["evidence"], row["page_number"])
                            and valid_boxes(row["alt_evidence"], row["alt_page"])
                            and row["evidence"]["bboxes"] == row["alt_evidence"]["bboxes"]):
                        labels.append("same_page_and_geometry")
                        if row["fields_equal"]:
                            labels.append("exact_fields_and_geometry")
                            if row["evidence_equal"]:
                                labels.append("exact_fields_and_full_evidence")
                            if not same_id:
                                labels.append("exact_fields_and_geometry_different_id")
                            exact.append({"kind": kind, **row})
                    for label in labels:
                        pairs[(*scope, label)] += 1
                        pairs[(*scope[:2], "any_admitted", label)] += 1
                        targets[(*scope, label)].add(key)
                        targets[(*scope[:2], "any_admitted", label)].add(key)

        all_runs = {}
        run_ids = sorted({row[field] for row in exact for field in ("run_id", "alt_run_id")})
        for run in db.execute("""SELECT run_id,bundle_path,runner_version,model,admission_mode,pdf_path
                                 FROM digest_v2_runs WHERE run_id=ANY(%s)""", (run_ids,)):
            all_runs[run["run_id"]] = tuple(run.values())
        for entry in exact:
            kind = entry["kind"]
            for prefix in ("", "alt_"):
                query = f"""SELECT to_jsonb(i) AS claim FROM digest_v2_{kind} i
                             WHERE i.run_id=%s AND i.item_id=%s"""
                entry[prefix + "claim"] = db.execute(
                    query, (entry[prefix + "run_id"], entry[prefix + "item_id"])
                ).fetchone()["claim"]

    blockers = verify_candidates(exact, all_runs)
    return {
        "version": VERSION,
        "snapshot_at": identity["at"].isoformat(),
        "exclusion_ledger": relative(ledger),
        "exclusion_sha256": sha256(ledger),
        "exclusion_ledger_items": len(excluded),
        "target_reports": len(set().union(*reports.values())),
        "population": [
            {"kind": kind, "status": status, "items": totals[kind, status, "items"],
             "reports": len(reports[kind, status]), "excluded": totals[kind, status, "excluded"]}
            for kind in sorted(_FIELDS) for status in PENDING
        ],
        "comparisons": [
            {"kind": key[0], "status": key[1], "alternate_status": key[2], "test": key[3],
             "items": len(items), "pairs": pairs.get(key)}
            for key, items in sorted(targets.items())
        ],
        "reuse_blocker_targets": blockers,
        "reusable_independent_approvals": 0,
        "exact_candidates": exact,
        "candidate_runs": all_runs,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("ledger")
    cli.add_argument("output")
    args = cli.parse_args()
    write_json(local_path(args.output, must_exist=False), census(local_path(args.ledger)))
