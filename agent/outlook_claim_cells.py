"""Bind a short-term judgment to the printed product and rating cells."""

import re

from .luna_digest_v2_labels import PRODUCT_SYNONYMS
from .luna_digest_v2_router import normalize_binding_text
from .prepare import _bbox

VERSION = "outlook-claim-cells-v1"
_HEADERS = ("板块及观点", "品种", "近期市场逻辑", "关注要点", "短期判断")
_DAILY_HEADERS = ("品种", "点评", "观点")
_RATINGS = {
    "震荡": ("range", "range"),
    "震荡偏强": ("up", "bullish"),
    "震荡偏弱": ("down", "bearish"),
}
_OCR_METHODS = {
    ("趋势空头", "震荡偏空", "震荡", "震荡偏多", "趋势多头"): ("基于基本面研判", "基本面"),
    ("偏空", "震荡", "偏多"): ("基于量化指标研判", "量化指标"),
}
_UNSUPPORTED_FIELDS = (
    "contract", "condition_text", "entry_zone", "stop_loss", "target_zone",
    "long_leg", "short_leg", "horizon_start", "horizon_end", "attribution_name",
)


def _contains(rect, box):
    return all(rect[i] - 0.1 <= box[i] for i in (0, 1)) and all(box[i] <= rect[i] + 0.1 for i in (2, 3))


def _words(page):
    return [
        {"id": f"p{page.number + 1}-outlook-w{i}", "text": normalize_binding_text(word[4]), "box": word[:4]}
        for i, word in enumerate(page.get_text("words"))
    ]


def _same_columns(left, right):
    return all(abs(left[i] - right[i]) < 0.15 for i in (0, 2))


def _same_row(left, right):
    return all(abs(left[i] - right[i]) < 0.15 for i in (1, 3))


def _layouts(source, max_width=0.5):
    words = _words(source)
    rectangles = set()
    white = set()
    for item in source.get_drawings():
        rect, fill = item["rect"], item.get("fill")
        if fill is None or rect.height < 9 or not 15 <= rect.width < source.rect.width * max_width:
            continue
        box = tuple(round(float(v), 2) for v in rect)
        rectangles.add(box)
        if fill == (1.0, 1.0, 1.0):
            white.add(box)
    return words, rectangles, white


def _header(words, rectangles, headings=_HEADERS):
    cells = []
    for label in headings:
        hits = [w for w in words if w["text"] == label]
        if len(hits) != 1:
            return None
        word = hits[0]
        rects = [r for r in rectangles if _contains(r, word["box"])]
        rects = {tuple(round(v, 1) for v in r) for r in rects}
        if len(rects) != 1:
            return None
        cells.append((word, next(iter(rects))))
    boxes = [c[1] for c in cells]
    if not all(_same_row(boxes[0], box) for box in boxes):
        return None
    if not all(0 <= right[0] - left[2] < 2 for left, right in zip(boxes, boxes[1:])):
        return None
    return cells


def _text_cells(words, rectangles, header_box, minimum_y):
    return {
        rect: [w for w in words if _contains(rect, w["box"])]
        for rect in rectangles if rect[1] >= minimum_y and _same_columns(rect, header_box)
    }


def _masthead(source):
    hits = [
        b for b in source.get_text("blocks")
        if b[1] < source.rect.height * 0.08
        and re.fullmatch(r"[\u4e00-\u9fff]{2,12}(?:期货)?研究[|｜]晨报", normalize_binding_text(b[4]))
    ]
    if len(hits) != 1:
        return None
    block = hits[0]
    return {"id": f"p{source.number + 1}-outlook-masthead", "text": normalize_binding_text(block[4]), "box": block[:4]}


def _title(source, header_box):
    hits = [
        b for b in source.get_text("blocks")
        if b[3] <= header_box[1] and re.fullmatch(r"图表\d+[:：]晨会汇总", normalize_binding_text(b[4]))
    ]
    if len(hits) == 1:
        block = hits[0]
        return {"id": f"p{source.number + 1}-outlook-title", "text": normalize_binding_text(block[4]), "box": block[:4]}
    return None


