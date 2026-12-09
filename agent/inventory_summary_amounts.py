"""Check printed inventory summary cells against amounts independently printed in the prose."""

from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

import numpy as np
from PIL import Image
import pymupdf

from . import tables
from .numbered_risk_product_scope import _paper_lines
from .native_line_visibility import native_line_visibility
from .paths import read_json
from .prepare import _bbox

VERSION = "inventory-summary-raster-amount-check-v1"
_LABELS = (
    (0, 0, "现货"), (0, 1, "地方"), (0, 2, "中间价"), (0, 3, "涨跌"),
    (0, 4, "库存"), (0, 5, "类型"), (0, 6, "总量（吨）"), (0, 7, "增减"),
    (1, 1, "昨日上海"), (1, 5, "仓单"), (2, 1, "今日上海"),
    (2, 5, "LME库存（日）"), (3, 5, "SHFE库存（周）"),
)
_STYLE = Image.Resampling.LANCZOS


def _shape(mask):
    picture = Image.fromarray(np.where(mask, 0, 255).astype(np.uint8))
    return np.asarray(picture.resize((32, 48), _STYLE)) < 128


@lru_cache(maxsize=1)
def _references():
    result = []
    with Image.open(Path(__file__).with_name("inventory_summary_digits.png")) as image:
        ink = np.asarray(image.convert("L")) < 128
    for i, char in enumerate("0123456789.,-"):
        strip = ink[180*i:180*(i+1)]
        for left in range(0, strip.shape[1], 180):
            patch = strip[:, left:left+180]
            ys, xs = np.nonzero(patch)
            if len(xs):
                glyph = patch[ys.min():ys.max()+1, xs.min():xs.max()+1]
                result.append((char, glyph.shape[1]/glyph.shape[0], _shape(glyph)))
    return result


def _printed_token(gray):
    # Excel cell bitmaps can include a thin frame touching the image boundary.
    ink = gray < 110
    for axis in (1, 0):
        indices = np.flatnonzero(ink.mean(axis=axis) < .65)
        if not len(indices):
            return None
        n = ink.shape[1-axis]
        if indices[0] > .12*n or n-1-indices[-1] > .12*n:
            return None
        ink = ink[indices[0]:indices[-1]+1, :] if axis == 1 else ink[:, indices[0]:indices[-1]+1]
    boundaries = np.diff(np.r_[False, ink.any(axis=0), False].astype(int))
    letters = []
    for start, stop in zip(np.flatnonzero(boundaries == 1), np.flatnonzero(boundaries == -1), strict=True):
        band = ink[:, start:stop]
        ys = np.flatnonzero(band.any(axis=1))
        if start == 0 or stop == ink.shape[1]:
            corner = ys[0] == 0 and ys[-1] < .10*ink.shape[0]
            if stop-start <= .04*ink.shape[1] and (corner or len(ys) >= .88*ink.shape[0]):
                continue
            return None
        glyph = band[ys[0]:ys[-1]+1]
        sample = _shape(glyph)
        ratio = glyph.shape[1]/glyph.shape[0]
        distances = {}
        for char, reference_ratio, reference in _references():
            distance = float((sample != reference).mean()) + .05*abs(np.log(ratio/reference_ratio))
            if char not in distances or distance < distances[char]:
                distances[char] = distance
        first, second = sorted(distances, key=distances.get)[:2]
        if distances[first] > .06 or distances[second]-distances[first] < .12:
            return None
        letters.append(first)
    return "".join(letters)


def _gray(page, clip, scale):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)


