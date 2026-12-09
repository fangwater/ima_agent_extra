"""Exclude a source-bound bibliographic entry from the current report's views."""

import re

from .dated_research_reference import dated_research_reference_binding
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text

VERSION = "dated-research-list-exclusion-v1"
_HEADING = re.compile(r"(?:[\u3400-\u9fff]{0,24}(?:研究系列报告|系列研究报告)|相关研究报告|往期研究报告|历史研究报告)")
_BINDING = ("source_kind", "page_number", "block_ids", "bboxes", "matched_text")


def decision(row, evidence, page, pages):
    if (not evidence or not row.get("diagnostics") or row.get("review_status") != "needs_code_repair"
            or page.get("page_number") != row.get("page_number") or not evidence.get("bboxes")
            or evidence.get("source_kind") not in {"native_block", "native_adjacent_blocks"}):
        return None
    # A section heading and nearby dated bilingual titles prove this is a list
    # of research documents, even when current commentary shares the page.
    headings = [b for b in page.get("blocks", ()) if b.get("bbox")
                and b["bbox"][3] <= evidence["bboxes"][0][1]
                and _HEADING.fullmatch(normalize_binding_text(b.get("text") or ""))]
    if len(headings) != 1:
        return None
    proof = dated_research_reference_binding(row, page)
    if not proof:
        return None
    rebound = bind_quote_to_page(row["quote"], page, allow_elision=False)
    if not rebound or any(rebound.get(k) != evidence.get(k) for k in _BINDING):
        return None
    return {
        "rule": VERSION, "rule_version": VERSION,
        "exclusion": "dated_title_in_prior_research_list", "evidence": rebound,
        "entry": proof, "list_heading": {k: headings[0][k] for k in ("id", "bbox", "text")},
    }
