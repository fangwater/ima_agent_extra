"""Verify dated, method-specific stainless cold-rolled cost estimates."""

from decimal import Decimal, InvalidOperation
import re

import pymupdf

from .luna_digest_v2_router import (
    _native_column_flows, _normalized_chain_map, bind_quote_to_page, normalize_binding_text,
)
from .paths import local_path, sha256
from .prepare import _bbox
from .quote_claim_recovery import _ESCAPED_BREAK

VERSION = "historical-stainless-cost-levels-v1"
_DAY = r"(?:1[0-2]|[1-9])月(?:3[01]|[12]\d|[1-9])日"
_METHOD = r"(?:短流程工艺冶炼304冷轧成本|外购高镍铁工艺冷轧成本)"
_NUMBER = r"\d+(?:\.\d+)?"
_FRAME = re.compile(
    rf"(?P<date>截至{_DAY})，(?P<first>{_METHOD})(?P<value1>{_NUMBER})元/吨、"
    rf"周环比(?:上调|下调){_NUMBER}元/吨，(?P<second>{_METHOD})(?P<value2>{_NUMBER})元/吨、"
    rf"(?:上调|下调){_NUMBER}元/吨"
)


def _text(value):
    return normalize_binding_text(_ESCAPED_BREAK.sub("", value or "")).translate(str.maketrans({",": "，", ";": "；"}))


def _overlap(box, other):
    width = max(0, min(box[2], other[2]) - max(box[0], other[0]))
    height = max(0, min(box[3], other[3]) - max(box[1], other[1]))
    area = (box[2] - box[0]) * (box[3] - box[1])
    return area > 0 and width * height >= area * .5


def decision(row, candidate, pages, declared_page):
    """Prove one estimate and quote the complete original paired-cost sentence."""
    number = candidate.get("page_number")
    if (declared_page not in pages or number not in pages or candidate.get("layer") != "native_pdf"
            or not candidate.get("active_edition") or not candidate.get("bboxes")
            or row.get("kind") != "estimate" or row.get("measure_type") != "level"
            or row.get("metric") != "成本" or row.get("metric_category") != "cost_profit"
            or row.get("unit") != "元/吨" or row.get("comparison_kind") != "unknown"
            or row.get("comparison_basis_text") or row.get("asof") or row.get("source_name")
            or row.get("source_role") != "unknown" or set(row.get("diagnostics") or ()) != {"quote_not_found_on_page"}):
        return None
    literal = candidate["text"]
    source = _text(literal).rstrip("。；")
    quote = _text(row.get("quote")).rstrip("。；")
    match = _FRAME.fullmatch(source)
    if not match or not quote or source.count(quote) != 1 or match["first"] == match["second"]:
        return None
    subject = _text(row.get("subject"))
    if subject not in {match["first"], match["second"]} or _text(row.get("period_text")) != match["date"]:
        return None
    value = match["value1"] if subject == match["first"] else match["value2"]
    try:
        if Decimal(str(row.get("value"))) != Decimal(value) or _text(row.get("raw_value_text")) not in {value, value + "元/吨"}:
            return None
    except InvalidOperation:
        return None
    statement = _text(row.get("statement")).rstrip("。")
    if not re.fullmatch(rf"(?:{match['date']}，)?{re.escape(subject)}为{re.escape(value)}元/吨", statement):
        return None
    anchored = bind_quote_to_page(literal, pages[number])
    if (not anchored or not anchored["source_kind"].startswith("native_") or anchored.get("quote_normalization")
            or not anchored.get("bboxes") or not all(
                any(_overlap(box, other) for other in anchored["bboxes"]) for box in candidate["bboxes"]
            )):
        return None
    return {"rule": VERSION, "fields": {"quote": literal}, "page_number": number, "evidence": anchored,
            "source_span": literal, "physical_candidate": candidate}


def _source_frames(blocks, number):
    blocks = [b for b in blocks if b.get("id") and b.get("bbox") and b.get("text")]
    flows = _native_column_flows(blocks)
    represented = {unit["id"] for flow in flows for unit in flow}
    for flow in [*flows, *[[block] for block in blocks if block["id"] not in represented]]:
        content, offsets, raw = _normalized_chain_map(flow, "binding")
        source = _text(content)
        if len(source) != len(content):
            continue
        for match in _FRAME.finditer(source):
            start, end = match.span()
            if start and source[start - 1] not in "。！？；":
                continue
            if end < len(source):
                if source[end] not in "。；":
                    continue
                end += 1
            used = list(dict.fromkeys(unit for unit, _ in offsets[start:end]))
            yield {"page_number": number, "layer": "native_pdf", "bboxes": [flow[i]["bbox"] for i in used],
                   "source_unit": [flow[i]["id"] for i in used],
                   "text": raw[offsets[start][1]:offsets[end - 1][1] + 1]}


def _select(row, candidates, pages):
    declared = row.get("page_number")
    quote = _text(row.get("quote")).rstrip("。；")
    relevant = [candidate for candidate in candidates if quote and quote in _text(candidate["text"])]
    if len(relevant) != 1:
        return None
    found = relevant[0]
    return decision(row, {**found, "active_edition": found["page_number"] in pages}, pages, declared)


def decide_on_page(row, page, active_pages):
    """Check the complete frame from the current prepared page, with no page move."""
    number = page["page_number"]
    if number != row.get("page_number") or active_pages.get(number) != page:
        return None
    return _select(row, _source_frames(page.get("blocks", ()), number), active_pages)


class OriginalCostIndex:
    """Index complete paired-cost frames once per checksum-verified physical PDF."""

    def __init__(self, document):
        self.frames = []
        for page in document:
            blocks = [{"id": f"pdf-b{b[5]}", "bbox": _bbox(b[:4], page), "text": b[4]}
                      for b in page.get_text("blocks", sort=False) if b[6] == 0 and b[4].strip()]
            self.frames.extend(_source_frames(blocks, page.number + 1))

    @classmethod
    def from_pdf(cls, path, expected_sha256):
        source = local_path(path)
        if sha256(source) != expected_sha256:
            raise ValueError("Cold-rolled cost source checksum differs")
        with pymupdf.open(source) as document:
            return cls(document)

    def decide(self, row, active_pages):
        """Check a unique original-PDF frame, including possible active-page relocation."""
        return _select(row, self.frames, active_pages)
