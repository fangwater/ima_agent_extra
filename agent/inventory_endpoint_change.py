"""Bind two printed inventory levels to a dated, regional source paragraph."""

from datetime import date
from decimal import Decimal, InvalidOperation
import re

import pymupdf

from .historical_quote_locator import _indexed_text, _source_blocks
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text

VERSION = "inventory-endpoint-change-source-v1"
DIAGNOSTIC = "decimal_differs_from_raw_value_text"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_NUM = r"\d+(?:\.\d+)?"
_UNIT = r"(?:万吨|吨)"
_DIRECTION = r"(?:增加|减少|上升|下降|增|减|升|降)"
_FULL_DATE = r"(?:19|20)\d{2}年\d{1,2}月\d{1,2}日"
_SHORT_DATE = r"\d{1,2}月\d{1,2}日"
_TITLE = re.compile(r"(?:\d+(?:\.\d+){0,3})?(?P<product>[\u3400-\u9fff]{2,12})库存")
_SUMMARY = re.compile(
    rf"(?P<source>[A-Za-z][A-Za-z0-9]{{1,20}}|[\u3400-\u9fff]{{2,16}})统计显示[,，]"
    rf"(?P<end_date>{_FULL_DATE})(?:中国|国内)主要市场(?P<product>[\u3400-\u9fff]{{2,12}})库存合计"
    rf"(?P<total_end>{_NUM})(?P<unit>{_UNIT})[,，]较(?P<start_date>(?:{_FULL_DATE}|{_SHORT_DATE}))的"
    rf"(?P<total_start>{_NUM})(?P=unit)(?P<total_direction>{_DIRECTION})(?P<total_delta>{_NUM})(?P=unit)。(?:其中)"
)
_ENDPOINT = (
    rf"由(?P<start_level>(?P<start>{_NUM})(?P<unit>{_UNIT}))(?P<direction>{_DIRECTION})"
    rf"至(?P<end_level>(?P<end>{_NUM})(?P=unit))"
)
_CITY = re.compile(rf"(?P<city>[\u3400-\u9fff]{{2,8}}?)(?:库存)?(?P<endpoints>{_ENDPOINT})")
_OTHER = re.compile(r"(?:[\u3400-\u9fff]{2,8}[、])+(?:[\u3400-\u9fff]{2,8})等(?:其他|其余)地区库存持平")
_INTRO = re.compile(r"(?:期货|持仓|净空|净多|仓单|成交|原材料|原料|价格)")
_GROWTH = frozenset({"增加", "上升", "增", "升"})


def candidate(row):
    return bool(
        row.get("item_type") == "fact"
        and row.get("review_status") == "needs_code_repair"
        and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed"
        and row.get("measure_type") == "absolute_change"
        and row.get("metric_category") == "inventory"
        and row.get("source_role") == "data_producer"
        and row.get("source_name")
        and row.get("comparison_kind") == "explicit_reference"
        and row.get("unit") in {"万吨", "吨"}
        and (row.get("evidence") or {}).get("source_kind") in _NATIVE
        and _CITY.fullmatch(normalize_binding_text(row.get("quote") or ""))
    )


def _text(value):
    return normalize_binding_text(value or "")


