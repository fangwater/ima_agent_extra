"""Locate one comment cell between printed product and strategy columns on a scanned futures daily."""
from datetime import date
from hashlib import sha256 as hash_bytes
import re

import numpy as np
import pymupdf

from .historical_scanned_subreport import _bound_render
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import _page_ocr_lines
from .morning_outlook_rows import _target

VERSION = "scanned-daily-comment-row-v1"
HEADERS = ("板块", "品种", "主力合约", "点评", "操作建议")
_DATE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日")


def _one(items):
    unique = list(items)
    return unique[0] if len(unique) == 1 else None


def _runs(indices):
    if not len(indices):
        return []
    breaks = np.where(np.diff(indices) > 1)[0] + 1
    return [(int(g[0]), int(g[-1])) for g in np.split(indices, breaks)]


def _layout(lines, physical):
    headers = [_one(l for l in lines if _text(l["text"]) == label) for label in HEADERS]
    if not all(headers):
        return None
    boxes = [h["bbox"] for h in headers]
    if (max(b[1] for b in boxes) >= min(b[3] for b in boxes)
            or any(left[2] >= right[0] for left, right in zip(boxes, boxes[1:]))):
        return None
    pix = physical.get_pixmap(alpha=False, colorspace=pymupdf.csRGB)
    w, h = pix.width, pix.height
    if min(w, h) < 600 or max(w, h) > 4400:
        return None
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(h, w, 3)
    pixels = ((rgb[..., 0].astype("uint16") * 77 + rgb[..., 1].astype("uint16") * 150
               + rgb[..., 2].astype("uint16") * 29) >> 8).astype("uint8")
    heading_colors = []
    for x0, y0, x1, y1 in boxes:
        crop = rgb[round(y0 * h):round(y1 * h), round(x0 * w):round(x1 * w)]
        if not crop.size:
            return None
        red, green, blue = (int(value) for value in np.median(crop.reshape(-1, 3), axis=0))
        if blue - green < 25 or green - red < 10:
            return None
        heading_colors.append([red, green, blue])
    centers = [round(w * (b[0] + b[2]) / 2) for b in boxes]
    top = round(max(b[3] for b in boxes) * h)
    # Use a broad stretch of the ruled body so individual glyphs cannot
    # impersonate a divider. Ignore the painted sector column on the left.
    bottom = int(.84 * h)
    if bottom - top < .35 * h:
        return None
    vertical = (pixels[top:bottom] < 228).mean(axis=0) > .984
    dividers = []
    for left, right in zip(boxes[1:], [*boxes[2:], (1, 0, 1, 1)]):
        lo, hi = round(w * left[2]), round(w * right[0])
        runs = _runs(np.flatnonzero(vertical[lo:hi]) + lo)
        if len(runs) != 1 or runs[0][1] - runs[0][0] > .02 * w:
            return None
        dividers.append(runs[0][0])
    horizontal = (pixels[:, centers[1]:centers[4]] < 231).mean(axis=1) > .99
    edges = [round((a + b) / 2) for a, b in _runs(np.flatnonzero(horizontal)) if a >= top and b - a <= .004 * h]
    if len(edges) < 4:
        return None
    return {"headings": headers, "width": w, "height": h, "dividers": dividers,
            "product_left_limit": (centers[0] + centers[1]) / 2, "edges": edges, "pixels": pixels,
            "rgb": rgb, "heading_colors": heading_colors}


def open_page(page, frozen, physical, issue, dpi):
    if (len(physical.parent) != 1 or page.get("page_number") != 1 or frozen.get("page_number") != 1
            or frozen.get("status") != "ocr_required" or frozen.get("blocks")):
        return None
    ocr = frozen.get("ocr") or {}
    if ocr.get("status") != "complete" or ocr.get("region") != [0, 0, 1, 1] or ocr.get("rois"):
        return None
    lines = _page_ocr_lines(page)
    frozen_lines = _page_ocr_lines(frozen)
    keys = ("ocr_id", "text", "bbox")
    if ([[l[k] for k in keys] for l in lines] != [[l[k] for k in keys] for l in frozen_lines]
            or len(set(l["ocr_id"] for l in lines)) != len(lines)):
        return None
    layout = _layout(lines, physical)
    if not layout:
        return None
    heading_top = min(l["bbox"][1] for l in layout["headings"])
    upper = [l for l in lines if l["bbox"][3] < heading_top]
    title = _one(l for l in upper if _text(l["text"]) == "广发期货日评")
    owner = _one(l for l in upper if _text(l["text"]) == "广发期货")
    dated = _one((l, m) for l in upper if (m := _DATE.fullmatch(_text(l["text"]))))
    if not (title and owner and dated):
        return None
    try:
        day = date(*map(int, dated[1].groups())).isoformat()
    except ValueError:
        return None
    if issue and day != issue:
        return None
    render = _bound_render(physical, frozen, dpi)
    if not render:
        return None
    return {**layout, "lines": lines, "issue": day, "date_line": dated[0], "title": title, "owner": owner,
            "render": render}


