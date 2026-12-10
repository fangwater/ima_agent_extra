"""Project explicitly printed volatility clauses from proven ITG strategy rows."""

import re

from .historical_view_fields import _text
from .luna_digest_v2_contract import build_template_statement
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "itg-daily-strategy-risk-v1"
REVIEW_REASON = "itg_daily_strategy_risk_pending_review"
_PRICE_TOPIC_CONFLICT = "non_price_topic_cannot_assert_price_direction"
_CLAUSES = {
    "市场情绪退潮，价格波动剧烈": {"市场情绪退潮，价格波动剧烈"},
    "期市降温，资金行为可能会带来较大波动": {
        "期市降温，资金行为可能会带来较大波动", "期市降温，资金行为可能带来较大波动",
    },
}
_PRICE_FIELDS = ("direction", "metric_direction", "price_direction", "price_implication", "price_level")


def _sentence(value):
    return _text(value).removesuffix("。")


def candidate(row):
    return (
        row.get("review_status") == "needs_code_repair"
        and row.get("diagnostics") == [_PRICE_TOPIC_CONFLICT]
        and row.get("page_number") == 1 and row.get("topic_slot") == "risk"
        and row.get("stance_type") == "risk_watch" and row.get("assertion_role") == "risk_factor"
        and row.get("kind") == "viewpoint" and row.get("attribution_kind") == "author"
        and row.get("attribution_name") in {None, "国贸期货研究院", "国贸期货"}
        and row.get("strategy_action") in {None, "none"}
        and row.get("horizon_bucket") in {None, "unspecified"}
        and row.get("subject") == row.get("target_product")
        and not any(row.get(key) for key in (
            "condition_text", "contract", "horizon_text", "horizon_start", "horizon_end",
            "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg",
        ))
        and _sentence(row.get("statement")) in _CLAUSES.get(_sentence(row.get("quote")), ())
    )


def prove(row, layout):
    if not layout or not layout.get("original_render") or not candidate(row):
        return None
    clause = _sentence(row["quote"])
    evidence = row.get("evidence") or {}
    if (evidence.get("page_number") != 1 or evidence.get("source_kind") != "ocr_line"
            or len(evidence.get("block_ids") or ()) != 1):
        return None
    matches = []
    for source in layout["rows"]:
        if source["status"] != "complete" or source["target_product"] != row["target_product"]:
            continue
        logic = source["logic"]
        clauses = re.split(r"[。！？；]", logic["text"])
        if clauses.count(clause) != 1:
            continue
        for line in logic["lines"]:
            if (evidence["block_ids"] == [line["ocr_id"]] and evidence.get("bboxes") == [line["bbox"]]
                    and _text(evidence.get("matched_text")) == _text(line["text"])
                    and _sentence(line["text"]) == clause):
                matches.append(source)
    if len(matches) == 1:
        return {
            "risk_clause": clause,
            "row": matches[0],
            "page": {key: value for key, value in layout.items() if key != "rows"},
        }
    return None


def correct(row, proof, *, queue_review=False):
    fields = dict.fromkeys(_PRICE_FIELDS, "unknown")
    result = {**row, **fields, "statement": proof["risk_clause"] + "。",
              "review_status": "ready_for_review" if queue_review else "review_required",
              "review_reason": REVIEW_REASON, "diagnostics": [PRODUCT_SENTIMENT_PENDING],
              "code_repairs": [*(row.get("code_repairs") or ()), {
                  "code": REVIEW_REASON, "rule_version": VERSION, "source_proof": proof,
                  "original_fields": {key: row.get(key) for key in (*fields, "statement", "template_statement")},
                  "original_review_status": row["review_status"],
                  "original_review_reason": row.get("review_reason"),
                  "original_diagnostics": row["diagnostics"],
              }]}
    return {**result, "template_statement": build_template_statement(result)}


def reconcile(rows, layout, *, queue_review=False):
    return [correct(row, proof, queue_review=queue_review) if (proof := prove(row, layout)) else row
            for row in rows]
