"""Reproduce the printed inventory comparisons and attach their two original pages."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import printed_inventory_verdict as rule
from .luna_digest_v2_router import normalize_binding_text as text
from .paths import ROOT, local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK


def _dependencies(block_layout=False):
    return {name: sha256(ROOT / "agent" / (name + ".py")) for name in (
        "printed_inventory_verdict", "printed_inventory_review", "native_line_visibility",
        "native_watermarked_text", "numbered_risk_product_scope",
        *(("numbered_inventory_block", "historical_character_quote_binding") if block_layout else ()))}


def review_scope(row, page, physical, cover):
    proof = rule.checked_source(row, page, physical, cover)
    if proof:
        return {**proof, "rule_sha256": _dependencies("numbered_block" in proof)}


def check_context(row, scope, contexts):
    step = rule.receipt(row)
    if (not step or scope.get("rule_sha256") != _dependencies("numbered_block" in scope)
            or step["source_proof"] != {k: v for k, v in scope.items() if k != "rule_sha256"}):
        raise ValueError("Printed inventory review has no matching field proof")
    previous = {**row, **step["previous"], "code_repairs": [r for r in row["code_repairs"] if r is not step]}
    if rule.correct(previous, step["source_proof"]) != row:
        raise ValueError("Printed inventory fields differ from their source proof")
    n = row["page_number"]
    cover = scope["cover_attribution"]
    selected = [scope["product_title"], *scope["selected_lines"]]
    if block := scope.get("numbered_block"):
        selected += block["numbered_headers"]
        if row["evidence"] != block["quote_binding"]:
            raise ValueError("Numbered inventory review requires the bound quote characters")
    for page, lines in ((1, [cover["issue_title"], cover["printed_date"], cover["byline"], *cover["credentials"]]),
                        (n, selected)):
        context = contexts.get(page) or {}
        if not context.get("image_sha256") or any(l["text"] not in text(context.get("text") or "") for l in lines):
            raise ValueError("Printed inventory review requires the original issue cover and inventory page")


def review_inputs(rows, pages, pdf, digest, directory):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Printed inventory review source checksum differs")
    sources, contexts, images = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        cover = rule.cover_source(doc[0])
        for row in rows:
            number = row["page_number"]
            scope = review_scope(row, pages[number], doc[number-1], cover)
            if not scope:
                raise ValueError("Printed inventory fields do not reproduce their source")
            for n in (1, number):
                if n in contexts:
                    continue
                page = doc[n-1]
                raw = page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                checksum = hash_bytes(raw).hexdigest()
                image = directory / f"{n}-{checksum}.png"
                if not image.exists():
                    write_bytes_atomic(image, raw)
                if sha256(image) != checksum:
                    raise ValueError("Inventory review image checksum differs")
                contexts[n] = {"page_number": n, "text": page.get_text(), "image_sha256": checksum}
                images[n] = str(image)
            check_context(row, scope, contexts)
            sources[row["item_id"]] = scope
    return sources, contexts, images
