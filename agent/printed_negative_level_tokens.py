"""Recover a minus sign omitted only from a printed level's raw scalar field."""

import re

from .bound_interval_claim import _window
from .fact_claim_recovery import _source_entity, _supported_date, _supported_source
from .historical_fact_fields import _number
from .historical_percentage_change import text
from .historical_native_fact_revision import native_source_crops
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .verbatim_fact_fields import _metadata_anchors

VERSION = "printed-negative-level-tokens-v1"
REVISION = "revision-projection-v1-printed-negative-level-tokens"
DIAGNOSTIC = "decimal_differs_from_raw_value_text"
PROOF_KEY = "printed_negative_level_token_proof"
REVIEW_REASON = "printed_negative_level_token_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_negative_level_reprojection_differs"
UNPROVED = "exact_negative_level_token_not_proven"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_DIAGNOSTIC_FREE = True
KEEP_ROW_PROOF = True
NEEDS_REPORT_PAGES = True

_LABEL = re.compile(r"利润率|利润|毛利率|毛利|亏损|加工费|基差率|基差|价差|榨利|现金流")
_UNCERTAIN = re.compile(r"约|附近|左右|预计|预测|预期|估计|将|可能|若|假设|至少|不足|低于|以上|以下")
_UNITS = {
    "%", "元/吨", "元/干吨", "元/湿吨", "美元/吨", "美元/干吨", "元/公斤", "元/斤",
    "美金", "美元", "元/头", "元",
}
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,6})?"
_BREAK = re.compile(r"[。;!?]")


def _literal_occurrences(value, unit):
    return re.finditer(rf"(?<![.+\-\d])(?P<scalar>-{_NUMBER}){re.escape(unit)}(?![\d./千百元吨克])", value)


def _fields(row):
    evidence = row.get("evidence") or {}
    unit = text(row.get("unit"))
    if (row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [DIAGNOSTIC]
            or row.get("kind") != "observed" or row.get("measure_type") != "level"
            or row.get("comparison_kind") not in {None, "unknown"} or row.get("comparison_basis_text")
            or not str(evidence.get("source_kind", "")).startswith("native_") or unit not in _UNITS):
        return None
    metric = _LABEL.findall(text(row.get("subject")) + text(row.get("metric")))
    if not metric:
        return None
    value = _number(row.get("value"))
    raw = text(row.get("raw_value_text")).removesuffix(unit)
    if value is None or value >= 0 or _number(raw) != -value or not re.fullmatch(_NUMBER, raw):
        return None
    quote, statement = (text(row[key]).rstrip("。") for key in ("quote", "statement"))
    if _UNCERTAIN.search(quote) or _UNCERTAIN.search(statement) or _BREAK.search(quote):
        return None
    hits = [match for match in _literal_occurrences(quote, unit) if _number(match["scalar"]) == value]
    statements = [match for match in _literal_occurrences(statement, unit) if _number(match["scalar"]) == value]
    if len(hits) != 1 or len(statements) != 1:
        return None
    hit, = hits
    stated, = statements
    if not set(metric).intersection(_LABEL.findall(quote[:hit.start()]), _LABEL.findall(statement[:stated.start()])):
        return None
    if re.match(r"(?:[-—–~至到])[+-]?\d", quote[hit.end():]):
        return None
    return hit["scalar"], unit


def plausible(row):
    return _fields(row) is not None


def proof(row, page, physical, digest, prepared_ref=None, *, pages=None):
    match = _fields(row)
    if not match or prepared_ref is not None or physical.rotation or row["page_number"] != physical.number + 1:
        return None
    evidence = row["evidence"]
    found = _window(row, evidence, page)
    if not found or bind_quote_to_page(row["quote"], page, allow_elision=False) != evidence:
        return None
    quote, prefix, suffix = map(text, found)
    before = _BREAK.split(prefix)[-1]
    scoped = before + quote + _BREAK.split(suffix, maxsplit=1)[0]
    if (_UNCERTAIN.search(before) or not _source_entity(row, {"matched_text": scoped}, before + quote, scoped)
            or not _supported_date(row, page, pages, before + quote, scoped)
            or not _supported_source(row, page, pages, before + quote)):
        return None
    period = text(row.get("period_text"))
    if period and period not in scoped:
        return None
    anchors = _metadata_anchors(row, page, pages, row["quote"])
    if anchors is None:
        return None
    native = native_literal_lines(physical, evidence, row["quote"])
    if not native:
        return None
    mask = None
    if not all(native_line_visibility(physical, native)):
        mask = watermarked_native_line_proof(physical, native)
        if not mask:
            return None
    if anchors and not native_source_crops(physical.parent, {
        "source_span": row["quote"], "evidence": evidence, "metadata_anchors": anchors,
    }, pages):
        return None
    signed, unit = match
    return {"rule_version": VERSION, "pdf_sha256": digest, "fields": {"raw_value_text": signed},
            "printed_scalar": signed + unit, "evidence": evidence, "native_lines": native,
            "watermark_proof": mask, "metadata_anchors": anchors, "old_raw_value_text": row["raw_value_text"]}
