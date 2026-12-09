"""Recover a printed absolute level followed by a separate flat comparison."""

import re

from .bound_interval_claim import _window
from .historical_percentage_change import decimal, text
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _inside, _paper_lines

VERSION = "printed-flat-comparison-level-v1"
REVISION = "revision-projection-v1-printed-flat-comparison-level"
DIAGNOSTIC = "qualitative_state_cannot_have_scalar_value"
PROOF_KEY = "printed_flat_comparison_level_proof"
REVIEW_REASON = "printed_flat_comparison_level_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_flat_comparison_level_reprojection_differs"
UNPROVED = "independent_level_and_flat_comparison_not_bound_to_visible_source"
DERIVED_NULL_FIELDS = ()
REQUIRE_DIAGNOSTIC_FREE = REQUIRE_ORIGINAL_EXTRACTION = KEEP_ROW_PROOF = True

_AMOUNT = r"(?:0|[1-9]\d*)(?:\.\d+)?"
_LABEL = r"[\u4e00-\u9fff()]{2,40}?"
_FLAT = r"环比持平|与前周持平|较上周持平|与上月持平|较上月持平|较上一交易日持平"
_CLAIM = re.compile(
    rf"(?P<label>{_LABEL})(?:为|在|报)?(?P<amount>{_AMOUNT})(?P<unit>%|座|手|吨|万吨|元/公斤|元/斤|元/吨)"
    rf",(?P<flat>{_FLAT})"
)
_UNCERTAIN = re.compile(r"预计|预测|预期|估计|目标|计划|可能|若|如果|约|超过|不足|接近|至多|至少|"
                        r"变化|变动|增加|减少|下降|上升|未|没有|暂未")
_PERIOD = re.compile(r"(?:截至|截止)\d{1,2}月\d{1,2}日的一周")
_ADDITIONAL_COMPARISON = re.compile(rf",比(?:去年|上年)同期(?:增加|减少){_AMOUNT}(?:座|手|吨|万吨)(?=[。;!?])")
_COMPARISONS = {
    "环比持平": "unknown",
    "与前周持平": "wow",
    "较上周持平": "wow",
    "与上月持平": "mom",
    "较上月持平": "mom",
    "较上一交易日持平": "dod",
}


def _claim(row):
    printed = _CLAIM.fullmatch(text(row.get("quote")).rstrip("。"))
    stated = _CLAIM.fullmatch(text(row.get("statement")).rstrip("。"))
    if not printed or not stated:
        return None
    claim = printed.groupdict()
    if stated.groupdict() != claim:
        return None
    label, number, unit, flat = (claim[key] for key in ("label", "amount", "unit", "flat"))
    metric, subject = text(row.get("metric")), text(row.get("subject"))
    region = text(row.get("region"))
    if (not subject or subject not in label.replace("(", "").replace(")", "") or _UNCERTAIN.search(label)
            or metric not in (label, label.removeprefix("国内"))
            or (region and region not in label and (region, label[:2]) != ("中国", "国内"))
            or text(row.get("unit")) != unit
            or text(row.get("raw_value_text")) not in (number, number + unit)
            or decimal(row.get("value")) != decimal(number)
            or row.get("comparison_kind") != _COMPARISONS[flat]
            or text(row.get("comparison_basis_text")) not in (flat, flat.removesuffix("持平"))):
        return None
    return claim


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed" and row.get("measure_type") == "qualitative_state"
        and row.get("asof") is None and not row.get("source_name")
        and row.get("source_role") in (None, "unknown")
        and (not row.get("period_text") or _PERIOD.fullmatch(text(row["period_text"])))
        and _claim(row) is not None
    )


def proof(row, page, physical, digest, prepared_ref):
    if not plausible(row) or physical.rotation or physical.number + 1 != row.get("page_number"):
        return None
    evidence = row["evidence"]
    if not _window(row, evidence, page):
        return None
    quote = text(row["quote"]).rstrip("。")
    period = text(row.get("period_text"))
    context = period + "," + quote if period else quote
    anchor = text(evidence["matched_text"])
    if anchor.count(context) != 1:
        return None
    before, _, after = anchor.partition(context)
    if before and before[-1] not in "。;!?" or (
        after and after[0] not in "。;!?" and not _ADDITIONAL_COMPARISON.match(after)
    ):
        return None
    lines = [line for line in _paper_lines(physical)
             if any(_inside(line["bbox"], bounds) for bounds in evidence["bboxes"])]
    matches = []
    for index in range(len(lines)):
        for stop in range(index + 1, min(index + 3, len(lines)) + 1):
            span = lines[index:stop]
            if any(abs(left["bbox"][0] - right["bbox"][0]) > .012
                   or not 0 <= right["bbox"][1] - left["bbox"][3] < .025
                   for left, right in zip(span, span[1:])):
                break
            if context not in text("".join(line["text"] for line in span)):
                continue
            matches.append(span)
            break
    shortest = min((len(span) for span in matches), default=0)
    matches = [span for span in matches if len(span) == shortest]
    if len(matches) != 1 or not all(native_line_visibility(physical, matches[0])):
        return None
    return {
        "rule_version": VERSION, "claim": _claim(row), "observation_period": row.get("period_text"),
        "source_span": row["quote"], "native_lines": matches[0], "evidence": evidence,
        "fields": {"measure_type": "level", "comparison_kind": "unknown", "comparison_basis_text": None},
    }
