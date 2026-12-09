"""Source-bound probability wording for one commodity and one exact contract.

Only the outlook qualifier is promoted. Prices, levels, dates, and directions are
left as extracted. A date in the source sentence must agree with the report date.
"""
from __future__ import annotations

from datetime import date
import re

from .author_wording_v2 import bound_author_source

VERSION = "explicit-author-conviction-v4"
_CONTRACT = re.compile(r"[A-Z]{1,3}\d{3,4}")
_OUTLOOKS = (
    "偏强宽幅震荡", "偏弱宽幅震荡", "宽幅震荡偏强", "宽幅震荡偏弱",
    "震荡偏强", "震荡偏弱", "偏强震荡", "偏弱震荡", "宽幅震荡",
    "区间震荡", "震荡整理", "低位震荡", "高位震荡",
)
_OUTLOOK = "|".join(_OUTLOOKS)
_QUOTE_CALL = re.compile(
    rf"(?P<name>[\u4e00-\u9fff]{{1,10}})期货主力合约(?P<contract>[A-Z]{{1,3}}\d{{3,4}})"
    rf"大概率将(?P<outlook>{_OUTLOOK})"
)
_SUMMARY_CALL = re.compile(rf"大概率(?:将)?(?P<outlook>{_OUTLOOK})")
_DATE = re.compile(r"(?:(?P<year>20\d{2})年)?(?P<month>\d{1,2})月(?:(?P<day>\d{1,2})日)?")
_ALIASES = {"热轧卷板": {"热卷"}, "聚氯乙烯": {"PVC"}, "乙二醇": {"MEG"}}
_UNSAFE = re.compile(r"若|如果|一旦|除非|此前|曾经|上周|旧刊|历史|回顾|据.{0,15}(?:称|认为|预计)|[“”「」]")


def _compact(value: object) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _as_date(value: object) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _source_date(view: dict) -> date | None:
    """Require a geometric first-page issue date from the original PDF."""
    tagged = _as_date(view.get("source_report_date"))
    catalog = _as_date(view.get("report_date"))
    if (tagged and view.get("source_date_kind") == "first_page_issue_date"
            and (catalog is None or catalog == tagged)):
        return tagged
    return None


def _date_agrees(fragment: str, source_date: date | None) -> bool:
    dates = list(_DATE.finditer(fragment))
    if not dates:
        return True
    if source_date is None or len(dates) != 1:
        return False
    m = dates[0]
    if m["year"] and int(m["year"]) != source_date.year:
        return False
    if int(m["month"]) != source_date.month:
        return False
    return not m["day"] or int(m["day"]) == source_date.day


def explicit_author_conviction_v4(view: dict) -> str | None:
    """Return strong only for a uniquely bound, exact-contract probability call."""
    if (view.get("conviction") != "moderate"
            or view.get("stance_type") != "price_outlook"
            or view.get("topic_slot") != "price"
            or view.get("condition_text")):
        return None
    bound = bound_author_source(view)
    if not bound:
        return None
    quote, statement, preceding = bound
    if _UNSAFE.search(quote + statement + preceding[-80:]):
        return None
    from .luna_digest_v2_labels import PRODUCT_CATALOG
    target = view.get("target_product") or ""
    symbol = PRODUCT_CATALOG.get(target, {}).get("symbol")
    contract = view.get("contract") or ""
    if (not symbol or not re.fullmatch(r"[A-Z]+", symbol)
            or not _CONTRACT.fullmatch(contract)
            or not contract.startswith(symbol)
            or set(_CONTRACT.findall(quote)) != {contract}
            or set(_CONTRACT.findall(statement)) != {contract}):
        return None
    calls = list(_QUOTE_CALL.finditer(quote))
    if len(calls) != 1:
        return None
    call = calls[0]
    if (call["contract"] != contract
            or call["name"] not in {target, *_ALIASES.get(target, set())}
            or quote.count("大概率") != 1
            or statement.count("大概率") != 1):
        return None
    # Other instruments or a second forecast after the bound sentence are ambiguous.
    if re.search(r"(?:期货|合约|大概率)", quote[call.end():]):
        return None
    source_date = _source_date(view)
    if source_date is None:
        return None
    if not _date_agrees(quote[:call.start()], source_date):
        return None
    # "今日" alone has no dated source-page anchor in the ordinary view row.
    # A future page-date binding may admit it; this version keeps it pending.
    if "今日" in statement and (source_date is None or
            _as_date(view.get("verified_current_page_date")) != source_date):
        return None
    if not _date_agrees(statement, source_date):
        return None
    summary = _SUMMARY_CALL.search(statement)
    if not summary or summary["outlook"] != call["outlook"]:
        return None
    lead = statement[:summary.start()]
    if contract not in lead[:32]:
        return None
    if not (lead.startswith(contract) or any(
            lead.startswith(name + "期货") for name in {target, *_ALIASES.get(target, set())})):
        return None
    return "strong"
