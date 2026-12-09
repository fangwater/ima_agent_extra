"""Recognize an outlook section in one continuously numbered, single-issue slide deck."""
import hashlib
import re

from .emotion_logic_scope import _blocks, _cell, _COVER_DATE, _text

_REPORT_TITLE = re.compile(r".{1,30}(?:期货)?(?:日报|早报|周报|月报|季报|年报)")


def _folio(page, blocks):
    matches = [b for b in blocks if b[1] == str(page.number + 1) and
               b[0][0] > .85 * page.rect.width and b[0][1] > .85 * page.rect.height]
    return _cell(page, matches[0]) if len(matches) == 1 else None


def _background(page):
    # Reference the same embedded slide master object, not a color or a
    # visually similar screenshot from another report.
    matches = [img for img in page.get_image_info(xrefs=True) if img["xref"] > 0 and
               all(abs(a - b) < .5 for a, b in zip(img["bbox"], page.rect))]
    if len(matches) == 1:
        image = matches[0]
        raw = page.parent.xref_stream_raw(image["xref"])
        return {"xref": image["xref"], "stream_sha256": hashlib.sha256(raw).hexdigest(),
                "width": image["width"], "height": image["height"]}
    return None


def _only_block(page, blocks, text):
    matches = [b for b in blocks if b[1] == text]
    return _cell(page, matches[0]) if len(matches) == 1 else None


def printed_section_edition(document, source):
    """Certify the printed contents page, outlook folios and start of the next section."""
    number = source["logic"]["page_number"]
    product, heading = source["product"], source["panel_heading"]["text"]
    if not 3 < number < len(document):
        return None
    master = None
    folios = []
    contents = []
    previous_heading = None
    next_heading = None
    for page in document:
        blocks = _blocks(page)
        n = page.number + 1
        if n > 1 and any(_REPORT_TITLE.fullmatch(text) for _, text in blocks):
            return None
        if n > number + 1:
            continue
        if page.rotation or page.rect != document[0].rect:
            return None
        if n > 1:
            background = _background(page)
            if not background or (master and background != master):
                return None
            master = background
        if n == 2:
            # In the contents, 1 and 2 are section numbers, not source page numbers.
            entries = [(b, _text(b[1])) for b in blocks]
            expected = {"目录", heading + "1", "2基本面/持仓数据"}
            if len(entries) != 3 or {text for _, text in entries} != expected:
                return None
            contents = [_cell(page, b) for b, _ in entries]
            if not all(contents):
                return None
            continue
        folio = _folio(page, blocks)
        if not folio or (folios and any(abs(a - b) > .012 for a, b in zip(folios[0]["bbox"], folio["bbox"]))):
            return None
        folios.append(folio)
        if 2 < n < number:
            previous_heading = _only_block(page, blocks, heading)
            if (not previous_heading or not any(product in text for _, text in blocks)
                    or any(_COVER_DATE.fullmatch(text) for _, text in blocks)):
                return None
        elif n == number + 1:
            next_heading = _only_block(page, blocks, product + "行情概览")
            if not next_heading or not any(re.fullmatch(r"表1[.．、]昨日行情概览", text) for _, text in blocks):
                return None
    if not all((contents, master, previous_heading, next_heading)):
        return None
    return {"version": "printed-outlook-section-v1", "issue_date": source["issue_date"], "contents": contents,
            "folios": folios, "slide_master": master, "preceding_heading": previous_heading,
            "following_product_heading": next_heading, "selected_page": number}
