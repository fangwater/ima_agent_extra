"""Recover narrowly scoped fields and classify proven non-claims on their source page."""

import re

from .luna_digest_v2_router import normalize_binding_text

VERSION = "view-claim-recovery-v1"

# These phrases do not express an investment recommendation. Match the entire
# source sentence and extracted statement before classifying either as boilerplate.
_DISCLAIMER = re.compile(
    r"(?:本报告(?:内容)?仅供参考[,，](?:并)?不构成(?:任何)?(?:投资|交易)建议"
    r"|请务必(?:阅读|参阅)(?:正文后|正文后面|报告末页|报告末尾)的(?:信息披露和法律声明|免责声明))"
)
_ORDINAL = r"(?:[(（]\d+[)）])?"
_EMPTY_STRATEGY = re.compile(_ORDINAL + r"方向性策略[:：]无")
_EMPTY_STATEMENT = re.compile(r"方向性策略(?:(?:为)?空|[:：]无)")
_RECAP = re.compile(r"(?P<subject>[\u4e00-\u9fff]{2,8})(?:日内收涨|日内收跌|日内走弱|日内走强)")
_CAPTION = re.compile(r"(?:资料来源|数据来源|信息来源)[:：](?P<source>.+)")
_MARKER = re.compile(r"^(?:注|附注|备注|资料来源|数据来源|信息来源|表注|图注|图\d+|表\d+)[:：]")
_BODY = re.compile(
    r"预计|有望|我们(?:判断|认为|看好)|若|后续|需要警惕|值得持续关注|"
    r"正套策略|买入.{1,24}卖出|对冲|改善|将.{0,20}提升"
)
_PROFIT_PREDICATE = (
    r"(?:盈利(?:能力|空间)?|利润|毛利率?)"
    r"(?:有望|或可?|可能|存在|能够|可望|仍可|将|进一步|边际|持续|明显|逐步|小幅|温和|加快){0,5}"
    r"(?:回升|修复|改善|提升|增长|扩张)"
)
_MONTH_CONTRACT = re.compile(r"(0[1-9]|1[0-2])合约")
_MAIN_CONTRACT = re.compile(r"(?P<name>[A-Za-z]{1,3}|[\u4e00-\u9fff]{2,10})主力合约")
_SENTENCE_END = "。！？；;!?"
_PRICE_OR_VALUE = re.compile(r"价|估值|盘面|期货|现货|升贴水|基差|套保|套利|指数|看多|看空|偏强|偏弱|盈亏平衡")


def _bound_span(row, evidence, page):
    if (
        not evidence
        or not evidence.get("bboxes")
        or not evidence.get("block_ids")
        or evidence.get("page_number") is None
        or evidence.get("page_number") != page.get("page_number")
        or evidence.get("source_kind") not in {
            "native_block", "native_adjacent_blocks", "native_multi_blocks", "ocr_line",
        }
    ):
        return None
    quote = normalize_binding_text(row.get("quote") or "")
    source = normalize_binding_text(evidence.get("matched_text") or "")
    if not quote:
        return None
    start = source.find(quote)
    if start < 0 or source.find(quote, start + 1) >= 0:
        return None
    return quote, source, start


def _complete_sentence(quote, source, start):
    end = start + len(quote)
    return (start == 0 or source[start - 1] in _SENTENCE_END) and (
        quote[-1] in _SENTENCE_END or end == len(source) or source[end] in _SENTENCE_END
    )


def quote_in_body_after_caption(row, evidence, page):
    """Recognize a bound prose paragraph explicitly separated from a chart credit."""
    span = _bound_span(row, evidence, page)
    if not span or evidence["source_kind"] != "native_block":
        return False
    quote, _, start = span
    if _MARKER.match(quote) or not _BODY.search(quote):
        return False
    # Keep the PDF's paragraph breaks. A blank line directly after the credit
    # closes the credit, and a quote must sit inside the prose that follows it.
    offset = 0
    after_credit = False
    in_body = False
    lines = (evidence.get("matched_text") or "").splitlines()
    end = start + len(quote)
    for i, line in enumerate(lines):
        text = normalize_binding_text(line)
        next_offset = offset + len(text)
        if _MARKER.match(text):
            if offset < end and next_offset > start:
                return False
            caption = _CAPTION.fullmatch(text)
            after_credit = (
                caption is not None
                and not re.search(r"[。！？]|(?:预计|建议|可能|推荐)", caption["source"])
                and i + 1 < len(lines)
                and not lines[i + 1].strip()
            )
            in_body = False
        elif text and after_credit:
            in_body = bool(re.search(r"[\u4e00-\u9fff]{4,}", text))
            after_credit = False
        if offset <= start < next_offset and not in_body:
            return False
        if next_offset >= end:
            return in_body
        offset = next_offset
    return False


