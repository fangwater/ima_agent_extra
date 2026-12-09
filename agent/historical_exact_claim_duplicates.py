"""Prove same-page re-extractions of already admitted original claims."""

import re

from .luna_digest_v2_contract import page_extraction_schema
from .luna_digest_v2_labels import PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text
from .quote_claim_recovery import _ESCAPED_BREAK, recover_proof

VERSION = "historical-exact-claim-duplicate-v1"
_FIELDS = {
    kind: tuple(name for name in fields["items"]["properties"] if name != "quote")
    for kind, fields in page_extraction_schema()["properties"].items() if kind in {"facts", "views"}
}
_BINDING_FIELDS = ("page_number", "source_kind", "block_ids", "bboxes", "matched_text")


def _text(text):
    return normalize_binding_text(_ESCAPED_BREAK.sub("", text or "")).rstrip("。；！？")


def _binding(row, page, kind):
    quote = row.get("quote") or ""
    found = bind_quote_to_page(quote, page, allow_elision=False)
    if not found:
        recovered = recover_proof(row, page, kind)
        if recovered:
            found, quote = recovered["evidence"], recovered["quote"]
    if not found or not found.get("block_ids") or not found.get("bboxes"):
        return None
    literal = _text(found.get("bound_quote") or quote)
    if not literal or _text(found.get("matched_text")).count(literal) != 1:
        return None
    if found["source_kind"].startswith("native_") and any(
        block["id"] not in found["block_ids"] and literal in _text(block.get("text"))
        for block in page.get("blocks", ())
    ):
        return None
    return literal, found


def _shared_breakout_clause(row, literal, pending, other_literal, canonical, page):
    """Prove an identical parenthesized price clause where quotes straddle a product boundary."""
    focus = _text(row.get("subject"))
    if not re.fullmatch(r"关注(?:上破|下破)", focus):
        return None
    shape = re.fullmatch(
        rf"(?P<owner>[\u3400-\u9fff]{{1,16}})"
        rf"(?P<clause>（\d+(?:\.\d+)?-\d+(?:\.\d+)?(?:美金|美元|元){focus}）)", literal
    )
    if not shape or PRODUCT_SYNONYMS.get(shape["owner"], shape["owner"]) != row.get("target_product"):
        return None
    if _text(row.get("statement")) != shape["owner"] + focus:
        return None
    clause = shape["clause"]
    pending_units = dict(zip(pending["block_ids"], pending["bboxes"]))
    shared_units = dict(zip(canonical["block_ids"], canonical["bboxes"]))
    if (not pending["source_kind"].startswith("native_") or canonical["source_kind"] != "native_block"
            or not shared_units.keys() < pending_units.keys()
            or any(pending_units[key] != box for key, box in shared_units.items())
            or not other_literal.startswith(clause + "、")
            or sum(_text(block.get("text")).count(clause) for block in page.get("blocks", ())) != 1):
        return None
    return clause


def decision(row, admitted, kind, active_pages):
    """Return one fully equivalent active-page target from the same original bundle.

    The caller supplies claims from one checksum-verified report and active route.
    The return value is an independently replayable proof, with no write side effects.
    """
    number = row.get("page_number")
    if (kind not in _FIELDS or row.get("review_status") != "needs_code_repair"
            or not row.get("diagnostics") or number not in active_pages):
        return None
    page = active_pages[number]
    pending = _binding(row, page, kind)
    if not pending:
        return None
    literal, pending_evidence = pending
    results = []
    for other in admitted:
        if (other.get("page_number") != number or not other.get("item_id")
                or other["item_id"] == row.get("item_id")
                or other.get("review_status") not in {"code_validated", "verified"} or other.get("diagnostics")
                or not other.get("evidence")
                or any(row.get(field) != other.get(field) for field in _FIELDS[kind])):
            continue
        rebound = _binding(other, page, kind)
        if not rebound:
            continue
        other_literal, canonical_evidence = rebound
        if any(other["evidence"].get(k) != canonical_evidence.get(k) for k in _BINDING_FIELDS):
            continue
        identical_binding = (literal == other_literal
                             and all(pending_evidence.get(k) == canonical_evidence.get(k) for k in _BINDING_FIELDS))
        focal = (_shared_breakout_clause(row, literal, pending_evidence, other_literal, canonical_evidence, page)
                 if kind == "views" and not identical_binding else None)
        if not identical_binding and not focal:
            continue
        results.append({"rule": VERSION, "canonical_item_id": other["item_id"], "canonical_page": number,
                        "pending_evidence": pending_evidence, "canonical_evidence": canonical_evidence,
                        "shared_source_span": focal or literal,
                        "matching_fields": {key: row.get(key) for key in _FIELDS[kind]}})
    return results[0] if len(results) == 1 else None