def _source_table(source):
    words, rectangles, white = _layouts(source)
    masthead = _masthead(source)
    if not masthead:
        return None
    header = _header(words, rectangles)
    if header:
        return source, masthead, _title(source, header[0][1]), header, words, white, header[0][1][3]
    # Only the immediately following page may inherit an explicit table title
    # and headings. The continuation has to start with the same physical grid.
    if source.number == 0 or any(w["text"] in _HEADERS for w in words):
        return None
    previous = source.parent[source.number - 1]
    previous_masthead = _masthead(previous)
    if not previous_masthead or previous_masthead["text"] != masthead["text"]:
        return None
    before_words, before_rectangles, before_white = _layouts(previous)
    header = _header(before_words, before_rectangles)
    if not header:
        return None
    title = _title(previous, header[0][1])
    if not title:
        return None
    rating_column = header[-1][1]
    previous_rows = [r for r in before_white if _same_columns(r, rating_column)]
    if not previous_rows or max(r[3] for r in previous_rows) < previous.rect.height * 0.85:
        return None
    product_column = header[1][1]
    starts = [r for r in white if
              r[1] > masthead["box"][3] and _same_columns(r, rating_column)
              and any(_same_row(r, p) and _same_columns(p, product_column) for p in white)]
    if not starts or min(r[1] for r in starts) > source.rect.height * 0.13:
        return None
    return previous, masthead, title, header, words, white, min(r[1] for r in starts)


def _evidence_cell(source, word):
    return {"id": word["id"], "page_number": source.number + 1, "text": word["text"],
            "bbox": _bbox(word["box"], source)}


def _valid_inline_table(table):
    if not isinstance(table, list) or len(table) < 2:
        return False
    for row_index, row in enumerate(table):
        if (
            not isinstance(row, dict)
            or type(row.get("row")) is not int
            or row["row"] != row_index
            or not isinstance(row.get("cells"), list)
        ):
            return False
        for column, cell in enumerate(row["cells"]):
            if (
                not isinstance(cell, dict)
                or type(cell.get("col")) is not int
                or cell["col"] != column
                or not isinstance(cell.get("text"), str)
            ):
                return False
    width = len(table[0]["cells"])
    return width > 0 and all(len(row["cells"]) == width for row in table)


def _ocr_table(page, method, subject):
    results = []
    tables = page.get("inline_view_tables")
    if not isinstance(tables, list):
        return None
    for table in tables:
        if not _valid_inline_table(table):
            continue
        for i, entry in enumerate(table[:2]):
            labels = tuple(normalize_binding_text(cell["text"]) for cell in entry["cells"])
            if _OCR_METHODS.get(labels, (None,))[0] != method:
                continue
            products = [
                (product["row"], cell["col"], part_index)
                for product in table[i + 1:]
                for cell in product["cells"]
                for part_index, part in enumerate(cell["text"].split())
                if normalize_binding_text(part) == subject
            ]
            if len(products) == 1:
                results.append((labels, products[0]))
    return results[0] if len(results) == 1 else None


def _ocr_outlook(row, page, source_page):
    target = normalize_binding_text(row.get("target_product") or "")
    subject = normalize_binding_text(row.get("subject") or "")
    statement = normalize_binding_text(row.get("statement") or "").rstrip("。")
    if (
        not target or target not in {subject, PRODUCT_SYNONYMS.get(subject, subject)}
        or row.get("horizon_text") or row.get("horizon_bucket") != "unspecified"
        or normalize_binding_text(row.get("quote") or "").rstrip("。") != "震荡"
        or row.get("price_implication") != "range"
        or any(row.get(key) not in {None, "unknown", "range"} for key in
               ("direction", "price_direction", "metric_direction"))
        or row.get("driver_tags") not in (None, [], ["量价指标"])
    ):
        return None
    if statement == subject + "走势震荡" and not row.get("driver_tags"):
        method, tag = "基于基本面研判", "基本面"
    elif statement == "量化指标研判震荡":
        method, tag = "基于量化指标研判", "量化指标"
    else:
        return None
    binding = _ocr_table(page, method, subject)
    if not binding:
        return None
    headings, (row_index, column, part_index) = binding
    if headings[column] != "震荡":
        return None
    lines = [
        line for line in page.get("ocr", {}).get("lines", [])
        if line.get("bbox") and line.get("confidence", 0) >= 0.94
        and not line.get("is_axis_tick") and not line.get("overlaps_native")
    ]

    def find(text):
        return [line for line in lines if normalize_binding_text(line["text"]) == text]

    captions = find(method)
    if len(captions) != 1 or any(find(other[0]) for other in _OCR_METHODS.values() if other[0] != method):
        return None
    caption = captions[0]
    image_boxes = [
        _bbox(info["bbox"], source_page) for info in source_page.get_image_info()
        if info["width"] > 500 and info["height"] > 250
    ]

    def in_image(rect, box):
        return all(rect[i] - 0.001 <= box[i] for i in (0, 1)) and all(box[i] <= rect[i] + 0.001 for i in (2, 3))

    images = [box for box in image_boxes if in_image(box, caption["bbox"])]
    if len(images) != 1:
        return None
    image = images[0]
    header = []
    for label in headings:
        matches = [
            line for line in find(label)
            if in_image(image, line["bbox"])
            and caption["bbox"][3] <= line["bbox"][1] <= caption["bbox"][3] + 0.035
        ]
        if len(matches) != 1:
            return None
        header.append(matches[0])
    if not all(
        left["bbox"][2] < right["bbox"][0] and abs(left["bbox"][1] - right["bbox"][1]) <= 0.005
        for left, right in zip(header, header[1:])
    ):
        return None

    def midpoint(box):
        return (box[0] + box[2]) / 2

    centers = [midpoint(line["bbox"]) for line in header]
    boundaries = [
        image[0], *((left + right) / 2 for left, right in zip(centers, centers[1:])), image[2],
    ]
    rating = header[column]
    products = [
        line for line in find(subject)
        if in_image(image, line["bbox"]) and line.get("roi_kind") == "raster_table"
        and line["bbox"][1] >= rating["bbox"][3]
        and boundaries[column] < line["bbox"][0] <= line["bbox"][2] < boundaries[column + 1]
    ]
    if len(products) != 1:
        return None
    product = products[0]
    first_index = 2 if method == "基于基本面研判" else 1
    product_lines = [
        line for line in lines
        if line.get("roi_kind") == "raster_table" and in_image(image, line["bbox"])
        and line["bbox"][1] >= rating["bbox"][3]
        and boundaries[column] < line["bbox"][0] <= line["bbox"][2] < boundaries[column + 1]
        and line["bbox"][1] <= product["bbox"][1]
    ]
    if len(product_lines) != row_index - first_index + 1 + part_index:
        return None
    cells = {
        role: {"id": line["id"], "page_number": page["page_number"], "text": line["text"], "bbox": line["bbox"]}
        for role, line in (("table_title", caption), ("rating", rating), ("product", product))
    }
    proof = {
        "source_kind": "ocr_outlook_table", "page_number": page["page_number"],
        "matched_text": "\n".join(cell["text"] for cell in cells.values()),
        "block_ids": [cell["id"] for cell in cells.values()], "bboxes": [cell["bbox"] for cell in cells.values()],
        "table_cells": cells,
        "table_position": {"row": row_index, "column": column, "cell_line": part_index, "image_bbox": image},
    }
    return {
        "statement": method + "，" + subject + "走势震荡。", "direction": "range",
        "metric_direction": "range", "price_direction": "range", "price_implication": "range",
        "conviction": "unknown", "driver_tags": [tag],
    }, proof


