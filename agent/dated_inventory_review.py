"""Bind an inventory view's independent review to its cover, opinion page and signed-amount table."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import dated_inventory_summary as rule, printed_inventory_verdict as inventory
from .luna_digest_v2_router import normalize_binding_text
from .paths import ROOT, local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK

_FILES = ("dated_inventory_summary.py", "dated_inventory_review.py", "historical_dated_inventory_summary.py",
          "inventory_summary_amounts.py", "inventory_summary_digits.png", "inventory_summary_labels.json",
          "raster_masthead_date.py", "raster_masthead_date_glyphs.png", "raster_masthead_date_visible.png",
          "printed_inventory_verdict.py", "historical_character_quote_binding.py", "native_line_visibility.py",
          "numbered_risk_product_scope.py", "tables.py", "report_byline.py")


def _png(doc, n):
    return doc[n-1].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")


def dependencies():
    return {name: sha256(ROOT / "agent" / name) for name in _FILES}


def review_scope(row, page, doc, cover):
    step = rule.receipt(row)
    if not step:
        return None
    original = {**row, **step["previous"], "code_repairs": [c for c in row["code_repairs"] if c is not step]}
    proof = rule.prove(original, page, doc, cover, allow_friday=step["rule_version"] == rule.FRIDAY_VERSION)
    if not proof or proof["rule_version"] != step["rule_version"] or proof != step["source_proof"] or inventory.correct(original, proof) != row:
        return None
    return {**proof, "review_instructions": rule.NOTE, "rule_sha256": dependencies(),
            "review_page_sha256": {str(n): hash_bytes(_png(doc, n)).hexdigest() for n in (1, 2, 4)}}


def check_context(row, scope, contexts):
    step = rule.receipt(row)
    if (not step or scope.get("rule_sha256") != dependencies() or scope.get("review_instructions") != rule.NOTE
            or step["source_proof"] != {k: v for k, v in scope.items()
                                       if k not in ("rule_sha256", "review_page_sha256", "review_instructions")}):
        raise ValueError("Dated inventory review differs from the original field proof")
    original = {**row, **step["previous"], "code_repairs": [c for c in row["code_repairs"] if c is not step]}
    if inventory.correct(original, step["source_proof"]) != row:
        raise ValueError("Dated inventory fields differ from their source proof")
    cover = scope["cover_attribution"]
    labels = [[cover["issue_title"], cover["byline"], *cover["credentials"]],
              [scope["product_title"], *scope["basis_lines"], *scope["selected_lines"]], [scope["summary"]["heading"]]]
    for n, anchors in zip((1, 2, 4), labels, strict=True):
        context = contexts.get(n) or {}
        expected = (scope.get("review_page_sha256") or {}).get(str(n))
        if (not expected or context.get("image_sha256") != expected
                or any(normalize_binding_text(line["text"]) not in normalize_binding_text(context.get("text") or "") for line in anchors)):
            raise ValueError("Dated inventory review requires all three matching original pages")


def review_inputs(rows, pages, pdf, digest, directory):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Dated inventory review PDF differs from its saved source")
    sources, contexts, images = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        cover = rule._cover(doc[0], None)
        for row in rows:
            scope = review_scope(row, pages[row["page_number"]], doc, cover)
            if not scope:
                raise ValueError("Dated inventory original pages no longer reproduce the pending view")
            for n in (1, 2, 4):
                if n in images:
                    continue
                raw = _png(doc, n)
                checksum = hash_bytes(raw).hexdigest()
                image = directory / f"{n}-{checksum}.png"
                if not image.exists():
                    write_bytes_atomic(image, raw)
                if sha256(image) != checksum:
                    raise ValueError("Dated inventory original page image differs")
                contexts[n] = {"page_number": n, "text": doc[n-1].get_text(), "image_sha256": checksum}
                images[n] = str(image)
            check_context(row, scope, contexts)
            sources[row["item_id"]] = scope
    return sources, contexts, images
