"""Hold scored ITG views whose original evidence belongs to a different product."""

from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import detect_page_products
from .price_read_protection import PRODUCT_CONFLICT

VERSION = "itg-daily-strategy-product-hold-v1"
REASON = "original_itg_cell_belongs_to_another_product"


def _cell_lines(layout):
    return {
        line["ocr_id"]: (row, role, line)
        for row in layout["rows"] if row["status"] == "complete"
        for role in ("rating", "logic")
        for line in row[role]["lines"]
    }


def candidate(row):
    evidence = row.get("evidence") or {}
    target = row.get("target_product")
    return (row.get("page_number") == 1 and row.get("review_status") in {"code_validated", "ready_for_review"}
            and row.get("diagnostics") == [] and target in PRODUCT_CATALOG and row.get("subject") == target
            and row.get("attribution_kind") == "author" and row.get("topic_slot") == "price"
            and row.get("stance_type") == "price_outlook" and row.get("strategy_action") in {None, "none"}
            and row.get("assertion_role") == "forecast_or_view" and not row.get("contract")
            and evidence.get("page_number") == 1 and evidence.get("source_kind") == "ocr_line"
            and len(evidence.get("block_ids") or ()) == 1)


def prove(row, layout, *, line_index=None):
    if not layout or not layout.get("original_render") or not candidate(row):
        return "outside_direct_price_scope", None
    evidence, target = row["evidence"], row["target_product"]
    lines = line_index if line_index is not None else _cell_lines(layout)
    found = lines.get(evidence["block_ids"][0])
    if not found:
        return "complete_archived_cell_unproved", None
    physical, role, line = found
    owner = physical["target_product"]
    if target == owner:
        return "archived_cell_matches_target", None
    quote = _text(row.get("quote"))
    original = _text(line["text"])
    if (evidence.get("bboxes") != [line["bbox"]] or _text(evidence.get("matched_text")) != original
            or not quote or original.count(quote) != 1):
        return "archive_quote_or_box_unproved", None
    targets = [source for source in layout["rows"] if source.get("target_product") == target
               and source["status"] == "complete"]
    if len(targets) != 1:
        return "separate_printed_target_unproved", None
    own = targets[0]
    if (role == "rating" and (quote != physical["rating"]["text"] or quote not in {"看多", "看空", "震荡"})):
        return "exact_independent_rating_unproved", None
    if role == "logic":
        if target in detect_page_products({"text": physical[role]["text"]}):
            return "prose_explicitly_references_target", None
        # Only complete, literal single-line prose qualifies. Row ownership
        # alone cannot resolve sub-claims in mixed prose about other products.
        if quote != physical[role]["text"]:
            return "complete_literal_prose_unproved", None
    target_literal = quote in own[role]["text"]
    status = "other_product_with_target_literal" if target_literal else "confirmed_other_product_" + role
    return status, {
        "rule_version": VERSION, "admission": False, "original_binding": evidence,
        "target_product": target, "archived_owner": owner, "cell_role": role,
        "target_cell_contains_quote": target_literal,
        "archived_row": physical, "separate_target_row": own,
        "source_page": {key: value for key, value in layout.items() if key != "rows"},
    }


def hold(row, proof):
    if proof["target_cell_contains_quote"]:
        raise ValueError("The target cell also prints the same quote")
    return {
        **row, "review_status": "needs_code_repair", "review_reason": REASON,
        "diagnostics": [PRODUCT_CONFLICT],
        "code_repairs": [*(row.get("code_repairs") or ()), {
            "code": REASON, "rule_version": VERSION, "source_proof": proof,
            "original_review_status": row["review_status"],
            "original_review_reason": row.get("review_reason"),
            "original_diagnostics": row["diagnostics"],
        }],
    }


def reconcile(rows, layout):
    lines = _cell_lines(layout)
    result = []
    for row in rows:
        status, proof = prove(row, layout, line_index=lines)
        result.append(hold(row, proof) if status == "confirmed_other_product_logic" else row)
    return result


def patch_protected(row):
    repairs = row.get("code_repairs") or ()
    return (row.get("review_status") == "needs_code_repair" and row.get("review_reason") == REASON
            and row.get("diagnostics") == [PRODUCT_CONFLICT] and bool(repairs)
            and repairs[-1].get("rule_version") == VERSION)
