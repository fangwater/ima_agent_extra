"""Replay exact sentiment extraction receipts after conservative page relocation."""

from collections import defaultdict
import json

import pymupdf

from . import emotion_logic_scope as rule
from . import emotion_logic_scope_supplement as v2
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _norm, _source_hits, _stage_outputs
from .historical_reported_physical_side import _receipt
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_initial import _hash
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .printed_outlook_section_v2 import printed_section_edition

VERSION = "revision-projection-v2-emotion-logic"
_LEGACY_RUNNER = "luna-digest-v2.6-text-views-runner"


def _raw_relocation_candidates(route_path, digest, row):
    number = row["page_number"]
    for stage in sorted(route_path.parent.glob("stages/text-views-chunk-*")):
        paths = {key: stage / (key + ".json") for key in ("request", "receipt", "projected")}
        if not all(path.is_file() for path in paths.values()):
            continue
        request, receipt = read_json(paths["request"]), read_json(paths["receipt"])
        request_hash = request.pop("request_sha256", None)
        prompt = request.pop("prompt", None)
        if (not isinstance(prompt, str) or request.get("simulation") or request.get("images")
                or request.get("version") != _LEGACY_RUNNER or receipt.get("status") != "returned"
                or request_hash != _hash(request) or receipt.get("request_sha256") != request_hash
                or _hash(prompt) != request.get("prompt_sha256")):
            continue
        _, marker, encoded = prompt.rpartition("Input JSON follows:")
        if not marker:
            continue
        requested_pages = json.loads(encoded)["pages"]
        requested = {page["page_number"]: page for page in requested_pages}
        returned = receipt["response"]["pages"]
        numbers = [page["page_number"] for page in returned]
        if (len(requested) != len(requested_pages) or numbers.count(number) != 1
                or numbers.count(number - 1) != 1 or not {number, number - 1} <= requested.keys()
                or _source_hits({"source_pages": requested}, _norm(row["quote"])) != {number: 1}):
            continue
        original_page, = (page for page in returned if page["page_number"] == number - 1)
        for raw in original_page.get("views", ()):
            if stable_item_id("v2-view", digest, number, raw) == row["item_id"]:
                yield raw, original_page, paths, request_hash


def relocated_receipt(route_path, parent, row, source_page, document, products):
    """Accept the original wrong page number only with exact ordinary projection replay."""
    if parent["version"] != _LEGACY_RUNNER:
        prior = parent.get("revision_projection") or {}
        if prior.get("rule_version") != "revision-projection-v1-emotion-logic" or row["item_id"] in prior["item_ids"]:
            return None
        ancestor_path = local_path(prior["parent_bundle"])
        ancestor = read_json(ancestor_path)
        if (sha256(ancestor_path) != prior["parent_sha256"] or compute_run_id(ancestor) != prior["parent_run"]
                or ancestor["pdf_sha256"] != parent["pdf_sha256"] or ancestor["version"] != _LEGACY_RUNNER
                or [view for view in ancestor["views"] if view["item_id"] == row["item_id"]] != [row]):
            return None
    number = row["page_number"]
    quote = _norm(row["quote"])
    occurrences = {page.number + 1: _norm(page.get_text()).count(quote)
                   for page in document if quote in _norm(page.get_text())}
    if occurrences != {number: 1}:
        return None
    candidates = list(_raw_relocation_candidates(route_path, parent["pdf_sha256"], row))
    if len(candidates) != 1:
        return None
    raw, declared, paths, request_hash = candidates[0]
    projected = read_json(paths["projected"])["pages"]
    archived_rows = [view for page in projected if page["page_number"] == number
                     for view in page["views"] if view["item_id"] == row["item_id"]]
    projection = project_page_extraction(
        {"page_role": declared["page_role"], "views": [raw], "facts": [], "visual_gaps": []},
        source_page, parent["pdf_sha256"], report_products=products,
    )
    if len(archived_rows) != 1 or projection["views"] != archived_rows:
        return None
    replayed, = archived_rows
    finalized = {}
    if (parent["admission_mode"].endswith("_no_review") and replayed["review_status"] == "ready_for_review"
            and not replayed.get("diagnostics")):
        finalized = {"review_status": "code_validated", "review_reason": "single_pass_code_validated"}
    if {**replayed, **finalized} != row:
        return None
    result = {
        "kind": "unique_request_quote_relocated_original_projection",
        "stage": relative(paths["request"].parent), "request_sha256": request_hash,
        "request_file_sha256": sha256(paths["request"]), "receipt_file_sha256": sha256(paths["receipt"]),
        "projected_file_sha256": sha256(paths["projected"]), "raw_row_sha256": _fingerprint(raw),
        "declared_page": declared["page_number"], "verified_page": number, "physical_occurrences": [[number, 1]],
        "contract_clearance": v2.contract_clearance(row),
    }
    if finalized:
        result["ordinary_no_review_finalization"] = finalized
    return result


