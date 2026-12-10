"""Keep a printed close return's reference to the previous settlement price."""

from decimal import Decimal, ROUND_HALF_UP
import re

from .bound_interval_claim import _window
from .historical_independent_level_fields import _normalized_span
from .historical_percentage_change import decimal, text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof

VERSION = "printed-prior-settlement-close-v1"
REVISION = "revision-projection-v1-printed-prior-settlement-close"
PROOF_KEY = "printed_prior_settlement_close_proof"
DIAGNOSTIC = "comparison_basis_text_not_in_bound_evidence"
REVIEW_REASON = "printed_prior_settlement_close_awaiting_independent_review"
UNPROVED = "prior_settlement_close_source_unproved"
REPROJECTION_DIAGNOSTIC = "prior_settlement_close_reprojection_differs"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_DIAGNOSTIC_FREE = True
KEEP_ROW_PROOF = True

_BASIS = "较前一个交易日结算价"
_NUMBER = r"(?:0|[1-9]\d{0,8})(?:\.\d{1,6})?"
_QUOTE = re.compile(rf"(?P<direction>涨幅|跌幅)(?:为)?(?P<percent>{_NUMBER})%")
_SOURCE = re.compile(
    rf"(?P<span>(?:\d+[.、])?期货价格:(?P<asset>[\u4e00-\u9fff]{{2,9}}?)(?:期货)?主力合约"
    rf"日内震荡,收于(?P<close>{_NUMBER})元/吨,{_BASIS}(?P<move>涨|跌)(?P<delta>{_NUMBER})元/吨,"
    rf"(?P<direction>涨幅|跌幅)(?P<percent>{_NUMBER})%)(?=[。;]|$)"
)


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed" and row.get("metric_category") == "price"
        and row.get("measure_type") == "relative_change" and row.get("unit") == "%"
        and row.get("comparison_basis_text") == _BASIS and row.get("comparison_kind") == "explicit_reference"
        and row.get("period_text") in (None, "日内") and row.get("asof") is None
        and row.get("source_role") in (None, "unknown") and not row.get("source_name") and not row.get("region")
        and row.get("metric") in {"涨幅", "跌幅", "涨跌幅"} and _QUOTE.fullmatch(text(row.get("quote")))
    )


def _matches(row, printed):
    asset = printed["asset"]
    subject = row["subject"]
    if PRODUCT_SYNONYMS.get(asset, asset) not in PRODUCT_CATALOG:
        return False
    if subject not in {asset + "主力合约", asset + "期货主力合约"}:
        return False
    statement = text(row["statement"]).rstrip("。")
    for prefix in (subject, _BASIS):
        if statement.startswith(prefix):
            statement = statement.removeprefix(prefix)
            break
    asserted = _QUOTE.fullmatch(statement)
    quote = _QUOTE.fullmatch(text(row["quote"]))
    if not asserted or not quote:
        return False
    direction = printed["direction"]
    percent_text = printed["percent"]
    if (row["metric"] not in {direction, "涨跌幅"}
            or not direction == printed["move"] + "幅" == asserted["direction"] == quote["direction"]
            or not percent_text == asserted["percent"] == quote["percent"]):
        return False
    positive = printed["move"] == "涨"
    close, amount, percent = (Decimal(printed[key]) for key in ("close", "delta", "percent"))
    signed = amount if positive else -amount
    if not amount or not percent or close <= 0 or close - signed <= 0:
        return False
    precision = Decimal(1).scaleb(percent.as_tuple().exponent)
    checked = (amount * 100 / (close - signed)).quantize(precision, rounding=ROUND_HALF_UP)
    return (checked == percent == decimal(text(row["raw_value_text"]).removesuffix("%"))
            and decimal(row["value"]) == (percent if positive else -percent))


def proof(row, page, physical, digest, prepared_ref=None):
    if not plausible(row) or prepared_ref is not None or physical.rotation:
        return None
    old = row["evidence"]
    if row["page_number"] != physical.number + 1 or not _window(row, old, page):
        return None
    printed = _SOURCE.match(text(old["matched_text"]))
    if not printed or not _matches(row, printed):
        return None
    literal = _normalized_span(old["matched_text"], printed["span"])
    bound = bind_quote_to_page(literal, page, allow_elision=False) if literal else None
    if bound != old:
        return None
    lines = native_literal_lines(physical, bound, literal)
    if not lines:
        return None
    mask = None
    if not all(native_line_visibility(physical, lines)):
        mask = watermarked_native_line_proof(physical, lines)
        if not mask:
            return None
    return {
        "rule_version": VERSION, "pdf_sha256": digest, "old_quote": row["quote"], "fields": {"quote": literal},
        "evidence": bound, "native_lines": lines, "watermark_proof": mask, "printed_basis": _BASIS,
        "printed_close": printed["close"] + "元/吨", "printed_change": printed["move"] + printed["delta"] + "元/吨",
        "printed_return": printed["direction"] + printed["percent"] + "%",
    }
