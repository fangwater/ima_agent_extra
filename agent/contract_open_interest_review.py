"""Require the printed contract and its separate open-interest sentence in review."""

from . import printed_contract_open_interest as position
from .historical_native_fact_revision import native_source_crops
from .historical_percentage_change import text


def applies(row):
    return row.get("review_reason") == position.REVIEW_REASON or position.PROOF_KEY in row


def review_source(row, page):
    prior = {**row, "review_status": "needs_code_repair", "diagnostics": [position.DIAGNOSTIC]}
    if (row.get("item_type") != "fact" or row.get("review_status") != "review_required"
            or row.get("diagnostics") != [] or not page.get("image_sha256")
            or row.get("page_number") != page.get("page_number") or not position.plausible(prior)):
        raise ValueError("Open-interest review requires a pending observation and an original page image")
    source = position._source_match(prior)
    span = position.source_span(row, source) if source else None
    if not span or text(page["text"]).count(text(span)) != 1:
        raise ValueError("The contract and open-interest statement are not unique on the original page")
    return {
        "source_sentence": span,
        "contract": source["contract"],
        "observation_date_label": source["date"],
        "position_comparison": source["position"],
        "printed_comparator": source["basis"],
    }


def verify_original(row, document, page):
    source = review_source(row, page)
    number = row["page_number"]
    anchor = {"source_span": source["source_sentence"], "evidence": row["evidence"], "metadata_anchors": []}
    if anchor["evidence"]["page_number"] != number or not native_source_crops(document, anchor, {number}):
        raise ValueError("Open-interest coordinates do not reproduce the original contract context")