def caption_claim_supported(row, evidence, page):
    """Verify a narrowly specified author monitoring or supply claim in report prose."""
    if not quote_in_body_after_caption(row, evidence, page):
        return False
    quote, source, start = _bound_span(row, evidence, page)
    target = row.get("target_product") or ""
    attribution = normalize_binding_text(row.get("attribution_name") or "")
    if (
        len(target) < 1
        or len(attribution) < 4
        or row.get("attribution_kind") != "author"
        or row.get("strategy_action") != "none"
        or row.get("price_implication") != "unknown"
        or row.get("price_direction") not in {None, "unknown"}
        or row.get("price_level") not in {None, "unknown"}
        or any(row.get(field) for field in (
            "contract", "horizon_start", "horizon_end",
            "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg",
        ))
    ):
        return False
    lines = evidence["matched_text"].splitlines()
    offset = 0
    caption = None
    caption_index = 0
    caption_end = 0
    for i, line in enumerate(lines):
        text = normalize_binding_text(line)
        if offset + len(text) > start:
            break
        offset += len(text)
        if match := _CAPTION.fullmatch(text):
            caption = match
            caption_index = i
            caption_end = offset
    if not caption or attribution not in re.split(r"[,，、]", caption["source"]):
        return False
    statement = normalize_binding_text(row.get("statement") or "").rstrip("。")
    left = max(source.rfind(mark, 0, start) for mark in "。！？!?") + 1
    preceding = source[left:start]
    if (
        row.get("topic_slot") == "supply"
        and row.get("assertion_role") == "forecast_or_view"
        and row.get("stance_type") == "fundamental_driver"
        and row.get("direction") == "up"
        and row.get("metric_direction") == "loose_or_build"
    ):
        return _conditional_supply_recovery(
            row, target, "\n".join(lines[caption_index:]), preceding, quote, statement,
        )
    if (
        row.get("topic_slot") != "risk"
        or row.get("stance_type") != "risk_watch"
        or row.get("assertion_role") != "monitoring"
        or row.get("direction") != "unknown"
        or row.get("metric_direction") != "unknown"
        or row.get("horizon_bucket") != "unspecified"
        or row.get("condition_text")
        or row.get("horizon_text")
    ):
        return False
    # Preserve the entire monitoring object, allowing omission of the
    # explicitly delimited factual apposition "作为…收入来源".
    monitor = re.fullmatch(
        re.escape(target) + r"产业(?:作为(?:重要|主要)收入来源[,，])?"
        r"(?P<object>后续(?:[\u4e00-\u9fff]{2,12}))值得持续关注。?", quote,
    )
    if not monitor:
        return False
    # The signature on the chart credit only identifies a contributor.
    # Require the surrounding prose to carry an explicit author voice.
    return (
        re.search(r"我们(?:认为|判断)", source[max(caption_end, left - 120):left]) is not None
        and (
            not preceding
            or (
                preceding.endswith(("；", ";"))
                and not re.search(r"若|如果|假设|假如|一旦|预计|称[:：]|表示[:：]", preceding)
            )
        )
        and statement == target + "产业" + monitor["object"] + "值得持续关注"
    )