def prove_row(row, source):
    """Resolve whole OCR cells by the original horizontal and vertical rulings."""
    evidence = row.get("evidence") or {}
    if (not source or evidence.get("source_kind") != "ocr_line" or row.get("page_number") != 1
            or evidence.get("page_number") != 1 or len(evidence.get("block_ids", ())) != 1
            or _text(evidence.get("matched_text")) != _text(row.get("quote"))):
        return None
    line = _one(l for l in source["lines"] if [l["ocr_id"]] == evidence["block_ids"]
                and [l["bbox"]] == evidence["bboxes"] and l["text"] == evidence["matched_text"])
    if not line:
        return None
    w, h = source["width"], source["height"]
    center = (line["bbox"][1] + line["bbox"][3]) * h / 2
    bounds = _one((a, b) for a, b in zip(source["edges"], source["edges"][1:]) if a < center < b)
    if not bounds:
        return None
    top, bottom = bounds
    if not .006 * h <= bottom - top <= .065 * h:
        return None
    borders = [source["product_left_limit"], *source["dividers"]]
    cells = [[] for _ in range(4)]
    for unit in source["lines"]:
        x0, y0, x1, y1 = unit["bbox"]
        if not top < h * (y0 + y1) / 2 < bottom or not borders[0] < w * (x0 + x1) / 2 < borders[-1]:
            continue
        column = _one(i for i, (a, b) in enumerate(zip(borders, borders[1:])) if a - 1 <= x0*w < x1*w <= b + 1)
        if column is None or not top - 1.5 <= y0*h < y1*h <= bottom + 1.5:
            return None
        cells[column].append(unit)
    product, contract, comment, strategy = cells
    if (len(product) != 1 or len(contract) != 1 or comment != [line] or not strategy
            or _target(product[0]["text"]) != row.get("target_product") or row.get("target_product") not in PRODUCT_CATALOG):
        return None
    ticker = _text(contract[0]["text"]).upper()
    name = row["target_product"]
    symbols = PRODUCT_CATALOG[name]["symbol"].upper().split("/")
    if not any(re.fullmatch(re.escape(symbol) + r"[0-9]{1,2}(?:0[1-9]|1[012])", ticker) for symbol in symbols):
        return None
    if row.get("contract") and _text(row["contract"]).upper() != ticker:
        return None
    paint_x0 = int(source["headings"][0]["bbox"][0] * w)
    paint_x1 = int(source["product_left_limit"])
    paint = source["rgb"][top + 2:bottom - 2, paint_x0:paint_x1]
    if not paint.size:
        return None
    red, green, blue = (int(value) for value in np.median(paint.reshape(-1, 3), axis=0))
    if red - green >= 42 and red - blue >= 35:
        sector_color = "red"
    elif blue - green >= 25 and green - red >= 10:
        sector_color = "blue"
    else:
        return None

    # A missing OCR line or clipped OCR cell leaves dark glyphs elsewhere in
    # the ruled cell. Ignore a narrow boundary and the known glyph rectangle.
    left, right = borders[2] + 3, borders[3] - 3
    inner_top, inner_bottom = top + 3, bottom - 3
    if left >= right or inner_top >= inner_bottom:
        return None
    ink = source["pixels"][inner_top:inner_bottom, left:right] < 155
    x0, y0, x1, y1 = line["bbox"]
    known_ink = ink.copy()
    known_ink[max(0, int(y0*h) - inner_top - 2):max(0, round(y1*h) - inner_top + 2),
              max(0, int(x0*w) - left - 2):max(0, round(x1*w) - left + 2)] = False
    if int(known_ink.sum()) > max(2, .014 * int(ink.sum())) or int(ink.sum()) < 14:
        return None
    def anchor(l):
        return {k: l[k] for k in ("ocr_id", "text", "bbox")}
    return {"rule_version": VERSION, "page_number": 1, "issue": source["issue"], "title": anchor(source["title"]),
            "owner": anchor(source["owner"]), "date_line": anchor(source["date_line"]), "original_render": source["render"],
            "headers": [anchor(l) for l in source["headings"]], "product": anchor(product[0]), "contract": anchor(contract[0]),
            "comment": anchor(line), "strategy": [anchor(l) for l in sorted(strategy, key=lambda x: x["bbox"][1])],
            "row_top_bottom_px": [top, bottom], "body_dividers_px": source["dividers"], "grid_size_px": [w, h],
            "heading_background_rgb": source["heading_colors"],
            "sector_band": {"color": sector_color, "rgb": [red, green, blue]},
            "row_grayscale_sha256": hash_bytes(source["pixels"][top:bottom+1, int(borders[0]):borders[-1]+1].tobytes()).hexdigest(),
            "admission": False}
