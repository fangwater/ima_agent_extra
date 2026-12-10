"""Correct an LPG label on a source-proved standalone L summary opinion."""

import re

from .historical_view_fields import _text
from .luna_digest_v2_contract import build_template_statement
from .price_read_protection import OUTLOOK_ROW_PENDING
from .printed_energy_summary_grid import _LPG_REFERENCE, locate

VERSION = "printed-energy-summary-product-v3"
REASON = "printed_energy_L_summary_product_pending_review"
_OLD = "液化石油气"
_NEW = "聚乙烯"
_OLD_PREFIX = re.compile(r"^(?:液化石油气|液化气|LPG)(?![A-Za-z])")
_OTHER_CHEMICAL = re.compile(r"聚丙烯|聚氯乙烯|(?<![A-Za-z])(?:PP|PVC)(?![A-Za-z])")


def candidate(row):
    evidence = row.get("evidence") or {}
    return (row.get("target_product") == _OLD and row.get("page_number") in (1, 2, 3)
            and row.get("attribution_kind") == "author"
            and (row.get("attribution_name") or "") in {"中辉能化", "中辉期货研究院", "中辉期货", ""}
            and row.get("review_status") in {"code_validated", "ready_for_review", "needs_code_repair"}
            and set(row.get("diagnostics") or ()) <= {"non_price_topic_cannot_assert_price_direction"}
            and row.get("stance_type") in {"price_outlook", "trading_strategy", "fundamental_driver"}
            and row.get("assertion_role") == "forecast_or_view" and row.get("strategy_action") != "spread"
            and row.get("topic_slot") in {"price", "supply", "demand", "inventory", "cost_profit"}
            and all(not row.get(key) for key in ("contract", "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone"))
            and evidence.get("source_kind") in {"native_block", "native_adjacent_blocks", "native_multi_blocks"})


def claim_key(row):
    return row["page_number"], _text(row.get("quote"))


def duplicates_existing_PE(row, peers):
    return any(peer.get("target_product") == _NEW and peer["item_id"] != row["item_id"]
               and claim_key(peer) == claim_key(row) for peer in peers)


def _label(value):
    if not value:
        return None
    prefix = _OLD_PREFIX.match(value)
    remainder = value[prefix.end():] if prefix else value
    if _LPG_REFERENCE.search(remainder) or _OTHER_CHEMICAL.search(remainder):
        return None
    return _NEW + remainder if prefix else remainder


def prove(row, routed, layout):
    if not candidate(row):
        return "outside_summary_product_repair", None
    status, source = locate(row, layout)
    if not source:
        return status, None
    if _OTHER_CHEMICAL.search(source["row"]["logic"]["text"]):
        return "logic_mentions_another_plastic", None
    evidence = source["original_binding"]
    blocks = {block["id"]: block for block in routed.get("blocks", ())}
    ids = evidence.get("block_ids") or ()
    if (not ids or any(i not in blocks for i in ids)
            or [blocks[i]["bbox"] for i in ids] != evidence.get("bboxes")
            or _text("".join(blocks[i]["text"] for i in ids)) != _text(evidence.get("matched_text"))
            or _text(row["quote"]) not in _text(evidence.get("matched_text"))):
        return "archived_summary_binding_differs", None
    subject = _label(row.get("subject"))
    statement = _label(row.get("statement"))
    if not subject or not statement:
        return "structured_product_replacement_unproved", None
    if source["role"] == "rating":
        literal = _text(row["quote"]).rstrip("。")
        written = _text(statement).removeprefix(_NEW).rstrip("。")
        wording = {literal, *(prefix+literal for prefix in ("价格", "走势", "盘面"))}
        if (row["topic_slot"] != "price" or row["stance_type"] != "price_outlook"
                or row["strategy_action"] not in {None, "none"} or written not in wording):
            return "standalone_rating_claim_not_exclusively_printed", None
    if any(_LPG_REFERENCE.search(value or "") for value in (
        row.get("condition_text"), row.get("horizon_text"), *(row.get("driver_tags") or ()),
    )):
        return "other_structured_product_fields_unresolved", None
    return "polyethylene_summary_repair_proved", {
        **source, "rule_version": VERSION, "admission": False, "summary": {k:v for k,v in layout.items() if k!="rows"},
        "fields": {"target_product": _NEW, "subject": subject, "statement": statement},
    }


def correct(row, proof):
    """Change only the source-proved product identity and queue semantic review."""
    original_diagnostics = row.get("diagnostics") or []
    status = "needs_code_repair" if original_diagnostics else "review_required"
    updated = {**row, **proof["fields"], "review_status": status, "review_reason": REASON,
               "diagnostics": [OUTLOOK_ROW_PENDING, *original_diagnostics],
               "code_repairs": [*(row.get("code_repairs") or ()), {
                   "code": REASON, "rule_version": VERSION, "source_proof": proof,
                   "original_fields": {key: row.get(key) for key in (*proof["fields"], "template_statement")},
                   "original_review_status": row["review_status"], "original_review_reason": row.get("review_reason"),
                   "original_diagnostics": row["diagnostics"],
               }]}
    return {**updated, "template_statement": build_template_statement(updated)}