def _cell_check(page, cell, pictures, expected, *, level):
    if cell["text"] or not cell["bbox"]:
        return None
    area = pymupdf.Rect(cell["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
    inside = [p for p in pictures if area.contains(pymupdf.Rect(p["bbox"]))]
    if len(inside) != 1:
        return None
    pic, = inside
    xref = pic["xref"]
    a, b, c, d, _, _ = pic["transform"]
    if not (xref and a > 0 and d > 0 and b == c == 0 and 0 < pic["width"] <= 1024 and 0 < pic["height"] <= 512):
        return None
    box = pymupdf.Rect(pic["bbox"])
    interior = area + (1, 1, -1, -1)
    if not interior.contains(box):
        return None
    # An adjacent sign outside the embedded image would change the printed amount.
    for margin in (pymupdf.Rect(interior.x0, interior.y0, box.x0, interior.y1),
                   pymupdf.Rect(box.x1, interior.y0, interior.x1, interior.y1),
                   pymupdf.Rect(box.x0, interior.y0, box.x1, box.y0),
                   pymupdf.Rect(box.x0, box.y1, box.x1, interior.y1)):
        margin += (0.6, 0.6, -0.6, -0.6)
        if not margin.is_empty:
            empty = _gray(page, margin, 3)
            if np.ptp(empty) > 4:
                return None
    image = pymupdf.Pixmap(page.parent, xref)
    if image.n not in (3, 4):
        return None
    raw = Image.frombytes("RGBA" if image.n == 4 else "RGB", (image.width, image.height), image.samples)
    token = _printed_token(np.asarray(raw.convert("L")))
    pattern = r"(?:0|[1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\.00" if level else r"-?(?:0|[1-9][0-9]*)"
    if not token or not re.fullmatch(pattern, token) or Decimal(token.replace(",", "")) != expected:
        return None
    # Validate the final painted cell as well as its source bitmap. The unrounded
    # value in the body is required independently for every one of the four cells.
    painted = _gray(page, box, min(12, image.width / box.width))
    if _printed_token(painted) != token:
        return None
    return {"row": cell["row"], "column": cell["column"], "bbox": cell["bbox"], "printed": token,
            "image_xref": xref, "source_image_sha256": sha256(image.samples).hexdigest(),
            "visible_crop_sha256": sha256(painted.tobytes()).hexdigest()}


@lru_cache(maxsize=1)
def _label_references():
    return read_json(Path(__file__).with_name("inventory_summary_labels.json"))


def check_summary(page, changes, spot=None):
    """Bind two prose series to distinct LME daily and SHFE weekly inventory rows."""
    if page.rotation or not 0 < page.rect.width <= 1500 or not 0 < page.rect.height <= 1500 or len(changes) != 2:
        return None
    first, weekly = changes
    if (not re.fullmatch(r"[\u4e00-\u9fff]{1,12}库存", first["series"])
            or weekly["series"] != "上期所" + first["series"]
            or first["reference"] is not None or weekly["reference"] != "较上周"):
        return None
    headings = [l for l in _paper_lines(page) if l["text"] == "每日汇总"]
    if len(headings) != 1 or not all(native_line_visibility(page, headings)):
        return None
    found, _ = tables.extract(page, page.number+1, _bbox)
    if len(found) != 1:
        return None
    rows = found[0]["rows"]
    if len(rows) != 4 or any(len(r) != 8 for r in rows):
        return None
    labels = []
    for n, c, name in _LABELS:
        cell = rows[n][c]
        if re.sub(r"\s+", "", cell["text"] or "") != name or not cell["bbox"]:
            return None
        box = pymupdf.Rect(cell["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
        pixels = _gray(page, box + (1, 1, -1, -1), 2)
        check = {"size": list(reversed(pixels.shape)), "sha256": sha256(pixels.tobytes()).hexdigest()}
        if _label_references().get(name) != check:
            return None
        labels.append({"text": name, "bbox": cell["bbox"], **check})
    pictures = page.get_image_info(xrefs=True)
    cells = []
    for n, change in enumerate(changes, 2):
        if (change["level_unit"] != "吨" or change["change_unit"] not in (None, "吨")
                or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?吨", change["level"])
                or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", change["magnitude"])
                or change["direction"] not in ("down", "up")):
            return None
        sign = "减" if change["direction"] == "down" else "增"
        if change["change"] != sign + change["magnitude"] + (change["change_unit"] or ""):
            return None
        amount = Decimal(change["level"][:-1])
        delta = Decimal(change["magnitude"]) * (-1 if change["direction"] == "down" else 1)
        for col, value in ((6, amount), (7, delta)):
            bound = _cell_check(page, rows[n][col], pictures, value, level=col == 6)
            if not bound:
                return None
            cells.append(bound)
    if spot is not None:
        bound = _cell_check(page, rows[2][2], pictures, spot, level=True)
        if not bound:
            return None
        cells.append(bound)
    return {"version": VERSION, "page_number": page.number+1, "heading": headings[0],
            "table_bbox": found[0]["bbox"], "labels": labels, "cells": cells}
