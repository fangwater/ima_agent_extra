"""Source-bound alternate-page candidate reprojection for historical quotations."""

from copy import deepcopy

import pymupdf

from .claim_review import FIELDS, _claim_key, review_historical_document
from .historical_quote_index import OriginalQuoteIndex
from .history_claim_projection import (
    NON_PRICE_DIRECTION_REPAIR_V2, VIEW_GUARD_V10, adapt_route, build_pages_from_route,
)
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_router import bind_quote_to_page, compact_text
from .page_field_evidence import V6_VERSION
from .prepare import _bbox
from .quote_claim_semantics import supported

VERSION = "historical-quote-reprojection-v1"


def _contains(bounds, candidate):
    margin = 0.00001
    return (bounds[0] - margin <= candidate[0] <= candidate[2] <= bounds[2] + margin
            and bounds[1] - margin <= candidate[1] <= candidate[3] <= bounds[3] + margin)


def _independently_bound(quote, page, source_page, proof):
    binding = bind_quote_to_page(quote, page, allow_elision=False)
    if (not binding or not binding["source_kind"].startswith("native_")
            or binding.get("quote_normalization") or not binding.get("bboxes")
            or compact_text(quote) not in compact_text(binding.get("matched_text") or "")):
        return None
    if not all(any(_contains(box, _bbox(raw, source_page)) for box in binding["bboxes"])
               for raw in proof["bboxes"]):
        return None
    return binding


def reproject_candidates(parent, route, pdf, products, targets):
    """Audit alternative-page candidates using the ordinary claim projector and policy."""
    effective, edition = adapt_route(route, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    active = set(edition["active_pages"])
    independent = not parent["admission_mode"].endswith("_no_review")
    options = {"report_products": sorted(set(products)), "view_guard_version": VIEW_GUARD_V10,
               "view_repair_version": NON_PRICE_DIRECTION_REPAIR_V2}
    result = []
    with pymupdf.open(pdf) as document:
        index = OriginalQuoteIndex(document)
        physical_text = [compact_text(page.get_text("text")) for page in document]
        for kind in ("facts", "views"):
            eligible = [row for row in parent[kind] if row["item_id"] in targets]
            known = [row for row in parent[kind] if not row.get("diagnostics")]
            for row in eligible:
                receipt = {"rule": VERSION, "item_id": row["item_id"], "kind": kind,
                           "original_page": row["page_number"], "original_quote": row["quote"],
                           "original_diagnostics": row["diagnostics"], "independent_review_required": independent}
                result.append(receipt)
                located = index.locate(row["quote"], active)
                proof = located.get("evidence")
                if proof != targets[row["item_id"]] or not proof:
                    receipt["outcome"] = "location_replay_mismatch"
                    continue
                n = proof["page_number"]
                receipt["original_pdf_evidence"] = proof
                if n not in active or row["page_number"] not in active or n not in pages:
                    receipt["outcome"] = "edition_or_target_route_unproved"
                    continue
                if (n == row["page_number"] or "quote_not_found_on_page" not in row["diagnostics"]
                        or row["review_status"] != "needs_code_repair"):
                    receipt["outcome"] = "relocation_not_applicable"
                    continue
                quote = proof["matched_text"]
                if sum(text.count(compact_text(quote)) for text in physical_text) > 1:
                    receipt["outcome"] = "literal_repeated_in_physical_page_text"
                    continue
                binding = _independently_bound(quote, pages[n], document[n - 1], proof)
                if not binding:
                    receipt["outcome"] = "archived_target_geometry_unproved"
                    continue
                fields = {key: quote if key == "quote" else row.get(key) for key in FIELDS[kind]}
                checked, = project_page_extraction({kind: [fields]}, pages[n], parent["pdf_sha256"], **options)[kind]
                changed_fields = {key: {"before": value, "after": checked.get(key)}
                                  for key, value in fields.items() if checked.get(key) != value}
                binding_changed = checked.get("evidence") != binding
                if changed_fields or binding_changed:
                    receipt["outcome"] = "ordinary_projection_changed_fields_or_binding"
                    receipt["projector_changes"] = changed_fields
                    receipt["binding_changed"] = binding_changed
                    receipt["projector_diagnostics"] = checked["diagnostics"]
                    continue
                relocated = {**checked, "item_id": row["item_id"]}
                if checked["diagnostics"]:
                    relocated["review_status"] = "needs_code_repair"
                    inputs = {"facts": [], "views": [], kind: [*deepcopy(known), relocated]}
                    review = review_historical_document(
                        inputs["facts"], inputs["views"], effective, parent["pdf_sha256"], options,
                        pdf=pdf, audit=True, version=V6_VERSION, admitted=False,
                    )
                    candidate = next((r for r in review[kind] if r["item_id"] == row["item_id"]), None)
                    receipt["field_review"] = review["audit"]
                    if (not candidate or candidate.get("diagnostics")
                            or candidate["page_number"] != n
                            or candidate.get("quote") != quote
                            or any(candidate["evidence"].get(k) != binding[k] for k in ("block_ids", "bboxes", "matched_text"))):
                        receipt["outcome"] = "semantic_fields_unproved"
                        continue
                elif supported(relocated, pages[n], kind):
                    candidate = relocated
                else:
                    receipt["outcome"] = "full_claim_semantics_unproved"
                    continue
                if any(_claim_key(candidate, kind) == _claim_key(existing, kind) for existing in known):
                    receipt["outcome"] = "already_represented"
                    continue
                receipt["candidate"] = candidate
                receipt["outcome"] = "independent_review_pending" if independent else "source_checked_candidate"
    return result
