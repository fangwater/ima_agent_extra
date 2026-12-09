"""Bind a market participant's physical premises in two adjacent, explicitly attributed paragraphs."""
import re

import pymupdf

from . import market_side_attribution as market
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import bind_quote_to_page
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import MARKET_SIDE_ATTRIBUTION, UNPROVEN

VERSION = "reported-physical-side-v1"
REVIEW_REASON = "reported_physical_premises_other_fields_pending"
_PHYSICAL = re.compile(
    r"(?:宏观预期(?:边际)?(?:转差|转好|不确定|改善|走弱)|"
    r"(?:供应|供给|产量|需求|消费|库存)(?:端)?(?:小幅|持续|明显|季节性)?"
    r"(?:增加|减少|回升|回落|趋弱|偏弱|转弱|转强|旺盛|平淡)|"
    r"(?:需求|消费)(?:处于|进入|正处于)?(?:季节性)?(?:淡季|旺季)|"
    r"(?:供应的|供给的|产量的)?(?:减产|增产)幅度(?:或|可能)?(?:不及|超出)预期)"
)
_PRICE_OR_ROLE = re.compile(r"价|盘面|做多|做空|看涨|看跌|将涨|将跌|利多|利空|看多|看空|震荡|反弹|回调|支撑|压制|预测涨|预测跌|区间|建议|我们|笔者|引用")
_END = "。！？"
_BREAK = re.compile(r"[，,、；;。]")
_SECTION = re.compile(r"(?:行业如何|市场如何|供需如何)[？?]|(?:基本面分析|市场分析|操作建议|行情回顾|风险提示)[：:]")
_DATED = re.compile(r".{1,22}[|｜]\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?")


def premises(row):
    if (row.get("review_status") not in {"ready_for_review", "needs_code_repair"}
            or row.get("review_reason") == REVIEW_REASON
            or row.get("stance_type") != "fundamental_driver"
            or row.get("topic_slot") not in {"supply", "demand", "inventory", "other"}
            or row.get("attribution_kind") not in {"author", "cited_source"}
            or row.get("strategy_action") not in {None, "none"}
            or row.get("assertion_role") != "forecast_or_view"
            or row.get("price_direction") not in {"up", "down", "range", "flat"}
            or row.get("price_implication") not in {"unknown", "bearish", "bullish", "neutral", "range"}
            or row.get("target_product") not in PRODUCT_CATALOG
            or UNPROVEN not in (row.get("diagnostics") or ())
            or (row.get("evidence") or {}).get("source_kind") not in market._NATIVE
            or any(row.get(field) for field in (
                "condition_text", "entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg"))):
        return None
    quote = market._compact(row.get("quote"))
    label = market._labels(row).match(quote)
    if (not label or not label["product"] or not quote.endswith("。")
            or not row.get("statement") or _PRICE_OR_ROLE.search(market._compact(row["statement"]))):
        return None
    role = quote[:label.end("side")]
    if row.get("attribution_name") and market._compact(row["attribution_name"]) not in {role, label["side"]}:
        return None
    clauses = _BREAK.split(quote[label.end():-1])
    if not clauses or not all(_PHYSICAL.fullmatch(clause) for clause in clauses):
        return None
    return role, label["side"], clauses


def _native_lines(page):
    """Read text blocks in paper order, regardless of PDF insertion order."""
    blocks = [(tuple(block[:4]), text) for block in page.get_text("blocks")
              if block[6] == 0 and (text := market._compact(block[4]))]
    return sorted(blocks, key=lambda block: (block[0][1], block[0][0]))


def _same_column(first, second):
    upper, lower = first[0], second[0]
    upper_height, lower_height = upper[3] - upper[1], lower[3] - lower[1]
    height = min(upper_height, lower_height)
    return (height > 0 and max(upper_height, lower_height) <= 1.3 * height
            and abs(upper[0] - lower[0]) <= height
            and 0 <= lower[1] - upper[3] <= 1.6 * height)


