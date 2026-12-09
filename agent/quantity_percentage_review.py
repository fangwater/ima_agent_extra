"""Verify the printed quantity and comparable percentage for independent review."""

from . import printed_quantity_percentage as quantity
from .historical_native_fact_revision import native_source_crops
from .historical_percentage_change import text


def applies(row):
    return row.get("review_reason") == quantity.REVIEW_REASON or quantity.PROOF_KEY in row


def review_source(row, page):
    prior = {**row, "measure_type": "rate_change", "review_status": "needs_code_repair",
             "diagnostics": [quantity.DIAGNOSTIC]}
    if (row.get("item_type") != "fact" or row.get("measure_type") != "relative_change"
            or row.get("review_status") != "review_required" or row.get("diagnostics") != []
            or not page.get("image_sha256") or row["page_number"] != page.get("page_number")
            or not quantity.plausible(prior)):
        raise ValueError("Quantity percentage review needs a complete pending fact and original page image")
    proof = quantity._source_decision(prior, row["evidence"], review=True)
    if not proof or text(page["text"]).count(text(proof["source_span"])) != 1:
        raise ValueError("Printed quantity and percentage comparison are not unique on the original page")
    return {
        "source_sentence": proof["source_span"],
        "quantity_label": proof["quantity_label"],
        "quantity_value": proof["quantity_value"],
        "quantity_unit": proof["quantity_unit"],
        "same_metric_comparison": proof["same_metric_clause"],
        "printed_comparator": proof["printed_comparator"],
        "printed_percentage": proof["printed_percentage"],
        "printed_direction": proof["printed_direction"],
    }


def verify_original(row, document, page):
    source = review_source(row, page)
    number = row["page_number"]
    anchor = {"source_span": source["source_sentence"], "evidence": row["evidence"], "metadata_anchors": []}
    if anchor["evidence"]["page_number"] != number or not native_source_crops(document, anchor, {number}):
        raise ValueError("Quantity percentage evidence coordinates differ from the original page")
