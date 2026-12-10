"""Prove a single printed product assessment bounded by adjacent digest rows."""

import re
from functools import lru_cache

from . import native_physical_families_v3 as physical_v3
from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import _table_contaminated
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS, _PRODUCT_BY_SYMBOL
from .native_claim_bylines import _visible
from .native_driver_projection import painted_binding
from .native_original_context_v4 import _CREDIT, _INCOMPLETE, _REPRINT, _RELATED, _names
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-product-digest-rows-v4.1"
KIND = "complete_printed_product_digest_row"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_LABEL = re.compile(r"^(?P<label>[\u3400-\u9fffA-Za-z0-9]{1,12})[:：](?P<body>.+)$")
_REFERENCE = re.compile(r"目录|[·…\.]{2,}|\d$|[《》“”「」『』]|转载|引述|(?:根据|引用|援引).{1,20}(?:认为|预计|判断|观点)|(?:观点|研判|点评)[:：]")
_HORIZONTAL = .008
_CALENDAR = re.compile(r"(?<!\d)(?:1[0-2]|[1-9])月|[一二三四1-4]季度")
_NEGATED_MOVE = re.compile(r"负增长|(?:并未|尚未|未能|未见|未|不再|并非|没有)(?:明显|持续)?(?:增长|增加|下降|改善|好转|转弱|转强)")


@lru_cache(maxsize=512)
def _canonical(label):
    name = PRODUCT_SYNONYMS.get(label, PRODUCT_SYNONYMS.get(label.upper(), _PRODUCT_BY_SYMBOL.get(label.upper(), label.upper())))
    return name if name in PRODUCT_CATALOG else None


def _row(line):
    matched = _LABEL.fullmatch(line["text"])
    if not matched:
        return None
    product = _canonical(matched["label"])
    body = matched["body"]
    if (
        not product or not 5 <= len(body) <= 110
        or _REFERENCE.search(body.rstrip("。！？!?"))
        or _CREDIT.search(body) or _REPRINT.search(body)
        or _INCOMPLETE.search(body.rstrip("。！？!?"))
        or re.search(r"[:：]", body)
        or not re.search(r"[\u3400-\u9fff]", body)
    ):
        return None
    return product, body


def _support(printed, center, target):
    left, top, right, bottom = center["bbox"]
    height = bottom - top
    # Include protruding lines in the column so a wrapped continuation or
    # intervening heading cannot be skipped while looking for product rows.
    column = [
        line for line in printed if line["bbox"][0] < right - .014
        and line["bbox"][2] > left + .014
    ]
    index = column.index(center)
    if index == 0 or index == len(column) - 1:
        return None
    neighbors = column[index - 1], column[index + 1]
    if any(abs(line["bbox"][0] - left) > _HORIZONTAL for line in neighbors):
        return None
    labels = [_row(line) for line in neighbors]
    if not all(labels) or len({target, *(entry[0] for entry in labels)}) != 3:
        return None
    before, after = [line["bbox"] for line in neighbors]
    pitches = top - before[1], after[1] - top
    if (
        any(not 1.02 * height <= pitch <= 1.95 * height for pitch in pitches)
        or abs(pitches[0] - pitches[1]) > .20 * height
        or any(abs((box[3] - box[1]) - height) > .18 * height for box in (before, after))
        or before[3] > top or bottom > after[1]
    ):
        return None
    # A separate fragment on any of these baselines can be a printed page
    # pointer, a neighboring cell, or another portion of the assessment.
    for line in printed:
        if line in (*neighbors, center):
            continue
        box = line["bbox"]
        if box[0] <= max(right, before[2], after[2]) + .05 and box[2] >= left - .018 and any(
            abs(box[1] - row_box[1]) < .45 * height for row_box in (before, center["bbox"], after)
        ):
            return None
    return [neighbors[0], center, neighbors[1]]


