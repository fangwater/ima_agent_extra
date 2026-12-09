"""Prove a common PDF slide master even when identical streams have distinct xrefs."""

from hashlib import sha256
import re

import pymupdf

from .emotion_logic_scope import _blocks, _cell, _COVER_DATE, _text
from .printed_outlook_section import _background, _folio, _only_block, _REPORT_TITLE


def _opaque_placement(page, ref):
    document = page.parent
    resources = [(image[7], image[-1]) for image in page.get_images(full=True) if image[0] == ref]
    if len(resources) != 1:
        return None
    image_name, form = resources[0]
    forms = [name for xref, name, invoker, _ in page.get_xobjects() if xref == form and invoker == 0]
    if len(forms) != 1:
        return None
    identity = rb"1\s+0\s+0\s+1\s+0\s+0"
    wrapper = rb"q\s+BT\s+[-.\d]+\s+[-.\d]+\s+Td\s+ET\s+Q\s+q\s+" + identity
    if not re.fullmatch(wrapper + rb"\s+cm\s+/" + re.escape(forms[0].encode()) + rb"\s+Do\s+Q\s*", page.read_contents()):
        return None
    prefix = re.match(rb"\s*/Artifact\s+BMC\s+/(?P<state>\w+)\s+gs\s+q\s+"
                      rb"(?P<clip>[-.\d\s]+)\s+re\s+W\*\s+n\s+[-.\d\s]+\s+cm\s+/"
                      + re.escape(image_name.encode()) + rb"\s+Do\s+Q\s+EMC", document.xref_stream(form))
    if prefix is None:
        return None
    kind, value = document.xref_get_key(form, f"Resources/ExtGState/{prefix['state'].decode()}")
    if kind != "xref":
        return None
    state = int(value.split()[0])
    if (set(document.xref_get_keys(state)) != {"Type", "BM", "ca"}
            or document.xref_get_key(state, "BM") != ("name", "/Normal")
            or document.xref_get_key(state, "ca") != ("int", "1")):
        return None
    return {"blend_mode": "Normal", "opacity": 1, "clip": [float(v) for v in prefix["clip"].split()]}


def _master(page):
    anchor = _background(page)
    if not anchor:
        return None
    document, ref = page.parent, anchor["xref"]
    image, = (item for item in page.get_image_info(xrefs=True) if item["xref"] == ref
              and all(abs(a - b) < .5 for a, b in zip(item["bbox"], page.rect)))
    keys = document.xref_get_keys(ref)
    dictionary = {key: list(document.xref_get_key(ref, key)) for key in keys if key != "Length"}
    # Only directly specified opaque native RGB image resources can be compared.
    if (dictionary.get("ColorSpace") != ["name", "/DeviceRGB"]
            or set(dictionary) - {"Type", "Subtype", "Width", "Height", "ColorSpace", "BitsPerComponent",
                                  "Filter", "Interpolate"}
            or image["bpc"] != 8 or image["cs-name"] != "DeviceRGB"):
        return None
    pixmap = pymupdf.Pixmap(document, ref)
    if pixmap.alpha or pixmap.n != 3 or pixmap.colorspace.name != "DeviceRGB":
        return None
    transform = image["transform"]
    if transform[0] <= 0 or transform[3] <= 0 or transform[1] or transform[2]:
        return None
    placement = _opaque_placement(page, ref)
    if placement is None:
        return None
    return {
        **anchor, "decoded_sha256": sha256(pixmap.samples).hexdigest(), "dictionary": dictionary,
        "bbox": list(image["bbox"]), "transform": list(transform), "bits_per_component": image["bpc"],
        "colorspace": pixmap.colorspace.name, "alpha": bool(pixmap.alpha), "placement": placement,
    }


def printed_section_edition(document, source):
    """Prove all printed section boundaries alongside the identical opaque bitmap."""
    number = source["logic"]["page_number"]
    product, title = source["product"], source["panel_heading"]["text"]
    if not 3 < number < len(document):
        return None
    masters, folios = [], []
    contents = previous_heading = next_heading = None
    for page in document:
        blocks = _blocks(page)
        n = page.number + 1
        if n > 1 and any(_REPORT_TITLE.fullmatch(text) or _COVER_DATE.fullmatch(text) for _, text in blocks):
            return None
        if n > number + 1:
            continue
        if page.rotation or page.rect != document[0].rect:
            return None
        if n > 1:
            master = _master(page)
            if not master:
                return None
            masters.append({"page_number": n, **master})
        if n == 2:
            expected = {"目录", title + "1", "2基本面/持仓数据"}
            if len(blocks) != 3 or {_text(text) for _, text in blocks} != expected:
                return None
            contents = [_cell(page, block) for block in blocks]
            if not all(contents):
                return None
            continue
        folio = _folio(page, blocks)
        if not folio or (folios and any(abs(a - b) > .012 for a, b in zip(folios[0]["bbox"], folio["bbox"]))):
            return None
        folios.append(folio)
        if 2 < n < number:
            previous_heading = _only_block(page, blocks, title)
            if not previous_heading or not any(product in text for _, text in blocks):
                return None
        elif n == number + 1:
            next_heading = _only_block(page, blocks, product + "行情概览")
            if not next_heading or not any(re.fullmatch(r"表1[.．、]昨日行情概览", text) for _, text in blocks):
                return None
    if not all((contents, masters, previous_heading, next_heading)):
        return None
    descriptors = [{k: v for k, v in item.items() if k not in {"xref", "page_number"}} for item in masters]
    if any(item != descriptors[0] for item in descriptors[1:]):
        return None
    return {
        "version": "printed-outlook-section-v2", "issue_date": source["issue_date"], "contents": contents,
        "folios": folios, "slide_masters": masters, "preceding_heading": previous_heading,
        "following_product_heading": next_heading, "selected_page": number,
    }
