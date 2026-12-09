"""Recognize a standalone operating-rate level printed beside a signed note."""

from decimal import Decimal
import re

from .bound_interval_claim import _window
from .historical_percentage_change import decimal, text

VERSION = "printed-operating-rate-level-v1"
REVISION = "revision-projection-v1-printed-operating-rate-level"
DIAGNOSTIC = "rate_change_requires_percentage_points_or_bp"
PROOF_KEY = "printed_operating_rate_level_proof"
REVIEW_REASON = "printed_operating_rate_level_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_operating_rate_level_reprojection_required"
DERIVED_NULL_FIELDS = ()
UNPROVED = "operating_rate_level_not_bound_on_original_page"

_NUMBER = r"\d+(?:\.\d+)?"
_LABEL = r"[\u4e00-\u9fff0-9]{0,20}(?:开工率|产能利用率)"
_SOURCE = re.compile(
    rf"(?P<label>{_LABEL})(?:为|报|录得)?(?P<level>{_NUMBER})"
    rf"(?:%(?P<after>\([+-]{_NUMBER}\))|(?P<before>\([+-]{_NUMBER}\))%)"
)
_STATEMENT = re.compile(rf"(?P<label>{_LABEL})(?:为|报|录得)?(?P<level>{_NUMBER})%")
_MODAL = re.compile(r"预计|预测|预期|估计|假设|若|如果|将|目标|计划|推算|可能|有望")


def _span(value):
    return text(value).rstrip("。")


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and DIAGNOSTIC in (row.get("diagnostics") or ())
        and row.get("kind") == "observed" and row.get("metric_category") == "operating_rate"
        and row.get("measure_type") == "rate_change" and text(row.get("unit")) == "%"
        and _SOURCE.fullmatch(_span(row.get("quote"))) is not None
        and _STATEMENT.fullmatch(_span(row.get("statement"))) is not None
    )


def decision(row, evidence, page):
    if not plausible(row) or row.get("page_number") != page.get("page_number"):
        return None
    source = _SOURCE.fullmatch(_span(row["quote"]))
    stated = _STATEMENT.fullmatch(_span(row["statement"]))
    level = Decimal(source["level"])
    note = source["before"] or source["after"]
    label = source["label"]
    if (label != stated["label"] or label != text(row.get("metric"))
            or _MODAL.search(label) or not 0 <= level <= 100 or Decimal(stated["level"]) != level
            or text(row.get("raw_value_text")).removesuffix("%") != source["level"]
            or decimal(row.get("value")) != level or row.get("comparison_kind") not in (None, "unknown")
            or text(row.get("comparison_basis_text")) not in ("", note)):
        return None
    window = _window(row, evidence, page)
    if not window:
        return None
    quote = _span(row["quote"])
    before, _, after = text(evidence["matched_text"]).partition(quote)
    if (before and before[-1] not in "、:;,。!?" or after and after[0] not in "、:;,。!?"):
        return None
    # Verify subject and observation metadata in the part of the paragraph introducing this statistic.
    section = re.split(r"[。!?]", before)[-1]
    product = text(row.get("canonical_product"))
    scope = re.sub(r"(?:开工率|产能利用率)$", "", label)
    subject = text(row.get("subject"))
    if (not product or not subject or product not in section + quote
            or subject not in {product, scope, product + scope}
            or _MODAL.search(re.split(r"[;,]", section.rstrip(","))[-1])
            or any(text(row.get(key)) and text(row[key]) not in section + quote
                   for key in ("period_text", "source_name"))
            or row.get("asof")):
        return None
    return {
        "rule_version": VERSION, "rule": "printed_operating_rate_level_with_separate_signed_note",
        "fields": {"measure_type": "level", "comparison_kind": "unknown", "comparison_basis_text": None},
        "source_span": row["quote"], "require_verbatim_crop": True, "evidence": evidence,
        "require_full_matched_text": True,
        "printed_level": source["level"] + "%", "uninterpreted_signed_note": note,
    }
