"""Bind a printed close and its following open-interest change to one futures contract."""

from collections import defaultdict
import re

import pymupdf

from .historical_fact_fields import _matches_scalar, _number
from .historical_native_fact_revision import native_source_crops
from .historical_percentage_change import text
from .luna_digest_v2_fact_norm import _products
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import bind_quote_to_page
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "printed-contract-open-interest-v1"
REVISION = "revision-projection-v1-printed-contract-open-interest"
DIAGNOSTIC = "comparison_frequency_not_explicit"
REVIEW_REASON = "printed_contract_open_interest_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_contract_open_interest_reprojection_required"
UNPROVED = "printed_contract_open_interest_owner_or_comparison_unproved"
OVERLAP = "printed_contract_open_interest_same_report_overlap"
PROOF_KEY = "printed_contract_open_interest_proof"
UNSIGNED = "printed_contract_open_interest_change_sign_missing"
REQUIRE_DIAGNOSTIC_FREE = True
REQUIRE_ORIGINAL_EXTRACTION = True
DERIVED_NULL_FIELDS = ()

_DAY = r"(?:0?[1-9]|1[0-2])月(?:0?[1-9]|[12]\d|3[01])日"
_CONTRACT = r"[A-Za-z]{1,4}\d{3,4}"
_REFERENCE = r"较(?:上一日|前一日|前日|上日)"
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_PRICE = r"\d+(?:\.\d+)?"
_OWNER = r"[\u4e00-\u9fff]{2,12}"
_SOURCE = re.compile(
    rf"(?P<title>{_OWNER}):截至(?P<date>{_DAY})收盘,"
    rf"(?P<owner>{_OWNER}?)主力合约(?P<contract>{_CONTRACT})收盘价为{_PRICE}元/吨,"
    rf"{_REFERENCE}[+-]{_PRICE}%。"
    rf"(?P<position>持仓量为{_NUMBER}手[，,](?P<comparison>(?P<basis>{_REFERENCE})(?P<delta>[+-]?{_NUMBER})手))。"
)
_SUMMARY = re.compile(
    rf"(?P<owner>{_OWNER}?)(?P<front>主力合约)?(?P<contract>{_CONTRACT})?"
    rf"持仓量(?P<basis>{_REFERENCE})(?P<verb>增加|减少)(?P<delta>{_NUMBER})手"
)
_SUBJECT = re.compile(rf"(?P<owner>{_OWNER}?)(?P<front>主力合约)?(?P<contract>{_CONTRACT})?")
_METRIC = re.compile(r"(?:主力合约)?持仓量(?:日)?(?:变化|变动)")
_TICKER = re.compile(_CONTRACT)


def plausible(row, *, fresh=False):
    status = row.get("review_status"), row.get("diagnostics")
    return (
        (status == ("needs_code_repair", [DIAGNOSTIC]) or fresh and status == ("ready_for_review", []))
        and row.get("kind") == "observed" and row.get("measure_type") == "absolute_change"
        and row.get("metric_category") == "other" and row.get("unit") == "手"
        and row.get("comparison_kind") == "dod" and re.fullmatch(_REFERENCE, text(row.get("comparison_basis_text")))
        and _METRIC.fullmatch(text(row.get("metric"))) and row.get("canonical_product") in PRODUCT_CATALOG
        and not any(row.get(k) for k in ("asof", "price_basis", "region", "source_name"))
        and row.get("source_role") in (None, "unknown")
        and (row.get("evidence") or {}).get("source_kind") == "native_block"
    )


def overlaps(facts):
    groups = defaultdict(list)
    for row in facts:
        if (row.get("kind") != "observed" or row.get("measure_type") != "absolute_change"
                or row.get("unit") != "手" or not _METRIC.fullmatch(text(row.get("metric")))
                or row.get("comparison_kind") != "dod" or not row.get("canonical_product")):
            continue
        amount = _number(row.get("value"))
        if amount is not None:
            groups[row["canonical_product"], amount].append(row["item_id"])
    return {item: sorted(other for other in group if other != item)
            for group in groups.values() if len(group) > 1 for item in group}


def hold_overlap(row, peer_ids):
    if row.get("review_status") != "ready_for_review" or not _source_match(row):
        return row
    return {**row, "review_status": "needs_code_repair", "review_reason": None,
            "diagnostics": [OVERLAP],
            PROOF_KEY: {"rule_version": VERSION, "overlapping_item_ids": peer_ids, "admission": False}}


