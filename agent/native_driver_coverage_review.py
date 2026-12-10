"""Include every original product-scope page in the independent review input."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import native_driver_projection as original
from .historical_view_fields import _text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK


def scope_lines(decision):
    scope = decision.get("product_scope") or decision.get("semantics", {}).get("product_scope")
    return scope.get("lines", ()) if isinstance(scope, dict) else ()


def support_pages(row):
    source = row["code_repairs"][-1]["source"]
    return original.support_pages(row) | {line["page_number"] for line in scope_lines(source["decision"])}


def review_source(row, pages, digest):
    source = original.review_source(row, pages, digest)
    if "projection_version" not in source:
        return source
    lines = scope_lines(source["decision"])
    hashes = {str(line["page_number"]): pages.get(line["page_number"], {}).get("image_sha256") for line in lines}
    if hashes != source.get("scope_page_images", {}) or any(not value for value in hashes.values()):
        raise ValueError("Independent review lacks the original product scope image")
    for line in lines:
        if not line["text"] or _text(line["text"]) not in _text(pages[line["page_number"]].get("text")):
            raise ValueError("Independent review lacks the printed product scope text")
    return source


def ordinary_review_inputs(rows, pdf, digest, folder):
    sources, contexts, images = original.ordinary_review_inputs(rows, pdf, digest, folder)
    missing = {n for row in rows for n in support_pages(row)} - contexts.keys()
    if missing:
        with PYMUPDF_LOCK, pymupdf.open(local_path(pdf)) as doc:
            for n in sorted(missing):
                page = doc[n-1]
                image = original._render(page)
                checksum = hash_bytes(image).hexdigest()
                dest = folder / f"{n}-{checksum}.png"
                if not dest.exists():
                    write_bytes_atomic(dest, image)
                if sha256(dest) != checksum:
                    raise ValueError("Original product scope page image differs")
                images[n] = str(dest)
                contexts[n] = {"page_number": n, "text": page.get_text(), "image_sha256": checksum}
    for row in rows:
        sources[row["item_id"]] = review_source(row, contexts, digest)
    return sources, contexts, images
