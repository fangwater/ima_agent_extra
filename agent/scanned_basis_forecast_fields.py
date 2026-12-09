"""Clear unsupported outright-price fields for a complete scan-bound basis outlook."""

from __future__ import annotations

import re

from .basis_forecast_fields import _CONDITION_OR_QUOTE, _FOLLOWING_PRICE, _SENTENCE_END, surface
from .historical_scanned_subreport import VERSION as SUBREPORT_VERSION
from .historical_view_fields import _proof, _text
from .history_claim_projection import _fingerprint
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_router import _ocr_column_flows, _page_ocr_lines
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN

VERSION = "basis-forecast-fields-v2-scanned-subreport"
_SOURCE_KINDS = {"ocr_line", "ocr_adjacent_lines", "ocr_column_lines"}
_SENTENCES = re.compile(r"[。！？!?；;]")
_EXPLICIT_AUTHOR = re.compile(r"转引|引用|转述|据悉|来源[:：]|分析师.{0,12}(?:称|认为|表示)")
_TRAILING_RELATION = re.compile(r"(?:因此|因而|这将|从而|故|由此).{0,40}(?:盘面|价格|期价|支撑|压制)")


def decision(row, routed_page, frozen_page, verified_subreport):
    """Return the field patch using host-verified, immutable page-scoped OCR evidence."""
    number = row.get("page_number")
    if (not surface(row) or not verified_subreport or verified_subreport.get("rule_version") != SUBREPORT_VERSION
            or not number == routed_page.get("page_number") == frozen_page.get("page_number")
            == verified_subreport["page_number"]):
        return None
    subreport = verified_subreport["subreport"]
    if _fingerprint(frozen_page.get("ocr")) != subreport["ocr_page_sha256"]:
        return None
    author = subreport["anchors"]["author"]["text"]
    if row.get("attribution_name") not in {None, "", author, subreport["institution"]}:
        return None
    original = row.get("evidence") or {}
    proof = _proof(row, routed_page, original)
    if (not proof or proof["source_kind"] not in _SOURCE_KINDS
            or proof["source_kind"] != original.get("source_kind")
            or _text(proof["matched_text"]) != _text(original.get("matched_text"))):
        return None
    frozen_proof = _proof(row, frozen_page, original)
    if frozen_proof != proof:
        return None
    context = _sentence_context(row, proof, frozen_page, routed_page)
    if context is None:
        return None
    patch = {}
    if row.get("price_direction") not in {None, "unknown"}:
        patch["price_direction"] = None
    if row.get("price_implication") not in {None, "unknown"}:
        patch["price_implication"] = "unknown"
    if not patch:
        return None
    return patch, {"rule_version": VERSION, "page_number": number, "quote": row["quote"],
                   "source_kind": proof["source_kind"], "block_ids": proof["block_ids"], "bboxes": proof["bboxes"],
                   "context": context, "subreport_evidence": verified_subreport}


def _sentence_context(row, proof, frozen_page, routed_page):
    quote = _text(row["quote"])
    units = _page_ocr_lines(frozen_page)
    routed = {line["ocr_id"]: (line["text"], line["bbox"]) for line in _page_ocr_lines(routed_page)}
    target = proof["block_ids"]
    flows = [flow for flow in _ocr_column_flows(units)
             if set(target) <= {line["ocr_id"] for line in flow}]
    if len(flows) != 1:
        return None
    flow = flows[0]
    head = next(i for i, unit in enumerate(flow) if unit["ocr_id"] == target[0])
    tail = next(i for i, unit in enumerate(flow) if unit["ocr_id"] == target[-1])
    if [line["ocr_id"] for line in flow[head:tail + 1]] != target:
        return None
    window = flow[max(0, head - 3):tail + 4]
    if (len(window) < 3
            or any(routed.get(line["ocr_id"]) != (line["text"], line["bbox"]) for line in window)):
        return None
    text = _text("".join(line["text"] for line in window))
    if text.count(quote) != 1:
        return None
    previous, _, following = text.partition(quote)
    if not previous or previous[-1] not in _SENTENCE_END or not following:
        return None
    previous = _SENTENCES.split(previous[:-1])[-1]
    next_clause = _SENTENCES.split(following, maxsplit=1)[0]
    if (not previous or not next_clause
            or any(pattern.search(text) for pattern in (_CONDITION_OR_QUOTE, _EXPLICIT_AUTHOR)
                   for text in (previous, next_clause))
            or _FOLLOWING_PRICE.search(next_clause) or _TRAILING_RELATION.search(next_clause)):
        return None
    return {"preceding_sentence": previous, "following_context": next_clause,
            "lines": [{"ocr_id": line["ocr_id"], "text": line["text"], "bbox": line["bbox"]} for line in window]}


def apply_patch(row, patch, proof):
    """Keep the unchanged claim pending semantic review after a scoped field edit."""
    if (not patch or patch.keys() - {"price_direction", "price_implication"}
            or patch.get("price_direction") is not None
            or patch.get("price_implication", "unknown") != "unknown"
            or proof.get("rule_version") != VERSION):
        raise ValueError("Invalid scanned basis correction")
    diagnoses = [error for error in row.get("diagnostics", ()) if error != UNPROVEN]
    if PHYSICAL_ONLY not in diagnoses:
        diagnoses.append(PHYSICAL_ONLY)
    revised = {
        **row, **patch, "review_status": "needs_code_repair", "diagnostics": diagnoses,
        "review_reason": "basis_price_fields_corrected_awaiting_semantic_review",
        "code_repairs": [*row.get("code_repairs", ()), {
            "code": "standalone_basis_forecast_price_fields", "rule_version": VERSION,
            "from": {key: row.get(key) for key in patch}, "to": patch, "source_proof": proof,
        }],
    }
    if (revised["price_direction"] not in {None, "unknown"}
            or revised["price_implication"] not in {None, "unknown"}):
        raise ValueError("Scanned basis patch left an unsupported price judgment")
    return {**revised, "template_statement": build_template_statement(revised)}
