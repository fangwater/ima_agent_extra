"""Replay source-bound fact field corrections, retaining the original review lineage."""

from copy import deepcopy

import pymupdf

from .claim_review import FIELDS
from .historical_comparison_scope_revision import _verify_native_span
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import compact_text
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

_PRIOR = {"revision_projection", "history_claim_projection", "page_field_projection",
          "report_edition_projection", "view_recovery_projection", "non_price_projection"}


def plausible(rule, row):
    return (rule.plausible(row) and (hasattr(rule, "proof") or
            (row.get("evidence") or {}).get("source_kind", "").startswith("native_")))


def project_fact(rule, row, route_page, pdf_page, digest, products, *, prepared_ref=None, pages=None, fresh=False):
    """Return a narrowly patched fact with validator and source receipts."""
    if pdf_page.rotation:
        return None
    if hasattr(rule, "proof"):
        options = {"pages": pages} if getattr(rule, "NEEDS_REPORT_PAGES", False) else {}
        if fresh:
            options["fresh"] = True
        proof = rule.proof(row, route_page, pdf_page, digest, prepared_ref, **options)
        return _validate(rule, row, route_page, digest, products, proof) if proof else None
    proof = rule.decision(row, row.get("evidence"), route_page)
    crop = _verify_native_span(pdf_page, proof) if proof else None
    if not crop or (proof.get("require_verbatim_crop")
                    and compact_text(crop).count(compact_text(proof["source_span"])) != 1):
        return None
    if proof.get("require_full_matched_text") and compact_text(crop) != compact_text(row["evidence"]["matched_text"]):
        return None
    return _validate(rule, row, route_page, digest, products, {**proof, "native_crop": crop})


def native_source_crops(document, proof, active_pages):
    """Rebind a complete comparison and its separate edition anchors to the native PDF text."""
    crops = []
    for anchor in [proof, *proof["metadata_anchors"]]:
        number = anchor["evidence"]["page_number"]
        if not 1 <= number <= len(document) or number not in active_pages or document[number-1].rotation:
            return None
        span = anchor.get("source_span") or anchor["quote"]
        crop = _verify_native_span(document[number-1], {"source_span": span, "evidence": anchor["evidence"]})
        if not crop or compact_text(crop).count(compact_text(span)) != 1:
            return None
        crops.append({"page_number": number, "quote": span, "crop": crop})
    return crops


def _validate(rule, row, route_page, digest, products, proof):
    raw = {key: row.get(key) for key in FIELDS["facts"]}
    fields = {**raw, **proof["fields"]}
    options = rule.validator_options(fields, digest, proof) if hasattr(rule, "validator_options") else {}
    checked, = project_page_extraction({"facts": [fields]}, route_page, digest, report_products=products,
                                       apply_evidence_repairs=False, **options)["facts"]
    delta = sorted(key for key, value in fields.items() if checked.get(key) != value)
    resolved = {rule.DIAGNOSTIC}
    if hasattr(rule, "PROVABLE_DIAGNOSTICS") and not delta and not checked["diagnostics"] and checked["evidence"] == row["evidence"]:
        resolved.update(set(proof.get("input_diagnostics", ())) & rule.PROVABLE_DIAGNOSTICS)
    diagnostics = list(dict.fromkeys([
        *(problem for problem in row["diagnostics"] if problem not in resolved),
        *checked["diagnostics"], *proof.get("source_diagnostics", ()),
    ]))
    if delta or checked["evidence"] != row["evidence"]:
        diagnostics.append(rule.REPROJECTION_DIAGNOSTIC)
    if diagnostics and getattr(rule, "REQUIRE_DIAGNOSTIC_FREE", False):
        return None
    status = "needs_code_repair" if diagnostics else "review_required"
    derived = {key: None for key in rule.DERIVED_NULL_FIELDS if key in row}
    derived.update(proof.get("normalization", {}))
    output = {**row, **proof["fields"], **derived, "diagnostics": diagnostics, "review_status": status,
              "review_reason": rule.REVIEW_REASON}
    receipt = {
        "source_proof": proof,
        "previous_fields": {key: row.get(key) for key in (*proof["fields"], *derived)},
        "original_review": {key: value for key, value in row.items() if key.startswith("review_")},
        "planned_validation": {"diagnostics": checked["diagnostics"], "other_field_changes": delta,
                               "same_evidence": checked["evidence"] == row["evidence"]},
        "admission": False,
    }
    return output, receipt


