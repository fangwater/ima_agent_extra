"""Bind the red ITG daily strategy table to complete original-raster rows."""

from datetime import date
from hashlib import sha256
import re

import numpy as np
import pymupdf

from .historical_scanned_subreport import _bound_render
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import _page_ocr_lines
from .morning_outlook_rows import _target
from .scanned_daily_comment_rows import _runs

VERSION = "itg-daily-strategy-grid-v2"
HEADERS = ("行业板块", "品种", "趋势研判", "逻辑观点精粹及策略参考")
_RATINGS = {
    "看多": ("up", "bullish"), "看空": ("down", "bearish"), "震荡": ("range", "range"),
}
_RATING_LABELS = {*_RATINGS, "观望", "震荡偏空", "震荡偏多"}
_PRODUCT_LABELS = {"br橡胶": "合成橡胶", "pe": "聚乙烯", "pp": "聚丙烯"}
_DATE = re.compile(r"发布日期[:：](20\d{2})/(\d{1,2})/(\d{1,2})")
_WATERMARK = re.compile(r"(?:[I1TLFHSG0O]{1,4}[/\\|]?(?:[国目自]贸?(?:期[货具赁]?)?)?|(?:国?贸)?期[货具赁]|国贸)", re.I)


def _one(items):
    matches = list(items)
    return matches[0] if len(matches) == 1 else None


def _mid(box, axis):
    return (box[axis] + box[axis + 2]) / 2


def _header(lines, issue):
    headers = [_one(line for line in lines if _text(line["text"]) == label and line["bbox"][1] < .14)
               for label in HEADERS]
    if not all(headers):
        return None
    boxes = [line["bbox"] for line in headers]
    if (max(box[1] for box in boxes) >= min(box[3] for box in boxes)
            or any(left[2] >= right[0] for left, right in zip(boxes, boxes[1:]))):
        return None
    top = min(box[1] for box in boxes)
    above = [line for line in lines if line["bbox"][3] < top]
    masthead = _one(line for line in above if _text(line["text"]) == "ITG国贸期货"
                    and line["bbox"][0] < .07 and line["bbox"][1] < .02)
    title = _one(line for line in above if _text(line["text"]) == "日度策略参考"
                 and .35 < _mid(line["bbox"], 0) < .68)
    labeled = _one((line, match) for line in above if (match := _DATE.fullmatch(_text(line["text"]))))
    if not masthead or not title or not labeled:
        return None
    try:
        printed = date(*map(int, labeled[1].groups())).isoformat()
    except ValueError:
        return None
    if issue and printed != issue:
        return None
    return {"headers": headers, "masthead": masthead, "title": title, "date_line": labeled[0], "issue": printed}


def _pixel_grid(physical, headers):
    pixmap = physical.get_pixmap(alpha=False, colorspace=pymupdf.csRGB)
    w, h = pixmap.width, pixmap.height
    rgb = np.frombuffer(pixmap.samples_mv, np.uint8).reshape(h, w, 3)
    r, g, b = rgb.transpose(2, 0, 1).astype(np.int16)
    tinted = ((r - g) > 6) & ((r - b) > 4) & (g < 246)
    dark = ((r.astype(np.int32) * 77 + g.astype(np.int32) * 150 + b.astype(np.int32) * 29) >> 8) < 145
    dark_or_colored = (np.min(rgb, axis=2) < 145)
    boxes = [line["bbox"] for line in headers]
    x0 = round(_mid(boxes[1], 0) * w)
    x1 = round(.96 * w)
    header_top = round(min(box[1] for box in boxes) * h)
    header_bottom = round(max(box[3] for box in boxes) * h)
    strong = ((r - g) > 55) & ((r - b) > 50) & (g < 125)
    band = (strong[:, x0:x1].mean(axis=1) > .70)
    header_rule = _one((a, z) for a, z in _runs(np.flatnonzero(band))
                       if a <= header_top + 2 and z + 3 >= header_bottom and z < header_bottom + .009*h)
    if not header_rule:
        return None
    start = header_rule[1] + 1
    horizontal = tinted[:, x0:x1].mean(axis=1) >= .91
    ys = [start, *[round((a+z)/2) for a,z in _runs(np.flatnonzero(horizontal))
                   if a > start+4 and z-a <= max(4, .003*h)]]
    if not 35 <= len(ys) <= 70 or not all(7 < z-a < .12*h for a,z in zip(ys,ys[1:])):
        return None
    vertical = tinted[start:ys[-1]].mean(axis=0) >= .92
    marks = _runs(np.flatnonzero(vertical))
    sector = _one((a,z) for a,z in marks if a <= _mid(boxes[0],0)*w <= z < boxes[1][0]*w)
    if not sector:
        return None
    left = sector[1]+1
    borders = []
    for old,new in zip(boxes[1:3],boxes[2:4]):
        part = _one((a,z) for a,z in marks if old[2]*w < a <= z < new[0]*w and z-a <= 4)
        if not part:
            return None
        borders.append(round((part[0]+part[1])/2))
    return {"width":w, "height":h, "rows":ys, "columns":(left,*borders,w),
            "dark":dark, "dark_or_colored":dark_or_colored}


