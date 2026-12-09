"""Source-bound historical view proposals for the ordinary page projector."""

import re

from .cached_view_evidence import bind_unique_cached_view_quote
from .historical_view_recovery import (
    DIAGNOSTIC, _METRICS, propose_metric_recovery, propose_quote_recovery,
)
from .luna_digest_v2_contract import non_price_direction_repair
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page, detect_page_products, normalize_binding_text
from .verbatim_view_fields import recover as verbatim_fields
from .view_claim_recovery import recover as review_fields

VERSION = "historical-view-fields-v1"
_CONTEXT = "。！？!?"
_GEOMETRY = ("page_number", "block_ids", "bboxes")
_FORWARD = r"(?:预计|预期|后续|未来|有望|仍将|将继续|将|持续|延续)"
_QUALIFIER = re.compile(r"若|如果|一旦|但|不过|除非|取决于|未必|并非|不再|可能|据|援引|报道称|表示|认为|[“”「」]")
_PRICE = re.compile(r"价|支撑|承压|压制|估值|盘面|行情|利多|利空|看多|看空|合约|期货|现货")
_PRICE_EFFECT = re.compile(r"(?P<lead>.+)[，,](?:对|对(?:于)?)(?P<product>[^，,。；;]{1,16})(?P<signal>构成利多|构成利空|形成利多|形成利空)")
_EMPTY = re.compile(r"(?:[(（]?\d+[)）.、])?(?P<label>跨期|跨品种|方向性策略|单边策略|套利策略)[:：](?:暂无|无)")
_RECAP = re.compile(
    r"(?:上周|昨日|昨夜)(?P<name>[\u4e00-\u9fff]{2,16})(?:市场|盘面|期货)?"
    r"(?:收涨|收跌|走弱|走强|小幅回落|小幅反弹)"
)
_DIRECTIONS = {"bullish": "up", "bearish": "down", "neutral": "flat", "range": "range"}


def _text(value):
    return normalize_binding_text(value or "")


def _proof(row, page, evidence=None):
    quote = row.get("quote") or ""
    proof = bind_quote_to_page(quote, page)
    if not proof or not proof.get("bboxes") or proof.get("bound_quote"):
        return None
    unique = bind_unique_cached_view_quote(quote, page, minimum_length=4)
    if not unique or any(proof.get(key) != unique.get(key) for key in _GEOMETRY):
        return None
    if evidence and any(evidence.get(key) != proof.get(key) for key in _GEOMETRY):
        return None
    return proof


def _whole_clause(row, evidence):
    quote = _text(row.get("quote")).rstrip("。")
    source = _text(evidence.get("matched_text"))
    if not quote or source.count(quote) != 1:
        return None
    lead, _, tail = source.partition(quote)
    if lead and lead[-1] not in _CONTEXT or tail and tail[0] not in _CONTEXT:
        return None
    return quote


def _author_forecast(row):
    return (
        row.get("attribution_kind") == "author"
        and row.get("assertion_role") == "forecast_or_view"
        and row.get("stance_type") == "fundamental_driver"
        and row.get("strategy_action") in {None, "none"}
        and not any(row.get(k) for k in (
            "condition_text", "contract", "horizon_start", "horizon_end",
            "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg",
        ))
        and row.get("price_level") in {None, "unknown"}
    )


def _period_bound(row, quote, statement):
    period = _text(row.get("horizon_text"))
    if not period:
        return row.get("horizon_bucket") in {None, "unspecified"}
    horizons = {
        "短期": "short_term", "短期内": "short_term", "中期": "medium_term",
        "长期": "long_term", "本周": "short_term", "下周": "short_term",
    }
    return period in quote and period in statement and horizons.get(period) == row.get("horizon_bucket")


