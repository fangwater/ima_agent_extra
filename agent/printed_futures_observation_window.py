"""Separate an observed futures return window from a printed comparison reference."""

import re

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _supported_date, _supported_source, _text
from .historical_fact_fields import _matches_scalar, _number
from .historical_native_fact_revision import native_source_crops
from .historical_printed_comparison import _BREAK, _CLAUSE, _owner
from .luna_digest_v2_router import bind_quote_to_page
from .verbatim_fact_fields import _metadata_anchors

VERSION = "printed-futures-observation-window-v1"
REVISION = "revision-projection-v1-printed-futures-observation-window"
DIAGNOSTIC = "comparison_frequency_not_explicit"
PROOF_KEY = "printed_futures_observation_window_proof"
REVIEW_REASON = "printed_futures_observation_window_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "futures_observation_window_reprojection_required"
UNPROVED = "futures_observation_window_or_unknown_comparator_not_proved"
DERIVED_NULL_FIELDS = ()
NEEDS_REPORT_PAGES = True
REQUIRE_DIAGNOSTIC_FREE = True
REQUIRE_ORIGINAL_EXTRACTION = True

_WINDOWS = {
    "dod": ("当日", "日内", "本日", "当天", "今日", "昨日", "前一交易日", "上一交易日"),
    "wow": ("周内", "本周", "上周", "周度", "单周"),
}
_WINDOW = "|".join(window for windows in _WINDOWS.values() for window in windows)
_NUMBER = r"[+-]?\d+(?:\.\d+)?"
_MOVE = re.compile(rf"(?P<window>{_WINDOW})(?P<move>涨跌幅|涨幅|跌幅|上涨|下跌|收涨|收跌)(?:为)?(?P<amount>{_NUMBER})%")
_PRICE = re.compile(rf"(?:收盘价|结算价|收于|收报|价格|报)(?:报|为)?{_NUMBER}(?:元/吨|元/点|美元/吨|点)$")
_COMPARATOR = re.compile(r"较|同比|环比|相比|对比|对照|比前|比上|比较|参照|相对|基准|以[^。；;,，]{1,20}(?:计算|为基期|为基数|计)|从[^，,。；;]{1,20}至")
_RISK = re.compile(r"预计|预估|预测|假设|如果|若|有望|可能|(?<!合)约|逾|附近|左右|以上|以下|区间|分别|折算")
_DATE_LEAD = re.compile(r"(?:截至|截止)?(?:20\d{2}年)?\d{1,2}月\d{1,2}日(?:收盘)?")
_PRICE_METRIC = re.compile(r"涨跌幅|涨幅|跌幅|价格变化|价格变动")


def plausible(row, *, fresh=False):
    status = row.get("review_status")
    diagnostics = row.get("diagnostics")
    eligible = status == "needs_code_repair" and diagnostics == [DIAGNOSTIC]
    if fresh:
        eligible = eligible or (status == "ready_for_review" and diagnostics == [])
    return (
        eligible and row.get("kind") == "observed" and row.get("metric_category") == "price"
        and row.get("measure_type") == "relative_change" and row.get("unit") == "%"
        and row.get("series_candidate_key") is None and row.get("comparison_kind") in _WINDOWS
        and "合约" in _text(row.get("subject")) and _PRICE_METRIC.search(_text(row.get("metric"))) is not None
        and (row.get("evidence") or {}).get("source_kind", "").startswith("native_")
        and _MOVE.search(_text(row.get("quote"))) is not None
    )


def _amount(row, match):
    amount, cue = _number(match["amount"]), match["move"]
    downside = cue in {"跌幅", "下跌", "收跌"}
    upside = cue in {"涨幅", "上涨", "收涨"}
    if (upside and (amount < 0 or match["amount"].startswith("-"))
            or downside and match["amount"].startswith("+")
            or cue == "涨跌幅" and not match["amount"].startswith(("-", "+"))):
        return False
    sign = -1 if downside or amount < 0 else 1
    return _matches_scalar(row, match["amount"], "%", sign=sign)


def decision(row, page, pages, *, fresh=False):
    if not plausible(row, fresh=fresh) or row["page_number"] != page.get("page_number"):
        return None
    evidence = row["evidence"]
    window = _window(row, evidence, page)
    if not window or bind_quote_to_page(row["quote"], page) != evidence:
        return None
    quote, before, after = map(_text, window)
    if _BREAK.search(quote):
        return None
    prefix = _BREAK.split(before)[-1]
    sentence = prefix + quote + _BREAK.split(after, maxsplit=1)[0]
    if _COMPARATOR.search(sentence) or _RISK.search(sentence):
        return None
    movements = [match for match in _MOVE.finditer(sentence)
                 if len(prefix) <= match.start() and match.end() <= len(prefix) + len(quote)
                 and match["window"] in _WINDOWS[row["comparison_kind"]] and _amount(row, match)]
    if len(movements) != 1:
        return None
    observed = movements[0]
    basis = _text(row.get("comparison_basis_text"))
    if basis and basis not in (observed["window"], observed["window"] + observed["move"]):
        return None
    lead, tail = sentence[:observed.start()], sentence[observed.end():]
    if tail and not _CLAUSE.match(tail):
        return None
    subject = _text(row["subject"])
    if subject != _PRICE.sub("", _CLAUSE.split(lead.rstrip("，,"))[-1]):
        return None
    statement = _text(row.get("statement")).rstrip("。")
    stated = _MOVE.search(statement)
    if (not stated or stated["window"] != observed["window"] or not _amount(row, stated) or stated.end() != len(statement)
            or _CLAUSE.split(statement[:stated.start()])[-1] != subject or _COMPARATOR.search(statement)
            or _RISK.search(statement)):
        return None
    stated_date = statement[:stated.start()].removesuffix(subject).rstrip("，,")
    if stated_date and (not _DATE_LEAD.fullmatch(stated_date) or stated_date not in lead):
        return None
    span = sentence[:observed.end()]
    period = _text(row.get("period_text"))
    region = _text(row.get("region"))
    owning_row = {**row, "statement": row["statement"] + " " + _text(row.get("metric"))}
    if (period and period not in lead and period != observed["window"] or region and region not in lead
            or not _owner(owning_row, lead, span) or not _supported_date(row, page, pages, lead, span)
            or not _supported_source(row, page, pages, lead)):
        return None
    literal = _literal_span(span, page)
    bound = bind_quote_to_page(literal, page) if literal else None
    anchors = _metadata_anchors(row, page, pages, span)
    if anchors is None or not bound or bound["source_kind"] not in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}:
        return None
    return {
        "rule_version": VERSION, "rule": "printed_futures_return_window_with_no_explicit_comparator",
        "fields": {"comparison_kind": "unknown", "comparison_basis_text": None},
        "source_span": literal, "evidence": bound, "original_evidence": evidence, "metadata_anchors": anchors,
        "printed_observation_window": observed["window"], "printed_movement": observed["move"],
        "printed_percentage": observed["amount"] + "%",
    }


def proof(row, page, pdf_page, digest, prepared_ref=None, *, pages=None, fresh=False):
    pages = pages or {page["page_number"]: page}
    result = decision(row, page, pages, fresh=fresh)
    if not result:
        return None
    crops = native_source_crops(pdf_page.parent, result, pages)
    return {**result, "native_crops": crops} if crops else None
