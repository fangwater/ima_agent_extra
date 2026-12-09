"""Read-only replay of report issue dates mis-extracted as scalar market facts."""

import argparse
from collections import Counter
import csv
from datetime import date
import gzip
import re

import psycopg
from psycopg.rows import dict_row
import pymupdf

from .fact_projection_policy import ISSUE_DATE_FACTS as VERSION
from .historical_edition_identity_preflight import clean, native_lines, title_strings
from .historical_independent_review_audit import _FIELDS, _same
from .history_claim_projection import _archived_route, _fingerprint
from .luna_digest_v2_store import _storage_version, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .prepare import PYMUPDF_LOCK

VERSION_KEY = "issue_date_fact_exclusion_version"
PROJECTION_VERSION = "revision-projection-v1-issue-date-exclusion"
DISPOSITION = "exclude_report_issue_metadata_from_market_facts"
DIAGNOSTIC = "invalid_decimal_value"
_DATE = re.compile(r"(20\d{2})(?:年(\d{1,2})月(\d{1,2})日|([-/.])(\d{1,2})\4(\d{1,2}))")
_LABEL = re.compile(r"(?:报告日期|报告发布日期|发布日期)[:：]?")
_STATEMENT = re.compile(r"(?:该页)?(?:报告日期|报告发布日期)为(.+?)[。.]?")
_METRICS = {"报告日期", "发布日期", "报告发布日期", "日期"}


def stamp(text):
    match = _DATE.fullmatch(clean(text) if isinstance(text, str) else "")
    if match:
        try:
            return date(int(match[1]), int(match[2] or match[5]), int(match[3] or match[6]))
        except ValueError:
            pass
    return None


def _contains(outer, inner, tolerance=.007):
    return (outer[0] <= inner[0] + tolerance and outer[1] <= inner[1] + tolerance
            and outer[2] >= inner[2] - tolerance and outer[3] >= inner[3] - tolerance)


def _claim_state(row, initial):
    status = row.get("review_status")
    diagnostics = row.get("diagnostics")
    if status == "needs_code_repair":
        return diagnostics == [DIAGNOSTIC] or initial and diagnostics == ["calendar_date_not_scalar_value"]
    return initial and status == "ready_for_review" and diagnostics == []


def proof(row, lines, report_date, *, initial=False):
    """Identify a cover date supported by native text and the archived claim's geometry."""
    needed = stamp(row.get("quote"))
    if not needed:
        return "quote_not_full_calendar_date", None
    statement = _STATEMENT.fullmatch(clean(row.get("statement") or ""))
    if (row.get("page_number") != 1 or row.get("kind") != "observed"
            or not _claim_state(row, initial)
            or row.get("metric_category") != "other" or row.get("metric") not in _METRICS
            or row.get("measure_type") not in {"level", "unknown", "qualitative_state"}
            or row.get("value") is not None or row.get("unit") or row.get("comparison_basis_text")
            or row.get("comparison_kind") not in {None, "unknown"}
            or stamp(row.get("raw_value_text")) != needed
            or not statement or stamp(statement[1]) != needed):
        return "claim_not_cover_issue_date_only", None
    if report_date is not None and needed != report_date:
        return "conflicting_document_issue_date", None
    evidence = row.get("evidence") or {}
    boxes = evidence.get("bboxes") or ()
    if (evidence.get("page_number") != 1 or not evidence.get("source_kind", "").startswith("native_")
            or not evidence.get("block_ids") or not boxes
            or not all(isinstance(box, list) and len(box) == 4
                       and all(type(value) in (int, float) and 0 <= value <= 1 for value in box)
                       and box[0] < box[2] and box[1] < box[3] for box in boxes)
            or clean(row["quote"]) not in clean(evidence.get("matched_text") or "")):
        return "archived_native_evidence_unproved", None

    dates = [line for line in lines if line["box"][1] < .22 and stamp(line["text"]) == needed]
    if len(dates) != 1:
        return "native_cover_date_missing_or_ambiguous", None
    anchor = dates[0]
    location = anchor["box"]
    if not any(_contains(box, location) for box in boxes):
        return "cover_date_outside_archived_geometry", None

    labels = [line for line in lines if _LABEL.fullmatch(clean(line["text"]))
              and abs(line["box"][1] - location[1]) <= .007
              and line["box"][2] <= location[0]
              and any(_contains(box, line["box"]) and _contains(box, location) for box in boxes)]
    titles = [
        line for line in title_strings(lines, .22).values()
        if abs(line["box"][1] - location[1]) <= .012 and line["box"][2] <= location[0]
    ]
    if len(labels) == 1:
        reason, cue = "explicit_native_issue_label", labels[0]
    elif report_date == needed and len(titles) == 1:
        reason, cue = "native_masthead_with_document_issue", titles[0]
    else:
        return "native_publication_cue_unproved", None
    return reason, {
        "rule_version": VERSION, "document_issue": needed.isoformat(), "physical_page": 1,
        "native_date": anchor, "native_publication_cue": cue, "original_evidence": evidence,
        "original_review": {key: value for key, value in row.items() if key.startswith("review_")},
        "proposed_disposition": DISPOSITION,
    }


