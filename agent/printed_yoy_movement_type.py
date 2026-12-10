"""Distinguish a printed YoY movement from a level of the measured quantity."""

import re

from .bound_interval_claim import _window
from .fact_claim_recovery import _source_entity, _supported_date, _supported_source
from .historical_fact_fields import _matches_scalar, _number
from .historical_native_fact_revision import native_source_crops
from .historical_percentage_change import text
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .verbatim_fact_fields import _metadata_anchors

VERSION = "printed-yoy-movement-type-v1"
REVISION = "revision-projection-v1-printed-yoy-movement-type"
DIAGNOSTIC = "level_cannot_have_comparison_kind"
PROOF_KEY = "printed_yoy_movement_type_proof"
REVIEW_REASON = "printed_yoy_movement_type_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_yoy_movement_type_reprojection_differs"
UNPROVED = "printed_yoy_movement_scope_unproved"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_DIAGNOSTIC_FREE = KEEP_ROW_PROOF = NEEDS_REPORT_PAGES = True

_POSITIVE = r"上涨|上升|增长|增加|提高"
_NEGATIVE = r"下跌|下降|下滑|减少|降低"
_NUMBER = r"\d{1,3}(?:\.\d{1,6})?"
_SERIES = r"核心CPI|CPI|核心PCE(?:物价指数)?|PCE(?:物价指数)?|PPI|国内生产总值|GDP|(?:规模以上)?工业增加值|出口金额|销售额|食品价格|非食品价格"
_MOVE = re.compile(rf"(?P<series>{_SERIES})(?:初值|终值)?同比(?P<verb>{_POSITIVE}|{_NEGATIVE})(?P<value>{_NUMBER})%(?![\d.%])")
_CONDITION = re.compile(r"预计|预测|预期|估计|若|或将|如果|假设|约|近|至少|超过|不足|前值|初步估计|分别|依次|共同|预测值")
_PERIOD = re.compile(r"(?:(?:20\d{2}年)?(?:\d{1,2}月(?:份)?|\d{1,2}[-—至]\d{1,2}月(?:份)?|前三季度))")
_BREAK = re.compile(r"[。;!?•●▪➢]")


def plausible(row):
    return (row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
            and row.get("kind") == "observed" and row.get("measure_type") == "level"
            and row.get("comparison_kind") == "yoy" and row.get("comparison_basis_text") == "同比"
            and row.get("unit") == "%" and _MOVE.search(text(row.get("quote")))
            and (row.get("evidence") or {}).get("source_kind") in {"native_block", "native_adjacent_blocks"})


def _tied_measure(row, quote, statement, before):
    printed = list(_MOVE.finditer(quote))
    narrated = list(_MOVE.finditer(statement))
    if len(narrated) != 1:
        return None
    stated, = narrated
    chosen = [hit for hit in printed if hit.groupdict() == stated.groupdict()]
    if len(chosen) != 1 or stated.end() != len(statement):
        return None
    hit, = chosen
    if re.match(r"[-—~至到]\d", quote[hit.end():]):
        return None
    sign = -1 if re.fullmatch(_NEGATIVE, hit["verb"]) else 1
    if (not _matches_scalar(row, hit["value"], "%", sign=sign)
            or _number(stated["value"]) * sign != _number(row["value"])):
        return None
    label = hit["series"]
    metric = text(row["metric"])
    allowed = {"同比", "同比变化", "同比变化率", "同比涨幅", "同比增幅", "同比增速", "同比降幅", "同比跌幅"}
    if metric not in allowed and label not in metric:
        return None
    source = before + quote[:hit.end()]
    if _CONDITION.search(source) or _CONDITION.search(statement):
        return None
    period = text(row.get("period_text"))
    if period and (not _PERIOD.fullmatch(period) or period not in source or period not in statement):
        return None
    return source, hit


def proof(row, page, physical, digest, prepared_ref=None, *, pages=None):
    if not plausible(row) or prepared_ref is not None or physical.rotation or row["page_number"] != physical.number + 1:
        return None
    evidence = row["evidence"]
    found = _window(row, evidence, page)
    if not found or bind_quote_to_page(row["quote"], page, allow_elision=False) != evidence:
        return None
    quote, before, _ = map(text, found)
    local_prefix = _BREAK.split(before)[-1]
    matched = evidence["matched_text"]
    normalized = text(matched)
    if normalized.count(quote) != 1:
        return None
    same_block = normalized[:normalized.index(quote)]
    prefix = _BREAK.split(same_block)[-1]
    if not local_prefix.endswith(prefix) or _CONDITION.search(local_prefix):
        return None
    statement = text(row["statement"]).rstrip("。!?")
    located = _tied_measure(row, quote, statement, prefix)
    if not located:
        return None
    scoped, hit = located
    lead = scoped[:-len(hit[0])] + hit["series"]
    if (not _source_entity(row, evidence, lead, scoped) or not _supported_date(row, page, pages, lead, scoped)
            or not _supported_source(row, page, pages, lead)):
        return None
    if normalized.count(scoped) != 1:
        return None
    start = normalized.index(scoped)
    offsets = [i for i, char in enumerate(matched) for _ in text(char)]
    literal = matched[offsets[start]:offsets[start + len(scoped) - 1] + 1]
    if bind_quote_to_page(literal, page, allow_elision=False) != evidence:
        return None
    anchors = _metadata_anchors(row, page, pages, lead)
    if anchors is None or anchors and not native_source_crops(physical.parent, {
        "source_span": literal, "evidence": evidence, "metadata_anchors": anchors,
    }, pages):
        return None
    native = native_literal_lines(physical, evidence, literal)
    if not native:
        return None
    mask = None
    if not all(native_line_visibility(physical, native)):
        mask = watermarked_native_line_proof(physical, native)
        if not mask:
            return None
    return {"rule_version": VERSION, "pdf_sha256": digest, "fields": {"measure_type": "relative_change"},
            "old_measure_type": row["measure_type"], "printed_literal": literal, "printed_indicator": hit["series"],
            "evidence": evidence, "native_lines": native, "watermark_proof": mask, "metadata_anchors": anchors}