def _decimal(value):
    if not isinstance(value, (str, int, Decimal)) or type(value) is bool:
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _date(text, assumed_year=None):
    match = re.fullmatch(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日", text)
    if not match:
        return None
    year, month, day = match.groups()
    if year is None and assumed_year is None:
        return None
    try:
        return date(int(year or assumed_year), int(month), int(day))
    except ValueError:
        return None


def _agrees_with_direction(delta, direction):
    return delta > 0 if direction in _GROWTH else delta < 0


def _line_text(line):
    return _text(_indexed_text([line])[0])


def _paper_lines(page):
    lines = [(block, line) for block, lines in _source_blocks(page)
             for line in lines if _line_text(line)]
    return sorted(lines, key=lambda item: (item[1]["bbox"][1], item[1]["bbox"][0]))


def _joins(upper, lower, *, first=False):
    a, b = pymupdf.Rect(upper["bbox"]), pymupdf.Rect(lower["bbox"])
    height = min(a.height, b.height)
    overlap = min(a.x1, b.x1) - max(a.x0, b.x0)
    indent = 2.5 * height if first else .5 * height
    return (height > 0 and max(a.height, b.height) <= 1.3 * height
            and 0 < b.y0 - a.y1 <= 1.3 * height and abs(a.x0 - b.x0) <= indent
            and overlap >= .8 * min(a.width, b.width))


class _PaperSpan:
    def __init__(self, page, lines):
        self.page = page
        self.lines = lines
        self.raw, _, self.positions = _indexed_text([line for _, line in lines])
        glyphs = [(i, _text(char)) for i, char in enumerate(self.raw)]
        self.text = "".join(glyph for _, glyph in glyphs)
        self.offsets = [i for i, glyph in glyphs for _ in glyph]

    def anchor(self, start, end):
        first, stop = self.offsets[start], self.offsets[end - 1] + 1
        boxes = {}
        for index in range(first, stop):
            position = self.positions[index]
            if position is not None and _text(self.raw[index]):
                line, bounds = position
                boxes.setdefault(line, pymupdf.Rect()).include_rect(bounds)
        width, height = self.page.rect.width, self.page.rect.height
        # Crop each physical line independently to keep neighboring columns out.
        crop = "".join(self.page.get_textbox((b.x0 - .2, b.y0 - .2, b.x1 + .2, b.y1 + .2)) for b in boxes.values())
        if _text(crop) != self.text[start:end]:
            return None
        return {
            "page_number": self.page.number + 1, "text": self.raw[first:stop],
            "bboxes": [[round(b.x0 / width, 8), round(b.y0 / height, 8),
                        round(b.x1 / width, 8), round(b.y1 / height, 8)] for b in boxes.values()],
            "native_block_numbers": list(dict.fromkeys(self.lines[line][0] for line in boxes)),
        }


def _contains(outer, inner):
    return all(outer[i] - .00002 <= inner[i] for i in (0, 1)) and all(inner[i] <= outer[i] + .00002 for i in (2, 3))


def _visible_source(page, source):
    width, height = page.rect.width, page.rect.height
    boxes = [pymupdf.Rect(a * width, b * height, c * width, d * height) for a, b, c, d in source["bboxes"]]
    return not any(
        (span["type"] not in {0, 1} or span["opacity"] != 1)
        and any(box.intersects(span["bbox"]) for box in boxes)
        for span in page.get_texttrace()
    )


def _paragraphs(page, source_name):
    lines = _paper_lines(page)
    for title_index, title_line in enumerate(lines[:-1]):
        title = _TITLE.fullmatch(_line_text(title_line[1]))
        if not title or _INTRO.search(title["product"]):
            continue
        first_index = title_index + 1
        first = lines[first_index][1]
        title_box, first_box = pymupdf.Rect(title_line[1]["bbox"]), pymupdf.Rect(first["bbox"])
        if (not _line_text(first).startswith(source_name + "统计显示")
                or not 0 < first_box.y0 - title_box.y1 <= 2 * title_box.height
                or not 0 <= first_box.x0 - title_box.x0 <= .16 * page.rect.width):
            continue
        body = [lines[first_index]]
        for entry in lines[first_index + 1:first_index + 8]:
            if not _joins(body[-1][1], entry[1], first=len(body) == 1):
                break
            body.append(entry)
        for stop in range(1, len(body) + 1):
            span = _PaperSpan(page, body[:stop])
            summary = _SUMMARY.match(span.text)
            if (summary and summary["product"] == title["product"] and summary["source"] == source_name
                    and span.text.endswith("。")):
                yield _PaperSpan(page, [title_line]), span, summary
                break


def _city_segments(paragraph, start):
    """Only distinct complete city clauses, optionally ending in a flat-other-regions note."""
    end = len(paragraph) - 1
    offset = start
    members = {}
    for clause in re.split(r"[,，;；]", paragraph[start:end]):
        match = _CITY.fullmatch(clause)
        if match:
            if match["city"] in members or _INTRO.search(match["city"]):
                return None
            members[match["city"]] = (offset, match)
        elif offset + len(clause) != end or not _OTHER.fullmatch(clause):
            return None
        offset += len(clause) + 1
    return members if len(members) >= 2 else None


def _anchored_row(row, section, paragraph, summary, evidence):
    product = summary["product"]
    quote = _CITY.fullmatch(_text(row["quote"]))
    city = quote["city"]
    if (row.get("unit") != summary["unit"] or quote["unit"] != summary["unit"]
            or _text(row.get("subject")) != city + product
            or _text(row.get("metric")) != city + product + "库存变化"
            or row.get("region") not in {None, "", city}
            or _text(row.get("statement")).rstrip("。") != city + product + "库存" + quote["endpoints"]
            or _text(row.get("comparison_basis_text")) != "由" + quote["start"] + quote["unit"] + quote["direction"] + "至"):
        return None
    members = _city_segments(paragraph.text, summary.end())
    if not members or city not in members:
        return None
    offset, item = members[city]
    if item[0] != quote[0] or paragraph.text.count(item[0]) != 1:
        return None
    end_day = _date(summary["end_date"])
    start_day = _date(summary["start_date"], end_day.year) if end_day else None
    if (not start_day or not end_day or start_day >= end_day
            or str(row.get("asof")) != end_day.isoformat() or _date(_text(row.get("period_text"))) != end_day):
        return None
    total_delta = Decimal(summary["total_end"]) - Decimal(summary["total_start"])
    if abs(total_delta) != Decimal(summary["total_delta"]) or not _agrees_with_direction(total_delta, summary["total_direction"]):
        return None
    first, last = Decimal(item["start"]), Decimal(item["end"])
    change = last - first
    old_value_text = _text(row.get("raw_value_text"))
    if (not _agrees_with_direction(change, item["direction"]) or _decimal(row.get("value")) != change
            or old_value_text not in {item["start"], item["end"]} or Decimal(old_value_text) == change):
        return None

    def anchored(group):
        first_offset, last_offset = item.span(group)
        return paragraph.anchor(offset + first_offset, offset + last_offset)

    anchors = {
        "section": section.anchor(0, len(section.text)),
        "source": paragraph.anchor(*summary.span("source")),
        "comparison_header": paragraph.anchor(0, summary.end()),
        "paragraph": paragraph.anchor(0, len(paragraph.text)),
        "clause": paragraph.anchor(offset, offset + len(item[0])),
        "region": anchored("city"),
        "raw_endpoints": anchored("endpoints"),
        "start_date": paragraph.anchor(*summary.span("start_date")),
        "end_date": paragraph.anchor(*summary.span("end_date")),
        "start": anchored("start_level"), "end": anchored("end_level"), "direction": anchored("direction"),
    }
    if any(anchor is None for anchor in anchors.values()) or any(
        not any(_contains(outer, box) for outer in evidence["bboxes"]) for box in anchors["clause"]["bboxes"]
    ) or not _visible_source(paragraph.page, anchors["paragraph"]):
        return None
    return {
        "rule_version": VERSION, "page_number": paragraph.page.number + 1, "coordinate_system": "display_normalized_top_left",
        "section": anchors["section"], "source": {**anchors["source"], "role": row["source_role"]},
        "region": anchors["region"], "product": product, "direction": anchors["direction"],
        "comparison_header": anchors["comparison_header"], "paragraph": anchors["paragraph"], "clause": anchors["clause"],
        "dates": {"start": anchors["start_date"], "end": anchors["end_date"],
                  "start_year_explicit": "年" in summary["start_date"]},
        "start": {"printed_amount": item["start"], "unit": item["unit"], "value": str(first),
                  "date": start_day.isoformat(), "anchor": anchors["start"]},
        "end": {"printed_amount": item["end"], "unit": item["unit"], "value": str(last),
                "date": end_day.isoformat(), "anchor": anchors["end"]},
        "calculation": {"operation": "end_minus_start", "value": str(change), "unit": item["unit"], "printed": False},
        "raw_endpoint_text": anchors["raw_endpoints"]["text"],
        "endpoint_anchor": anchors["raw_endpoints"], "archived_evidence": evidence,
        "admission": False,
    }


def prove(row, route_page, physical_page):
    """Locate both endpoints in the printed inventory source, without changing the claim."""
    number = row.get("page_number")
    if (not candidate(row) or physical_page.rotation or number != physical_page.number + 1
            or number != route_page.get("page_number")):
        return None
    evidence = row["evidence"]
    if (bind_quote_to_page(row["quote"], route_page) != evidence
            or _text(physical_page.get_text(sort=True)).count(_text(row["quote"])) != 1):
        return None
    matches = [proof for section, paragraph, summary in _paragraphs(physical_page, _text(row["source_name"]))
               if (proof := _anchored_row(row, section, paragraph, summary, evidence))]
    return matches[0] if len(matches) == 1 else None