def _pixels_in(box, grid):
    w,h = grid["width"],grid["height"]
    return tuple(round(value * (w if i%2 == 0 else h)) for i,value in enumerate(box))


def _visible_mark(line, grid, *, colored=False):
    x0,y0,x1,y1 = _pixels_in(line["bbox"],grid)
    section = grid["dark_or_colored" if colored else "dark"][y0:y1,x0:x1]
    return int(section.sum()) >= 6 if section.size else False


def _unexplained_watermark_ink(line, enclosed, grid):
    x0, y0, x1, y1 = _pixels_in(line["bbox"], grid)
    remaining = grid["dark"][y0:y1, x0:x1].copy()
    for other in enclosed:
        left, top, right, bottom = _pixels_in(other["bbox"], grid)
        a, b = max(0, left-x0), min(x1-x0, right-x0)
        c, d = max(0, top-y0), min(y1-y0, bottom-y0)
        if a < b and c < d:
            remaining[c:d, a:b] = False
    return np.count_nonzero(remaining) >= 6


def _complete_cell(lines, grid, top, bottom, left, right, *, colored=False):
    if not lines:
        return False
    y0,y1 = top+3,bottom-3
    x0,x1 = left+3,right-3
    if y0 >= y1 or x0 >= x1:
        return False
    observed = grid["dark_or_colored" if colored else "dark"][y0:y1,x0:x1]
    unseen = observed.copy()
    for line in lines:
        a,b,z,t = _pixels_in(line["bbox"],grid)
        unseen[max(0,b-y0-2):max(0,t-y0+2),max(0,a-x0-2):max(0,z-x0+2)] = False
    # A whole omitted word or line is stronger evidence of a clipped OCR cell
    # than isolated JPEG noise along its borders.
    stray = np.count_nonzero(unseen)
    ink = np.count_nonzero(observed)
    return ink >= 20 and stray <= max(9, .032*ink)


def _row_target(label):
    label = _text(label)
    canonical = _PRODUCT_LABELS.get(label.lower()) or PRODUCT_SYNONYMS.get(label.lower(), label)
    return canonical if canonical in PRODUCT_CATALOG else _target(label)


def _cell(lines):
    boxes = [line["bbox"] for line in lines]
    return {"lines": lines, "text": "".join(_text(line["text"]) for line in lines),
            "bbox": [min(box[0] for box in boxes), min(box[1] for box in boxes),
                     max(box[2] for box in boxes), max(box[3] for box in boxes)]}


