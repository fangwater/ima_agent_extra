"""Bind an exact product headline to the signer in its physical page header."""

from collections import defaultdict
import re

import pymupdf

from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS, _clean_person_name
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "section-headline-byline-v1"
VERSION_KEY = "section_headline_byline_version"
PUBLISHER = "国泰君安期货"
_REPORT_TITLE = re.compile(r"(?:商品研究晨报|研究晨报|周报合集)")
_MARKER = "【基本面跟踪】"
_HEADLINE = re.compile(r"([\u4e00-\u9fffA-Za-z0-9（）()]{1,11})\s*[:：]\s*([^：:]{1,50})")
_PERSON = r"[\u4e00-\u9fff](?:\s*[\u4e00-\u9fff]){1,3}"
_CODE = r"Z\d{7,9}"
_QUALIFICATION = rf"投资咨询从业资格号\s*[:：]\s*(?P<code>{_CODE})"
_SIGNER = re.compile(rf"(?P<name>{_PERSON})\s*{_QUALIFICATION}"
                     r"(?:\s+[A-Za-z0-9.+_-]+@[A-Za-z0-9.-]+)?")
_NAME_ONLY = re.compile(_PERSON)
_CODE_ONLY = re.compile(_QUALIFICATION)
_PRINTED_Z = re.compile(r"(?<![A-Za-z0-9])Z(?:[ \t]*\d){7,9}(?![A-Za-z0-9])")
_CONTACT = re.compile(r"联系人|联络人|研究助理|分析师助理|审核|审校|复核")
_CONTACT_PERSON = re.compile(rf"(?P<name>{_PERSON})\s*[（(]\s*(?:联系人|联络人|研究助理|分析师助理)\s*[）)]")
_INSTITUTION_ATTRIBUTION = re.compile(
    rf"{PUBLISHER}(?:研究(?:所|院)?|[\u4e00-\u9fff]{{1,6}}(?:晨报|周报|研究所|研究院|团队))?"
)


def supported_report(institution, title, report_analyst):
    return institution == PUBLISHER and not report_analyst and bool(_REPORT_TITLE.search(title or ""))


def _text(text):
    return re.sub(r"\s+", "", text or "").replace(":", "：")


def _product(product):
    return PRODUCT_SYNONYMS.get(product.lower(), PRODUCT_SYNONYMS.get(product, product))


def _lines(page):
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    return sorted(
        ((text, pymupdf.Rect(line["bbox"]))
         for block in page.get_text("dict", flags=flags)["blocks"]
         for line in block.get("lines", ())
         if (text := "".join(span["text"] for span in line["spans"]).strip())),
        key=lambda line: (line[1].y0, line[1].x0),
    )


def _page_headlines(page):
    """Return a unique signer and each heading it physically follows."""
    lines = _lines(page)
    markers = [box for text, box in lines if _text(text) == _MARKER and box.y0 < page.rect.height * 0.38]
    if len(markers) != 1:
        return None
    marker = markers[0]
    headings = []
    for text, box in lines:
        if not 0.07 * page.rect.height < box.y0 < marker.y0:
            continue
        match = _HEADLINE.fullmatch(text)
        if match and (product := _product(match[1])) in PRODUCT_CATALOG:
            headings.append((product, text, box))
    if not 1 <= len(headings) <= 2:
        return None
    if len(headings) == 2 and (
        headings[0][0] == headings[1][0]
        or not 0 < headings[1][2].y0 - headings[0][2].y1 <= 0.065 * page.rect.height
    ):
        return None

    # The byline must be in the header itself, after the last product heading
    # and before the first body label. Next-page and roster credentials stay out.
    bottom = headings[-1][2].y1
    between = [(text, box) for text, box in lines if bottom - 1.5 < box.y0 < marker.y0]
    if len(_PRINTED_Z.findall("\n".join(text for text, _ in between))) != 1:
        # Another Z number is evidence of a possible second owner, even if its
        # name layout is malformed or omitted by the native text extraction.
        return None
    signers = []
    for i, (text, box) in enumerate(between):
        if _CONTACT.search(text) or (i and _CONTACT.fullmatch(between[i - 1][0].strip(" ：:"))):
            continue
        if match := _SIGNER.fullmatch(text):
            signers.append((_text(match["name"]), match["code"], text, box))
        elif _NAME_ONLY.fullmatch(text) and i + 1 < len(between):
            next_text, next_box = between[i + 1]
            if (match := _CODE_ONLY.fullmatch(next_text)) and 0 < next_box.y0 - box.y0 < 0.04 * page.rect.height:
                # The label must remain in the same left-aligned author block.
                if abs(next_box.x0 - box.x0) < 0.12 * page.rect.width:
                    signers.append((_text(text), match["code"], text + "\n" + next_text, box | next_box))
    if len(signers) != 1 or _clean_person_name(signers[0][0]) != signers[0][0]:
        return None
    contacts = {_text(match["name"]) for line, _ in between if (match := _CONTACT_PERSON.match(line))}
    return headings, signers[0], marker, contacts


