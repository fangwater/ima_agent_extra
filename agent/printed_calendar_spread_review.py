"""Bind independent calendar spread review to the cover, forecast and separate rating."""
from hashlib import sha256 as bytes_sha256

import pymupdf

from . import printed_calendar_spread as rule
from .historical_printed_outlook_logic import source_receipt
from .historical_quote_claim_identity import _stage_outputs
from .paths import local_path, read_json, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY

VERSION = "independent-review-v10-printed-calendar-spread-v1"
SOURCE_KEY = "printed_calendar_spread_source"
NOTE = ("核对封面刊期、品种栏、观点原句、仓单或库存条件与月差方向。区分绝对价格估值、"
        "月差走势和右侧独立的中期评级，核实作者使用的推测措辞。\n")
DEPENDENCIES = ("printed_calendar_spread_review", "printed_calendar_spread", "historical_calendar_spread",
                "historical_printed_outlook_logic", "printed_outlook_logic", "numbered_risk_product_scope",
                "historical_view_fields", "native_line_visibility")


def applies(row):
    return row.get("review_reason") == rule.REASON


def _image(doc, n):
    return doc[n - 1].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")


def verify_original(row, pages, doc, digest, *, issue=None):
    old = rule.original(row)
    step = row["code_repairs"][-1]
    proof = rule.prove(old, pages, doc, digest, expected_issue=issue or step["source_proof"]["issue"])
    if not proof or proof != step["source_proof"] or rule.correct(old, proof) != row:
        raise ValueError("Calendar spread fields differ from their source row or edition")
    return {"source_proof": proof, "pdf_sha256": digest, "admission": False,
            "page_hashes": {str(n): bytes_sha256(_image(doc, n)).hexdigest() for n in (1, row["page_number"])}}


def check_scope(row, scope, contexts, digest, *, route_sha256=None):
    proof = scope.get("source_proof") or {}
    if (not applies(row) or row.get("item_type") != "view" or row.get("diagnostics") != [PHYSICAL_ONLY]
            or row.get("review_status") != "review_required" or scope.get("admission") is not False
            or digest != scope.get("pdf_sha256") or proof != row["code_repairs"][-1]["source_proof"]
            or rule.correct(rule.original(row), proof) != row):
        raise ValueError("Calendar spread review requires the exact pending source-bound fields")
    if route_sha256 is not None:
        receipt = scope.get("extraction_receipt") or {}
        if not receipt.get("stage"):
            raise ValueError("Missing original calendar spread extraction")
        stage = local_path(receipt["stage"], must_exist=False)
        path = local_path(stage.parent.parent / "route.json")
        if stage.parent.name != "stages" or sha256(path) != route_sha256 or read_json(path)["pdf_sha256"] != digest:
            raise ValueError("Calendar spread extraction route differs")
        iid = row["item_id"]
        original = source_receipt(rule.original(row), _stage_outputs(path, digest, {iid}).get(iid, ()))
        if not original or original != receipt:
            raise ValueError("Calendar spread first extraction differs")
    for number, anchors in ((1, proof["cover"]), (row["page_number"], proof["anchors"])):
        context = contexts.get(number, {})
        if (not context.get("image_sha256") or context["image_sha256"] != scope["page_hashes"].get(str(number))
                or any(rule.text(line["text"]) not in rule.text(context.get("text")) for line in anchors)):
            raise ValueError("Calendar spread review requires the original cover and complete printed row")


def review_inputs(rows, pages, pdf, digest, folder):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Calendar spread review belongs to a different PDF")
    scopes, contexts, images = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in rows:
            scope = verify_original(row, pages, doc, digest)
            for n in (1, row["page_number"]):
                if n in images:
                    continue
                checksum = scope["page_hashes"][str(n)]
                dest = folder / f"{n}-{checksum}.png"
                if not dest.is_file():
                    write_bytes_atomic(dest, _image(doc, n))
                if sha256(dest) != checksum:
                    raise ValueError("Calendar spread review page checksum differs")
                images[n] = str(dest)
                contexts[n] = {"page_number": n, "text": doc[n-1].get_text(), "image_sha256": checksum}
            check_scope(row, scope, contexts, digest)
            scopes[row["item_id"]] = scope
    return scopes, contexts, images
