"""Check that a native PDF line is painted in the reported position and remains visible."""

import pymupdf

from .luna_digest_v2_router import normalize_binding_text


def _later_paint(page):
    """A table border often has one path containing many disjoint filled rectangles."""
    rectangles = {
        path["seqno"]: [item[1] for item in path["items"]]
        for path in page.get_drawings()
        if path["type"] == "f" and path["items"] and all(item[0] == "re" for item in path["items"])
    }
    paint = []
    for seq, (operation, bounds) in enumerate(page.get_bboxlog()):
        if operation in {"fill-path", "stroke-path", "fill-image", "fill-shade"}:
            for rect in rectangles.get(seq, [pymupdf.Rect(bounds)]):
                paint.append((seq, rect))
    return paint


def native_line_visibility(page, lines, *, allow_red=False):
    """Verify opaque dark glyphs and reject a subsequently overpainted letter.

    Match the actual character stream at the provided normalized coordinates.
    Even when an image, fill or unrecognized drawing could be transparent,
    an intersection is insufficient evidence for using that text as a source.
    """
    if page.rotation or not lines:
        return [False] * len(lines)
    marks = []
    for span in page.get_texttrace():
        red = allow_red and span["color"] == (1., 0., 0.)
        if (span["type"] != 0 or span["opacity"] != 1 or span["colorspace"] not in (1, 3)
                or (max(span["color"]) > .85 and not red)):
            continue
        for code, _, _, bbox in span["chars"]:
            ch = chr(code)
            if ch.isspace():
                continue
            rect = pymupdf.Rect(bbox)
            marks.append(((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2, ch, rect, span["seqno"]))
    paint = _later_paint(page)
    results = []
    for line in lines:
        x, y, right, bottom = line["bbox"]
        if not (0 <= x < right <= 1 and 0 <= y < bottom <= 1):
            results.append(False)
            continue
        width, height = page.rect.width, page.rect.height
        cells = sorted((m for m in marks if x * width - .01 <= m[0] <= right * width + .01
                        and y * height <= m[1] <= bottom * height), key=lambda m: m[3].x0)
        text = normalize_binding_text("".join(c[2] for c in cells))
        if not text or text != normalize_binding_text(line["text"]):
            results.append(False)
            continue
        first = min(m[4] for m in cells)
        line_bounds = pymupdf.Rect(x * width, y * height, right * width, bottom * height)
        later = [(seq, rect) for seq, rect in paint if seq > first and rect.intersects(line_bounds)]
        results.append(not any(seq > m[4] and rect.intersects(m[3]) for m in cells for seq, rect in later))
    return results
