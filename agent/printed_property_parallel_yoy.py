"""Bind a clipped property percentage to its printed cumulative YoY series."""

import re
from decimal import Decimal

from .bound_interval_claim import _window
from .historical_percentage_change import decimal, text
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof

VERSION = "printed-property-parallel-yoy-v1"
REVISION = "revision-projection-v1-printed-property-parallel-yoy"
DIAGNOSTIC = "comparison_basis_text_not_in_bound_evidence"
PROOF_KEY = "printed_property_parallel_yoy_proof"
REVIEW_REASON = "printed_property_parallel_yoy_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_property_parallel_yoy_reprojection_differs"
UNPROVED = "printed_property_period_owner_or_return_unproved"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_DIAGNOSTIC_FREE = True
KEEP_ROW_PROOF = True

_ALIASES = {
    "开发投资": {"房地产开发投资", "开发投资", "房地产"},
    "新开工面积": {"房地产新开工面积", "房屋新开工面积", "新开工面积"},
    "施工面积": {"房地产施工面积", "房屋施工面积", "施工面积"},
    "竣工面积": {"房地产竣工面积", "房屋竣工面积", "竣工面积"},
    "销售面积": {"房地产销售面积", "商品房销售面积", "销售面积"},
    "销售额": {"房地产销售额", "商品房销售额", "销售额"},
}
_LABEL = r"(?:房地产开发投资|开发投资|(?:房地产|房屋)?(?:新开工面积|施工面积|竣工面积)|(?:房地产|商品房)?(?:销售面积|销售额))"
_NUM = r"(?:[1-9]\d{0,2}|0)(?:\.\d{1,4})?"
_PERIOD = r"(?:20\d{2}年)?1[-—–~至](?:[2-9]|1[012])月份?"
_CHANGE = rf"{_LABEL}(?:同比)?[+-]{_NUM}%"
_LIST = re.compile(rf"(?P<period>{_PERIOD})(?P<lead>{_LABEL})同比[+-]{_NUM}%(?:、{_CHANGE}){{1,5}}")
_ITEM = re.compile(rf"(?P<label>{_LABEL})(?:同比)?(?P<value>[+-]{_NUM})%")
_QUOTE = re.compile(rf"(?P<label>{_LABEL})(?P<value>[+-]{_NUM})%")
_SENTENCE = re.compile(r"[。;!?]")
_UNCERTAIN = re.compile(r"预计|预期|预测|假设|若|约|可能|或将|不足|附近")
_LEADER = {"房地产开发投资", "房屋竣工面积", "房地产竣工面积", "商品房销售面积", "房屋施工面积",
           "房屋新开工面积", "房地产施工面积", "房地产新开工面积"}
_STATED = re.compile(rf"(?P<period>{_PERIOD})[,，]?(?P<label>{_LABEL})同比(?P<verb>下降|减少|增长|上升|变动)"
                     rf"(?P<value>[+-]?{_NUM})%")


def _period(value):
    return re.sub(r"[-—–~至]", "-", text(value)).removesuffix("份")


def _metric_name(label):
    return next((name for name, aliases in _ALIASES.items() if label in aliases), None)


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed" and row.get("measure_type") == "relative_change"
        and row.get("comparison_kind") == "yoy" and row.get("comparison_basis_text") == "同比"
        and row.get("unit") == "%" and row.get("asof") is None
        and row.get("source_role") in {None, "unknown"} and not row.get("source_name") and not row.get("region")
        and re.fullmatch(_PERIOD, text(row.get("period_text"))) and _QUOTE.fullmatch(text(row.get("quote")).rstrip("。"))
        and _STATED.fullmatch(text(row.get("statement")).rstrip("。"))
        and (row.get("evidence") or {}).get("source_kind") == "native_block"
    )


def _span(raw, start, end):
    offsets = [index for index, char in enumerate(raw) for _ in text(char)]
    return raw[offsets[start]:offsets[end - 1] + 1]


def decide(row):
    if not plausible(row):
        return None
    old = row["evidence"]["matched_text"]
    source = text(old)
    old_quote = _QUOTE.fullmatch(text(row["quote"]).rstrip("。"))
    statement = _STATED.fullmatch(text(row["statement"]).rstrip("。"))
    metric = _metric_name(old_quote["label"])
    if (not metric or _metric_name(statement["label"]) != metric or text(row["subject"]) not in _ALIASES[metric]
            or text(row["metric"]) not in {"同比变化", "同比变化率", "累计同比变化", "同比变动", "同比跌幅",
                                           "同比降幅", metric + "同比变化", metric + "同比降幅"}):
        return None
    expected = Decimal(old_quote["value"])
    stated = Decimal(statement["value"])
    if statement["verb"] in {"下降", "减少"}:
        if stated <= 0:
            return None
        stated = -stated
    if statement["verb"] in {"增长", "上升"} and stated <= 0:
        return None
    if (stated != expected or expected != decimal(row.get("value"))
            or decimal(text(row.get("raw_value_text")).removesuffix("%")) not in {expected, abs(expected)}):
        return None
    matches = []
    for match in _LIST.finditer(source):
        period = _period(match["period"])
        if (match["lead"] not in _LEADER or period != _period(statement["period"]) or period != _period(row["period_text"])
                or _UNCERTAIN.search(_SENTENCE.split(source[:match.start()])[-1])
                or match.end() < len(source) and source[match.end()] not in "。,;!?"):
            continue
        components = list(_ITEM.finditer(match[0][match.end("period") - match.start():]))
        metrics = [_metric_name(component["label"]) for component in components]
        if None in metrics or len(metrics) != len(set(metrics)):
            continue
        chosen = [component for component in components if _metric_name(component["label"]) == metric]
        if len(chosen) == 1 and chosen[0]["label"] == old_quote["label"] and chosen[0]["value"] == old_quote["value"]:
            matches.append(match)
    if len(matches) != 1:
        return None
    match, = matches
    return _span(old, match.start(), match.end()), {"printed_period": match["period"], "metric": metric,
                                                  "printed_value": old_quote["value"] + "%"}


def proof(row, page, physical, digest, prepared_ref=None):
    if prepared_ref is not None or physical.rotation or row["page_number"] != physical.number + 1:
        return None
    candidate = decide(row)
    if not candidate or not _window(row, row["evidence"], page):
        return None
    literal, fields = candidate
    if bind_quote_to_page(literal, page, allow_elision=False) != row["evidence"]:
        return None
    native = native_literal_lines(physical, row["evidence"], literal)
    if not native:
        return None
    mask = None
    if not all(native_line_visibility(physical, native)):
        mask = watermarked_native_line_proof(physical, native)
        if not mask:
            return None
    return {**fields, "rule_version": VERSION, "pdf_sha256": digest, "fields": {"quote": literal},
            "printed_basis": "同比", "native_lines": native, "watermark_proof": mask,
            "evidence": row["evidence"], "old_quote": row["quote"]}
