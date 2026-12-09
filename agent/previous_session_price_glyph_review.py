"""Review a previous-session return with original same-page glyph proof."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import printed_previous_session_price_glyph as rule
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK

VERSION = "independent-review-v10.26"
SOURCE_KEY = "previous_session_price_glyph_source"
NOTE = ("核对同一行情页上标的合约的表格与正文，以及封面和页眉刊期。"
        "仅当原页字形、表格、正文三者相符时采用修订的 OCR 读数。"
        "区分涨跌额与涨跌幅。原文‘昨日’未给出日历观察日。\n")


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON or rule.PROOF_KEY in row


def _receipt(row):
    receipt = row.get(rule.PROOF_KEY) or {}
    proof = receipt.get("source_proof") or {}
    fields = proof.get("fields") or {}
    previous = receipt.get("previous_fields") or {}
    claim = proof.get("claim") or {}
    if (row.get("item_type") != "fact" or row.get("review_status") != "review_required"
            or row.get("diagnostics") != [] or row.get("review_reason") != rule.REVIEW_REASON
            or receipt.get("admission") is not False or row.get("period_text") != "昨日" or row.get("asof") is not None
            or proof.get("rule_version") != rule.VERSION or not proof.get("glyph_proof") or "asof" not in fields or fields.keys() != previous.keys()
            or fields.keys() - {"asof", "comparison_kind", "comparison_basis_text", "raw_value_text"}
            or any(row.get(k) != v for k, v in fields.items()) or not previous.get("asof")
            or previous["asof"] != proof.get("issue_date") or claim.get("measure_type") != row.get("measure_type")):
        raise ValueError("Previous-session price requires the original dated fact and the scoped field correction")
    return receipt, proof


def review_source(row, contexts):
    receipt, proof = _receipt(row)
    pages = [1, row["page_number"]]
    if any((contexts.get(n) or {}).get("page_number") != n or not contexts[n].get("image_sha256") for n in pages):
        raise ValueError("Previous-session price requires both the original cover and the market page")
    return {"page_number": pages[1], "support_pages": pages, "original_pdf_sha256": receipt["pdf_sha256"],
            "issue_date": proof["issue_date"], "cover": proof["cover_anchors"], "page_header": proof["page_anchors"],
            "price_table": proof["price_table"], "glyph_proof": proof["glyph_proof"], "printed_price": proof["claim"],
            "claim_boxes": proof["physical_source"]["bbox"]}


def verify_original(row, pages, document, digest):
    receipt, proof = _receipt(row)
    prior = {**row, **receipt["previous_fields"], **receipt["original_review"], "diagnostics": proof["input_diagnostics"]}
    n = prior["page_number"]
    if (receipt.get("pdf_sha256") != digest or n not in pages or
            rule.proof(prior, pages[n], document[n-1], digest, proof["prepared_ref"], pages=pages,
                       fresh=prior["review_status"] == "ready_for_review") != proof):
        raise ValueError("Previous-session price glyph reading differs from its original PDF")


def ordinary_review_inputs(rows, pages, pdf, digest, cache):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Review PDF differs from the previous-session price evidence")
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            iid = row["item_id"]
            try:
                verify_original(row, pages, document, digest)
                for n in (1, row["page_number"]):
                    if n in images:
                        continue
                    page = document[n-1]
                    raw = page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                    checksum = hash_bytes(raw).hexdigest()
                    image = cache / f"{n}-{checksum}.png"
                    if not image.exists():
                        write_bytes_atomic(image, raw)
                    if sha256(image) != checksum:
                        raise ValueError("Original review price image checksum differs")
                    images[n] = str(image)
                    contexts[n] = {"page_number": n, "text": page.get_text(), "image_sha256": checksum}
                sources[iid] = review_source(row, contexts)
            except (ValueError, OSError, TypeError, KeyError, IndexError) as error:
                blockers[iid] = str(error)
    return sources, contexts, images, blockers