def is_candidate_page(page):
    """Recognize a supported table or immediate morning-report continuation."""
    text = normalize_binding_text(page.get("text") or "")
    if "晨报" in text or ("研究观点" in text and all(label in text for label in _DAILY_HEADERS)):
        return True
    methods = {caption for caption, _ in _OCR_METHODS.values()}
    return any(
        normalize_binding_text(line.get("text") or "") in methods
        for line in page.get("ocr", {}).get("lines", [])
    )


def _daily_outlook(row, page, source):
    target = normalize_binding_text(row.get("target_product") or "")
    quote = normalize_binding_text(row.get("quote") or "").rstrip("。")
    subject = normalize_binding_text(row.get("subject") or "")
    statement = normalize_binding_text(row.get("statement") or "").rstrip("。")
    ratings = {"上涨": ("up", "bullish"), "下跌": ("down", "bearish"), "震荡": ("range", "range")}
    if (
        not target or subject not in {target, target + "价格"}
        or row.get("horizon_text") or quote not in ratings or statement != target + "观点为" + quote
        or row.get("assertion_role") not in ({"forecast_or_view", "monitoring"} if quote == "震荡" else {"forecast_or_view"})
    ):
        return None
    direction, implication = ratings[quote]
    if row.get("price_implication") != implication or any(
        row.get(key) not in {None, "unknown", direction} for key in ("direction", "price_direction", "metric_direction")
    ):
        return None
    words, rectangles, _ = _layouts(source, max_width=0.7)
    header = _header(words, rectangles, _DAILY_HEADERS)
    if not header:
        return None
    right = header[-1][1][2]
    left = header[0][1][0]
    top = header[0][1][1]
    sections = []
    titles = []
    for block in source.get_text("blocks"):
        if block[3] > top:
            continue
        text = normalize_binding_text(block[4])
        if re.fullmatch(r"(?:[一二三]、)?研究观点", text):
            sections.append((block, text))
        elif re.fullmatch(r"[\u4e00-\u9fff]{2,12}日报[（(]20\d{2}年\d{1,2}月\d{1,2}日[）)]", text):
            titles.append((block, text))
    if len(sections) != 1 or len(titles) != 1 or titles[0][0][3] >= sections[0][0][1]:
        return None
    rails = sorted({
        round(drawing["rect"].y0, 2) for drawing in source.get_drawings()
        if drawing["type"] == "s" and drawing["rect"].height < 0.2
        and drawing["rect"].x0 <= left and drawing["rect"].x1 >= right
        and drawing["rect"].y0 >= header[0][1][3]
    })
    if len(rails) < 3 or rails[0] > header[0][1][3] + 3:
        return None
    candidates = []
    for low, high in zip(rails, rails[1:]):
        boxes = [(box[0], low, box[2], high) for _, box in (header[0], header[-1])]
        product, rating = [[w for w in words if _contains(box, w["box"])] for box in boxes]
        if len(product) == 1 and product[0]["text"] == target:
            candidates.append((product, rating))
    if len(candidates) != 1:
        return None
    product, rating = candidates[0]
    if len(rating) != 1 or rating[0]["text"] != quote:
        return None
    cells = {}
    for key, (block, text) in (("report_title", titles[0]), ("table_title", sections[0])):
        cells[key] = _evidence_cell(source, {"id": f"p{source.number + 1}-outlook-{key}", "text": text, "box": block[:4]})
    cells.update({w["text"]: _evidence_cell(source, w) for w, _ in header})
    cells["product"] = _evidence_cell(source, product[0])
    cells["rating"] = _evidence_cell(source, rating[0])
    proof = {
        "source_kind": "native_outlook_table", "page_number": page["page_number"],
        "matched_text": "\n".join((header[0][0]["text"], header[-1][0]["text"], target, quote)),
        "block_ids": [cell["id"] for cell in cells.values()], "bboxes": [cell["bbox"] for cell in cells.values()],
        "table_cells": cells,
    }
    return {
        "direction": direction, "metric_direction": direction, "price_direction": direction,
        "price_implication": implication, "conviction": "unknown", "driver_tags": [],
        "assertion_role": "forecast_or_view",
    }, proof


