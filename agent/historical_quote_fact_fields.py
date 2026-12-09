"""Rebind one common cutoff-date wording variant to a unique native fact occurrence."""

from datetime import date
from decimal import Decimal, InvalidOperation
import re

from .bound_interval_claim import _literal_span
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text

VERSION = "historical-quote-fact-fields-v1"
_CUTOFF = re.compile(r"(?P<cue>截至|截止)(?P<month>\d{1,2})月(?P<day>\d{1,2})日[，,]")
_LEVEL = re.compile(
    r"(?P<label>[\u3400-\u9fffA-Za-z0-9]{3,65}?)"
    r"(?:为|录得|达到|报)(?P<number>\d+(?:\.\d+)?)(?P<unit>%|元/吨|万吨|吨|万手|手|亿元|天)"
)


def _text(value):
    return normalize_binding_text(value or "").rstrip("。！？")


def decision(row, evidence, page, pages):
    """Return source quotation and an equivalent scalar claim, retaining original semantics."""
    del pages
    if (
        row.get("diagnostics") != ["quote_not_found_on_page"] or evidence
        or row.get("kind") != "observed" or row.get("measure_type") != "level"
        or row.get("asof") or row.get("source_name") or row.get("source_role") not in {None, "unknown"}
        or row.get("comparison_kind") not in {None, "unknown"} or row.get("comparison_basis_text")
    ):
        return None
    original = _text(row.get("quote"))
    if _text(row.get("statement")) != original or bind_quote_to_page(row.get("quote"), page):
        return None
    cutoff = _CUTOFF.match(original)
    if not cutoff:
        return None
    try:
        # Leap-capable sentinel verifies month/day syntax without claiming a calendar year.
        date(2000, int(cutoff["month"]), int(cutoff["day"]))
    except ValueError:
        return None
    if _text(row.get("period_text")) != original[:cutoff.end() - 1]:
        return None
    level = _LEVEL.fullmatch(original[cutoff.end():])
    if not level or level["unit"] != row.get("unit"):
        return None
    scope = level["label"].removeprefix("本周").removeprefix("当日")
    subject = _text(row.get("subject"))
    metric = _text(row.get("metric"))
    expanded_metric = metric.replace("整体开工负荷", "整体装置开工负荷")
    if not subject or not metric or not scope.endswith((metric, expanded_metric)):
        return None
    # The literal subject can overlap the metric (装置开工负荷). A generic
    # suffix alone never establishes the owner.
    if not (scope.startswith(subject) or scope.replace("整体装置", "装置", 1).startswith(subject)):
        return None
    raw = _text(row.get("raw_value_text"))
    try:
        if raw not in {level["number"], level["number"] + level["unit"]} or Decimal(str(row["value"])) != Decimal(level["number"]):
            return None
    except InvalidOperation:
        return None

    alternative = ("截止" if cutoff["cue"] == "截至" else "截至") + original[2:]
    units = [block for block in page.get("blocks", ()) if block.get("bbox") and block.get("text")]
    physical = _text("".join(block["text"] for block in units))
    if physical.count(alternative) != 1 or original in physical:
        return None
    stop = physical.index(alternative) + len(alternative)
    # A short quotation must carry the entire numerical token.
    if re.match(r"(?:\d|\.|%|至\d|[-—–~～]\d|以上|以下|左右|附近)", physical[stop:]):
        return None
    quote = _literal_span(alternative, page)
    bound = bind_quote_to_page(quote, page) if quote else None
    if not bound or not bound.get("bboxes") or not bound.get("source_kind", "").startswith("native_"):
        return None
    matched = _text(bound.get("matched_text"))
    if matched.count(alternative) != 1:
        return None
    prefix = re.split(r"[。！？；;]", matched.split(alternative, 1)[0])[-1]
    if re.search(r"如果|假设|若|预计|预期|并未|不足|可能", prefix):
        return None
    return {
        "fields": {"quote": quote}, "rule": "equivalent_cutoff_wording",
        "rule_version": VERSION, "source_span": quote, "evidence": bound,
    }
