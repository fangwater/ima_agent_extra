"""Explicit monthly continuous-contract probability in source-bound author text."""
from __future__ import annotations

from datetime import date
import re

from .author_wording_v2 import bound_author_source

VERSION = "explicit-author-monthly-conviction-v5"
_OUTLOOKS = (
    "偏强宽幅震荡", "偏弱宽幅震荡", "宽幅震荡偏强", "宽幅震荡偏弱",
    "震荡偏强", "震荡偏弱", "偏强震荡", "偏弱震荡", "宽幅震荡",
    "区间震荡", "震荡整理", "低位震荡", "高位震荡",
)
_OUTLOOK = "|".join(_OUTLOOKS)
_QUOTE = re.compile(
    rf"预期，(?P<year>20\d{{2}})年(?P<month>\d{{1,2}})月，"
    rf"(?P<product>[\u4e00-\u9fff]{{1,10}})期货主力连续合约大概率将"
    rf"(?P<outlook>{_OUTLOOK})"
)
_SUMMARY = re.compile(
    rf"(?:预计|预期)?，?(?:(?P<year_a>20\d{{2}})年(?P<month_a>\d{{1,2}})月，?)?"
    rf"(?P<product>[\u4e00-\u9fff]{{1,10}}?)(?:(?:期货)?主力连续合约|期货)"
    rf"(?:预计|预期)?(?:(?P<year_b>20\d{{2}})年(?P<month_b>\d{{1,2}})月，?)?"
    rf"大概率(?:将)?(?P<outlook>{_OUTLOOK})"
)
_CONTRACT = re.compile(r"[A-Z]{1,3}\d{3,4}")
_UNSAFE = re.compile(r"若|如果|一旦|除非|此前|曾经|上周|旧刊|历史|回顾|据.{0,15}(?:称|认为|预计)|[“”「」]")
_POST_OUTLOOK_DISQUALIFIER = re.compile(
    r"偏强|偏弱|震荡|上涨|下跌|回落|反弹|可能性不大|概率不高|概率较低|未必|不确定|或许"
)


def _as_date(value: object) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def explicit_author_monthly_conviction_v5(view: dict) -> str | None:
    """Promote only a same-product, same-month, same-outlook probability call."""
    if (view.get("conviction") != "moderate"
            or view.get("stance_type") != "price_outlook"
            or view.get("topic_slot") != "price"
            or view.get("condition_text")
            or view.get("contract")
            or any(view.get(k) for k in ("long_leg", "short_leg"))):
        return None
    bound = bound_author_source(view)
    if not bound:
        return None
    quote, statement, preceding = bound
    if (_UNSAFE.search(quote + statement + preceding[-80:])
            or "今日" in quote + statement
            or _CONTRACT.search(quote + statement)
            or quote.count("大概率") != 1
            or statement.count("大概率") != 1):
        return None
    call = _QUOTE.match(quote)
    summary = _SUMMARY.match(statement)
    if not call or not summary:
        return None
    target = view.get("target_product") or ""
    from .luna_digest_v2_labels import PRODUCT_CATALOG
    symbol = PRODUCT_CATALOG.get(target, {}).get("symbol")
    if (not symbol or not re.fullmatch(r"[A-Z]+", symbol)
            or target != call["product"] or target != summary["product"]
            or call["outlook"] != summary["outlook"]):
        return None
    # The summary must actually state the same numbered year and month.
    year = summary["year_a"] or summary["year_b"]
    month = summary["month_a"] or summary["month_b"]
    if (not year or not month or (summary["year_a"] and summary["year_b"])
            or not 1 <= int(call["month"]) <= 12 or not 1 <= int(month) <= 12
            or int(year) != int(call["year"]) or int(month) != int(call["month"])):
        return None
    if (re.search(r"(?:期货|合约|大概率)", quote[call.end():])
            or re.search(r"(?:期货|合约|大概率)", statement[summary.end():])
            or _POST_OUTLOOK_DISQUALIFIER.search(quote[call.end():])
            or _POST_OUTLOOK_DISQUALIFIER.search(statement[summary.end():])):
        return None
    issue = _as_date(view.get("source_report_date"))
    catalog = _as_date(view.get("report_date"))
    if (view.get("source_date_kind") != "first_page_issue_date"
            or issue is None or (catalog is not None and catalog != issue)):
        return None
    forecast_month = int(call["year"]) * 12 + int(call["month"])
    issue_month = issue.year * 12 + issue.month
    if forecast_month - issue_month not in {0, 1}:
        return None
    return "strong"
