"""Prove a malformed cached numeric token from exact glyph masks on one PDF page."""

from collections import defaultdict
from hashlib import sha256 as hash_bytes
from io import BytesIO
from math import ceil, floor
import re

import numpy as np
from PIL import Image

from .historical_option_comparison import _text
from .printed_previous_session_lots import _anchors

VERSION = "same-page-numeric-glyphs-v1"
_MALFORMED = re.compile(r"[0-9]{1,5}[+-]")
_TOKEN = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?%?")
_SIGNED = re.compile(r"[+-][0-9]{1,5}")
_CEILING = .40


def _components(image, bbox):
    width, height = image.size
    left, top, right, bottom = bbox
    if not 0 < left < right < 1 or not 0 < top < bottom < 1:
        return []
    bounds = floor(left * width), floor(top * height), ceil(right * width), ceil(bottom * height)
    pixels = np.asarray(image.crop(bounds)) < 110
    cut = np.diff(np.r_[False, pixels.any(axis=0), False].astype(int))
    result = []
    for a, b in zip(np.flatnonzero(cut == 1), np.flatnonzero(cut == -1), strict=True):
        band = pixels[:, a:b]
        ink_rows = np.flatnonzero(band.any(axis=1))
        glyph = band[ink_rows[0]:ink_rows[-1] + 1, :]
        result.append((glyph.shape, hash_bytes(glyph.tobytes()).hexdigest()))
    return result


def _embedded_page_image(physical):
    if physical.rotation:
        return None
    pictures = physical.get_image_info(xrefs=True)
    if len(pictures) != 1:
        return None
    picture, = pictures
    if (
        not picture["xref"] or tuple(physical.rect) != tuple(picture["bbox"])
        or picture["transform"] != (physical.rect.width, 0, 0, physical.rect.height, 0, 0)
    ):
        return None
    raw = physical.parent.extract_image(picture["xref"])["image"]
    with Image.open(BytesIO(raw)) as source:
        gray = source.convert("L")
    return gray, hash_bytes(raw).hexdigest()


def recover_signed_integer(physical, bad_cell, lines, frozen_page):
    """Require an exact ink-mask match for every glyph before reading a malformed token."""
    original = _text(bad_cell["text"])
    if not _MALFORMED.fullmatch(original):
        return None
    source = _embedded_page_image(physical)
    if source is None:
        return None
    image, source_hash = source
    glyphs = _components(image, bad_cell["bbox"])
    if not glyphs or len(glyphs) != len(original):
        return None
    references = defaultdict(list)
    target = bad_cell["ocr_id"]
    attested = _anchors({"malformed_cell": bad_cell}, frozen_page)
    if not attested:
        return None
    for cell in lines:
        token = _text(cell["text"])
        if cell["ocr_id"] == target or cell["bbox"][1] > _CEILING or not _TOKEN.fullmatch(token):
            continue
        refs = _components(image, cell["bbox"])
        if not refs or len(refs) != len(token) or not set(refs).intersection(glyphs):
            continue
        anchor = _anchors({"numeric_ref": cell}, frozen_page)
        if not anchor:
            continue
        for shape, char in zip(refs, token, strict=True):
            if shape in glyphs:
                references[shape].append((char, anchor["numeric_ref"]))
    readings = []
    for size, checksum in glyphs:
        ref = references[size, checksum]
        symbols = {char for char, _ in ref}
        if len(symbols) != 1:
            return None
        character, = symbols
        # Preserve one reproducible source entry per reference cell.
        entries = {item["id"]: item for _, item in ref}
        readings.append({"size": list(size), "mask_sha256": checksum, "character": character,
                         "same_page_references": [entries[key] for key in sorted(entries)]})
    corrected = "".join(reading["character"] for reading in readings)
    if not _SIGNED.fullmatch(corrected):
        return None
    return {
        "rule_version": VERSION, "embedded_image_sha256": source_hash,
        "ocr_before": original, "glyph_reading": corrected, "original_cell": attested["malformed_cell"],
        "glyphs": readings,
    }
