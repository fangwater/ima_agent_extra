"""Bind an author's view to a signed product section of the source PDF."""

import re

import pymupdf

from .luna_digest_v2_labels import _clean_person_name
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .report_byline import CERT

TAIL_VERSION = "tail-signed-product-section-v1"
TAIL_VERSION_KEY = "tail_section_byline_version"
TAIL_RUNTIME_ENV = "IMA_TAIL_SECTION_BYLINE_VERSION"

_SIGNATURE = re.compile(r"^[（(]分析师[:：]")
_SINGLE = re.compile(
    r"^[（(]分析师[:：]([\u4e00-\u9fff]{2,4})[，,](?:期货)?(?:投资咨询|交易咨询|从业资格)(?:资格|证书|编号|证|号)*[:：]([FZ]\d{6,9})[）)]$"
)
_HEADER = frozenset(("【行情资讯】", "【行情回顾】", "【市场资讯】"))
_ALIASES = {"国债期货": "国债", "股指期货": "股指"}


def bind_sections(pages, views):
    # A new product header and its terminating signature must enclose the full quote.
    segments = []
    section = None
    previous = ""
    for page_no, text in enumerate(pages, 1):
        for line in text.splitlines():
            line = re.sub(r"\s+", "", line)
            if not line:
                continue
            if line in _HEADER:
                section = (
                    (previous, {})
                    if re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9（）()]{1,16}", previous)
                    else None
                )
            elif _SIGNATURE.match(line):
                match = _SINGLE.fullmatch(line)
                if (
                    section
                    and match
                    and _clean_person_name(match[1])
                    and CERT.fullmatch(match[2])
                ):
                    segments.append((*section, match[1], match[2], page_no, line))
                section = None
            elif section is not None:
                content = section[1]
                content[page_no] = content.get(page_no, "") + line
            previous = line
    results = {}
    for v in views:
        if v.get("attribution_kind") != "author" or v.get("review_status") not in (
            "verified",
            "code_validated",
        ):
            continue
        product = v.get("target_product")
        quote = re.sub(r"\s+", "", v.get("quote") or "")
        evidence = v.get("evidence") or {}
        if len(quote) < 8 or quote not in re.sub(
            r"\s+", "", evidence.get("matched_text") or ""
        ):
            continue
        matches = [
            (n, c, p, s)
            for head, body, n, c, p, s in segments
            if head == _ALIASES.get(product, product)
            and quote in body.get(v["page_number"], "")
        ]
        if len(matches) == 1:
            name, cert, page, signature = matches[0]
            results[v["item_id"]] = {
                "name": name,
                "cert": cert,
                "signature_page": page,
                "signature": signature,
            }
    return results


def pdf_section_bylines(path, sha, views):
    if not views:
        return {}
    try:
        pdf = local_path(path)
        with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
            first = [doc[i].get_text() for i in range(min(2, len(doc)))]
            if not any(re.search(r"(?m)^\s*[（(]\s*分析师\s*[:：]", t) for t in first):
                return {}
            if sha256(pdf) != sha:
                return {}
            pages = first + [doc[i].get_text() for i in range(len(first), len(doc))]
    except (RuntimeError, OSError, ValueError):
        return {}
    return bind_sections(pages, views)