def inspect(run, ledger):
    path = local_path(run["bundle_path"])
    bundle = read_json(path)
    if (compute_run_id(bundle), bundle["pdf_sha256"], _storage_version(bundle), bundle["model"],
        bundle["admission_mode"]) != (
            run["run_id"], run["pdf_sha256"], run["runner_version"], run["model"], run["admission_mode"]):
        raise ValueError("Archived bundle identity differs")
    originals = [item for item in bundle["facts"] if item["item_id"] == run["item_id"]]
    current = run["claim"]
    if len(originals) != 1:
        return "archived_item_missing_or_ambiguous", None
    original = originals[0]
    # PostgreSQL stores a null numeric for an archived invalid scalar string.
    archived = {**original}
    if current["value"] is None and stamp(original.get("value")) == stamp(current["quote"]):
        archived["value"] = None
    different = sorted(field for field in _FIELDS["facts"] | {"review_status", "diagnostics", "page_number", "evidence"}
                       if not _same(field, archived.get(field), current.get(field)))
    if different:
        return "archived_fields_differ:" + ",".join(different), None
    route = _archived_route(path, bundle)
    if not route:
        return "route_archive_missing", None
    route_path, route_payload, route_sha = route
    if any(item["page_number"] == current["page_number"]
           for item in (*route_payload.get("skipped_pages", ()), *bundle.get("skipped_pages", ()))):
        return "page_archived_as_skipped", None
    pdf = local_path(run["pdf_path"])
    if sha256(pdf) != run["pdf_sha256"]:
        raise ValueError("Original PDF checksum differs")
    if (current["page_number"], current["quote"], current["statement"]) != (
            int(ledger["原页"]), ledger["原引文"], ledger["原陈述"]):
        return "current_claim_differs_from_ledger", None
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != bundle["page_count"]:
            raise ValueError("Original PDF page count differs")
        if doc[0].rotation:
            return "native_page_rotation_unproved", None
        report_date = _cover_report_date(doc[0])
        if run["doc_report_date"] and run["doc_report_date"] != report_date:
            return "conflicting_document_issue_date", None
        classification, result = proof(current, native_lines(doc[0]), report_date)
    if result:
        result.update(bundle_path=relative(path), bundle_sha256=sha256(path), pdf_path=relative(pdf),
                      pdf_sha256=run["pdf_sha256"], route_path=relative(route_path), route_sha256=route_sha,
                      original_item=originals[0])
    return classification, result


def _cover_report_date(cover):
    from .luna_digest_v2_labels import _parse_cover_report_date

    return stamp(_parse_cover_report_date(cover.get_text("text")))


def _exclude_facts(facts, pdf, pdf_sha, *, initial):
    """Apply the versioned source proof before the independent-review stage."""
    candidates = [row for row in facts if row.get("page_number") == 1
                  and _claim_state(row, initial) and stamp(row.get("quote"))]
    if not candidates:
        return facts, []
    pdf = local_path(pdf)
    if sha256(pdf) != pdf_sha:
        raise ValueError("Issue-date initial source PDF checksum differs")
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        cover = doc[0]
        if cover.rotation:
            return facts, []
        lines = native_lines(cover)
        report_date = _cover_report_date(cover)
        exclusions = []
        for row in candidates:
            source_row = row
            if stamp(row.get("value")) == stamp(row["quote"]):
                source_row = {**row, "value": None}
            _, result = proof(source_row, lines, report_date, initial=initial)
            if result:
                exclusions.append({
                    "item": row, "reason": DISPOSITION, "rule_version": VERSION,
                    "evidence": row["evidence"], "proof": {**result, "pdf_sha256": pdf_sha},
                })
    excluded = {entry["item"]["item_id"] for entry in exclusions}
    return [row for row in facts if row["item_id"] not in excluded], exclusions


def exclude_initial_facts(facts, pdf, pdf_sha):
    return _exclude_facts(facts, pdf, pdf_sha, initial=True)