def _matches_heading(page_rect, headline_box, stored_boxes):
    for stored in stored_boxes or ():
        if not isinstance(stored, (list, tuple)) or len(stored) != 4:
            continue
        if not all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in stored):
            continue
        box = pymupdf.Rect(
            stored[0] * page_rect.width, stored[1] * page_rect.height,
            stored[2] * page_rect.width, stored[3] * page_rect.height,
        )
        area = headline_box.get_area()
        if area > 0 and (headline_box & box).get_area() >= 0.95 * area:
            return True
    return False


def _eligible(view):
    return (
        view.get("attribution_kind") == "author"
        and view.get("review_status") in {"code_validated", "verified"}
        and not view.get("section_byline_v1")
        and view.get("target_product")
        and view.get("quote")
        and isinstance(view.get("page_number"), int)
        and isinstance(view.get("evidence"), dict)
    )


def _matches_attribution(attribution, signer, contacts):
    attribution = _text(attribution)
    if (not attribution or attribution == signer or _INSTITUTION_ATTRIBUTION.fullmatch(attribution)
            or attribution.lower() in {"未知", "unknown"}):
        return True
    names = {name for name in re.split(r"[、，,；;及和]", attribution) if name}
    return signer in names and names <= {signer, *contacts}


def bind_headline_bylines(pdf, pdf_sha, views):
    """Only bind claims whose full quote and evidence box identify the title."""
    by_page = defaultdict(list)
    for view in views:
        if _eligible(view):
            by_page[view["page_number"]].append(view)

    results = {}
    for page_number, page_views in by_page.items():
        if not 1 <= page_number <= len(pdf):
            continue
        page = pdf[page_number - 1]
        if not (parsed := _page_headlines(page)):
            continue
        headings, (name, cert, signature, signature_bbox), marker, contacts = parsed
        by_product = {product: (title, box) for product, title, box in headings}
        for view in page_views:
            evidence = view["evidence"]
            quote = _text(view["quote"])
            product = _product(view["target_product"])
            heading = by_product.get(product)
            if (not heading or evidence.get("page_number") != page_number
                    or _text(heading[0]) != quote or quote not in _text(evidence.get("matched_text"))
                    or not _matches_attribution(view.get("attribution_name"), name, contacts)
                    or not _matches_heading(page.rect, heading[1], evidence.get("bboxes"))):
                continue
            results[view["item_id"]] = {
                "version": VERSION,
                "name": name,
                "cert": cert,
                "product": product,
                "signature_page": page_number,
                "signature": signature,
                "signature_bbox_points": list(signature_bbox),
                "quote_bbox_points": list(heading[1]),
                "section_body_label_bbox_points": list(marker),
                "pdf_sha256": pdf_sha,
            }
    return results


def pdf_headline_bylines(path, pdf_sha, views, *, institution, title, report_analyst=None):
    if not supported_report(institution, title, report_analyst) or not any(_eligible(v) for v in views):
        return {}
    try:
        path = local_path(path)
        if sha256(path) != pdf_sha:
            return {}
        with PYMUPDF_LOCK, pymupdf.open(path) as doc:
            return bind_headline_bylines(doc, pdf_sha, views)
    except (RuntimeError, OSError, ValueError):
        return {}
