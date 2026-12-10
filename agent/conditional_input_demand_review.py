"""Verify an original conditional-use paragraph and its source pages for independent review."""

from hashlib import sha256 as bytes_hash

import pymupdf

from . import conditional_input_projection as rule
from .luna_digest_v2_router import normalize_binding_text as compact
from .paths import local_path, read_json, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY

VERSION = "independent-review-v10-conditional-input-demand-v1"
SOURCE_KEY = "conditional_input_demand_source"
NOTE = ("含 conditional_input_demand_source 的条目须核对原刊期、品种和作者归属。逐字核对配方变动的"
        "条件、可能性、用量和需求支撑，与前一句的配置建议分开判断。核对段尾各署名及证号的归属。\n")
DEPENDENCIES = ("conditional_input_demand", "conditional_input_projection", "conditional_input_demand_review",
                "historical_conditional_input_demand", "historical_printed_outlook_logic", "printed_outlook_logic",
                "native_line_visibility", "numbered_risk_product_scope")


def applies(row):
    return row.get("review_reason") == rule.REASON and bool(rule.receipt(row))


def _anchors(proof):
    n = proof["page_number"]
    result = {1: list(proof["cover"])}
    result.setdefault(n, []).extend(proof["visible_section"])
    return result


def verify_original(row, doc, digest):
    step = rule.receipt(row)
    old = rule.original(row, step)
    proof = rule.prove(old, doc, step["source_proof"]["issue_date"],
                       price_labels=step["rule_version"] == rule.PRICE_LABEL_VERSION)
    if not proof or proof != step["source_proof"] or rule.correct(old, proof) != row:
        raise ValueError("Conditional demand repair differs from the printed paragraph or original fields")
    hashes = {str(n): bytes_hash(_render(doc,n)).hexdigest() for n in _anchors(proof)}
    return {"source_proof": proof, "page_hashes": hashes, "pdf_sha256": digest, "admission": False}


def check_scope(row, scope, contexts, digest, *, route_sha256=None):
    step = rule.receipt(row)
    if (not step or scope.get("admission") is not False or scope.get("pdf_sha256") != digest
            or step["source_proof"] != scope.get("source_proof") or row.get("item_type") != "view"
            or row.get("review_reason") != rule.REASON or row.get("diagnostics") != [PHYSICAL_ONLY]
            or row.get("review_status") != "review_required"):
        raise ValueError("Conditional demand proof differs from its selected item")
    if rule.correct(rule.original(row, step), step["source_proof"]) != row:
        raise ValueError("Conditional demand fields differ from the source-qualified decision")
    if route_sha256 is not None:
        from .historical_conditional_input_demand import first_receipt
        from .historical_quote_claim_identity import _stage_outputs
        raw = scope.get("extraction_receipt") or {}
        if not raw.get("stage"):
            raise ValueError("Historical conditional demand requires the first extraction receipt")
        stage = local_path(raw["stage"], must_exist=False)
        route = local_path(stage.parent.parent / "route.json")
        if stage.parent.name != "stages" or sha256(route) != route_sha256 or read_json(route)["pdf_sha256"] != digest:
            raise ValueError("Historical conditional demand receipt uses a different route")
        records = _stage_outputs(route, digest, {row["item_id"]})
        first = first_receipt(rule.original(row, step), records.get(row["item_id"], ()),
                              price_labels=step["rule_version"] == rule.PRICE_LABEL_VERSION)
        if not first or first != raw:
            raise ValueError("Historical conditional demand receipt differs from its original source")
    for n, anchors in _anchors(step["source_proof"]).items():
        context = contexts.get(n, {})
        if (not context.get("image_sha256") or context["image_sha256"] != scope["page_hashes"].get(str(n))
                or any(compact(line["text"]) not in compact(context.get("text") or "") for line in anchors)):
            raise ValueError("Conditional demand review requires matching issue and section page images")
    return scope


def _render(doc, n):
    return doc[n-1].get_pixmap(matrix=pymupdf.Matrix(1.5,1.5),alpha=False).tobytes("png")


def review_inputs(rows, pages, pdf, digest, folder):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Conditional demand source PDF differs")
    scopes, contexts, images = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in rows:
            scope = verify_original(row, doc, digest)
            for n in _anchors(scope["source_proof"]):
                if n not in pages:
                    raise ValueError("Conditional demand source page missing from routing")
                if n in contexts:
                    continue
                checksum = scope["page_hashes"][str(n)]
                dest = folder / f"{n}-{checksum}.png"
                if not dest.is_file():
                    write_bytes_atomic(dest, _render(doc,n))
                if sha256(dest) != checksum:
                    raise ValueError("Conditional demand original page image differs")
                contexts[n] = {"page_number":n, "text":doc[n-1].get_text(), "image_sha256":checksum}
                images[n] = str(dest)
            scopes[row["item_id"]] = scope
    return scopes, contexts, images
