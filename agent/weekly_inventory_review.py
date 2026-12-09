"""Rebind the commodity clause of a weekly inventory change for independent review."""

from . import weekly_inventory_list as inventory
from .fact_claim_recovery import _text
from .historical_native_fact_revision import native_source_crops


def applies(row):
    return row.get("review_reason") == inventory.REVIEW_REASON or inventory.PROOF_KEY in row


def review_source(row, page):
    if (row.get("item_type") != "fact" or row.get("review_status") not in {"ready_for_review", "review_required"}
            or row.get("diagnostics") != [] or not page.get("image_sha256")
            or row.get("page_number") != page.get("page_number")
            or not inventory.plausible({**row, "review_status": "ready_for_review"}, fresh=True)):
        raise ValueError("Weekly inventory review requires the original page and a complete pending change")
    matches = inventory._locations(row)
    if len(matches) != 1 or _text(page["text"]).count(_text(matches[0][0])) != 1:
        raise ValueError("Weekly inventory clause is not unique on the original page")
    sentence, clause = matches[0]
    return {"source_sentence": sentence, "commodity_entry": clause["entry"]}


def verify_original(row, document, page, repeated):
    source = review_source(row, page)
    number = row["page_number"]
    anchor = {"source_span": source["source_sentence"], "evidence": row["evidence"], "metadata_anchors": []}
    if (row["item_id"] in repeated or anchor["evidence"]["page_number"] != number
            or not native_source_crops(document, anchor, {number})):
        raise ValueError("Weekly inventory original coordinates or report-local uniqueness differ")