def recover(row, page, source_page):
    """Return a label-only view and native coordinates when an entire row binds."""
    target = normalize_binding_text(row.get("target_product") or "")
    quote = normalize_binding_text(row.get("quote") or "").rstrip("。")
    statement = normalize_binding_text(row.get("statement") or "").rstrip("。")
    subject = normalize_binding_text(row.get("subject") or "")
    if (
        source_page.number + 1 != page.get("page_number")
        or row.get("topic_slot") != "price"
        or row.get("stance_type") != "price_outlook"
        or row.get("attribution_kind") != "author"
        or row.get("strategy_action") != "none"
        or row.get("price_level") not in {None, "unknown"}
        or any(row.get(key) for key in _UNSUPPORTED_FIELDS)
    ):
        return None
    if row.get("horizon_bucket") == "unspecified":
        ocr = _ocr_outlook(row, page, source_page) if row.get("assertion_role") == "forecast_or_view" else None
        return ocr or _daily_outlook(row, page, source_page)
    if (
        not target or subject not in {target, target + "价格"}
        or row.get("assertion_role") != "forecast_or_view"
        or quote not in _RATINGS or statement != target + "短期" + quote
        or row.get("horizon_text") != "短期" or row.get("horizon_bucket") != "short_term"
    ):
        return None
    direction, implication = _RATINGS[quote]
    if row.get("price_implication") != implication or any(
        row.get(key) not in {None, "unknown", direction} for key in ("direction", "price_direction", "metric_direction")
    ):
        return None
    table = _source_table(source_page)
    if not table:
        return None
    header_page, masthead, title, header, words, white, minimum_y = table
    product_cells = _text_cells(words, white, header[1][1], minimum_y)
    rating_cells = _text_cells(words, white, header[-1][1], minimum_y)
    product_hits = [
        (pbox, pwords[0]) for pbox, pwords in product_cells.items()
        if len(pwords) == 1 and pwords[0]["text"] == target
    ]
    if len(product_hits) != 1:
        return None
    product_box, product_word = product_hits[0]
    ratings = [rwords for rbox, rwords in rating_cells.items() if _same_row(rbox, product_box)]
    if len(ratings) != 1 or len(ratings[0]) != 1 or ratings[0][0]["text"] != quote:
        return None
    rating_word = ratings[0][0]
    cells = {"masthead": _evidence_cell(source_page, masthead)}
    if title:
        cells["table_title"] = _evidence_cell(header_page, title)
    cells.update({w["text"]: _evidence_cell(header_page, w) for w, _ in header})
    cells["product"] = _evidence_cell(source_page, product_word)
    cells["rating"] = _evidence_cell(source_page, rating_word)
    current = [cell for cell in cells.values() if cell["page_number"] == page["page_number"]]
    proof = {
        "source_kind": "native_outlook_table", "page_number": page["page_number"],
        "matched_text": "\n".join((header[1][0]["text"], header[-1][0]["text"], target, quote)),
        "block_ids": [c["id"] for c in current], "bboxes": [c["bbox"] for c in current],
        "table_cells": cells,
    }
    fields = {
        "direction": direction, "metric_direction": direction, "price_direction": direction,
        "price_implication": implication, "conviction": "unknown", "driver_tags": [],
    }
    return fields, proof
