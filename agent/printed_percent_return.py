"""Recover the numeric value of a printed signed return with a duplicated percent unit."""

import re

from .bound_interval_claim import _window
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import compact_text

VERSION = "printed-percent-return-v1"
REVISION = "revision-projection-v1-printed-percent-return"
DIAGNOSTIC = "invalid_decimal_value"
PROOF_KEY = "printed_percent_return_proof"
REVIEW_REASON = "printed_signed_return_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_signed_return_reprojection_required"
DERIVED_NULL_FIELDS = ()
UNPROVED = "signed_return_not_bound_to_original_product_and_percentage"

_DECIMAL = r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?"
_PERCENT = re.compile(rf"([+-]?)({_DECIMAL})%")
_CLOSE_PRICE = r"(?:(?:收|报)(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?(?:美元|元)(?:/吨|/桶)?)?"
_CONDITIONAL = re.compile(r"预计|预期|假设|预测|情景|如果|若|例如|举例|模拟|目标|上限|下限")


def plausible(row):
    """The SQL numeric column is null for malformed archived values."""
    return bool(row.get("review_status") == "needs_code_repair" and DIAGNOSTIC in (row.get("diagnostics") or ())
                and row.get("unit") == "%" and row.get("measure_type") == "relative_change"
                and row.get("metric_category") == "price" and row.get("kind") == "observed"
                and row.get("subject") in PRODUCT_CATALOG
                and _PERCENT.fullmatch(row.get("raw_value_text") or ""))


def _agrees_with_quote(row, quote, number, down):
    subject = re.escape(row["subject"])
    symbol = PRODUCT_CATALOG[row["subject"]].get("symbol")
    metric = compact_text(row.get("metric") or "")
    statement = compact_text(row.get("statement") or "").removesuffix("。")
    if symbol:
        verb = "跌" if down else "涨"
        contract = rf"{subject}期货(?:（{re.escape(symbol)}）|\({re.escape(symbol)}\))主力合约"
        if re.fullmatch(rf"{contract}{verb}{number}%", quote):
            name = row["subject"] + "期货主力合约"
            return (metric == name + "涨跌幅"
                    and re.fullmatch(re.escape(name) + ("下跌" if down else "上涨") + number + "%", statement))
    sign = "[-−]" if down else r"\+"
    observed = re.fullmatch(rf"(?P<name>(?:沪|CBOT|LME)?{subject}(?:期货)?){sign}{number}%{_CLOSE_PRICE}", quote)
    if not observed:
        return False
    name = re.escape(observed["name"])
    label = "跌幅" if down else "涨幅"
    verb = "下跌" if down else "上涨"
    return (re.fullmatch(rf"{name}(?:夜盘|收盘)?{label}", metric)
            and re.fullmatch(rf"{name}(?:夜盘|收盘)?{verb}{number}%", statement))


def decision(row, evidence, page):
    if not plausible(row) or row.get("page_number") != page.get("page_number"):
        return None
    scalar = _PERCENT.fullmatch(str(row.get("value")))
    raw = _PERCENT.fullmatch(row["raw_value_text"])
    if not scalar or scalar[2] != raw[2] or (raw[1] and raw[1] != scalar[1]):
        return None
    number = re.escape(scalar[2])
    quote = compact_text(row.get("quote") or "")
    if not _agrees_with_quote(row, quote, number, scalar[1] == "-"):
        return None
    window = _window(row, evidence, page)
    if not window or compact_text(evidence["matched_text"]).count(quote) != 1:
        return None
    _, before, after = window
    # Reject mid-name hits (e.g. 铜 inside 精铜), clipped thresholds, and
    # conditional price scenarios. Permit native list and sentence boundaries.
    if before and before[-1] not in "、；;。，,：:！？":
        return None
    if after and after[0] not in "、；;。，,！？":
        return None
    if _CONDITIONAL.search(re.split(r"[。；;！？]", before)[-1]):
        return None
    return {"rule_version": VERSION, "rule": "signed_product_return_with_percent_unit",
            "fields": {"value": scalar[1] + scalar[2]}, "source_span": row["quote"],
            "require_verbatim_crop": True, "evidence": evidence}