def _conditional_supply_recovery(row, target, source, preceding, quote, statement):
    if not re.fullmatch(re.escape(target) + r"供应有望(?:边际|逐步)恢复。", quote):
        return False
    context = re.fullmatch(
        r"展望(?P<time>20\d{2}年)[,，](?P<condition>若[^,，。；]{2,50})[,，]", preceding,
    )
    if not context:
        return False
    condition = context["condition"]
    period = context["time"]
    # The prose opens the same named product and outlook period before
    # any supporting references. Keep the exact condition in its own field.
    opening = (
        r"^[ \t]*(?:资料来源|数据来源|信息来源)[:：][^\n]+\n[ \t]*\n[ \t]*"
        + re.escape(target) + r"方面[,，][ \t]*预计"
        + re.escape(period[:-1]) + r"[ \t]*年"
    )
    return (
        normalize_binding_text(row.get("horizon_text") or "") == period
        and normalize_binding_text(row.get("condition_text") or "") == condition
        and re.search(opening, source) is not None
        and statement in {
            candidate + following + quote.rstrip("。")
            for candidate in (condition, condition.replace("、前期", "、"))
            for following in ("，", ",")
        }
    )


def _contract_fields(row, quote, statement, page):
    from .luna_digest_v2_contract import _resolve_single_symbol

    contract = normalize_binding_text(row.get("contract") or "")
    symbol = _resolve_single_symbol(row.get("target_product"))
    if not symbol or _resolve_single_symbol(row.get("subject")) != symbol:
        return {}
    if match := _MONTH_CONTRACT.fullmatch(contract):
        months = re.compile(r"(?<!\d)(?:0[1-9]|1[0-2])合约")
        body = "\n".join(block.get("text") or "" for block in page.get("blocks", []))
        headings = re.findall(r"(?im)^[ \t]*([a-z]{1,3})期货表现[ \t]*$", body)
        code = r"(?i)(?<![a-z0-9])" + re.escape(symbol) + r"\d{2}" + match[1] + r"(?![a-z0-9])"
        if (
            months.findall(quote) == months.findall(statement) == [contract]
            and [heading.lower() for heading in headings] == [symbol]
            and len(set(re.findall(code, body.upper()))) == 1
        ):
            return {"contract": symbol + match[1]}
    if (
        (match := _MAIN_CONTRACT.fullmatch(contract))
        and _resolve_single_symbol(match["name"]) == symbol
        and contract in quote and contract in statement
        and not re.search(r"[A-Za-z]{1,3}\d{2,4}|\d{2,4}合约", quote + statement)
    ):
        # 主力合约 is a moving reference. Preserve it verbatim in the view.
        return {"contract": None}
    return {}


def recover(row, evidence, page, diagnostics):
    """Return a field patch or a reason for excluding a proven non-claim."""
    span = _bound_span(row, evidence, page)
    if not span:
        return {}, ""
    quote, source, start = span
    statement = normalize_binding_text(row.get("statement") or "").rstrip("。")
    claim = quote.rstrip("。")
    diagnostics = set(diagnostics)

    if (
        "trading_strategy_missing_action" in diagnostics
        and _EMPTY_STRATEGY.fullmatch(source.rstrip("。"))
        and re.fullmatch(_ORDINAL, source[:start])
        and _EMPTY_STRATEGY.fullmatch(claim) and _EMPTY_STATEMENT.fullmatch(statement)
    ):
        return {}, "bound_empty_directional_strategy"
    if _complete_sentence(quote, source, start):
        if _DISCLAIMER.fullmatch(claim) and statement == claim:
            return {}, "bound_disclaimer_only"
        if (
            "historical_price_recap_not_view" in diagnostics
            and (match := _RECAP.fullmatch(claim))
            and statement == claim
            and row.get("subject") in {match["subject"], match["subject"] + "价格"}
        ):
            return {}, "bound_historical_price_recap_only"

    if diagnostics == {"invalid_contract_format"}:
        return _contract_fields(row, quote, statement, page), ""
    if (
        diagnostics == {"profit_outlook_not_target_price"}
        and row.get("topic_slot") == "cost_profit"
        and row.get("stance_type") == "fundamental_driver"
        and row.get("attribution_kind") == "author"
        and row.get("strategy_action") == "none"
        and row.get("price_implication") == "bullish"
        and row.get("price_direction") in {None, "unknown"}
        and row.get("metric_direction") in {"up", "unknown"}
        and row.get("price_level") in {None, "unknown"}
        and not _PRICE_OR_VALUE.search(quote + statement)
        and all(re.search(_PROFIT_PREDICATE, text) for text in (quote, statement))
    ):
        return {"price_implication": "unknown"}, ""
    return {}, ""
