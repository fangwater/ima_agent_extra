"""Freeze a narrowly corrected native quote location without admitting the view."""

from copy import deepcopy

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .caption_prose_binding import VERSION as FIELD_VERSION, analyze, correct, eligible
from .historical_continuous_issue import restore_continuous_issue
from .historical_direction_origin import audit_report
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-caption-body-location"
STRATEGY_VERSION = "revision-projection-v1-caption-strategy-location"
_ALLOWED = {"evidence","diagnostics","review_reason","code_repairs"}


def screen(path, parent_run, item_ids, *, pinned_sources=None, snapshots=None, revision_version=VERSION):
    if revision_version == STRATEGY_VERSION:
        from . import caption_strategy_location as strategy

        candidate = strategy.candidate
        correct_location = strategy.correct
        rule_version = strategy.VERSION

        def prove(row, page, pages, physical):
            proof = strategy.prove(row, page, pages, physical)
            return ("printed_strategy_location_only", proof) if proof else ("strategy_location_unproved", None)
    elif revision_version == VERSION:
        candidate = eligible
        correct_location = correct
        rule_version = FIELD_VERSION
        prove = analyze
    else:
        raise ValueError("Unsupported historical caption-body rule")
    path = local_path(path)
    parent = read_json(path)
    if compute_run_id(parent) != parent_run or not item_ids or len(set(item_ids)) != len(item_ids):
        raise ValueError("Caption-body preview requires an unchanged parent and unique items")
    originals = {r["item_id"]:r for r in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Caption-body preview item identity differs from the parent")
    selected = [originals[iid] for iid in sorted(item_ids)]
    snapshots = snapshots or {}
    sql_fields = ("quote","statement","diagnostics","evidence","target_product","review_status")
    if any(snapshot.get(key) != originals[iid].get(key) for iid,snapshot in snapshots.items() for key in sql_fields):
        raise ValueError("Archived caption-body fields differ from the frozen readback")
    pending = [row for row in selected if candidate(row)]
    outcomes = {row["item_id"]:"outside_native_body_scope" for row in selected if not candidate(row)}
    if not pending:
        return outcomes, None
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Caption-body preview PDF checksum differs")
    route_info = _archived_route(path,parent)
    if not route_info:
        raise ValueError("Caption-body preview lacks the original page route")
    route_path,route,route_sha = route_info
    effective, edition = adapt_route(route,pdf,parent)
    effective, edition = restore_continuous_issue(route,effective,edition,pdf,parent)
    _, edition = restore_same_issue_pages(route,effective,edition,pdf,parent)
    skipped = {r["page_number"] for r in (*route.get("skipped_pages",()),*parent.get("skipped_pages",()))}
    allowed = set(edition["active_pages"])-skipped
    active = [r for r in pending if r["page_number"] in allowed]
    outcomes.update({row["item_id"]:"inactive_original_page" for row in pending if row["page_number"] not in allowed})
    if not active:
        return outcomes, None
    numbers = {row["page_number"] for row in active}
    if any(row.get("attribution_name") for row in active):
        numbers.update({1,*range(max(1,parent["page_count"]-3),parent["page_count"]+1)})
    if pinned_sources is not None:
        numbers.intersection_update(map(int,pinned_sources))
    pages = load_cached_view_pages(route_path,digest,page_numbers=numbers,
                                   include_table_geometry=True,pinned_sources=pinned_sources)
    proofs, changes = {}, {}
    with PYMUPDF_LOCK,pymupdf.open(pdf) as document:
        if len(document) != parent["page_count"]:
            raise ValueError("Caption-body preview original page count differs")
        for row in active:
            iid,number = row["item_id"],row["page_number"]
            if number not in pages:
                outcomes[iid] = "cached_original_page_unavailable"
                continue
            status,proof = prove(row,pages[number],pages,document[number-1])
            outcomes[iid] = status
            if proof:
                proofs[iid] = proof
    if not proofs:
        return outcomes, None
    traces = {r["item_id"]:r for r in audit_report([
        {**originals[iid],"run_id":parent_run,"pdf_sha256":digest,"bundle_path":relative(path),
         "source_kind":originals[iid]["evidence"]["source_kind"],"report_date":parent.get("report_date")}
        for iid in proofs
    ])}
    for iid,proof in list(proofs.items()):
        original = originals[iid]
        trace = traces[iid]
        matches = trace["matches"]
        if (trace["stage_errors"] or len(matches) != 1 or any(matches[0]["changed_fields"].values())
                or matches[0]["projected_page"] != original["page_number"]
                or matches[0]["returned_page"] != original["page_number"]):
            outcomes[iid] = "extraction_receipt_unproved"
            del proofs[iid]
            continue
        revised = correct_location(original,proof)
        changed = {key for key in original.keys() | revised.keys() if original.get(key) != revised.get(key)}
        if not changed or changed - _ALLOWED or revised["review_status"] != "needs_code_repair":
            raise ValueError("Caption-body preview changed an extraction field or admission status")
        changes[iid] = revised
        proofs[iid] = {
            "source_proof":proof,"extraction_receipt":matches[0],
            "original_review":{key:deepcopy(value) for key,value in original.items() if key.startswith("review_")},
            "admission":False,
        }
    if not changes:
        return outcomes, None
    cached = {str(n):page["cached_source"] for n,page in sorted(pages.items())}
    # Only the selected source pages and any pages used by a named byline are
    # needed for reproducibility when replaying the accepted subset.
    used = {row["page_number"] for row in changes.values()}
    if any(row.get("attribution_name") for row in changes.values()):
        used.update({1,*range(max(1,parent["page_count"]-3),parent["page_count"]+1)})
    meta = {
        "rule_version":revision_version,"field_rule_version":rule_version,"parent_run":parent_run,
        "parent_bundle":relative(path),"parent_sha256":sha256(path),"pdf_sha256":digest,
        "route_path":relative(route_path),"route_sha256":route_sha,"edition_scope":edition,
        "item_ids":sorted(changes),"fact_ids":[],"proofs":proofs,"pending_only":True,
        "cached_sources":{n:value for n,value in cached.items() if int(n) in used},
    }
    child = complete_view_successor(parent,meta,changes)
    child["repair_needed"].extend(changes.values())
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    return outcomes, child


def replay(bundle):
    meta = bundle["revision_projection"]
    _, child = screen(meta["parent_bundle"],meta["parent_run"],meta["item_ids"],
                     pinned_sources=meta["cached_sources"],revision_version=meta["rule_version"])
    if child != bundle:
        raise ValueError("Caption-body revision does not reproduce the pinned original")
    return child
