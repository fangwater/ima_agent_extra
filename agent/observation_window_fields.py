"""Bind a dated move to its observation window without inventing a comparison base."""

import re

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _text
from .historical_fact_fields import _matches_scalar
from .historical_printed_comparison import _BREAK, _CHANGE_KINDS, _RISK
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "observation-window-fields-v1"
REVISION = "revision-projection-v1-observation-window"
REOPENED_REVISION = "revision-projection-v2-observation-window"
DIAGNOSTIC = "comparison_frequency_not_explicit"
PROOF_KEY = "observation_window_proof"
REVIEW_REASON = "observation_window_separated_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "observation_window_claim_reprojection_required"
DERIVED_NULL_FIELDS = ()
UNPROVED = "observation_window_or_native_pdf_crop_unproved"

_DATE = r"(?:(?:19|20)\d\d年)?(?:0?[1-9]|1[0-2])月(?:[12]\d|3[01]|0?[1-9])日"
_WEEK = r"(?:(?:本|上|当)周|(?:%s)当周)" % _DATE
_INTERVAL = r"\((?:\d{8}[-至]\d{8}|\d{1,2}\.\d{1,2}[-至]\d{1,2}\.\d{1,2})\)"
_WINDOW = re.compile(rf"(?:{_WEEK}(?:{_INTERVAL})?|{_DATE}|周[一二三四五六日天]|今[日天]|昨[日天]|"
                     r"当日|隔夜|夜盘|早盘|午盘|本月|上月|当月|月内|周内|年内|年初至今|月初至今)")
_BASELINE = re.compile(
    r"同比|环比|同期|较|相比|对比|相对|比(?:本|当|前|上|昨|去)|相对于|比较|与.{0,12}(?:比|相较)|以.{0,22}(?:起点|基准|基期|为准)|前值|前收|前结|前期|上期|基期|基准|"
    r"跑赢|跑输|高于|低于|从|(?:自|由)[+−-]?[0-9].{0,40}(?:至|到|为)|"
    r"y/?o?y|m/?o?m|w/?o?w|d/?o?d|q/?o?q|compared|versus|previous|prior|lastyear|lastweek", re.I)
_NEGATION = re.compile(r"可能|预计|并非|尚未|没有|不足|未见|不超|至多|至少|假如|假定|假使|而非|约|将")
_MOVE = re.compile(
    r"(?P<verb>上涨|下跌|增加|减少|增长|下降|回落|上升|提升|回升|收涨|收跌|上行|下行|涨|跌)"
    r"(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?P<unit>个百分点|百分点|基点|美元/吨|元/吨|元/公斤|万吨|万桶|万手|吨|桶|手|张|%)"
    r"(?=$|[，、,。；;！？])")
_DOWN = {"下跌", "减少", "下降", "回落", "收跌", "下行", "跌"}
# A different entity or a second value between the owner and the move
# breaks the relation. Both the quotation and statement must carry it.
_MODIFIER = re.compile(r"(?:平均批发价|现货价格|期货价格|价格|总库存|企业库存|库存|指数|主力合约|"
                       r"整体|继续|小幅|累计|大幅)*")
_SCOPE_NOTE = re.compile(r"(?:涨跌幅?|变动|变化|收益率|数据|指标).{0,16}(?:均|统一|全部|一律|皆)"
                         r".{0,18}(?:较|相比|同比|环比|基准|为基期)|(?:基期|计算口径|比较基准)[：:]")


def plausible(row):
    period = _text(row.get("period_text"))
    status = row.get("review_status")
    fixed = row.get("comparison_kind") in {"dod", "wow", "mom", "yoy"}
    duplicated = bool(period) and _text(row.get("comparison_basis_text")) == period
    if status == "needs_code_repair":
        eligible = fixed and DIAGNOSTIC in (row.get("diagnostics") or ())
    else:
        unreviewed = status == "ready_for_review" or (
            status == "code_validated" and row.get("review_reason") == "single_pass_code_validated"
            and not row.get("diagnostics"))
        eligible = unreviewed and duplicated and (fixed or row.get("comparison_kind") == "unknown")
    return (eligible and row.get("kind") == "observed"
            and row.get("measure_type") in {"relative_change", "absolute_change", "rate_change"}
            and bool(_WINDOW.fullmatch(period)) and _text(row.get("comparison_basis_text")) in {"", period}
            and period in _text(row.get("quote")) and not _BASELINE.search(_text(row.get("metric")))
            and bool(_MOVE.search(_text(row.get("quote")).rstrip("。！？"))))


def _dated_move(row, text, period):
    owner = _text(row.get("subject"))
    if len(owner) < 2 or text.count(owner) != 1 or text.count(period) != 1:
        return None
    owner_at, time_at = text.index(owner), text.index(period)
    # In the same clause the printed window either precedes the owner or
    # immediately follows it. Do not borrow a date from a different subject.
    if time_at < owner_at:
        if time_at + len(period) != owner_at:
            return None
        start = owner_at + len(owner)
    elif owner_at + len(owner) == time_at:
        start = time_at + len(period)
    else:
        return None
    for move in _MOVE.finditer(text, start):
        if not _MODIFIER.fullmatch(text[start:move.start()]):
            return None
        unit = move["unit"]
        direction = -1 if move["verb"] in _DOWN else 1
        if (row["measure_type"] == _CHANGE_KINDS.get(unit, "absolute_change")
                and _matches_scalar(row, move["number"], unit, sign=direction)):
            return direction, unit
    return None


def decision(row, evidence, page):
    if not plausible(row) or row.get("page_number") != page.get("page_number"):
        return None
    window = _window(row, evidence, page)
    if not window:
        return None
    quote, before, after = map(_text, window)
    if _BREAK.search(quote):
        return None
    statement = _text(row.get("statement")).rstrip("。！？")
    sentence = _BREAK.split(before)[-1] + quote + _BREAK.split(after, maxsplit=1)[0]
    # A separate list of movements can use 分别 (e.g. DRAM and DXI)
    # before a self-contained dated NAND quotation in the same sentence.
    if (_BASELINE.search(sentence + " " + statement)
            or _RISK.search(sentence.replace("分别", "") + statement)
            or "分别" in quote
            or _NEGATION.search(sentence + statement)
            or any(_SCOPE_NOTE.search(_text(block.get("text"))) for block in page.get("blocks", ()))):
        return None
    period = _text(row.get("period_text"))
    printed = _dated_move(row, quote, period)
    # Statements sometimes abbreviate a parenthesized date range after 本周.
    stated_period = period if period in statement else re.sub(_INTERVAL, "", period)
    if not printed or _dated_move(row, statement, stated_period) != printed:
        return None
    # Bind the full source sentence, including any follow-on comparison clause.
    literal = _literal_span(sentence, page)
    bound = bind_quote_to_page(literal, page) if literal else None
    if not bound or not bound.get("bboxes") or not bound.get("source_kind", "").startswith("native_"):
        return None
    return {"rule_version": VERSION, "rule": "dated_observation_without_printed_comparator",
            "fields": {"comparison_kind": "unknown", "comparison_basis_text": None},
            "source_span": literal, "evidence": bound, "observation_window": row["period_text"],
            "diagnostics": row["diagnostics"]}
