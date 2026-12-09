"""Resolve relative futures returns stated in a product section's opening sentence."""

import re
from decimal import Decimal

from .bound_interval_claim import _window
from .historical_percentage_change import decimal, text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines
from .quoted_futures_return import DIAGNOSTIC

VERSION = "product-section-session-return-v1"
REVISION = "revision-projection-v1-product-section-session-return"
PROOF_KEY = "section_session_return_proof"
REVIEW_REASON = "section_session_return_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "section_session_return_reprojection_differs"
UNPROVED = "section_or_session_return_not_supported_by_visible_original"
DERIVED_NULL_FIELDS = ()
REQUIRE_DIAGNOSTIC_FREE = REQUIRE_ORIGINAL_EXTRACTION = KEEP_ROW_PROOF = True

_AMOUNT = r"(?:0|[1-9]\d*)(?:\.\d+)?"
_OPENING = re.compile(
    rf"(?P<product>[\u4e00-\u9fff]{{1,12}}):(?P<session>夜盘|日盘)"
    rf"(?P<owner>[\u4e00-\u9fff]{{1,14}}?)(?P<verb>收涨|收跌|上涨|下跌)(?P<amount>{_AMOUNT})%。"
)


def plausible(row):
    return (row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
            and row.get("kind") == "observed" and row.get("metric_category") == "price"
            and row.get("measure_type") == "rate_change" and row.get("unit") == "%"
            and row.get("asof") is None and row.get("comparison_kind") == "unknown"
            and row.get("comparison_basis_text") is None and row.get("source_name") is None
            and row.get("source_role") in (None, "unknown") and row.get("period_text") in ("夜盘", "日盘")
            and not row.get("region") and (row.get("evidence") or {}).get("source_kind") == "native_block"
            and _printed_fields(row) is not None)


def _printed_fields(row):
    printed = _OPENING.fullmatch(text(row.get("quote")))
    if not printed:
        return None
    owner, period, verb = printed["owner"], printed["session"], printed["verb"]
    product = printed["product"]
    if product not in PRODUCT_CATALOG or row.get("canonical_product") not in (None, product):
        return None
    # A bare commodity name may refer to physical trade. Require a contract
    # designation or the exchange's futures alias in this opening sentence.
    if owner != product + "主力合约" and not (
        owner == "沪" + product and PRODUCT_SYNONYMS.get(owner) == product
        and PRODUCT_CATALOG[product].get("exchange") == "SHFE"
    ):
        return None
    if text(row.get("subject")) != owner or row.get("period_text") != period:
        return None
    down = verb in ("收跌", "下跌")
    metric = owner + period
    if text(row.get("metric")) not in (metric + ("跌幅" if down else "涨幅"), metric + "涨跌幅"):
        return None
    number = printed["amount"]
    amount = Decimal(number)
    if not amount or decimal(row.get("value")) != (-amount if down else amount):
        return None
    if text(row.get("raw_value_text")) != number + "%":
        return None
    summary = owner + period + verb
    if text(row.get("statement")) not in {summary + "。", summary + number + "%。"}:
        return None
    return {"product": product, "contract": owner, "session": period, "verb": verb,
            "printed_percentage": number + "%"}


def proof(row, page, physical, digest, prepared_ref):
    if not plausible(row) or physical.rotation or physical.number + 1 != row.get("page_number"):
        return None
    claim = _printed_fields(row)
    evidence = row["evidence"]
    if not claim or not _window(row, evidence, page) or len(evidence["bboxes"]) != 1:
        return None
    heading = "【" + claim["product"] + "】"
    quote = text(row["quote"])
    if not text(evidence["matched_text"]).startswith(heading + quote):
        return None
    lines = _paper_lines(physical)
    pairs = [(a, b) for a, b in zip(lines, lines[1:])
             if a["text"] == heading and text(b["text"]).startswith(quote)]
    if len(pairs) != 1 or sum(text(line["text"]).count(quote) for line in lines) != 1:
        return None
    title, opening = pairs[0]
    left, top, right, bottom = evidence["bboxes"][0]
    for line in (title, opening):
        x, y, x1, y1 = line["bbox"]
        if not (left - 1e-5 <= x < x1 <= right + 1e-5 and top - 1e-5 <= y < y1 <= bottom + 1e-5):
            return None
    if (abs(title["bbox"][0] - opening["bbox"][0]) > .015
            or not (0 <= opening["bbox"][1] - title["bbox"][3] < .025)
            or not all(native_line_visibility(physical, [title, opening]))):
        return None
    return {"rule_version": VERSION, "claim": claim, "heading": title, "opening": opening,
            "page_number": row["page_number"], "evidence": evidence, "fields": {"measure_type": "relative_change"}}