def _extract_rows(lines, grid):
    width,height = grid["width"],grid["height"]
    borders = grid["columns"]
    results = []
    for top,bottom in zip(grid["rows"],grid["rows"][1:]):
        by_col = [[],[],[]]
        ambiguity = []
        watermarks = []
        for line in lines:
            box = line["bbox"]
            if not top < _mid(box,1)*height < bottom or not borders[0] < _mid(box,0)*width < borders[-1]:
                continue
            # Diagonal template watermarks can be recognized as line-shaped OCR units.
            if _WATERMARK.fullmatch(_text(line["text"])):
                watermarks.append(line)
                continue
            index = _one(i for i,(a,z) in enumerate(zip(borders,borders[1:]))
                         if a-2 <= box[0]*width < box[2]*width <= z+2)
            if index is None or not top-2 <= box[1]*height < box[3]*height <= bottom+2:
                if _visible_mark(line,grid):
                    ambiguity.append(line["ocr_id"])
                continue
            if _visible_mark(line,grid,colored=index==1):
                by_col[index].append(line)
        enclosed = [line for column in by_col for line in column]
        ambiguity.extend(line["ocr_id"] for line in watermarks
                         if _unexplained_watermark_ink(line, enclosed, grid))
        product,rating,logic = by_col
        status = "row_ocr_crosses_ruling" if ambiguity else "row_product_unproved"
        target = (_row_target(product[0]["text"]) if len(product) == 1
                  and _complete_cell(product, grid, top, bottom, borders[0], borders[1]) else None)
        current = {"row_top_bottom_px":[top,bottom], "status":status,
                   "product_reads":[line["text"] for line in product], "rating_reads":[line["text"] for line in rating]}
        if ambiguity:
            current["ambiguous_line_ids"] = ambiguity
        if target:
            current.update(product=_cell(product),target_product=target)
        if not ambiguity and target:
            label = _text(rating[0]["text"]) if len(rating)==1 else ""
            if label in _RATING_LABELS and _complete_cell(
                rating, grid, top, bottom, borders[1], borders[2], colored=True,
            ):
                current["rating"] = _cell(rating)
                if label in _RATINGS:
                    current["direction"] = list(_RATINGS[label])
                logic.sort(key=lambda line:(_mid(line["bbox"],1),line["bbox"][0]))
                if _complete_cell(logic,grid,top,bottom,borders[2],borders[3]):
                    current.update(status="complete", logic=_cell(logic))
                else:
                    current.update(status="logic_cell_incomplete")
            else:
                current.update(status="printed_rating_unproved")
        results.append(current)
    return results


def open_page(routed, frozen, physical, issue, dpi, *, verify_render=True):
    if (len(physical.parent) != 1 or physical.number != 0 or physical.rotation or physical.get_text().strip()
            or routed["page_number"] != 1 or frozen["page_number"] != 1 or frozen["status"] != "ocr_required"
            or frozen.get("blocks") or physical.rect.width != frozen["width"] or physical.rect.height != frozen["height"]):
        return "not_single_original_raster", None
    ocr = frozen.get("ocr") or {}
    if ocr.get("status") != "complete" or ocr.get("region") != [0,0,1,1] or ocr.get("rois"):
        return "cached_ocr_not_whole_original", None
    lines = _page_ocr_lines(frozen)
    if (lines != _page_ocr_lines(routed) or len({line["ocr_id"] for line in lines}) != len(lines)
            or any(len(box) != 4 or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)
                   for line in lines if (box := line["bbox"]) is not None)):
        return "archived_ocr_geometry_differs", None
    masthead = _header(lines,issue)
    if not masthead:
        return "original_issue_or_red_header_unproved",None
    grid = _pixel_grid(physical,masthead["headers"])
    if not grid:
        return "red_grid_rulings_unproved",None
    render = _bound_render(physical,frozen,dpi) if verify_render else None
    if verify_render and not render:
        return "original_ocr_render_differs",None
    identity = {"rule_version":VERSION, **masthead, "page_number":1, "original_render":render,
                "grid_size_px":[grid["width"],grid["height"]], "body_dividers_px":list(grid["columns"])}
    rows = _extract_rows(lines,grid)
    for row in rows:
        if row["status"] == "complete":
            top,bottom = row["row_top_bottom_px"]
            left = grid["columns"][0]
            row["row_ink_sha256"] = sha256(grid["dark_or_colored"][top:bottom+1,left:].tobytes()).hexdigest()
    return "red_grid_located", {**identity,"rows":rows}
