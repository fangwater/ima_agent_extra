"""Freeze and replay physical daily commentary against raw and projected extraction."""

from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import re

import pymupdf

from . import scanned_daily_comment_scope as rule
from .historical_quote_claim_identity import _same_rows, _source_hits, _norm, _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json
from .scanned_basis_prepared import prepared_path_matches
from .scanned_daily_comment_rows import open_page, prove_row
from .historical_view_fields import _text

VERSION = "revision-projection-v1-scanned-daily-comment"
REGIONAL_SUPPLY_VERSION = "revision-projection-v1-scanned-regional-supply"
_RECEIPT = ("stage", "request_sha256", "request_file_sha256", "receipt_file_sha256")


def _open_prepared(path, digest, route_page, physical, issue):
    prepared = read_json(path)
    config = prepared.get("parse_config") or {}
    if (prepared.get("sha256") != digest or prepared.get("page_count") != 1
            or prepared.get("status") != "prepared" or prepared.get("schema_version") != "1.0"
            or prepared.get("parser_version") != "pymupdf-ocr-layout-4"
            or config.get("parser_version") != "pymupdf-ocr-layout-4"
            or len(prepared.get("pages", ())) != 1 or not prepared_path_matches(path, prepared)):
        return None
    return open_page(route_page, prepared["pages"][0], physical, issue, config["dpi"])


def _raw_and_projection(row, matches, printed_ticker, *, allow_month_alias=False):
    if len(matches) != 1:
        return None
    number, raw, kind, stage = matches[0]
    if (number != 1 or kind != "views" or stage["raw_page_numbers"] != [1]
            or _source_hits(stage, _norm(row["quote"])) != {1: 1}):
        return None
    raw_contract = raw.get("contract")
    literal = _text(raw_contract).upper()
    month_alias = (allow_month_alias and not row.get("contract") and bool(re.fullmatch(r"\d{3,4}", literal))
                   and bool(re.fullmatch(r"[A-Z]+" + literal, printed_ticker)))
    if raw_contract and literal != printed_ticker and not month_alias:
        return None
    cleaned = {**raw, "contract": row.get("contract")}
    if not _same_rows(cleaned, row, kind):
        return None
    if raw_contract and not row.get("contract"):
        clearing = {"field": "contract", "code": "contract_not_in_bound_evidence_cleared", "from": raw_contract}
        repairs = row["evidence"].get("code_repairs", ())
        if month_alias:
            cleared = [repair for repair in repairs if repair.get("field") == "contract"
                       and repair.get("code") == clearing["code"]]
            if len(cleared) != 1 or _text(cleared[0]["from"]).upper() != printed_ticker:
                return None
        elif clearing not in repairs:
            return None
    if row.get("contract") and not raw_contract:
        return None
    path = local_path(Path(stage["stage"]) / "projected.json", must_exist=False)
    if not path.is_file():
        return None
    pages = read_json(path).get("pages", ())
    projected = [item for page in pages if page.get("page_number") == 1 for item in page.get("views", ())
                 if item.get("item_id") == row["item_id"]]
    if len(projected) != 1 or not _same_rows(projected[0], row, kind) or projected[0].get("evidence") != row["evidence"]:
        return None
    return {**{key: stage[key] for key in _RECEIPT}, "raw_contract": raw_contract,
            "projected_contract": projected[0].get("contract"), "projection_sha256": sha256(path),
            **({"bound_printed_contract_for_month_alias": printed_ticker} if month_alias else {})}


def _pin_source(paths, digest, page, physical, issue):
    valid = []
    for path in paths:
        source = _open_prepared(path, digest, page, physical, issue)
        if source:
            valid.append((path, source))
    return valid[0] if len(valid) == 1 else (None, None)


