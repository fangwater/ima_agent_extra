"""Review issue and observation periods together on the original cover and market page."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import printed_previous_session_lots as rule
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK

VERSION = "independent-review-v10.20"
SOURCE_KEY = "previous_session_lots_source"
NOTE = ("核对封面刊期、正文页眉和完整行情句。按原文检查上一交易时段所属合约或期权、"
        "成交量或持仓量及较前日的手数。原文只写“昨日”时保留相对期间。\n")


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON or rule.PROOF_KEY in row


def _receipt(row):
    receipt = row.get(rule.PROOF_KEY) or {}
    proof = receipt.get("source_proof") or {}
    if (row.get("review_reason") != rule.REVIEW_REASON or row.get("review_status") != "review_required"
            or row.get("diagnostics") != [] or row.get("item_type") != "fact" or row.get("period_text") != "昨日"
            or row.get("asof") is not None or receipt.get("admission") is not False
            or proof.get("rule_version") != rule.VERSION or proof.get("fields") != {"asof": None}
            or not proof.get("issue_date") or receipt.get("previous_fields") != {"asof": proof["issue_date"]}):
        raise ValueError("Previous-session lot counts require the original dated claim and both source pages")
    return receipt, proof


def review_source(row, contexts):
    receipt, proof = _receipt(row)
    number = row["page_number"]
    for page in (1, number):
        context = contexts.get(page) or {}
        if context.get("page_number") != page or not context.get("image_sha256"):
            raise ValueError("Missing original cover or market page for previous-session lot counts")
    return {"page_number": number, "support_pages": [1, number], "issue_date": proof["issue_date"],
            "original_pdf_sha256": receipt["pdf_sha256"], "cover": proof["cover_anchors"],
            "page_header": proof["page_anchors"], "claim": proof["lot_claim"]["printed_clause"],
            "claim_boxes": proof["lot_claim"]["physical_source"]["bbox"]}


def verify_original(row, pages, document, digest):
    receipt, proof = _receipt(row)
    prior = {**row, **receipt["previous_fields"], **receipt["original_review"]}
    # The grammar was admitted for a pending comparison or a clean single-pass row.
    prior["diagnostics"] = [rule.DIAGNOSTIC] if prior["review_status"] == "needs_code_repair" else []
    number = row["page_number"]
    if (receipt.get("pdf_sha256") != digest or number not in pages
            or rule.proof(prior, pages[number], document[number - 1], digest, proof["prepared_ref"],
                          pages=pages, fresh=prior["review_status"] == "ready_for_review") != proof):
        raise ValueError("Previous-session lot claim, edition or original render differs")


def ordinary_review_inputs(rows, pages, pdf, digest, cache):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Previous-session review PDF differs from extraction")
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            iid = row["item_id"]
            try:
                verify_original(row, pages, document, digest)
                for number in (1, row["page_number"]):
                    if number not in images:
                        physical = document[number - 1]
                        raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                        checksum = hash_bytes(raw).hexdigest()
                        image = cache / f"{number}-{checksum}.png"
                        if not image.exists():
                            write_bytes_atomic(image, raw)
                        if sha256(image) != checksum:
                            raise ValueError("Original review page checksum differs")
                        images[number] = str(image)
                        contexts[number] = {"page_number": number, "text": physical.get_text(), "image_sha256": checksum}
                sources[iid] = review_source(row, contexts)
            except (ValueError, OSError, TypeError, KeyError, IndexError) as error:
                blockers[iid] = str(error)
    return sources, contexts, images, blockers
