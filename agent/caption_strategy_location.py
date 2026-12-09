"""Locate a strategy inside printed body prose below a distinct chart credit."""

import re

import pymupdf

from . import caption_prose_binding as caption
from .historical_caption_body_views import _clipped_lines, _owner
from .historical_single_fundamental_view import _author_anchor
from .historical_view_fields import _proof, _text
from .native_line_visibility import native_line_visibility
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import CAPTION_BODY_PENDING

VERSION = "caption-strategy-location-v1"
REASON = "printed_strategy_scope_pending"
DIAGNOSTIC = "caption_strategy_context_requires_review"
_CLAUSE_EDGE = "，,。；;：:!?！？、"
_ORIGINAL_STRATEGY = re.compile(r"策略推荐|策略建议|操作建议|交易策略")
_REPORTED_STRATEGY = re.compile(r"据[^。；;，,]{2,20}(?:报道|预计|估计|分析|判断|披露)")


def candidate(row, *, ordinary=False):
    if row.get("stance_type") != "trading_strategy" or row.get("assertion_role") != "forecast_or_view":
        return False
    if row.get("diagnostics") == [caption.DIAGNOSTIC]:
        return caption.eligible(row)
    evidence = row.get("evidence") or {}
    credit = (evidence.get("matched_text") or "").partition("\n")[0]
    return (ordinary and not row.get("diagnostics") and row.get("review_status") in {"ready_for_review", "code_validated"}
            and bool(caption._CREDIT.fullmatch(_text(credit)))
            and caption.eligible({**row, "review_status": "needs_code_repair", "diagnostics": [caption.DIAGNOSTIC]}))


def _labeled_strategy(lines, quote):
    if len(lines) < 2 or not caption._CREDIT.fullmatch(_text(lines[0]["text"])):
        return None
    credit_length = len(_text(lines[0]["text"]))
    source = "".join(_text(line["text"]) for line in lines)
    if source.count(quote) != 1:
        return None
    start = source.index(quote)
    end = start + len(quote)
    headings = [(a + credit_length, b + credit_length, i + 1, label, role)
                for a, b, i, label, role in caption._headings(lines[1:])]
    before = [heading for heading in headings if heading[1] <= start]
    if not before:
        return None
    marker, begin, index, label, role = before[-1]
    stop = next((a for a, *_ in headings if a > marker), len(source))
    prefix, suffix = source[begin:start], source[end:stop]
    if (role != "strategy" or not _ORIGINAL_STRATEGY.fullmatch(label) or end > stop
            or prefix and prefix[-1] not in _CLAUSE_EDGE
            or suffix and quote[-1] not in _CLAUSE_EDGE and suffix[0] not in _CLAUSE_EDGE
            or caption._SOURCE.search(source[begin:stop]) or _REPORTED_STRATEGY.search(source[begin:stop])
            or caption._REFERRED_FORECAST.search(source[begin:stop])):
        return None
    return {"quote_start": start, "quote_end": end, "heading_line": index, "label": label,
            "full_strategy_text": source[begin:stop], "prefix": prefix, "suffix": suffix,
            "following_section": next((h[3] for h in headings if h[0] == stop), None)}


def prove(row, routed, pages, physical, *, ordinary=False):
    if (not candidate(row, ordinary=ordinary) or physical.rotation or row["page_number"] != routed["page_number"]
            or physical.number + 1 != row["page_number"]):
        return None
    target = caption._canonical(row["target_product"])
    owner = _owner(routed, target)
    if not owner:
        return None
    owner_lines = _clipped_lines(physical, owner)
    if not owner_lines or not all(native_line_visibility(physical, owner_lines)):
        return None
    evidence = row["evidence"]
    original = _proof(row, routed, evidence)
    if not original or original["matched_text"] != evidence["matched_text"]:
        return None
    blocks = [block for block in routed["blocks"] if block["id"] == original["block_ids"][0]]
    if len(blocks) != 1 or owner["bbox"][3] >= blocks[0]["bbox"][1] or caption._table_contact(routed, original["bboxes"]):
        return None
    block = blocks[0]
    lines = _clipped_lines(physical, block)
    quote = _text(row["quote"])
    printed = _labeled_strategy(lines, quote)
    if not printed or _text(physical.get_text()).count(quote) != 1:
        return None
    if not row.get("diagnostics") and (
        not (printed["prefix"] or printed["suffix"]) or not caption._mixed_actions(printed["full_strategy_text"])
    ):
        return None
    heading = lines[printed["heading_line"]]
    if lines[0]["bbox"][3] > heading["bbox"][1] or not all(native_line_visibility(physical, (lines[0], heading))):
        return None
    spans = caption._character_locations(physical, block, lines, printed["quote_start"], printed["quote_end"])
    if not spans or _text("".join(span["text"] for span in spans)) != quote:
        return None
    if not all(native_line_visibility(physical, spans)):
        return None
    author = _author_anchor(row.get("attribution_name"), pages)
    if author is None:
        return None
    location = {
        "source_kind": "native_caption_body_quote", "page_number": row["page_number"],
        "block_ids": original["block_ids"], "bboxes": [span["bbox"] for span in spans],
        "matched_text": "\n".join(span["text"] for span in spans),
    }
    return {"rule_version": VERSION, "target_product": target, "chart_credit": lines[0], "product_heading": owner,
            "strategy": printed, "strategy_heading": heading, "quote_spans": spans, "original_binding": original,
            "location": location, "author_anchor": author, "admission": False}


def correct(row, proof):
    prior = {"original_review_status": row["review_status"]} if row["review_status"] != "needs_code_repair" else {}
    return {**row, "evidence": proof["location"], "review_reason": REASON, "review_status": "needs_code_repair",
            "diagnostics": [DIAGNOSTIC, CAPTION_BODY_PENDING],
            "code_repairs": [*(row.get("code_repairs") or ()), {
                "code": DIAGNOSTIC, "rule_version": VERSION, "source_proof": proof,
                "original_diagnostics": row["diagnostics"], "original_review_reason": row.get("review_reason"),
                **prior,
            }]}


def reconcile(rows, pages, pdf, digest):
    selected = [row for row in rows if row["page_number"] in pages and candidate(row, ordinary=True)]
    if not selected:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Printed strategy source differs from the original report")
    replacements = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for row in selected:
            number = row["page_number"]
            if 1 <= number <= len(source) and (proof := prove(row, pages[number], pages, source[number - 1], ordinary=True)):
                replacements[row["item_id"]] = correct(row, proof)
    return [replacements.get(row["item_id"], row) for row in rows]
