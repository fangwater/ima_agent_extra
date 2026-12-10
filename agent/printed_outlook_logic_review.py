"""Bind independent outlook review to the printed logic and watch columns and cover."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import printed_outlook_logic as logic
from .historical_printed_outlook_logic import edition_scope, source_receipt
from .historical_quote_claim_identity import _stage_outputs
from .luna_digest_v2_router import normalize_binding_text as text
from .paths import ROOT, local_path, relative, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import OUTLOOK_ROW_PENDING

NOTE = "核对封面刊期、品种和短期判断。驱动取自近期市场逻辑，另栏关注要点保留为监测事项。"
_FILES = ("printed_outlook_logic.py", "printed_outlook_logic_review.py", "historical_printed_outlook_logic.py",
          "product_outlook_grid.py", "contract_outlook_grid.py", "native_line_visibility.py")


def _page(doc, number):
    return doc[number-1].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")


def _source(row, doc, cache):
    step = logic.receipt(row)
    old = logic.original(row, step)
    proof = logic.prove(old, doc, step["source_proof"]["issue_date"], cache=cache)
    if not proof or proof != step["source_proof"] or logic.correct(old, proof) != row:
        raise ValueError("Outlook summary and tag roles differ from the printed columns")
    pages = {1, row["page_number"]}
    for n in pages:
        key = ("original_page_sha256", n)
        if key not in cache:
            cache[key] = hash_bytes(_page(doc, n)).hexdigest()
    return {"source_proof": proof, "page_hashes": {str(n): cache["original_page_sha256", n] for n in sorted(pages)},
            "rule_sha256": {name: sha256(ROOT / "agent" / name) for name in _FILES}, "admission": False}


def historical_scopes(rows, bundle, route_path, route, doc, digest):
    if not rows:
        return {}
    if bundle["pdf_sha256"] != digest or route["pdf_sha256"] != digest or sha256(local_path(doc.name)) != digest:
        raise ValueError("Printed outlook review belongs to a different PDF")
    _, active = edition_scope(route, doc.name, bundle)
    stages = _stage_outputs(route_path, digest, {v["item_id"] for v in rows})
    result, cache = {}, {}
    for row in rows:
        if not {1, row["page_number"]} <= active:
            continue
        old = logic.original(row, logic.receipt(row))
        first = source_receipt(old, stages[row["item_id"]])
        if first:
            result[row["item_id"]] = {**_source(row, doc, cache), "extraction_receipt": first,
                                      "route_path": relative(route_path), "route_sha256": sha256(route_path)}
    return result


def check_scope(row, scope, contexts, digest):
    step = logic.receipt(row)
    if (not step or step["source_proof"] != scope.get("source_proof") or scope.get("admission") is not False
            or row.get("item_type") != "view" or row.get("diagnostics") != [OUTLOOK_ROW_PENDING]
            or row.get("review_reason") != logic.REASON):
        raise ValueError("Outlook review lacks its complete printed-column repair")
    old = logic.original(row, step)
    if logic.correct(old, step["source_proof"]) != row:
        raise ValueError("Outlook review contains fields outside the printed-column proof")
    route = local_path(scope["route_path"])
    if sha256(route) != scope["route_sha256"]:
        raise ValueError("Outlook review route changed")
    stages = _stage_outputs(route, digest, {row["item_id"]})
    first = source_receipt(old, stages[row["item_id"]])
    if not first or first != scope.get("extraction_receipt"):
        raise ValueError("Outlook review lacks the pinned original extraction")
    proof = step["source_proof"]
    if scope.get("rule_sha256") != {name: sha256(ROOT / "agent" / name) for name in _FILES}:
        raise ValueError("Outlook review rule dependencies differ")
    required = {1: proof["cover"], row["page_number"]: [*proof["cells"].values(), *proof["source_credit"]]}
    for n, anchors in required.items():
        ctx = contexts.get(n, {})
        checksum = scope.get("page_hashes", {}).get(str(n))
        if (not checksum or checksum != ctx.get("image_sha256")
                or any(text(a["text"]) not in text(ctx.get("text") or "") for a in anchors)):
            raise ValueError("Outlook review requires matching cover and rating-table pages")


def review_inputs(rows, pages, pdf, digest, folder):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Printed outlook source PDF differs")
    sources, contexts, images, cache = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in rows:
            scope = _source(row, doc, cache)
            for n in (1, row["page_number"]):
                if n not in pages:
                    raise ValueError("Printed outlook review page missing from the extraction route")
                if n in images:
                    continue
                raw = _page(doc, n)
                checksum = scope["page_hashes"][str(n)]
                dest = folder / f"{n}-{checksum}.png"
                if not dest.is_file():
                    write_bytes_atomic(dest, raw)
                if sha256(dest) != checksum:
                    raise ValueError("Printed outlook review image differs")
                contexts[n] = {"page_number": n, "text": doc[n-1].get_text("text"), "image_sha256": checksum}
                images[n] = str(dest)
            sources[row["item_id"]] = scope
    return sources, contexts, images