def _literal_driver(row, evidence):
    quote = _whole_clause(row, evidence)
    statement = _text(row.get("statement")).rstrip("。")
    if (
        not quote or quote != statement or not _author_forecast(row) or _QUALIFIER.search(quote)
        or not _period_bound(row, quote, statement)
    ):
        return {}
    topic = row.get("topic_slot")
    target = row.get("target_product") or ""
    canonical = PRODUCT_SYNONYMS.get(target, target)
    if topic not in _METRICS or canonical not in PRODUCT_CATALOG:
        return {}
    if set(detect_page_products({"text": quote})) != {canonical}:
        return {}
    labels = {canonical, *(k for k, v in PRODUCT_SYNONYMS.items() if v == canonical)}
    names = "|".join(re.escape(k) for k in sorted(labels, key=lambda key: (-len(key), key)))
    explicit_effect = _PRICE_EFFECT.fullmatch(quote)
    if explicit_effect:
        metric_clause = explicit_effect["lead"]
        mention = explicit_effect["product"]
        implication = "bullish" if explicit_effect["signal"].endswith("利多") else "bearish"
        if mention not in labels or row.get("price_implication") != implication:
            return {}
    elif not _PRICE.search(quote):
        metric_clause, implication = quote, "unknown"
    else:
        return {}
    modifiers = r"(?:短期|中期|长期|本周|下周|仍将|将|继续|持续|小幅|仍|进一步|有望|预计|预期){0,5}"
    answers = {
        (metric, direction)
        for metric, direction, subject, predicate, context in _METRICS[topic]
        if not context and re.fullmatch(
            rf"{modifiers}(?:国内|全球|海外)?(?:{names})(?:{subject}){modifiers}(?:{predicate})",
            metric_clause,
        )
    }
    if not re.search(_FORWARD, metric_clause) or len(answers) != 1:
        return {}
    _, direction = next(iter(answers))
    if row.get("metric_direction") != direction:
        return {}
    if implication != "unknown" and _DIRECTIONS.get(implication) != row.get("price_direction"):
        return {}
    return {"price_direction": None, "price_implication": implication}



def _literal_price_topic(row, evidence):
    """Reclassify a direct price forecast when the original topic is the wrong metric."""
    if not _author_forecast(row) or row.get("topic_slot") not in _METRICS:
        return {}
    quote = _text(row.get("quote")).rstrip("。")
    if not quote or quote != _text(row.get("statement")).rstrip("。") or not _period_bound(row, quote, quote):
        return {}
    target = row.get("target_product") or ""
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,12}", target) or row.get("subject") not in {target, target + "价格"}:
        return {}
    sides = {
        "偏强": ("up", "bullish"), "上涨": ("up", "bullish"), "走强": ("up", "bullish"),
        "偏弱": ("down", "bearish"), "下跌": ("down", "bearish"), "走弱": ("down", "bearish"),
        "震荡": ("range", "range"),
    }
    period = _text(row.get("horizon_text"))
    direct = (
        r"预计" + (re.escape(period) if period else "") + re.escape(target)
        + r"(?:现货|期货)?价格(?:整体|仍|维持|将|继续){0,3}"
        + r"(?P<direction>" + "|".join(sides) + ")"
    )
    statement = re.fullmatch(direct, quote)
    if not statement:
        return {}
    source = _text(evidence.get("matched_text"))
    if source.count(quote) != 1:
        return {}
    before, _, after = source.partition(quote)
    if after and after[0] not in _CONTEXT:
        return {}
    prelude = re.split(r"[。！？!?]", before)[-1]
    if prelude and (
        not prelude.endswith(("，", ","))
        or re.search(r"若|如果|除非|但|然而|援引|据|(?:预计|预测|判断|称|显示|表示|认为)|短期|中期|长期|月|年", prelude)
        or not re.fullmatch(r"[^，,；;]{3,55}[，,]", prelude)
        or not re.search(r"叠加|带动|驱动|影响|支撑", prelude)
    ):
        return {}
    direction, implication = sides[statement["direction"]]
    if row.get("price_direction") != direction or row.get("price_implication") != implication:
        return {}
    return {
        "topic_slot": "price", "stance_type": "price_outlook", "direction": direction,
        "metric_direction": direction, "price_direction": direction, "price_implication": implication,
    }

