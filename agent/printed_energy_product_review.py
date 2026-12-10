"""Independent review material for product ownership recovered from an energy report."""
from hashlib import sha256 as bytes_hash

import pymupdf

from . import printed_energy_detail as detail
from .historical_printed_outlook_logic import edition_scope, source_receipt
from .historical_quote_claim_identity import _stage_outputs
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json, relative, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "independent-review-v10-printed-energy-product-v1"
SOURCE_KEY = "printed_energy_product_source"
NOTE = ("含 printed_energy_product_source 的观点，请核对刊期、品种代码、引文所在栏和原页。"
        "分别检查观点是否属于该品种、是否涉及其他合约，以及其余字段是否有原文依据。\n")
DEPENDENCIES = ("printed_energy_detail", "historical_printed_energy_detail", "printed_energy_product_review",
                "historical_printed_outlook_logic", "printed_outlook_logic", "native_line_visibility",
                "numbered_risk_product_scope", "historical_view_fields", "luna_digest_v2_labels")


def applies(row):
    return row.get("review_reason") == detail.REASON and bool(detail.receipt(row))


def render(doc, n):
    return doc[n-1].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")


def verify_original(row, pages, doc, digest):
    step = detail.receipt(row)
    old = detail.original(row, step)
    proof = detail.prove(old, pages, doc, step["source_proof"]["issue"]["day"])
    if not proof or proof != step["source_proof"] or detail.correct(old, proof) != row:
        raise ValueError("Printed product correction differs from the original page or archived fields")
    hashes = {str(n): bytes_hash(render(doc, n)).hexdigest() for n in (1, row["page_number"])}
    return {"source_proof": proof, "page_hashes": hashes, "pdf_sha256": digest, "admission": False}


def check_scope(row, scope, contexts, digest, *, route_sha256):
    step = detail.receipt(row)
    if (not applies(row) or scope.get("source_proof") != step["source_proof"] or scope.get("pdf_sha256") != digest
            or scope.get("admission") is not False or row["diagnostics"] != [PRODUCT_SENTIMENT_PENDING]
            or row["review_status"] != "review_required"):
        raise ValueError("Printed product scope differs from the selected pending view")
    old = detail.original(row, step)
    if detail.correct(old, step["source_proof"]) != row:
        raise ValueError("Printed product scope differs from the field correction")
    route_file = local_path(scope["route_path"])
    if sha256(route_file) != route_sha256 or read_json(route_file)["pdf_sha256"] != digest:
        raise ValueError("Printed product scope belongs to a different extraction route")
    iid = row["item_id"]
    raw = source_receipt(old, _stage_outputs(route_file, digest, {iid}).get(iid, ()))
    if not raw or raw != scope.get("extraction_receipt"):
        raise ValueError("Printed product scope lacks its exact first extraction")
    proof = scope["source_proof"]
    for n, anchors in ((1, proof["issue"]["anchors"]), (row["page_number"], proof["visible_detail"])):
        ctx = contexts.get(n, {})
        if (not ctx.get("image_sha256") or ctx["image_sha256"] != scope["page_hashes"].get(str(n))
                or any(detail.text(line["text"]) not in detail.text(ctx["text"]) for line in anchors)):
            raise ValueError("Printed product review requires the cover and detail page images")


def historical_inputs(rows, bundle, route_path, route, doc, digest):
    if not rows:
        return {}
    if sha256(local_path(doc.name)) != digest or route["pdf_sha256"] != digest:
        raise ValueError("Printed product original PDF differs")
    _, active = edition_scope(route, doc.name, bundle)
    pages = build_pages_from_route(route)[0]
    stages = _stage_outputs(route_path, digest, {row["item_id"] for row in rows})
    scopes = {}
    for row in rows:
        iid = row["item_id"]
        old = detail.original(row, detail.receipt(row))
        raw = source_receipt(old, stages.get(iid, ()))
        if raw and {1, row["page_number"]} <= active:
            scopes[iid] = {**verify_original(row, pages, doc, digest), "extraction_receipt": raw,
                           "route_path": relative(route_path)}
    return scopes


def review_inputs(rows, pages, pdf, digest, folder):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Printed product original PDF differs")
    scopes, contexts, images = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in rows:
            scope = verify_original(row, pages, doc, digest)
            for n in (1, row["page_number"]):
                if n not in pages:
                    raise ValueError("Printed product review page absent from the route")
                if n in images:
                    continue
                raw = render(doc, n)
                checksum = scope["page_hashes"][str(n)]
                dest = folder / f"{n}-{checksum}.png"
                if not dest.is_file():
                    write_bytes_atomic(dest, raw)
                if sha256(dest) != checksum:
                    raise ValueError("Printed product review image differs")
                contexts[n] = {"page_number": n, "text": doc[n-1].get_text("text"), "image_sha256": checksum}
                images[n] = str(dest)
            scopes[row["item_id"]] = scope
    return scopes, contexts, images