def _source_match(row, *, unsigned=False):
    evidence = row["evidence"]
    block = text(evidence["matched_text"])
    matches = list(_SOURCE.finditer(block))
    if len(matches) != 1 or matches[0].start() != 0:
        return None
    source, = matches
    if unsigned == source["delta"].startswith(("+", "-")):
        return None
    quote = text(row["quote"]).removesuffix("。")
    summary = _SUMMARY.fullmatch(text(row["statement"]).removesuffix("。"))
    subject = _SUBJECT.fullmatch(text(row["subject"]))
    if not summary or not subject or not (
        source["comparison"] in quote and quote in source[0].removesuffix("。") and block.count(quote) == 1
    ):
        return None
    product = row["canonical_product"]
    if any(_products(label) != {product} for label in
           (source["title"], source["owner"], summary["owner"], subject["owner"])):
        return None
    contract = source["contract"].upper()
    symbol = PRODUCT_CATALOG[product].get("symbol")
    if not symbol or not re.fullmatch(rf"{re.escape(symbol.upper())}\d{{3,4}}", contract):
        return None
    if any(m["contract"] and m["contract"].upper() != contract for m in (subject, summary)):
        return None
    # A named main contract in the print is different from another explicit
    # tenor or from a competing contract later in the same source block.
    if any(t.upper() != contract for t in _TICKER.findall(block)):
        return None
    if source["basis"] != row["comparison_basis_text"] or summary["basis"] != source["basis"]:
        return None
    printed_date = source["date"]
    if row.get("period_text") not in (None, printed_date, f"截至{printed_date}", f"截至{printed_date}收盘"):
        return None
    value = _number(source["delta"])
    claimed = _number(summary["delta"]) * (-1 if summary["verb"] == "减少" else 1)
    if unsigned:
        if value == 0 or abs(claimed) != value or _number(row.get("value")) != claimed:
            return None
    else:
        sign = -1 if source["delta"].startswith("-") else 1
        if (value != claimed or not _matches_scalar(row, source["delta"], "手", sign=sign)
                or text(row.get("raw_value_text")).startswith("+") and sign < 0):
            return None
    return source


def source_span(row, found):
    """Keep the original paragraph prefix, including original line breaks."""
    original = row["evidence"]["matched_text"]
    stops = [m.end() for m in re.finditer("。", original)][:2]
    if len(stops) != 2:
        return None
    span = original[:stops[-1]].strip()
    return span if text(span) == found[0] else None


def proof(row, page, pdf_page, digest, prepared_ref=None, *, fresh=False, unsigned=False):
    if (not plausible(row, fresh=fresh) or row["page_number"] != page["page_number"]
            or row["page_number"] != pdf_page.number + 1):
        return None
    evidence = row["evidence"]
    if bind_quote_to_page(row["quote"], page) != evidence or not (found := _source_match(row, unsigned=unsigned)):
        return None
    span = source_span(row, found)
    if (not span or bind_quote_to_page(span, page) != evidence
            or text(pdf_page.get_text()).count(text(span)) != 1):
        return None
    result = {"rule_version": VERSION, "rule": "close_and_same_contract_open_interest",
              "fields": {}, "source_span": span, "evidence": evidence, "metadata_anchors": [],
              "contract": found["contract"], "observation_date_label": found["date"],
              "printed_position_clause": found["position"], "printed_comparator": found["basis"]}
    crops = native_source_crops(pdf_page.parent, result, {pdf_page.number + 1})
    return {**result, "native_crops": crops} if crops else None


def hold_unsigned_changes(facts, pages, pdf, digest):
    """Keep a printed magnitude pending when the archive supplies an unprinted sign."""
    candidates = [
        row for row in facts
        if row["review_status"] == "ready_for_review" and row["page_number"] in pages
        and plausible(row, fresh=True) and _source_match(row, unsigned=True)
    ]
    if not candidates:
        return facts
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Open-interest original PDF checksum differs")
    held = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in candidates:
            number = row["page_number"]
            original = document[number - 1]
            if original.rotation:
                continue
            source = proof(row, pages[number], original, digest, fresh=True, unsigned=True)
            if source:
                held[row["item_id"]] = {
                    **row, "review_status": "needs_code_repair", "review_reason": None,
                    "diagnostics": [UNSIGNED],
                    PROOF_KEY: {"source_proof": source, "pdf_sha256": digest, "admission": False},
                }
    return [held.get(row["item_id"], row) for row in facts]