def reconcile(rule, facts, pages, pdf, digest, products=None, *, prepared_ref=None, fresh=False):
    """Run the same proof after ordinary extraction, within the active routed pages."""
    eligible = (lambda row: rule.plausible(row, fresh=True)) if fresh else (lambda row: plausible(rule, row))
    candidates = [row for row in facts if row.get("page_number") in pages and eligible(row)]
    if not candidates:
        return facts
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Source-bound fact original PDF checksum differs")
    changes = {}
    overlaps = rule.overlaps(facts) if hasattr(rule, "overlaps") else {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(doc):
                raise ValueError("Source-bound fact evidence page lies outside the original PDF")
            if peers := overlaps.get(row["item_id"]):
                changes[row["item_id"]] = rule.hold_overlap(row, peers)
                continue
            result = project_fact(rule, row, pages[number], doc[number-1], digest, products,
                                  prepared_ref=prepared_ref, pages=pages, fresh=fresh)
            if result:
                changed, receipt = result
                changes[row["item_id"]] = {**changed, rule.PROOF_KEY: {**receipt, "pdf_sha256": digest}}
    return [changes.get(row["item_id"], row) for row in facts]


def _original_extraction(matches, row, *, all_fields=False):
    """Check the archived authoring fields against a real, hashed extraction request."""
    from .historical_quote_claim_identity import _norm, _source_hits
    fields = FIELDS["facts"] if all_fields else (
        "subject", "metric", "measure_type", "kind", "unit", "quote", "statement",
        "period_text", "comparison_basis_text", "comparison_kind",
    )
    if len(matches) != 1:
        return None
    page, raw, kind, stage = matches[0]
    if (kind != "facts" or page != row["page_number"] or stage["raw_page_numbers"].count(page) != 1
            or any(raw.get(k) != row.get(k) for k in fields)
            or _source_hits(stage, _norm(row["quote"])).get(page) != 1):
        return None
    return {key: stage[key] for key in ("stage", "request_sha256", "request_file_sha256", "receipt_file_sha256")}


def screen_and_project(rule, path, parent_run, products, item_ids, *, reopen=False, prepared_ref=None):
    """Stage an immutable successor from scoped decisions that reproduce."""
    path = local_path(path)
    parent = read_json(path)
    revision = rule.REOPENED_REVISION if reopen else rule.REVISION
    selected = set(item_ids)
    if not selected or len(selected) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Source-bound fact revision requires a pinned parent and distinct fact IDs")
    by_id = {row["item_id"]: row for row in parent["facts"]}
    if len(by_id) != len(parent["facts"]) or not selected <= by_id.keys():
        raise ValueError("Source-bound fact membership differs from parent")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Source-bound fact original PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        raise ValueError("Source-bound fact original route is missing")
    route_path, route, route_hash = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    if hasattr(rule, "discover") and prepared_ref is None:
        prepared_ref = rule.discover(parent, pages)
    products = sorted(set(products or ()))
    active = set(edition["active_pages"])
    changes, proofs, rejected = {}, {}, {}
    overlaps = rule.overlaps(parent["facts"]) if hasattr(rule, "overlaps") else {}
    originals = None
    if reopen:
        from .historical_quote_claim_identity import _stage_outputs
        originals = _stage_outputs(route_path, digest, selected)
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Source-bound fact original PDF page count differs")
        for key in sorted(selected):
            row = by_id[key]
            number = row["page_number"]
            if reopen:
                if (row["review_status"] != "code_validated" or row.get("review_reason") != "single_pass_code_validated"
                        or row.get("diagnostics")):
                    rejected[key] = "outside_prior_single_pass_validation"
                    continue
                extraction = _original_extraction(originals.get(key, []), row,
                                                  all_fields=getattr(rule, "REQUIRE_ALL_REOPENED_FIELDS", False))
                if not extraction and hasattr(rule, "original_extraction") and number in active:
                    extraction = rule.original_extraction(originals.get(key, []), row, pages[number], digest, products)
                if not extraction:
                    rejected[key] = "original_extraction_fields_or_request_not_pinned"
                    continue
            elif row["review_status"] != "needs_code_repair":
                rejected[key] = "historical_fact_not_pending"
                continue
            if number not in active:
                rejected[key] = "outside_active_edition"
                continue
            if key in overlaps:
                rejected[key] = rule.OVERLAP
                continue
            result = project_fact(rule, row, pages[number], doc[number-1], digest, products, prepared_ref=prepared_ref, pages=pages)
            if not result:
                rejected[key] = rule.UNPROVED
                continue
            if not reopen and getattr(rule, "REQUIRE_ORIGINAL_EXTRACTION", False):
                if originals is None:
                    from .historical_quote_claim_identity import _stage_outputs
                    originals = _stage_outputs(route_path, digest, selected)
                extraction = _original_extraction(originals.get(key, []), row, all_fields=True)
                if not extraction:
                    rejected[key] = "all_original_extraction_fields_and_request_not_pinned"
                    continue
            changes[key], proofs[key] = result
            if getattr(rule, "KEEP_ROW_PROOF", False):
                changes[key] = {**changes[key], rule.PROOF_KEY: {**proofs[key], "pdf_sha256": digest}}
            if reopen or getattr(rule, "REQUIRE_ORIGINAL_EXTRACTION", False):
                proofs[key]["original_extraction"] = extraction
    if not changes:
        return None, rejected
    metadata = {
        "rule_version": revision, "field_rule_version": rule.VERSION,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_hash,
        "edition_scope": edition, "pending_only": not reopen, "proofs": proofs, "products": products,
        "fact_ids": sorted(changes), "item_ids": [],
    }
    if prepared_ref is not None:
        metadata["prepared_ref"] = prepared_ref
    successor = deepcopy(parent)
    for key in _PRIOR:
        successor.pop(key, None)
    repair_needed = [changes.get(row["item_id"], row) for row in parent.get("repair_needed", ())
                     if row["item_id"] not in changes or changes[row["item_id"]]["diagnostics"]]
    if reopen:
        existing = {row["item_id"] for row in repair_needed}
        repair_needed.extend(changes[k] for k in sorted(changes)
                             if changes[k]["diagnostics"] and k not in existing)
    successor.update(
        revision_projection=metadata,
        version=f"{parent['version']}+{revision}.{_fingerprint(metadata)[:16]}",
        facts=[changes.get(row["item_id"], row) for row in parent["facts"]],
        repair_needed=repair_needed, counts={**parent["counts"], "repair_needed": len(repair_needed)},
        usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    if reopen and getattr(rule, "KEEP_ROW_PROOF", False) and "facts_code_validated" in successor["counts"]:
        successor["counts"]["facts_code_validated"] = sum(
            row["review_status"] == "code_validated" for row in successor["facts"])
    return successor, rejected


def replay(rule, bundle):
    meta = bundle["revision_projection"]
    if hasattr(rule, "discover") and not meta.get("prepared_ref"):
        raise ValueError("Scanned fact successor lacks its immutable prepared reference")
    expected, rejected = screen_and_project(rule, meta["parent_bundle"], meta["parent_run"], meta["products"],
                                            meta["fact_ids"], reopen=meta["rule_version"] != rule.REVISION,
                                            prepared_ref=meta.get("prepared_ref"))
    if rejected or expected != bundle:
        raise ValueError("Source-bound fact successor differs from immutable replay")
    return expected
