"""Immutable, zero-call successor for a PDF containing older daily editions."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pymupdf

from .luna_digest_v2_router import (
    REPORT_EDITION_VERSION, _DAILY_MASTHEAD_CUE,
    _detect_historical_daily_rolloff, _extract_header_date_and_masthead,
    _masthead_matches, detect_page_products,
)
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256


VERSION = "report-edition-projection-v1"


def _source_proofs(pdf_path, pdf_sha, page_count, view_pages):
    if sha256(pdf_path) != pdf_sha:
        raise ValueError("Original PDF checksum differs")
    with pymupdf.open(pdf_path) as document:
        if len(document) != page_count:
            raise ValueError("Original PDF page count differs")
        pages = [{"page_number": index + 1, "text": document[index].get_text("text")}
                 for index in range(len(document))]
    first_date, first_template = _extract_header_date_and_masthead(pages[0])
    if first_date is None or not _DAILY_MASTHEAD_CUE.search(first_template):
        return None
    first_products = set(detect_page_products(pages[0]))
    cutoff = _detect_historical_daily_rolloff(pages)
    if cutoff is None:
        return None
    proofs = []
    excluded_pages = set()
    for page in pages[cutoff - 1:]:
        number = page["page_number"]
        dated, template = _extract_header_date_and_masthead(page)
        products = set(detect_page_products(page))
        older_same_issue_layout = bool(
            dated is not None and dated < first_date
            and _masthead_matches(first_template, template)
            and first_products and products and first_products.intersection(products)
        )
        if older_same_issue_layout:
            excluded_pages.add(number)
            proofs.append({
                "page_number": number, "issue_date": dated.isoformat(),
                "masthead_template": template,
                "same_product": sorted(first_products.intersection(products)),
                "page_text_sha256": hashlib.sha256(page["text"].encode()).hexdigest(),
            })
        elif number in view_pages:
            # A later/current edition or an undated body cannot be removed by a
            # first-cutoff rule. Keep the parent pending for human/source review.
            raise ValueError(f"Unproven view-bearing page after edition cutoff: {number}")
    if cutoff not in excluded_pages:
        raise ValueError("First older issue page lacks complete source proof")
    return {
        "cutoff_page": cutoff, "cover_issue_date": first_date.isoformat(),
        "cover_masthead_template": first_template,
        "cover_products": sorted(first_products),
        "cover_page_text_sha256": hashlib.sha256(pages[0]["text"].encode()).hexdigest(),
        "excluded_page_proofs": proofs,
        "excluded_pages": excluded_pages,
    }


def project_edition(parent_path, *, expected_sha=None):
    """Return a replayable current-issue successor, or None when no old issue exists.

    expected_sha is the original PDF SHA-256. This function never writes a bundle
    or database row; the caller owns publication and compare-and-swap admission.
    """
    path = local_path(str(parent_path))
    parent_hash = sha256(path)
    parent = read_json(path)
    pdf_sha = parent.get("pdf_sha256")
    if not pdf_sha or (expected_sha is not None and pdf_sha != expected_sha):
        raise ValueError("Expected original PDF SHA differs")
    if any(k in parent for k in ("report_edition_projection", "view_recovery_projection", "non_price_projection")):
        raise ValueError("Edition projection requires an original parent bundle")
    if parent.get("facts") or not isinstance(parent.get("views"), list):
        raise ValueError("Mixed fact/view edition payload requires separate review")
    by_id = {view["item_id"]: view for view in parent["views"]}
    if len(by_id) != len(parent["views"]):
        raise ValueError("Duplicate parent view item ID")
    repair_needed = parent.get("repair_needed") or []
    if any(item.get("item_id") not in by_id or item != by_id[item["item_id"]]
           for item in repair_needed):
        raise ValueError("Mixed or divergent repair payload requires separate review")
    route_path = path.parent / "route.json"
    route = read_json(route_path)
    if route.get("pdf_sha256") != pdf_sha or route.get("page_count") != parent.get("page_count"):
        raise ValueError("Archived route source differs from parent bundle")
    pdf_path = local_path(parent["pdf_path"])
    view_pages = {view["page_number"] for view in parent["views"]}
    proof = _source_proofs(pdf_path, pdf_sha, parent["page_count"], view_pages)
    if proof is None:
        return None
    excluded_pages = proof.pop("excluded_pages")
    excluded = [view for view in parent["views"] if view["page_number"] in excluded_pages]
    if not excluded:
        return None
    if any(view["page_number"] >= proof["cutoff_page"] and view["page_number"] not in excluded_pages
           for view in parent["views"]):
        raise ValueError("Later view lacks older-issue proof")
    retained = [view for view in parent["views"] if view["page_number"] not in excluded_pages]
    if not retained:
        raise ValueError("No current-issue views remain")
    retained_ids = {view["item_id"] for view in retained}
    pending = [item for item in repair_needed if item["item_id"] in retained_ids]
    counts = {**parent["counts"],
              "views_total": len(retained),
              "views_verified": sum(v["review_status"] == "verified" for v in retained),
              "views_code_validated": sum(v["review_status"] == "code_validated" for v in retained),
              "repair_needed": len(pending)}
    # Review omissions and their historical count are inherited provenance:
    # most entries have no structured page number, so no string-based filtering.
    if counts.get("review_omissions") != len(parent.get("review_omissions") or []):
        raise ValueError("Parent review omission count differs")
    old_skips = list(parent.get("skipped_pages") or [])
    prior_skips = {entry["page_number"] for entry in old_skips}
    skipped = old_skips + [
        {"page_number": entry["page_number"], "reason": "historical_daily_compilation_tail",
         "source_issue_date": entry["issue_date"]}
        for entry in proof["excluded_page_proofs"] if entry["page_number"] not in prior_skips
    ]
    source_usage = parent.get("usage") or {}
    usage = {key: 0 for key, value in source_usage.items() if type(value) is int}
    usage["source_extraction_usage"] = source_usage.get("source_extraction_usage", source_usage)
    meta = {
        "rule_version": VERSION,
        "parent_run": compute_run_id(parent),
        "parent_bundle": relative(path),
        "parent_sha256": parent_hash,
        "pdf_sha256": pdf_sha,
        "route_sha256": sha256(route_path),
        "cutoff_page": proof["cutoff_page"],
        "cover_issue_date": proof["cover_issue_date"],
        "cover_masthead_template": proof["cover_masthead_template"],
        "cover_products": proof["cover_products"],
        "cover_page_text_sha256": proof["cover_page_text_sha256"],
        "excluded_page_proofs": proof["excluded_page_proofs"],
        "excluded_item_ids": sorted(view["item_id"] for view in excluded),
        "retained_item_ids": sorted(retained_ids),
        "inherited_parent_review_omissions": True,
        "new_model_calls": 0,
    }
    digest = hashlib.sha256(json.dumps(meta, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":")).encode()).hexdigest()
    successor = {
        **deepcopy(parent),
        "version": f"{parent['version']}+{VERSION}.{digest[:24]}",
        "report_edition_version": REPORT_EDITION_VERSION,
        "report_edition_projection": meta,
        "views": deepcopy(retained),
        "repair_needed": deepcopy(pending),
        "counts": counts,
        "skipped_pages": skipped,
        "usage": usage,
    }
    return successor


def replay_projection(bundle):
    """Verify archived sources and regenerate an identical successor bundle."""
    meta = bundle.get("report_edition_projection")
    if not isinstance(meta, dict) or meta.get("rule_version") != VERSION:
        raise ValueError("Unsupported report edition projection version")
    path = local_path(meta["parent_bundle"])
    if sha256(path) != meta["parent_sha256"]:
        raise ValueError("Archived parent bundle checksum differs")
    parent = read_json(path)
    if compute_run_id(parent) != meta["parent_run"]:
        raise ValueError("Archived parent run differs")
    if parent.get("pdf_sha256") != meta["pdf_sha256"] or bundle.get("pdf_sha256") != meta["pdf_sha256"]:
        raise ValueError("Original PDF SHA differs")
    if sha256(path.parent / "route.json") != meta["route_sha256"]:
        raise ValueError("Archived route checksum differs")
    reproduced = project_edition(path, expected_sha=meta["pdf_sha256"])
    if reproduced is None or reproduced != bundle:
        raise ValueError("Report edition projection replay differs")
    return reproduced