def _isolated_text(page, line):
    (x0, y0, x1, y1), text = line
    return market._compact(page.get_textbox((x0 - .35, y0 - .35, x1 + .35, y1 + .35))) == text


def _page_number_footer(page, line):
    """Only a standalone, matching page number can be skipped at the foot."""
    box, text = line
    return (text == str(page.number + 1) and box[1] > .9 * page.rect.height
            and box[0] > .75 * page.rect.width)


def _issue_header(page, lines):
    headers = [line for line in lines if line[0][1] < .1 * page.rect.height and _DATED.fullmatch(line[1])]
    return headers[0] if len(headers) == 1 else None


def _first_next_page_line(page, lines, active_pages):
    next_number = page.number + 2
    if next_number not in active_pages or next_number > len(page.parent):
        return None
    next_page = page.parent[next_number - 1]
    if next_page.rotation or next_page.rect != page.rect:
        return None
    next_lines = _native_lines(next_page)
    header = _issue_header(page, lines)
    if header is None or header != _issue_header(next_page, next_lines) or next_lines[0] != header:
        return None
    first_body = next((line for line in next_lines[1:] if not _page_number_footer(next_page, line)), None)
    if first_body is None or first_body[0][1] < header[0][3]:
        return None
    return next_page, first_body


def _boundary_receipt(page, line):
    return {"page_number": page.number + 1, "text": line[1], "bbox": list(line[0])}


def _next_section(page, lines, paragraph_end, active_pages):
    end_box = lines[paragraph_end][0]
    height = end_box[3] - end_box[1]
    next_line = next((line for line in lines[paragraph_end + 1:] if not _page_number_footer(page, line)), None)
    if next_line is not None:
        if next_line[0][1] - end_box[3] < height:
            return None
    else:
        if end_box[1] < .85 * page.rect.height:
            return None
        continuation = _first_next_page_line(page, lines, active_pages)
        if continuation is None:
            return None
        page, next_line = continuation
    box, text = next_line
    if not _SECTION.fullmatch(text) or abs(box[0] - end_box[0]) > height or not _isolated_text(page, next_line):
        return None
    return _boundary_receipt(page, next_line)


def _quote_indices(page, lines, bboxes):
    scale = (page.rect.width, page.rect.height, page.rect.width, page.rect.height)
    indices = []
    for box in bboxes:
        coordinates = [value * unit for value, unit in zip(box, scale)]
        matches = [index for index, (rect, _) in enumerate(lines)
                   if all(abs(a - b) <= .5 for a, b in zip(rect, coordinates))]
        if len(matches) != 1:
            return []
        indices.append(matches[0])
    return indices


def _has_overlapping_text(lines, first, last):
    return any(min(other[3], box[3]) - max(other[1], box[1]) > .35 * (box[3] - box[1])
               for other, _ in lines[:first] + lines[last + 1:]
               for box, _ in lines[first:last + 1])


def _opposite_paragraph(lines, opposite_start, own_start, own_end):
    if opposite_start < own_start:
        return lines[opposite_start:own_start]
    if opposite_start != own_end + 1:
        return []
    opposite = [lines[opposite_start]]
    for line in lines[opposite_start + 1:opposite_start + 6]:
        if opposite[-1][1].endswith(tuple(_END)) or not _same_column(opposite[-1], line):
            break
        opposite.append(line)
    return opposite


