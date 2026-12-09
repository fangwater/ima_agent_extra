"""Read a dated native masthead followed by six inline raster tokens."""

from datetime import date
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

import numpy as np
from PIL import Image
import pymupdf

from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines

VERSION = "masthead-inline-raster-date-v1"
_CHARACTERS = "0123456789年月日"
_TITLE = re.compile(r"[\u4e00-\u9fff]{1,12}(?:早报|日报)[-－—]")
_DATE = re.compile(r"(20[0-9]{2})年([0-9]{1,2})月([0-9]{1,2})日")


def _ink_key(mask):
    rows, cols = np.nonzero(mask)
    if not len(rows):
        return None
    crop = mask[rows.min():rows.max()+1, cols.min():cols.max()+1]
    return crop.shape, sha256(crop.tobytes()).hexdigest()


@lru_cache(maxsize=2)
def _alphabet(filename, cell_size):
    # Lossless font exemplars. Each row contains variants of the same character.
    path = Path(__file__).with_name(filename)
    with Image.open(path) as atlas:
        mask = np.asarray(atlas.convert("L")) < 128
    lookup = {}
    for row, ch in enumerate(_CHARACTERS):
        strip = mask[row * cell_size:(row + 1) * cell_size]
        for col in range(0, mask.shape[1], cell_size):
            key = _ink_key(strip[:, col:col+cell_size])
            if key and lookup.setdefault(key, ch) != ch:
                raise ValueError("Ambiguous digit in raster masthead alphabet")
    return lookup


def _decode(mask, alphabet):
    boundaries = np.diff(np.r_[False, mask.any(axis=0), False].astype(int))
    letters = []
    for left, right in zip(np.flatnonzero(boundaries == 1), np.flatnonzero(boundaries == -1), strict=True):
        ch = alphabet.get(_ink_key(mask[:, left:right]))
        if ch is None:
            return None
        letters.append(ch)
    return "".join(letters)


def _normalized(box, page):
    return [value / extent for value, extent in zip(box, (page.rect.width, page.rect.height) * 2, strict=True)]


def read_cover(page):
    """Return only the cover's visible issue date. Body-page edition membership is checked separately."""
    try:
        return _read_cover(page)
    except (RuntimeError, pymupdf.mupdf.FzErrorBase):
        # A bad optional image or soft mask must not prevent access to native page text.
        return None


def _read_cover(page):
    if page.number != 0 or page.rotation or max(page.rect.width, page.rect.height) > 2500:
        return None
    lines = _paper_lines(page)
    titles = [line for line in lines if _TITLE.fullmatch(line["text"])]
    if len(titles) != 1:
        return None
    title, = titles
    if any(line != title and line["bbox"][1] < title["bbox"][3] + .06
           and re.search(r"20[0-9]{2}(?:年|[-./])[0-9]{1,2}(?:月|[-./])[0-9]{1,2}", line["text"])
           for line in lines):
        return None
    if native_line_visibility(page, titles) != [True]:
        return None
    _, top, right, bottom = title["bbox"]
    x = right * page.rect.width
    y = (top + bottom) * page.rect.height / 2
    images = sorted((im for im in page.get_image_info(xrefs=True)
                     if im["bbox"][0] >= x - 2 and im["bbox"][1] < y < im["bbox"][3]),
                    key=lambda im: im["bbox"][0])
    if len(images) != 6:
        return None
    masks = {record[0]: record[1] for record in page.get_images()}
    tokens = []
    alphabet = _alphabet("raster_masthead_date_glyphs.png", 128)
    for im in images:
        left, _, x1, _ = im["bbox"]
        a, b, c, d, _, _ = im["transform"]
        mask_xref = masks.get(im["xref"])
        if not (abs(left - x) <= 12 and x1 > x and a > 0 and d > 0 and b == c == 0 and mask_xref
                and d < .2 * page.rect.height and 0 < im["height"] <= 512 and 0 < im["width"] <= 1024):
            return None
        mask = pymupdf.Pixmap(page.parent, mask_xref)
        if mask.n != 1 or (mask.width, mask.height) != (im["width"], im["height"]):
            return None
        ink = np.frombuffer(mask.samples, np.uint8).reshape(mask.height, mask.width) > 127
        token = _decode(ink, alphabet)
        if not token:
            return None
        tokens.append(token)
        x = x1
    printed = "".join(tokens)
    match = _DATE.fullmatch(printed)
    if not match or tokens != [match[1], "年", match[2], "月", match[3], "日"]:
        return None
    try:
        stamp = date(*map(int, match.groups())).isoformat()
    except ValueError:
        return None
    # Compare the fully painted line, including blank space after the date. Overlays,
    # hidden bitmaps and adjacent qualifications can invalidate an embedded image.
    clip = pymupdf.Rect(images[0]["bbox"][0], min(i["bbox"][1] for i in images) - 1,
                        page.rect.width, max(i["bbox"][3] for i in images) + 1)
    rendered = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=clip, colorspace=pymupdf.csGRAY, alpha=False)
    pixels = np.frombuffer(rendered.samples, np.uint8).reshape(rendered.height, rendered.width)
    if _decode(pixels < 128, _alphabet("raster_masthead_date_visible.png", 96)) != printed:
        return None
    return {"version": VERSION, "page_number": 1, "title": title, "date": stamp, "printed": printed,
            "tokens": [{"text": token, "bbox": _normalized(im["bbox"], page), "xref": im["xref"], "smask": masks[im["xref"]]}
                       for token, im in zip(tokens, images, strict=True)],
            "clip_bbox": _normalized(clip, page), "rendered_gray_sha256": sha256(rendered.samples).hexdigest()}
