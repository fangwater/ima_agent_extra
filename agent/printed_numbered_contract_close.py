"""Bind a dated futures paragraph's numbered contract and prior-day close change."""

from decimal import Decimal, ROUND_HALF_UP
import re

from .bound_interval_claim import _window
from .historical_independent_level_fields import _normalized_span
from .historical_percentage_change import decimal, text
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof

VERSION = "printed-numbered-contract-close-v1"
REVISION = "revision-projection-v1-printed-numbered-contract-close"
PROOF_KEY = "printed_numbered_contract_close_proof"
DIAGNOSTIC = "comparison_basis_text_not_in_bound_evidence"
REVIEW_REASON = "printed_numbered_contract_close_awaiting_independent_review"
UNPROVED = "numbered_contract_prior_day_close_unproved"
REPROJECTION_DIAGNOSTIC = "numbered_contract_close_reprojection_differs"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_DIAGNOSTIC_FREE = True
KEEP_ROW_PROOF = True

_NUMBER = r"(?:0|[1-9]\d{0,8})(?:\.\d{1,6})?"
_OWNER = r"(?P<subject>[\u4e00-\u9fff]{1,8}\d{3,4}合约)"
_SOURCE = re.compile(
    rf"(?P<clause>期货方面,昨日收盘{_OWNER}(?P<close>{_NUMBER})元/吨,"
    rf"较前一日变动(?P<delta>[+-]{_NUMBER})元/吨,幅度(?P<return>[+-]{_NUMBER})%)"
    r"(?=。|$)"
)
_SUMMARY = re.compile(
    rf"{_OWNER}收盘价较前一日(?P<direction>上涨|下跌|变动幅度为)(?P<return>[+-]?{_NUMBER})%"
)
_QUOTE = re.compile(rf"幅度(?P<return>[+-]{_NUMBER})%")


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed" and row.get("metric_category") == "price"
        and row.get("measure_type") == "relative_change" and row.get("unit") == "%"
        and row.get("comparison_basis_text") == "较前一日" and row.get("comparison_kind") == "dod"
        and row.get("period_text") == "昨日" and row.get("asof") is None
        and row.get("source_role") in (None, "unknown") and not row.get("source_name") and not row.get("region")
        and row.get("metric") in {"收盘价涨幅", "收盘价跌幅", "收盘价变幅", "收盘价变动幅度"}
        and _QUOTE.fullmatch(text(row.get("quote")))
    )


def _values_agree(row, printed):
    quote = _QUOTE.fullmatch(text(row["quote"]))
    summary = _SUMMARY.fullmatch(text(row.get("statement")).rstrip("。"))
    if not summary or row["subject"] != printed["subject"] or summary["subject"] != printed["subject"]:
        return False
    close, delta, percent = (Decimal(printed[field]) for field in ("close", "delta", "return"))
    if not delta or not percent or close <= 0 or close - delta <= 0:
        return False
    stated = Decimal(summary["return"])
    if summary["direction"] in ("上涨", "下跌") and stated <= 0:
        return False
    if summary["direction"] == "下跌":
        stated = -stated
    precision = Decimal(1).scaleb(percent.as_tuple().exponent)
    check = (delta * 100 / (close - delta)).quantize(precision, rounding=ROUND_HALF_UP)
    return (stated == check == percent == decimal(row["value"]) == decimal(text(row["raw_value_text"]).removesuffix("%"))
            and quote["return"] == printed["return"]
            and (row["metric"] != "收盘价涨幅" or percent > 0)
            and (row["metric"] != "收盘价跌幅" or percent < 0))


def proof(row, page, physical, digest, prepared_ref=None):
    if not plausible(row) or prepared_ref is not None or physical.rotation:
        return None
    old = row["evidence"]
    if row["page_number"] != physical.number + 1 or not _window(row, old, page):
        return None
    printed = _SOURCE.match(text(old["matched_text"]))
    if not printed or not _values_agree(row, printed):
        return None
    literal = _normalized_span(old["matched_text"], printed["clause"])
    bound = bind_quote_to_page(literal, page, allow_elision=False) if literal else None
    if bound != old:
        return None
    lines = native_literal_lines(physical, bound, literal)
    if not lines or len(lines) != 1:
        return None
    mask = None
    if not all(native_line_visibility(physical, lines)):
        mask = watermarked_native_line_proof(physical, lines)
        if not mask:
            return None
    return {
        "rule_version": VERSION, "pdf_sha256": digest, "old_quote": row["quote"],
        "fields": {"quote": literal}, "evidence": bound, "native_lines": lines, "watermark_proof": mask,
        "printed_contract": printed["subject"], "printed_close": printed["close"] + "元/吨",
        "printed_change": printed["delta"] + "元/吨", "printed_return": printed["return"] + "%",
        "printed_observation_window": "昨日", "printed_basis": "较前一日",
    }
