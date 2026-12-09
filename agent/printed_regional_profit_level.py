"""Recover a signed profit per tonne in an attributed regional survey list."""

import re

from .bound_interval_claim import _window
from .historical_percentage_change import decimal, text
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof

VERSION = "printed-regional-profit-level-v1"
REVISION = "revision-projection-v1-printed-regional-profit-level"
DIAGNOSTIC = "qualitative_state_cannot_have_scalar_value"
PROOF_KEY = "printed_regional_profit_level_proof"
REVIEW_REASON = "printed_regional_profit_level_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_regional_profit_level_reprojection_differs"
UNPROVED = "regional_profit_or_survey_not_bound_to_visible_source"
DERIVED_NULL_FIELDS = ()
REQUIRE_DIAGNOSTIC_FREE = REQUIRE_ORIGINAL_EXTRACTION = KEEP_ROW_PROOF = True

_LABEL = r"[\u4e00-\u9fff]{3,18}?(?:平均(?:吨)?[\u4e00-\u9fff]{0,2}?)?(?:盈利|利润)"
_SIGNED = r"[+-](?:0|[1-9]\d*)(?:\.\d+)?"
_ENTRY = re.compile(rf"(?P<label>{_LABEL})(?:为)?(?P<amount>{_SIGNED})元/吨")
_MEMBER = re.compile(rf"{_LABEL}[+-]?(?:0|[1-9]\d*)(?:\.\d+)?元/吨")
_PERIODS = {"本周", "上周", "本月", "上月"}
_PROFIT_STATISTIC_NAMES = {"焦炭": "吨焦"}
_WORD = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]{2,20}")
_AMBIGUOUS = re.compile(r"变化|变动|预计|预估|预期|目标|可能|若|区间|水平以上|不低于|亏损收窄|同比|环比|前值")


def _claim(row):
    quote = _ENTRY.fullmatch(text(row.get("quote")).rstrip("。"))
    period = text(row.get("period_text"))
    statement = _ENTRY.fullmatch(text(row.get("statement")).rstrip("。").removeprefix(period))
    if not quote or not statement or quote.groupdict() != statement.groupdict():
        return None
    label, amount = quote["label"], quote["amount"]
    metric, region = text(row.get("metric")), text(row.get("region"))
    if (not region or not label.startswith(region) or _AMBIGUOUS.search(label + metric)
            or metric not in (label, "吨焦盈利情况") or (metric == "吨焦盈利情况" and label != "全国平均吨焦盈利")
            or text(row.get("raw_value_text")) not in (amount, amount + "元/吨")
            or decimal(row.get("value")) != decimal(amount)):
        return None
    return quote.groupdict()


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed" and row.get("measure_type") == "qualitative_state"
        and row.get("metric_category") == "cost_profit" and text(row.get("unit")) == "元/吨"
        and row.get("comparison_kind") == "unknown" and not row.get("comparison_basis_text")
        and row.get("asof") is None and text(row.get("period_text")) in _PERIODS
        and row.get("source_role") == "data_producer" and _WORD.fullmatch(text(row.get("source_name")))
        and _WORD.fullmatch(text(row.get("subject"))) and _claim(row) is not None
    )


def proof(row, page, physical, digest, prepared_ref):
    if not plausible(row) or physical.rotation or physical.number + 1 != row.get("page_number"):
        return None
    evidence = row["evidence"]
    if not _window(row, evidence, page):
        return None
    quote = text(row["quote"]).rstrip("。")
    source = text(row["source_name"])
    period = text(row["period_text"])
    subject = text(row["subject"])
    statistic = re.escape(subject)
    if subject in _PROFIT_STATISTIC_NAMES:
        statistic += "|" + re.escape(_PROFIT_STATISTIC_NAMES[subject])
    pattern = re.compile(
        rf"(?:利润|盈利)方面,(?P<survey>{re.escape(period + source)}[\u4e00-\u9fff]{{0,18}}?调研"
        rf"[\u4e00-\u9fff]{{0,18}}(?:{statistic})[\u4e00-\u9fff]{{0,8}}(?:盈利|利润)情况),"
        r"(?P<entries>[^。!?]{8,230})。"
    )
    source_text = text(evidence["matched_text"])
    surveys = list(pattern.finditer(source_text))
    if len(surveys) != 1 or _AMBIGUOUS.search(surveys[0]["survey"]):
        return None
    survey = surveys[0]
    entries = re.split(r"[,;、]", survey["entries"])
    if entries.count(quote) != 1 or len(entries) < 2 or not all(_MEMBER.fullmatch(entry) for entry in entries):
        return None
    labels = [re.match(_LABEL, entry)[0] for entry in entries]
    if len(set(labels)) != len(labels):
        return None
    heading = native_literal_lines(physical, evidence, source_text[survey.start():survey.start("entries")])
    target = native_literal_lines(physical, evidence, row["quote"])
    if not heading or not target:
        return None
    lines = heading + target
    watermark = None
    if not all(native_line_visibility(physical, lines)):
        watermark = watermarked_native_line_proof(physical, lines)
        if not watermark:
            return None
    return {
        "rule_version": VERSION, "claim": _claim(row), "source_span": row["quote"], "survey": survey["survey"],
        "native_lines": lines, "watermark_proof": watermark, "evidence": evidence, "fields": {"measure_type": "level"},
    }
