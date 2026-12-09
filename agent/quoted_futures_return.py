"""Distinguish printed futures percentage returns from percentage-point differences."""

from decimal import Decimal
import re

from .bound_interval_claim import _window
from .historical_percentage_change import decimal, text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS

VERSION = "quoted-futures-return-v1"
REVISION = "revision-projection-v1-quoted-futures-return"
DIAGNOSTIC = "rate_change_requires_percentage_points_or_bp"
PROOF_KEY = "quoted_futures_return_proof"
REVIEW_REASON = "printed_futures_percentage_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_futures_percentage_reprojection_required"
DERIVED_NULL_FIELDS = ()
UNPROVED = "futures_contract_percentage_not_bound_on_original_page"

_SYMBOLS = {product["symbol"]: name for name, product in PRODUCT_CATALOG.items() if product.get("symbol")}
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_WHEN = r"日盘|夜盘|尾盘|盘中|隔夜|日内|周度|单日|午盘|收盘|早盘|今日|昨日|当日|本周"
_REFERENCE = {
    "较上一工作日": "explicit_reference",
    "较上一交易日": "dod",
    "较前一交易日": "dod",
    "较前一日": "dod",
    "较上周": "wow",
}
_DIRECTIONS = {"涨": 1, "收涨": 1, "上涨": 1, "跌": -1, "收跌": -1, "下跌": -1}
_CHANGE = re.compile(
    rf"(?P<owner>[\u4e00-\u9fffA-Za-z]{{1,18}}?)(?:期货)?"
    r"(?P<tenor>主力|当月|近月|远月|次月)?"
    r"(?P<contract>合约|\([A-Z]{1,4}[0-9]{3,4}合约\)|[A-Z]{1,4}[0-9]{3,4}合约)?"
    rf"(?P<when>{_WHEN})?(?P<ref>{'|'.join(_REFERENCE)})?"
    rf"(?P<verb>{'|'.join(sorted(_DIRECTIONS,key=len,reverse=True))})"
    rf"(?P<sign>[+-]?)(?P<percent>\d+(?:\.\d+)?)%"
    rf"(?:至(?P<close>{_NUMBER})(?P<close_unit>点|(?:万?元|美元)(?:/[\u4e00-\u9fff]{{1,2}})?))?"
)
_DATE = r"(?:(?:20\d{2}年)?(?:1[0-2]|[1-9])月(?:3[01]|[12]\d|[1-9])日)[,，]?"
_PERIOD_LEAD = re.compile(rf"^(?:{_DATE}|(?:{_WHEN})[,，]?)")
_PRICE_METRIC = re.compile(r"涨跌幅|涨幅|跌幅|价格变动(?:幅度)?")
_OTHER_METRIC = re.compile(r"波动率|基差|月差|价差|持仓|成交量|利率|收益率|仓单|开工|供需")
_MODAL = re.compile(r"预计|预期|预测|假设|情景|如果|若|例如|举例|模拟|目标|上限|下限|涨超|跌超|涨近|跌近")
_RAW_PCT = re.compile(r"([+-]?)(\d+(?:\.\d+)?)%?")
_CLAUSE = re.compile(r"[。!?;]")


def _market_name(name):
    return _SYMBOLS.get(name.upper()) or PRODUCT_SYNONYMS.get(name) or (
        name if name in PRODUCT_CATALOG else None
    )


def _owner(raw):
    value = re.sub(r"(?:期货)?(?:主力|当月|近月|远月|次月)?(?:合约)?$", "", text(raw))
    return _market_name(value)


def _parsed(span, *, statement=False):
    span = text(span).rstrip("。！？")
    lead = _PERIOD_LEAD.match(span)
    m = _CHANGE.fullmatch(span[lead.end():] if lead else span)
    if not m or (not m["contract"] and not (statement and m["tenor"])):
        return None
    name = _market_name(m["owner"])
    if not name:
        return None
    if contract := re.search(r"([A-Z]{1,4})[0-9]{3,4}", m["contract"] or ""):
        if PRODUCT_CATALOG[name].get("symbol", "").upper() != contract[1]:
            return None
    direction = _DIRECTIONS[m["verb"]]
    if (m["sign"] == "+" and direction < 0) or (m["sign"] == "-" and direction > 0):
        return None
    return name, direction * Decimal(m["percent"]), m


def plausible(row):
    if (row.get("review_status") != "needs_code_repair" or DIAGNOSTIC not in (row.get("diagnostics") or ())
            or row.get("kind") != "observed" or row.get("metric_category") != "price"
            or row.get("measure_type") != "rate_change" or text(row.get("unit")) != "%"
            or not _PRICE_METRIC.search(text(row.get("metric"))) or _OTHER_METRIC.search(text(row.get("metric")))
            or not _RAW_PCT.fullmatch(text(row.get("raw_value_text")))):
        return False
    return _parsed(row.get("quote")) is not None


def decision(row, evidence, page):
    if not plausible(row) or row.get("page_number") != page.get("page_number"):
        return None
    return _decision(row, evidence, _window(row, evidence, page))


def _decision(row, evidence, window):
    product, amount, printed = _parsed(row["quote"])
    stated = _parsed(row.get("statement"), statement=True)
    raw = _RAW_PCT.fullmatch(text(row.get("raw_value_text")))
    if (not stated or stated[:2] != (product, amount) or decimal(row.get("value")) != amount
            or _owner(row.get("subject")) != product or Decimal(raw[2]) != abs(amount)
            or (raw[1] and (raw[1] == "-") != (amount < 0))):
        return None
    summary = stated[2]
    if any(printed[field] and summary[field] and printed[field] != summary[field] for field in ("when", "tenor", "ref")):
        return None
    if summary["contract"] not in (None, "合约", printed["contract"]):
        return None
    if summary["close"] and (printed["close"], printed["close_unit"]) != (summary["close"], summary["close_unit"]):
        return None
    if not window:
        return None
    _, before, after = window
    before, after = text(before), text(after)
    if ((before and before[-1] not in "、:;,。!?") or (after and after[0] not in "、,;。!?")
            or _MODAL.search(_CLAUSE.split(before)[-1] + text(row["quote"]) + text(row["statement"]))):
        return None
    prior_ref = text(row.get("comparison_basis_text"))
    if printed["ref"]:
        kind = _REFERENCE[printed["ref"]]
        if row.get("comparison_kind") not in (None, "unknown", kind) or prior_ref not in ("", printed["ref"]):
            return None
        basis = printed["ref"]
    else:
        if (row.get("comparison_kind") not in (None, "unknown", "dod", "wow")
                or prior_ref and (prior_ref not in {printed["when"], printed["verb"],
                                                       (printed["when"] or "") + printed["verb"]}
                                  and not _PERIOD_LEAD.fullmatch(prior_ref))):
            return None
        kind, basis = "unknown", None
    return {
        "rule_version": VERSION, "rule": "printed_futures_return_mislabeled_as_point_difference",
        "fields": {"measure_type": "relative_change", "comparison_kind": kind, "comparison_basis_text": basis},
        "source_span": row["quote"], "require_verbatim_crop": True, "evidence": evidence,
        "source_contract": printed["owner"] + (printed["tenor"] or "") + printed["contract"],
        "printed_observation_window": printed["when"], "printed_comparator": printed["ref"],
        "closing_level_in_same_clause": printed["close"], "closing_unit_in_same_clause": printed["close_unit"],
    }
