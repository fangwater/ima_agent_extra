"""Review repeated product risk rows with the issuer's printed republication credit."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import publisher_credit_risk as rule, repeated_product_risk_review as prior
from .historical_view_fields import _text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "independent-review-v10.24"
NOTE = ("同页核对免责声明的出版机构、转载时须注明的出处、末行双证署名及两个风险栏。"
        "报告级署名与单条风险判断分别核对。该条没有单独署名时，保留报告作者角色和空的条目署名。\n")


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON


def _source(row):
    repairs = row.get("code_repairs") or ()
    repair = repairs[-1] if repairs else {}
    proof = repair.get("source_proof") or {}
    rows = proof.get("risk_rows") or {}
    publisher = proof.get("publisher") or {}
    if (repair.get("code") != rule.REVIEW_CODE or repair.get("rule_version") != rule.VERSION
            or proof.get("rule_version") != rule.VERSION or proof.get("admission") is not False
            or row.get("attribution_kind") != "author" or row.get("attribution_name") is not None
            or row.get("diagnostics") != [PRODUCT_SENTIMENT_PENDING] or row.get("price_direction") is not None
            or row.get("price_implication") != "unknown" or row.get("page_number") != 1 or rows.get("page_number") != 1
            or rows.get("target_product") != row.get("target_product") or rows.get("location") != row.get("evidence")
            or proof.get("visible_risk_lines") != [True, True]
            or not publisher or repair.get("original_attribution_name") != publisher["issuer"]):
        raise ValueError("Publisher role and bound risk row require the scoped original-page receipt")
    return {**{key: rows[key] for key in ("page_number", "target_product", "source_rows", "original_binding", "location")},
            "publisher_credit": publisher}


def require_render(row, context):
    if not applies(row):
        return prior.require_review_source(row, context)
    source = _source(row)
    text = _text((context or {}).get("text"))
    credit = source["publisher_credit"]
    lines = [*credit["disclaimer_lines"], credit["signature"]]
    for entry in source["source_rows"]:
        lines.extend([entry["risk_line"], entry["product_label"]])
    if (not context or context.get("page_number") != 1 or not context.get("image_sha256")
            or any(_text(line["text"]) not in text for line in lines)):
        raise ValueError("Publisher credit or product risk row is missing on the original page")
    return source


def verify_original(row, page, physical):
    if not applies(row):
        return prior.verify_review_source(row, page, physical)
    source = _source(row)
    repairs = row["code_repairs"]
    receipt = repairs[-1]
    old = {**row, "code_repairs": repairs[:-1], "review_status": receipt["original_review_status"],
           "review_reason": receipt["original_review_reason"], "attribution_name": receipt["original_attribution_name"],
           "diagnostics": receipt["original_diagnostics"]}
    if rule.prove(old, page, physical) != receipt["source_proof"]:
        raise ValueError("The printed issuer or the product-specific risk warning changed")
    return source


def ordinary_inputs(rows, pages, pdf, digest, cache):
    legacy = [r for r in rows if not applies(r)]
    current = [r for r in rows if applies(r)]
    result = prior.ordinary_review_inputs(legacy, pages, pdf, digest, cache) if legacy else ({}, {}, {}, {})
    sources, contexts, images, blockers = result
    if not current:
        return result
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Publisher-credit source checksum differs")
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        pg = document[0]
        raw = pg.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
        checksum = hash_bytes(raw).hexdigest()
        image = cache / f"1-{checksum}.png"
        if not image.exists():
            write_bytes_atomic(image, raw)
        if sha256(image) != checksum:
            raise ValueError("Publisher-credit source image differs")
        context = {"page_number": 1, "text": pg.get_text(), "image_sha256": checksum}
        for row in current:
            iid = row["item_id"]
            try:
                source = verify_original(row, pages[1], pg)
                if source != require_render(row, context):
                    raise ValueError("Publisher-credit review inputs differ")
                sources[iid] = source
                contexts[1] = context
                images[1] = str(image)
            except (ValueError, KeyError, IndexError, OSError, TypeError) as error:
                blockers[iid] = str(error)
    return result
