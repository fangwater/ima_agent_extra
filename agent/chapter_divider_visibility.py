"""Check legacy native evidence against a printed chapter-divider background."""

from hashlib import sha256
import re

import pymupdf

from .luna_digest_v2_router import normalize_binding_text

VERSION = "chapter-divider-visibility-v1"
_RENDER_SCALE = 2


def _text(spans):
    return normalize_binding_text("".join(chr(glyph[0]) for span in spans for glyph in span["chars"]))


def _cover_context(page, artwork, headings):
    if page.rotation:
        return None
    covers = [(index, box) for index, (kind, box) in enumerate(page.get_bboxlog())
              if kind == "fill-image" and pymupdf.Rect(box).get_area() > .94 * page.rect.get_area()]
    if len(covers) != 1:
        return None
    sequence, box = covers[0]
    images = [image for image in page.get_image_info(xrefs=True)
              if all(abs(a - b) < .6 for a, b in zip(image["bbox"], box))]
    if len(images) != 1 or not images[0]["xref"]:
        return None
    image = images[0]
    x, xy, yx, y, _, _ = image["transform"]
    if x <= 0 or y <= 0 or xy or yx:
        return None
    resource = page.parent.extract_image(image["xref"])
    if not resource or resource["smask"]:
        return None
    digest = sha256(resource["image"]).hexdigest()
    if digest not in artwork:
        return None
    spans = page.get_texttrace()
    title = _text(span for span in spans if span["seqno"] > sequence)
    if title not in headings:
        return None
    before = _text(span for span in spans if span["seqno"] < sequence)
    return (sequence, image["xref"], digest, title), before


def _cover(page, quote, artwork, headings):
    result = _cover_context(page, artwork, headings) if quote else None
    return result[0] if result and quote in result[1] else None


def _image_operator(page, image_xref):
    names = {entry[7] for entry in page.get_images() if entry[0] == image_xref}
    if len(names) != 1:
        return None
    name = re.escape(names.pop().encode("ascii"))
    operator = re.compile(
        rb"/P <<[^>]*>> BDC\s+q\s+[-.0-9 ]+ re\s+W\* n\s+[-.0-9 ]+ cm\s+/" + name + rb" Do Q\s+EMC"
    )
    matches = []
    for form in page.get_xobjects():
        xref = form[0]
        content = page.parent.xref_stream(xref)
        matches.extend((xref, content, match) for match in operator.finditer(content))
    return matches[0] if len(matches) == 1 else None


def prove(source, page_number, quote, *, artwork, headings, page_cache=None):
    """Use a disposable PDF clone to compare the original and controlled renders.

    The hash allowlist names inspected bitmap artwork with no source prose.
    Equality must hold with all earlier paint removed and fail with the known
    image itself removed. The real document and its paint state stay intact.
    """
    if not 1 <= page_number <= len(source):
        return None
    page = source[page_number - 1]
    literal = normalize_binding_text(quote)
    if page_cache is None:
        cover = _cover(page, literal, artwork, headings)
    else:
        context_key = ("cover", page_number)
        if context_key not in page_cache:
            page_cache[context_key] = _cover_context(page, artwork, headings)
        context = page_cache[context_key]
        cover = context[0] if literal and context and literal in context[1] else None
    if not cover:
        return None
    sequence, image_xref, digest, title = cover
    cache_key = (page_number, sequence, image_xref, digest, title)
    if page_cache is not None and cache_key in page_cache:
        return page_cache[cache_key]
    operation = _image_operator(page, image_xref)
    if not operation:
        return None
    xref, stream, match = operation
    scaling = pymupdf.Matrix(_RENDER_SCALE, _RENDER_SCALE)
    original_render = page.get_pixmap(matrix=scaling).samples
    with pymupdf.open(stream=source.tobytes(), filetype="pdf") as controlled:
        controlled.update_stream(xref, stream[match.start():])
        rest = controlled[page_number - 1].get_pixmap(matrix=scaling).samples
        if rest != original_render:
            return None
        controlled.update_stream(xref, stream[:match.start()] + stream[match.end():])
        uncovered = controlled[page_number - 1].get_pixmap(matrix=scaling).samples
        if uncovered == original_render:
            return None
    receipt = {
        "rule_version": VERSION, "page_number": page_number, "image_sha256": digest,
        "image_sequence": sequence, "visible_title": title,
        "original_raster_sha256": sha256(original_render).hexdigest(),
        "raster_without_earlier_paint_sha256": sha256(rest).hexdigest(),
        "raster_without_image_sha256": sha256(uncovered).hexdigest(),
        "source_form_sha256": sha256(stream).hexdigest(), "image_operator_sha256": sha256(match[0]).hexdigest(),
        "render_scale": _RENDER_SCALE,
    }
    if page_cache is not None:
        page_cache[cache_key] = receipt
    return receipt
