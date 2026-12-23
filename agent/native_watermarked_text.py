"""Reproduce visible native glyphs underneath a single masked page image."""

from hashlib import sha256
import re
from unicodedata import normalize

import pymupdf

from .luna_digest_v2_router import normalize_binding_text
from .native_line_visibility import native_line_visibility

VERSION = "native-watermarked-text-v1"
_RENDER_SCALE = 4
_DARK_THRESHOLD = 96
_RAW_FLAGS = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
_PDF_SPACE = rb"[\x00\t\n\x0c\r ]"


def native_literal_lines(page, evidence, literal):
    """Return precise boxes for one contiguous literal inside routed native evidence."""
    if page.rotation or evidence.get("page_number") != page.number + 1:
        return None
    quote = normalize_binding_text(normalize("NFKC", literal))
    if not quote:
        return None
    width, height = page.rect.width, page.rect.height
    scale = (width, height, width, height)
    evidence_boxes = [pymupdf.Rect([v * d for v, d in zip(bounds, scale)])
                      for bounds in evidence.get("bboxes", ())]
    glyphs = []
    for block in page.get_text("rawdict", flags=_RAW_FLAGS)["blocks"]:
        for line in block.get("lines", ()):
            bounds = pymupdf.Rect(line["bbox"])
            if not any(pymupdf.Rect(box.x0 - .5, box.y0 - .5, box.x1 + .5, box.y1 + .5).contains(bounds)
                       for box in evidence_boxes):
                continue
            chars = [char for span in line["spans"] for char in span["chars"]]
            glyphs.append((bounds, chars))
    glyphs.sort(key=lambda pair: (pair[0].y0, pair[0].x0))
    joined = []
    for number, (_, chars) in enumerate(glyphs):
        for index, glyph in enumerate(chars):
            # Match a fullwidth dot as ".", but keep the printed glyph in the receipt so that
            # frozen receipts replay unchanged.
            char = glyph["c"] if glyph["c"] == "．" else normalize_binding_text(glyph["c"])
            joined.extend((letter, number, index, char, glyph["bbox"]) for letter in normalize("NFKC", char))
    text = "".join(letter for letter, *_ in joined)
    if text.count(quote) != 1:
        return None
    start = text.index(quote)
    stop = start + len(quote)
    selected = joined[start:stop]
    if (start and joined[start - 1][1:3] == selected[0][1:3]
            or stop < len(joined) and joined[stop][1:3] == selected[-1][1:3]):
        return None
    lines = {}
    previous = None
    for _, number, index, char, coords in selected:
        if (number, index) == previous:
            continue
        if number not in lines:
            lines[number] = {"text": "", "rect": pymupdf.Rect(coords)}
        lines[number]["text"] += char
        lines[number]["rect"] |= pymupdf.Rect(coords)
        previous = number, index
    for earlier, later in zip(lines, list(lines)[1:]):
        first, second = glyphs[earlier][0], glyphs[later][0]
        if first.x0 < second.x1 and second.x0 < first.x1 and 0 <= second.y0 - first.y1 <= .04 * height:
            continue
        return None
    return [{"text": data["text"], "bbox": [round(v / extent, 8) for v, extent in zip(data["rect"], scale)]}
            for data in lines.values()]


def _top_level_masked_image(page):
    if page.get_xobjects():
        return None
    images = page.get_image_info(xrefs=True)
    if len(images) != 1:
        return None
    image, = images
    if not image["xref"] or not image.get("has-mask"):
        return None
    resources = {(entry[7], entry[1]) for entry in page.get_images() if entry[0] == image["xref"] and entry[1]}
    if len(resources) != 1:
        return None
    name, mask_xref = resources.pop()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        return None
    operator = re.compile(rb"(?<![^\x00\t\n\x0c\r ])/" + name.encode("ascii") + _PDF_SPACE
                          + rb"+Do(?=[\x00\t\n\x0c\r ]|$)")
    placements = []
    for xref in page.get_contents():
        stream = page.parent.xref_stream(xref)
        placements.extend((xref, stream, match) for match in operator.finditer(stream))
    if len(placements) != 1:
        return None
    xref, stream, match = placements[0]
    return image, mask_xref, xref, stream, match


def _ink(page, bbox):
    dimensions = (page.rect.width, page.rect.height, page.rect.width, page.rect.height)
    clip = pymupdf.Rect([v * d for v, d in zip(bbox, dimensions)])
    pixels = page.get_pixmap(matrix=pymupdf.Matrix(_RENDER_SCALE, _RENDER_SCALE), clip=clip,
                             colorspace=pymupdf.csGRAY, alpha=False, annots=False)
    core = bytes(value <= _DARK_THRESHOLD for value in pixels.samples)
    return (pixels.width, pixels.height), core


def watermarked_native_line_proof(page, lines):
    """Return proof only if each target's dark ink mask is unchanged by the image."""
    if page.rotation or not lines:
        return None
    placement = _top_level_masked_image(page)
    if not placement:
        return None
    image, mask_xref, xref, stream, match = placement
    document = page.parent
    with pymupdf.open(stream=document.tobytes(), filetype="pdf") as copy:
        copy.update_stream(xref, stream[:match.start()] + b" " + stream[match.end():])
        bare = copy[page.number]
        if bare.get_image_info() or not all(native_line_visibility(bare, lines)):
            return None
        receipts = []
        for line in lines:
            size, original = _ink(page, line["bbox"])
            bare_size, uncovered = _ink(bare, line["bbox"])
            if size != bare_size or original != uncovered or 1 not in uncovered:
                return None
            receipts.append({**line, "size": list(size), "ink_mask_sha256": sha256(original).hexdigest()})
    return {
        "rule_version": VERSION, "page_number": page.number + 1, "render_scale": _RENDER_SCALE,
        "gray_threshold": _DARK_THRESHOLD, "image_sha256": sha256(document.xref_stream_raw(image["xref"])).hexdigest(),
        "mask_sha256": sha256(document.xref_stream_raw(mask_xref)).hexdigest(),
        "content_sha256": sha256(stream).hexdigest(), "operator_sha256": sha256(match[0]).hexdigest(),
        "lines": receipts,
    }