def project(path, parent_run, ids, products, day, *, include_placement=True):
    path = local_path(path)
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    rows = {row["item_id"]: row for row in parent["views"]}
    if (len(rows) != len(parent["views"]) or not ids or len(ids) != len(set(ids)) or not set(ids) <= rows.keys()
            or compute_run_id(parent) != parent_run or sha256(pdf) != digest):
        raise ValueError("Sentiment supplement parent or PDF differs")
    route_path, route, route_hash = _archived_route(path, parent)
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    original, _ = build_pages_from_route(route)
    skipped = {p["page_number"] for p in (*parent.get("skipped_pages", ()), *route.get("skipped_pages", ()))}
    active = set(edition["active_pages"]).intersection(pages) - skipped
    blocked = defaultdict(set)
    for number, reason in edition["blocked_pages"]:
        blocked[number].add(reason)
    first_tail = min((n for n, reasons in blocked.items() if "historical_daily_compilation_tail" in reasons),
                     default=parent["page_count"] + 1)
    original_receipts = _stage_outputs(route_path, digest, set(ids))
    changes, proofs, rejected = {}, {}, {}
    with pymupdf.open(pdf) as document:
        if len(document) != parent["page_count"]:
            raise ValueError("Sentiment supplement source page count differs")
        for iid in sorted(ids):
            row = rows[iid]
            number = row["page_number"]
            restorable = number < first_tail and blocked[number] == {"historical_edition_unproved"} and number in original and number not in skipped
            if (number not in active and not restorable) or row["review_status"] not in {"needs_code_repair", "code_validated"}:
                rejected[iid] = "inactive_or_ineligible"
                continue
            page = pages[number] if number in active else original[number]
            proof = v2.prove(row, page, document[number - 1], products, digest)
            restoration = printed_section_edition(document, proof) if proof else None
            if not proof or proof["issue_date"] != day or not restoration:
                rejected[iid] = "issue_master_or_panel_unproved"
                continue
            if not include_placement:
                # Early frozen supplements did not serialize the graphic-state
                # receipt. Recheck it above even when comparing the old shape.
                for descriptor in restoration["slide_masters"]:
                    descriptor.pop("placement")
            receipt = _receipt(original_receipts.get(iid, ()), row)
            if not receipt:
                receipt = relocated_receipt(route_path, parent, row, original[number], document, products)
            if not receipt:
                rejected[iid] = "original_receipt_or_relocation_unproved"
                continue
            changes[iid] = rule.correct(row, proof)
            proofs[iid] = {"source_proof": proof, "original_extraction": receipt, "admission": False,
                           "printed_section_restoration": restoration if number not in active else None,
                           "original_review": {k: v for k, v in row.items() if k.startswith("review_")}}
    if not changes:
        return None, rejected
    meta = {
        "rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": digest, "report_date": day, "products": sorted(products), "route_path": relative(route_path),
        "route_sha256": route_hash, "edition_scope": edition, "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs,
        "selected_views_sha256": _fingerprint(changes),
        "pending_only": all(rows[i]["review_status"] == "needs_code_repair" for i in changes),
        "views_code_validated": sum(changes.get(i, r)["review_status"] == "code_validated" for i, r in rows.items()),
    }
    child = complete_view_successor(parent, meta, changes)
    child["repair_needed"].extend(row for row in changes.values() if row["review_status"] == "needs_code_repair")
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    child["counts"]["views_code_validated"] = meta["views_code_validated"]
    return child, rejected


def replay(bundle):
    meta = bundle["revision_projection"]
    if meta["rule_version"] != VERSION:
        raise ValueError("Unsupported sentiment supplement version")
    descriptors = [master for item in meta["proofs"].values()
                   for master in (item["printed_section_restoration"] or {}).get("slide_masters", ())]
    include_placement = not descriptors or any("placement" in master for master in descriptors)
    child, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["products"],
                              meta["report_date"], include_placement=include_placement)
    if rejected or child != bundle:
        raise ValueError("Sentiment supplement does not exactly reproduce its source projection")
    return child


def freeze(destination, candidates):
    destination.mkdir(parents=True, exist_ok=False)
    entries, rejected = [], {}
    for row in sorted(candidates, key=lambda candidate: candidate["pdf_sha256"]):
        child, declined = project(row["bundle_path"], row["run_id"], [row["item_id"]], row["products"], row["report_date"])
        rejected.update(declined)
        if child is None:
            continue
        run = compute_run_id(child)
        path = destination / "bundles" / run / "bundle.json"
        write_json(path, child)
        replay(read_json(path))
        entries.append({"parent_run": row["run_id"], "child_run": run, "pdf_sha256": row["pdf_sha256"],
                        "report_date": row["report_date"], "item_ids": [row["item_id"]], "fact_ids": [],
                        "bundle_path": relative(path), "bundle_sha256": sha256(path)})
    write_json(destination / "manifest.json", {"runs": entries})
    write_json(destination / "screening.json", {"reviewed": len(candidates), "rejected": rejected, "model_calls": 0})
    return entries, rejected
