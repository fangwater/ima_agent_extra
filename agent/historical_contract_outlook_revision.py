"""Replay the physical product, issue and rating cell of a pending outlook."""

import pymupdf

from . import contract_outlook_grid, morning_outlook_rows, signed_period_rating
from .historical_continuous_issue import restore_continuous_issue
from .historical_direction_origin import _source_stage, audit_report
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-contract-outlook-rating-row"
MORNING_VERSION = "revision-projection-v1-morning-outlook-rows"
SIGNED_VERSION = "revision-projection-v1-signed-period-rating"
_ALLOWED = {"evidence", "diagnostics", "review_status", "review_reason", "code_repairs"}


def _extraction_sources(path, parent_run, digest, day, rows):
    views = {row["item_id"]: row for row in rows}
    snapshots = [{**row, "run_id": parent_run, "bundle_path": relative(path),
                  "pdf_sha256": digest, "report_date": day, "source_kind": row["evidence"]["source_kind"]}
                 for row in rows]
    results = {}
    for trace in audit_report(snapshots):
        iid = trace["item_id"]
        if trace["stage_errors"] or len(trace["matches"]) != 1:
            raise ValueError(f"Outlook rating original extraction receipt is not unique: {iid}")
        anchor = trace["matches"][0]
        response, _, _ = _source_stage(local_path(anchor["stage"], must_exist=False))
        available = [item for page in response["pages"] for item in page.get("views", ())
                     if stable_item_id("v2-view", digest, anchor["projected_page"], item) == iid]
        source = views[iid]
        if len(available) != 1 or any(available[0].get(k) != source.get(k) for k in ("target_product", "contract", "quote")):
            raise ValueError(f"Outlook rating raw target, contract or quote differs: {iid}")
        results[iid] = anchor
    return results


def project_contract_outlook(path, parent_run, products, item_ids, *, report_date, version=VERSION):
    if version == VERSION:
        policy = contract_outlook_grid
        def accepts(row):
            return policy.surface(row) or policy.short_term_surface(row)
    elif version == MORNING_VERSION:
        policy, accepts = morning_outlook_rows, morning_outlook_rows.surface
    elif version == SIGNED_VERSION:
        policy, accepts = signed_period_rating, signed_period_rating.candidate
    else:
        raise ValueError("Unknown outlook rating projection rule")
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Outlook rating source requires a pinned parent and unique items")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Outlook rating source item identity differs")
    rows = [originals[i] for i in sorted(item_ids)]
    if not all(accepts(r) for r in rows):
        raise ValueError("Outlook rating row requires an eligible pending conflict")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Outlook rating source PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        raise ValueError("Outlook rating source route is missing")
    route_path, route, route_sha = archive
    mapped, edition = adapt_route(route, pdf, parent)
    mapped, edition = restore_continuous_issue(route, mapped, edition, pdf, parent)
    mapped, edition = restore_same_issue_pages(route, mapped, edition, pdf, parent)
    if not {row["page_number"] for row in rows} <= set(edition["active_pages"]):
        raise ValueError("Outlook rating source is outside the proved edition")
    receipts = _extraction_sources(path, parent_run, digest, report_date, rows)
    changes, proofs = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Outlook rating source page count differs")
        cache = {}
        if version == SIGNED_VERSION:
            from .luna_digest_v2_reproject import build_pages_from_route

            pages, _ = build_pages_from_route(mapped)
            issue = signed_period_rating.signed_issue(doc, report_date)
        for row in rows:
            iid = row["item_id"]
            if version == SIGNED_VERSION:
                binding = policy.prove(row, pages[1], doc, issue)
                skips = [*route.get("skipped_pages", ()), *parent.get("skipped_pages", ())]
                if binding and not policy.permitted_support(binding, skips):
                    binding = None
            else:
                binding = policy.analyze(row, doc[row["page_number"] - 1], expected_issue=report_date, cache=cache)
            if not binding:
                raise ValueError(f"Outlook rating issue, row or prose is unproved: {iid}")
            candidate = policy.correct(row, binding)
            changed = {key for key in row.keys() | candidate.keys() if row.get(key) != candidate.get(key)}
            allowed = _ALLOWED | {"contract", "attribution_name"} if version == SIGNED_VERSION else _ALLOWED
            if not changed or changed - allowed or candidate["review_status"] not in {"needs_code_repair", "review_required"}:
                raise ValueError("Outlook rating revision changed fields outside its permitted scope")
            changes[iid] = candidate
            proofs[iid] = {"source_proof": binding, "extraction_receipt": receipts[iid],
                           "original_diagnostics": row["diagnostics"], "admission": False}
    meta = {
        "rule_version": version, "view_rule_version": policy.VERSION, "parent_run": parent_run,
        "parent_bundle": relative(path), "parent_sha256": sha256(path), "pdf_sha256": digest,
        "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
        "report_date": report_date, "products": sorted(set(products or ())),
        "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs, "pending_only": True,
    }
    successor = complete_view_successor(parent, meta, changes)
    successor["repair_needed"].extend(row for row in changes.values() if row["review_status"] == "needs_code_repair")
    successor["counts"]["repair_needed"] = len(successor["repair_needed"])
    return successor


def replay_contract_outlook(bundle):
    meta = bundle["revision_projection"]
    expected = project_contract_outlook(meta["parent_bundle"], meta["parent_run"],
                                        meta["products"], meta["item_ids"], report_date=meta["report_date"],
                                        version=meta["rule_version"])
    if expected != bundle:
        raise ValueError("Outlook rating revision differs from its pinned source and receipt")
    return expected