def _paragraph_pair(row, page, selected, quote, own_side, active_pages):
    lines = _native_lines(page)
    indices = _quote_indices(page, lines, selected)
    if not indices:
        return None
    own_start, own_end = indices[0], indices[-1]
    if (indices != list(range(own_start, own_end + 1))
            or "".join(lines[index][1] for index in indices) != quote):
        return None

    labels = market._labels(row)
    matches = []
    for index in range(max(0, own_start - 6), min(len(lines), own_end + 2)):
        label = labels.match(lines[index][1])
        if not label or not label["product"] or label["side"][0] == own_side[0]:
            continue
        opposite = _opposite_paragraph(lines, index, own_start, own_end)
        if not opposite:
            continue
        first, last = min(index, own_start), max(own_end, index + len(opposite) - 1)
        pair = lines[first:last + 1]
        if (not all(_same_column(a, b) for a, b in zip(pair, pair[1:]))
                or _has_overlapping_text(lines, first, last)):
            continue
        if any(text.endswith(tuple(_END)) for _, text in opposite[:-1]):
            continue
        opposite_quote = "".join(text for _, text in opposite)
        if (not market._pure_side(opposite_quote) or len(list(market._ROLE.finditer(opposite_quote))) != 1
                or not opposite_quote.endswith(tuple(_END))
                or not all(_isolated_text(page, line) for line in opposite)):
            continue
        section = _next_section(page, lines, last, active_pages)
        if section:
            width, height = page.rect.width, page.rect.height
            matches.append({
                "quote": opposite_quote, "side": label["side"], "product_label": label["product"],
                "bboxes": [[x0 / width, y0 / height, x1 / width, y1 / height] for (x0, y0, x1, y1), _ in opposite],
                "following_boundary": section if index < own_start else _boundary_receipt(page, opposite[0]),
            })
    return matches[0] if len(matches) == 1 else None


def prove(row, page, physical, active):
    parsed = premises(row)
    page_number = row.get("page_number")
    if not parsed or page_number not in active:
        return None
    role, side, clauses = parsed
    evidence = row["evidence"]
    quote = market._compact(row["quote"])
    for table in page.get("tables", ()):
        bounds = table.get("bbox")
        if bounds and any(pymupdf.Rect(bounds).intersects(box) for box in evidence.get("bboxes", ())):
            return None
    if (evidence.get("page_number") != page_number or not evidence.get("bboxes")
            or physical.number + 1 != page_number or page["page_number"] != page_number or physical.rotation
            or market._compact(evidence.get("matched_text")) != quote
            or bind_quote_to_page(row["quote"], page) != evidence
            or market._compact(physical.get_text(sort=True)).count(quote) != 1):
        return None
    opposite = _paragraph_pair(row, physical, evidence["bboxes"], quote, side, active)
    if opposite is None:
        return None
    return {
        "rule_version": VERSION, "quote": row["quote"], "evidence": evidence, "attributed_role": role,
        "physical_clauses": clauses, "opposite_context": opposite, "admission": False,
    }


def correct(row, proof):
    fixed = {"price_direction": None, "attribution_kind": "cited_source", "attribution_name": proof["attributed_role"]}
    receipt = {
        "code": "reported_physical_side", "rule_version": VERSION, "source_proof": proof,
        "from": {field: row.get(field) for field in fixed}, "to": fixed,
    }
    diagnostics = [diagnostic for diagnostic in row["diagnostics"] if diagnostic != UNPROVEN]
    if MARKET_SIDE_ATTRIBUTION not in diagnostics:
        diagnostics.append(MARKET_SIDE_ATTRIBUTION)
    result = {
        **row, **fixed, "review_reason": REVIEW_REASON, "review_status": "needs_code_repair",
        "diagnostics": diagnostics, "code_repairs": [*row.get("code_repairs", []), receipt],
    }
    result["template_statement"] = build_template_statement(result)
    return result


def reconcile(rows, pages, pdf, digest):
    candidates = [row for row in rows if row.get("page_number") in pages and premises(row)]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Reported physical paragraph PDF checksum differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in candidates:
            page_number = row["page_number"]
            if not 1 <= page_number <= len(doc):
                raise ValueError("Reported physical paragraph lies outside the source PDF")
            source = prove(row, pages[page_number], doc[page_number - 1], pages)
            if source:
                changes[row["item_id"]] = correct(row, source)
    return [changes.get(row["item_id"], row) for row in rows]
