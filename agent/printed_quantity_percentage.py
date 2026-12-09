"""Distinguish a printed relative quantity change from a difference between rates."""

import re

from .historical_percentage_change import decimal, text
from .historical_fact_fields import _matches_scalar
from .luna_digest_v2_fact_norm import _products
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "printed-quantity-percentage-v1"
REVISION = "revision-projection-v1-printed-quantity-percentage"
DIAGNOSTIC = "rate_change_requires_percentage_points_or_bp"
REVIEW_REASON = "printed_quantity_percentage_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_quantity_percentage_reprojection_required"
UNPROVED = "printed_quantity_percentage_owner_or_comparator_unproved"
PROOF_KEY = "printed_quantity_percentage_proof"
REQUIRE_DIAGNOSTIC_FREE = True
REQUIRE_ORIGINAL_EXTRACTION = True
DERIVED_NULL_FIELDS = ()

_QUANTITY = r"\d+(?:\.\d+)?"
_UNITS = r"万吨|万公吨|万重箱|万平方米|万桶|亿元"
_MOVES = {
    "增加": 1, "增长": 1, "增": 1, "涨幅": 1, "下降": -1, "减少": -1,
    "减": -1, "下跌": -1, "降幅": -1, "跌幅": -1,
}
_REF = r"周环比|同比|环比"
_MOVE = "|".join(sorted(_MOVES, key=len, reverse=True))
_COMPARISONS = {
    "同比": {"yoy", "unknown"},
    "周环比": {"wow", "unknown"},
    "环比": {"unknown", "explicit_reference"},
}
_CLAUSE = re.compile(
    rf"(?P<name>(?:\d+家)?[\u4e00-\u9fff]{{2,30}}?)(?:为|降至)?(?P<level>{_QUANTITY})(?P<unit>{_UNITS})"
    rf"(?P<between>,(?:{_REF})[+-]{_QUANTITY}(?P=unit))?"
    rf"[,、(](?P<ref>{_REF})(?:仅)?(?P<move>{_MOVE})?(?P<value>[+-]?{_QUANTITY})%"
    r"(?=[,、。;)]|$)"
)
_SUMMARY = re.compile(rf"(?P<name>[\u4e00-\u9fff\d—-]{{2,45}}?)(?P<ref>{_REF})(?P<move>{_MOVE})(?P<n>{_QUANTITY})%")
_METRIC_END = re.compile(r"(?:周环比|月环比|同比|环比)?(?:变化率?|变动|增幅|降幅)$")
_LEADING = re.compile(r"^(?:(?:本周期|本周|本期)?(?:国内|全国)|本周期|本周|本期)")
_MODAL = re.compile(r"预计|预期|预测|计划|若|如果|约|不超过|不足|超过|以上|以下|未来|尚未|并未|可能")
_RATE = re.compile(r"开工|负荷|利用率|开机|收益率|利率|占比|利润率|出油率|增长率")


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed" and row.get("measure_type") == "rate_change"
        and row.get("metric_category") in {"inventory", "production", "supply", "demand"}
        and text(row.get("unit")) == "%" and row.get("comparison_basis_text") in _COMPARISONS
        and not _RATE.search(text(row.get("metric"))) and row.get("subject")
        and (row.get("evidence") or {}).get("source_kind") == "native_block"
    )


def _name(value):
    value = re.sub(r"^(?:\d+月\d+日|\d+[—-]\d+月份)", "", value)
    value = _METRIC_END.sub("", value).removesuffix("量").replace("周度", "")
    return _LEADING.sub("", value)


def _compatible_name(row, source, summary, before):
    declared = _name(text(row["metric"]))
    stated = _name(summary)
    printed = _name(source)
    subject = text(row["subject"])
    canonical = row.get("canonical_product")
    if (declared != stated or not printed or
            (canonical and _products(subject) != {canonical}) or
            (not canonical and subject not in declared)):
        return False
    if printed == declared:
        return True
    # The short item in a comma-separated list can inherit a printed umbrella
    # explicitly named earlier in that same numbered item.
    prefix = declared.removesuffix(printed) if declared.endswith(printed) else ""
    if (prefix and _products(prefix) == {row.get("canonical_product")}
            and before.startswith(prefix) and _products(before) == {row.get("canonical_product")}):
        return True
    # A sample size and the generic transaction suffix are available in the
    # source but need not be reproduced in the metric label.
    printed = re.sub(r"^\d+家主流贸易商", "", printed)
    return printed == declared


def _signed(value, direction):
    number = decimal(value)
    if number is None or direction and value.startswith(("+", "-")) and (number < 0) != (direction < 0):
        return None
    if direction:
        return abs(number) * direction
    return number if value.startswith(("+", "-")) else None


def decision(row, evidence, page):
    if not plausible(row) or not evidence or bind_quote_to_page(row["quote"], page) != evidence:
        return None
    proof = _source_decision(row, evidence)
    if not proof or page["page_number"] != row["page_number"]:
        return None
    bound = bind_quote_to_page(proof["source_span"], page)
    return proof if bound == evidence else None


def _source_decision(row, evidence, *, review=False):
    stmt = text(row["statement"]).removesuffix("。")
    summary = _SUMMARY.fullmatch(stmt)
    if not summary or _MODAL.search(stmt):
        return None
    expected_ref = row["comparison_basis_text"]
    if summary["ref"] != expected_ref or row["comparison_kind"] not in _COMPARISONS[expected_ref]:
        return None
    normalized_quote = text(row["quote"]).removesuffix("。")
    block = evidence["matched_text"]
    period = text(row.get("period_text"))
    matches = []
    for literal in re.findall(r"[^。！？]+[。！？]?", block):
        segment = re.sub(r"^\d+[.]", "", text(literal).removesuffix("。"))
        if (period and period not in segment) or _MODAL.search(segment):
            continue
        prefix = re.match(r"^(?:本周|\d+月\d+日),", segment)
        claims = segment[prefix.end():] if prefix else segment
        for clause in _CLAUSE.finditer(claims):
            start = clause.start()
            if start and claims[start - 1] not in ",;":
                continue
            if clause["ref"] != expected_ref or _RATE.search(clause["name"]):
                continue
            # An extraction quote may include the printed period or a source
            # number. Require one occurrence within this clause and its prefix.
            if normalized_quote not in clause[0] and not (
                clause[0] in normalized_quote and normalized_quote in segment
            ):
                continue
            if not _compatible_name(row, clause["name"], summary["name"], claims[:start]):
                continue
            value = _signed(clause["value"], _MOVES.get(clause["move"]))
            if value is None or value != _signed(summary["n"], _MOVES[summary["move"]]):
                continue
            if (text(row["raw_value_text"]).startswith("+") and value < 0
                    or not _matches_scalar(row, clause["value"], "%", sign=-1 if value < 0 else 1)):
                continue
            matches.append((literal, clause))
    if len(matches) != 1:
        return None
    literal, clause = matches[0]
    return {
        "rule_version": VERSION,
        "rule": "quantity_level_with_relative_percentage",
        "fields": {"measure_type": "relative_change"},
        "source_span": literal,
        "require_verbatim_crop": True,
        "evidence": evidence,
        "quantity_label": clause["name"],
        "quantity_level": clause["level"] + clause["unit"],
        "printed_comparator": clause["ref"],
        "printed_percentage": clause["value"],
        "printed_direction": clause["move"],
        **({"quantity_value": clause["level"], "quantity_unit": clause["unit"],
            "same_metric_clause": clause[0]} if review else {}),
    }