def _standalone_exclusion(row, evidence):
    quote = _text(row.get("quote")).rstrip("。")
    statement = _text(row.get("statement")).rstrip("。")
    diagnostics = set(row.get("diagnostics") or ())
    empty = _EMPTY.fullmatch(quote)
    if empty and "trading_strategy_missing_action" in diagnostics:
        label = empty["label"]
        if re.fullmatch(
            rf"(?:暂无{label}(?:策略)?|{label}(?:策略)?[:：]?(?:暂无|无|为空))", statement,
        ) and _EMPTY.fullmatch(_text(evidence.get("matched_text")).rstrip("。")):
            return "bound_explicit_empty_strategy"
    if "historical_price_recap_not_view" in diagnostics and quote == statement and _whole_clause(row, evidence):
        if (past := _RECAP.fullmatch(quote)) and past["name"] in {
            row.get("subject"), row.get("target_product"),
        }:
            return "bound_standalone_past_market_recap"
    return ""


def decision(row, evidence, page, pages):
    """Suggest fields or a source-proven non-claim, leaving final admission to the caller.

    The caller must pin the source PDF and route, reproject patches under the
    current guards, check that no unrelated field or binding changed, and keep
    exclusions and original diagnostics in the audit.
    """
    if (
        row.get("review_status") != "needs_code_repair" or not row.get("diagnostics")
        or row.get("page_number") != page.get("page_number")
        or (pages is not None and pages.get(page["page_number"]) != page)
    ):
        return None
    diagnostics = set(row["diagnostics"])
    quote_fix = {}
    if "quote_not_found_on_page" in diagnostics:
        alternate = propose_quote_recovery(row, page)
        if alternate:
            quote_fix = {"quote": alternate["quote"]}
        elif evidence:
            return None
    current = {**row, **quote_fix}
    proof = _proof(current, page, None if "quote_not_found_on_page" in diagnostics else evidence)
    if not proof:
        return None
    original_diagnostics = diagnostics
    diagnostics = diagnostics - {"quote_not_found_on_page"}
    if not quote_fix and "quote_not_found_on_page" not in original_diagnostics:
        reason = _standalone_exclusion(current, proof)
        if reason:
            return {"exclusion": reason, "evidence": proof, "rule": reason, "rule_version": VERSION}
        changes, reason = review_fields(current, proof, page, diagnostics)
        if reason:
            return {"exclusion": reason, "evidence": proof, "rule": reason, "rule_version": VERSION}
        if changes:
            return {"fields": changes, "evidence": proof, "rule": "scoped_bound_view_fields", "rule_version": VERSION}
        if changes := verbatim_fields(current, proof, page, pages):
            return {"fields": changes, "evidence": proof, "rule": "verbatim_historical_view_fields", "rule_version": VERSION}
    if diagnostics not in (set(), {DIAGNOSTIC}) or not _author_forecast(current):
        return None
    if diagnostics == set() and "quote_not_found_on_page" not in original_diagnostics:
        return None
    literal = _literal_driver(current, proof)
    price_only = _literal_price_topic(current, proof) if not literal else {}
    if literal or price_only:
        fields = {**quote_fix, **(literal or price_only)}
        rule = "explicit_price_topic" if price_only else "named_physical_driver"
        if "quote_not_found_on_page" in original_diagnostics:
            rule += "_with_quote_rebind"
    elif diagnostics == {DIAGNOSTIC} and not quote_fix and current.get("target_product") in PRODUCT_CATALOG:
        quote = _whole_clause(current, proof)
        statement = _text(current.get("statement"))
        if not quote or not _period_bound(current, quote, statement):
            return None
        products = current.get("products") or ()
        metric = propose_metric_recovery(current, page, products) or {}
        repair = non_price_direction_repair(current, proof)
        fields = metric or ({"price_direction": repair["to"]} if repair else {})
        rule = "bound_physical_metric" if metric else "redundant_non_price_direction"
    else:
        return None
    fields = {key: value for key, value in fields.items() if row.get(key) != value}
    if not fields and "quote_not_found_on_page" not in original_diagnostics:
        return None
    return {"fields": fields, "evidence": proof, "rule": rule, "rule_version": VERSION}