def window(row, page, physical, target):
    """Bind the complete native row and preserve the archived quotation evidence."""
    quote = _text(row.get("quote"))
    evidence = row.get("evidence") or {}
    if (
        target not in PRODUCT_CATALOG or not 5 <= len(quote) <= 130
        or physical.rotation or physical.number + 1 != row.get("page_number")
        or page.get("page_number") != row.get("page_number")
        or evidence.get("source_kind") not in _NATIVE or row.get("attribution_kind") == "cited_source"
    ):
        return None
    printed = _paper_lines(physical)
    matches = [line for line in printed if quote in line["text"]]
    if len(matches) != 1 or _text(physical.get_text()).count(quote) != 1:
        return None
    center = matches[0]
    parsed = _row(center)
    if not parsed or parsed[0] != target or _names(parsed[1]) - {target} or _RELATED.search(parsed[1]):
        return None
    if any(
        (_REPRINT.search(line["text"]) or re.fullmatch(r"(?:目\s*录|Contents)", line["text"], re.I))
        and line["bbox"][1] < center["bbox"][1]
        for line in printed
    ):
        return None
    support = _support(printed, center, target)
    if not support or _table_contaminated({"bboxes": [line["bbox"] for line in support]}, page):
        return None
    archived = _proof(row, page, evidence)
    if not archived or not painted_binding(physical, archived, row["quote"]):
        return None
    text = center["text"]
    literal = row["quote"] if text == quote else _literal_span(text, page)
    bound = _proof({**row, "quote": literal}, page) if literal else None
    if not bound or not set(bound["block_ids"]) & set(archived["block_ids"]):
        return None
    ink = painted_binding(physical, bound, literal)
    anchors = _visible(physical, support)
    if not ink or len(ink["literal_lines"]) != 1 or not anchors:
        return None
    return literal, bound, archived, {
        "version": VERSION, "kind": KIND, "product": target, "page_number": physical.number + 1,
        "lines": anchors, "quote_lines": ink["literal_lines"],
    }


def surface(row, products=None):
    reason, initial = physical_v3.surface(row, products)
    if not initial:
        return reason, None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    quote = _text(row.get("quote"))
    archived = row["evidence"].get("matched_text") or ""
    matching = [
        line for raw in archived.splitlines() if quote in (line := _text(raw))
        and (parsed := _row({"text": line})) and parsed[0] == target
    ]
    return ("product_digest_row_candidate", initial) if len(matching) == 1 else ("no_product_digest_row", None)


def analyze(row, page, physical, products=None):
    reason, initial = surface(row, products)
    if not initial:
        return reason, None
    prior, candidate = physical_v3.analyze(row, page, physical, products)
    if candidate or prior not in {
        "physical_clause_printed_boundaries_unproved", "physical_clause_open_predicate",
        "expanded_physical_clause_has_different_role",
    }:
        return "outside_unresolved_digest_boundaries", None
    target = PRODUCT_SYNONYMS.get(row["target_product"], row["target_product"])
    resolved = window(row, page, physical, target)
    if not resolved:
        return "digest_product_boundaries_unproved", None
    if re.search(r"必要时|视情况|如有需要|视.{1,12}而定", resolved[0]):
        return "digest_product_condition_unresolved", None
    literal, bound, archived, geometry = resolved
    text = _text(literal)
    summary = _text(row.get("statement"))
    if physical_v3.missing_physical_assertion(summary, text):
        return "another_summarized_metric_lacks_printed_context", None
    final = physical_v3._reading(row, text)
    if (
        not final or any(initial[key] != final[key] for key in ("family", "assertion"))
        or initial["condition"] and initial["condition"] != final["condition"]
        or initial["period"] and initial["period"] != final["period"]
    ):
        return "digest_product_reading_changed_in_context", None
    family, action, period = final["family"], final["assertion"], final["period"]
    if not period and _CALENDAR.search(text):
        return "digest_product_period_unresolved", None
    topic = row.get("topic_slot")
    metric = "unknown"
    if action != "forecast_or_view":
        topic = "risk"
    elif family != "balance":
        if topic in {"risk", "policy", "other"}:
            topic = family
        source_sign = physical_v3._metric_sign(final["outcome"], family)
        if not _NEGATED_MOVE.search(text) and physical_v3._metric_sign(summary, family) == source_sign:
            metric = source_sign
    subject = row.get("subject")
    fields = {
        "statement": text, "quote": literal,
        "subject": subject if subject and _text(subject) in text else target,
        "topic_slot": topic, "assertion_role": action,
        "stance_type": "fundamental_driver" if action == "forecast_or_view" else "risk_watch",
        "price_direction": None, "price_implication": "unknown", "price_level": "unknown",
        "direction": "unknown", "metric_direction": metric, "condition_text": final["condition"],
        "horizon_text": period, "horizon_bucket": physical_v3._BUCKETS.get(period, "unspecified"),
        **retained_driver_fields(row, text),
    }
    if action == "forecast_or_view":
        fields["conviction"] = physical_v3._printed_conviction(final["outcome"], family)
    return "bound_complete_product_digest_row", {
        "fields": fields, "rule_version": VERSION, "admission": False,
        "source_evidence": bound, "archived_evidence": archived, "semantics": final,
        "product_scope": {"version": VERSION, "product": target, "scope": KIND, "lines": geometry["lines"]},
        "layout": geometry,
    }