def project(path, parent_run, ids, issue, prepared_path=None, *, revision_version=VERSION):
    if revision_version == REGIONAL_SUPPLY_VERSION:
        from . import scanned_regional_supply as active_rule
    elif revision_version == VERSION:
        active_rule = rule
    else:
        raise ValueError("Unsupported scanned daily report correction rule")
    path = local_path(path)
    parent = read_json(path)
    digest = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    views = {row["item_id"]: row for row in parent["views"]}
    if (not ids or len(ids) != len(set(ids)) or not set(ids) <= views.keys()
            or len(views) != len(parent["views"]) or compute_run_id(parent) != parent_run or sha256(pdf) != digest
            or parent.get("page_count") != 1):
        raise ValueError("Scanned daily comment candidate differs from pinned source")
    guarded_ids = [iid for iid in ids if active_rule.candidate(views[iid])]
    rejected = {iid: "outside_field_guard" for iid in ids if iid not in guarded_ids}
    if not guarded_ids:
        return None, rejected
    archive = _archived_route(path, parent)
    if not archive:
        return None, rejected | dict.fromkeys(guarded_ids, "missing_archived_route")
    route_path, route, route_sha = archive
    routed, _ = build_pages_from_route(route)
    if (set(routed) != {1} or any(s["page_number"] == 1 for artifact in (parent, route)
                                 for s in artifact.get("skipped_pages", ()))):
        return None, rejected | dict.fromkeys(guarded_ids, "outside_active_page")
    paths = [local_path(prepared_path)] if prepared_path else sorted((ROOT / "artifacts" / digest / "parse").glob("*/prepared.json"))
    changes, proofs = {}, {}
    with pymupdf.open(pdf) as document:
        physical = document[0]
        prepared, source = _pin_source(paths, digest, routed[1], physical, issue)
        if not source:
            return None, rejected | dict.fromkeys(guarded_ids, "no_unique_full_page_grid")
        stages = _stage_outputs(route_path, digest, set(views))
        for iid in sorted(guarded_ids):
            row = views[iid]
            layout = prove_row(row, source)
            if not layout:
                rejected[iid] = "complete_comment_cell_unproved"
                continue
            outcome = active_rule.decision(row, layout, parent["views"])
            if not outcome:
                rejected[iid] = "physical_statement_or_independent_strategy_unproved"
                continue
            patch, proof = outcome
            ticker = _text(layout["contract"]["text"]).upper()
            sibling = (proof["independent_strategy"] or {}).get("item_id")
            allow_month_alias = revision_version == REGIONAL_SUPPLY_VERSION
            extraction = _raw_and_projection(row, stages.get(iid, ()), ticker, allow_month_alias=allow_month_alias)
            strategy = (_raw_and_projection(views[sibling], stages.get(sibling, ()), ticker,
                                            allow_month_alias=allow_month_alias) if sibling else None)
            if not extraction or (sibling and (not strategy or extraction["request_sha256"] != strategy["request_sha256"])):
                rejected[iid] = "raw_or_projected_extraction_unproved"
                continue
            changes[iid] = active_rule.correct(row, patch, proof)
            proofs[iid] = {"source_proof": proof, "original_extraction": extraction, "strategy_extraction": strategy,
                           "original_review": {k: v for k, v in row.items() if k.startswith("review_")},
                           "admission": False}
    if not changes:
        return None, rejected
    meta = {"rule_version": revision_version, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "issue": source["issue"],
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs, "pending_only": True,
            "route_path": relative(route_path), "route_sha256": route_sha,
            "prepared_path": relative(prepared), "prepared_sha256": sha256(prepared),
            "selected_views_sha256": _fingerprint(changes)}
    return complete_view_successor(parent, meta, changes), rejected


def replay(child):
    meta = child["revision_projection"]
    expected, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"],
                                 meta["issue"], meta["prepared_path"], revision_version=meta["rule_version"])
    if rejected or expected != child:
        raise ValueError("Scanned daily comment revision differs from its original sources")
    return expected


def _group_work(work):
    bundle, parent, issue, ids = work
    child, rejects = project(bundle, parent, ids, issue)
    return child, rejects


def freeze(census_path, out, workers):
    source = read_json(census_path)
    groups = defaultdict(list)
    for row in source["entries"]:
        groups[(row["bundle_path"], row["run_id"], row["report_date"])].append(row["item_id"])
    out.mkdir(parents=True, exist_ok=False)
    rejected, runs = {}, []
    jobs = [(bundle, run, issue, ids) for (bundle, run, issue), ids in sorted(groups.items())]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for job, (child, rejects) in zip(jobs, pool.map(_group_work, jobs, chunksize=2), strict=True):
            _, parent, issue, _ = job
            rejected.update({iid: {"parent_run": parent, "reason": reason} for iid, reason in rejects.items()})
            if child is None:
                continue
            run = compute_run_id(child)
            path = out / "bundles" / run / "bundle.json"
            write_json(path, child)
            runs.append({"parent_run": parent, "child_run": run, "report_date": issue,
                         "pdf_sha256": child["pdf_sha256"], "bundle_path": relative(path),
                         "bundle_sha256": sha256(path), "item_ids": child["revision_projection"]["item_ids"], "fact_ids": []})
    counts = Counter(r["reason"] for r in rejected.values())
    counts["proved"] = sum(len(r["item_ids"]) for r in runs)
    manifest = {"census_sha256": sha256(census_path), "runs": runs, "counts": dict(counts),
                "model_calls": 0, "new_ocr": 0}
    write_json(out / "manifest.json", manifest)
    write_json(out / "rejected.json", rejected)
    print(len(runs), dict(counts), sha256(out / "manifest.json"))


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("census", type=Path)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--workers", type=int, default=8)
    args = cli.parse_args()
    freeze(local_path(args.census), local_path(args.directory, must_exist=False), args.workers)
