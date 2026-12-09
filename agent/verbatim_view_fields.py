"""Check field-local decisions against narrowly scoped, complete source clauses."""

import re

from .luna_digest_v2_router import normalize_binding_text

VERSION = "verbatim-view-fields-v1"
_HORIZONS = {"短期": "short_term", "中期": "medium_term", "长期": "long_term"}
_BOUNDARIES = "。！？；;!?"
_SOURCE_KINDS = {
    "native_block", "native_adjacent_blocks", "native_multi_blocks",
    "ocr_line", "ocr_adjacent_lines", "ocr_multi_lines",
}
_PROFIT_UP = r"(?:仍)?有望(?:迎来|进一步|持续|小幅|温和)?(?:修复|改善|回升)"
_ENTERPRISES = {"钢材": ("钢铁企业", "钢企"), "炼化": ("炼化行业", "炼化企业")}
_MODAL_PRICE = {"上涨": ("up", "bullish"), "下跌": ("down", "bearish"), "震荡": ("range", "range")}
_CAUSE = r"(?:行业|产业|国内)?(?:供需结构|供给结构|需求结构|产能结构)(?:持续|逐步)?(?:优化|改善)(?:趋势)?"
_EXTERNAL = r"(?:地缘冲突|地缘风险|地缘局势|外部冲突)(?:缓和|降温)"
_INPUT_PRICE = r"(?:原油价格|原油价|油价|海运运价|运价|运费|运输成本)"
_PRICE_EASE = r"(?:回落企稳|回落|走低|企稳)"


def _text(value):
    return normalize_binding_text(value or "").replace("，", ",")


def _bound_clause(row, evidence, page, pages):
    if (
        not evidence or not evidence.get("bboxes") or not evidence.get("block_ids")
        or evidence.get("source_kind") not in _SOURCE_KINDS
        or row.get("page_number") != page.get("page_number")
        or evidence.get("page_number") != page.get("page_number")
        or (pages is not None and pages.get(page["page_number"]) != page)
    ):
        return None
    quote = _text(row.get("quote")).rstrip("。")
    source = _text(evidence.get("matched_text"))
    if not quote or "…" in quote or "..." in quote:
        return None
    anchor = source.find(quote)
    if anchor < 0 or source.find(quote, anchor + 1) >= 0:
        return None
    if anchor and source[anchor - 1] not in _BOUNDARIES:
        return None
    suffix = source[anchor + len(quote):]
    if suffix and suffix[0] not in _BOUNDARIES and not suffix.startswith(",重视"):
        return None
    return quote, _text(row.get("statement")).rstrip("。")


def _period(row, period):
    if period is None:
        return not row.get("horizon_text") and row.get("horizon_bucket") == "unspecified"
    return _text(row.get("horizon_text")) == period and row.get("horizon_bucket") == _HORIZONS[period]


def _profit_fields(row, quote, statement):
    if (
        row.get("topic_slot") != "cost_profit" or row.get("stance_type") != "fundamental_driver"
        or row.get("price_implication") != "bullish" or row.get("price_direction") not in {None, "unknown"}
        or row.get("price_level") not in {None, "unknown"} or row.get("direction") != "up"
        or row.get("metric_direction") not in {"up", "unknown"}
    ):
        return {}
    target = row.get("target_product")
    subjects = _ENTERPRISES.get(target)
    if not subjects:
        return {}
    names = "|".join(map(re.escape, subjects))
    profit = rf"(?P<body>(?:{names})(?:盈利|利润){_PROFIT_UP})"
    if row.get("subject") not in {name + metric for name in subjects for metric in ("盈利", "利润")}:
        return {}

    cycle = r"(?P<period>短期|中期|长期)"
    source_match = re.fullmatch(
        cycle + rf"随着(?P<cause>{_CAUSE}),{profit}", quote,
    )
    rendered = re.fullmatch(
        cycle + rf"(?P<cause>{_CAUSE})下,{profit}", statement,
    )
    if (
        source_match and rendered and source_match.groupdict() == rendered.groupdict()
        and _period(row, source_match["period"]) and not row.get("condition_text")
    ):
        return {"price_implication": "unknown"}

    # Cost conditions may name another market's price. Restrict this form
    # to explicit input costs and preserve both prerequisites from the source.
    condition_expr = (
        rf"(?P<condition>(?P<first>(?:若|如果)(?:后续)?(?P<event>{_EXTERNAL}))"
        rf"[,、](?P<left>{_INPUT_PRICE})(?:、|和|及)(?P<right>{_INPUT_PRICE})(?P<changes>{_PRICE_EASE})),"
    )
    source_match = re.fullmatch(condition_expr + profit, quote)
    rendered = re.fullmatch(condition_expr + profit, statement)
    if (
        target != "炼化" or not source_match or not rendered or not _period(row, None)
        or any(source_match[field] != rendered[field] for field in ("event", "left", "right", "changes"))
        or source_match["body"].replace("迎来", "") != rendered["body"].replace("迎来", "")
    ):
        return {}
    condition = _text(row.get("condition_text"))
    complete = source_match["condition"]
    if condition not in {complete, source_match["first"]}:
        return {}
    patch = {"price_implication": "unknown"}
    if condition != complete:
        patch["condition_text"] = complete.replace(",", "，")
    return patch


def _explicit_price_fields(row, quote, statement):
    if (
        row.get("topic_slot") != "price" or row.get("stance_type") != "price_outlook"
        or row.get("condition_text") or row.get("price_level") not in {None, "unknown"} or quote != statement
    ):
        return {}
    target = row.get("target_product") or ""
    if not target or row.get("subject") not in {target, target + "价格"}:
        return {}
    match = re.fullmatch(
        r"预计(?P<period>短期|中期|长期)" + re.escape(target)
        + r"(?:期货|现货)?价格(?:将|会)?(?P<rating>上涨|下跌|震荡)", quote,
    )
    if not match or not _period(row, match["period"]):
        return {}
    direction, implication = _MODAL_PRICE[match["rating"]]
    if row.get("price_direction") != direction or any(
        row.get(field) not in {direction, "unknown"} for field in ("direction", "metric_direction")
    ):
        return {}
    return {"price_implication": implication} if row.get("price_implication") != implication else {}


def recover(row, evidence, page, pages):
    """Repair a price field when the exact economic target, role and period bind."""
    if (
        row.get("attribution_kind") != "author" or row.get("assertion_role") != "forecast_or_view"
        or row.get("strategy_action") != "none"
        or any(row.get(k) for k in ("contract", "horizon_start", "horizon_end", "entry_zone",
                                   "stop_loss", "target_zone", "long_leg", "short_leg"))
    ):
        return {}
    diagnostic = tuple(row.get("diagnostics") or ())
    if diagnostic not in {
        ("profit_outlook_not_target_price",), ("price_implication_contradicts_price_direction",),
    }:
        return {}
    bound = _bound_clause(row, evidence, page, pages)
    if not bound:
        return {}
    if diagnostic == ("profit_outlook_not_target_price",):
        return _profit_fields(row, *bound)
    return _explicit_price_fields(row, *bound)