def project_issue_date_exclusions(path, parent_run, products, item_ids):
    """Replay and archive only the selected pending extraction artifacts."""
    path = local_path(path)
    parent = read_json(path)
    if compute_run_id(parent) != parent_run or not item_ids or len(set(item_ids)) != len(item_ids):
        raise ValueError("Issue-date projection parent or item identities differ")
    selected = set(item_ids)
    targets = [row for row in parent["facts"] if row["item_id"] in selected]
    if len(targets) != len(selected):
        raise ValueError("Selected items are absent or ambiguous in the issue-date parent")
    pdf = local_path(parent["pdf_path"])
    route = _archived_route(path, parent)
    if not route:
        raise ValueError("Issue-date source route is missing")
    route_path, route_payload, route_sha = route
    if any(item["page_number"] == 1 for item in (*route_payload.get("skipped_pages", ()), *parent.get("skipped_pages", ()))):
        raise ValueError("Issue-date source cover is archived as skipped")
    _, exclusions = _exclude_facts(targets, pdf, parent["pdf_sha256"], initial=False)
    if {entry["item"]["item_id"] for entry in exclusions} != selected:
        raise ValueError("Current parent did not reproduce all requested issue-date exclusions")
    meta = {
        "rule_version": PROJECTION_VERSION, "issue_date_fact_exclusion_version": VERSION,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": parent["pdf_sha256"], "route_path": relative(route_path), "route_sha256": route_sha,
        "products": sorted(set(products or ())), "excluded_ids": sorted(selected), "fact_ids": [], "item_ids": [],
    }
    return fact_exclusion_successor(parent, meta, exclusions)


def fact_exclusion_successor(parent, meta, exclusions):
    selected = set(meta["excluded_ids"])
    exclusions.sort(key=lambda entry: entry["item"]["item_id"])
    facts = [row for row in parent["facts"] if row["item_id"] not in selected]
    repair_needed = [item for item in parent.get("repair_needed", ()) if item["item_id"] not in selected]
    prior_projections = {"revision_projection", "history_claim_projection", "page_field_projection",
                         "report_edition_projection", "view_recovery_projection", "non_price_projection"}
    return {
        **{key: value for key, value in parent.items() if key not in prior_projections},
        "revision_projection": meta, "version": f"{parent['version']}+{meta['rule_version']}.{_fingerprint(meta)[:16]}",
        "facts": facts, "repair_needed": repair_needed,
        "source_exclusions": [*parent.get("source_exclusions", ()), *exclusions],
        "counts": {**parent["counts"], "facts_total": len(facts), "repair_needed": len(repair_needed)},
        "usage": {**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
                  "source_extraction_usage": parent.get("usage", {})},
    }


def replay_issue_date_exclusions(bundle):
    meta = bundle["revision_projection"]
    expected = project_issue_date_exclusions(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["excluded_ids"])
    if expected != bundle:
        raise ValueError("Issue-date projection differs from its immutable replay")
    return expected


def audit(ledger):
    with gzip.open(ledger, "rt", encoding="utf-8-sig") as stream:
        candidates = [row for row in csv.DictReader(stream)
                      if row["类型"] == "facts" and row["最终状态"] == "unresolved" and row["原诊断"] == DIAGNOSTIC]
    outcomes = Counter()
    details = []
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL search_path=ima_reports,pg_catalog")
        identity = db.execute("""SELECT current_database() AS db,current_setting('port') AS port,
                              inet_server_addr() AS ip,transaction_timestamp() AS at""").fetchone()
        if (identity["db"], identity["port"], identity["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the project local PostgreSQL cluster")
        for row in candidates:
            result = None
            digest, item_id = row["PDF_SHA256"], row["条目ID"]
            run = None
            if not stamp(row["原引文"]):
                reason = "quote_not_full_calendar_date"
            else:
                run = db.execute("""
                    SELECT r.*, n.doc_report_date, to_jsonb(f) AS claim, f.item_id
                    FROM digest_v2_latest_runs l JOIN digest_v2_runs r USING(pdf_sha256,run_id)
                    JOIN digest_v2_facts f USING(pdf_sha256,run_id)
                    LEFT JOIN digest_v2_report_identities n USING(pdf_sha256)
                    WHERE pdf_sha256=%s AND f.item_id=%s
                """, (digest, item_id)).fetchone()
                if run:
                    reason, result = inspect(run, row)
                else:
                    reason = "latest_claim_missing"
            outcomes[reason] += 1
            details.append({"pdf_sha256": digest, "item_id": item_id, "run_id": run["run_id"] if run else None,
                            "outcome": reason, "proof": result})
    return {
        "version": VERSION, "snapshot_at": identity["at"].isoformat(), "ledger": relative(ledger),
        "ledger_sha256": sha256(ledger), "candidates": len(candidates), "outcomes": dict(sorted(outcomes.items())),
        "proved_items": sum(bool(entry["proof"]) for entry in details),
        "proved_pdfs": len({entry["pdf_sha256"] for entry in details if entry["proof"]}),
        "model_calls": 0, "details": details,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger")
    parser.add_argument("output")
    args = parser.parse_args()
    write_json(local_path(args.output, must_exist=False), audit(local_path(args.ledger)))
