"""Review an original printed conditional two-sided volatility warning."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import publisher_credit_review as prior, ruled_two_sided_volatility_risk as rule
from .historical_view_fields import _text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "independent-review-v10.25"
SOURCE_MARKER = "conditional_two_sided_volatility_risk"
NOTE = ("核对同一品种行内印刷的短期双向波动风险、监管收紧及多头可能止盈的条件。"
        "分别核对相邻建议、独立的远期评级和波动风险。双向波动风险不提供区间价格、价格高低或涨跌方向。\n")


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON


def _receipt(row):
    repairs = row.get("code_repairs") or ()
    receipt = repairs[-1] if repairs else {}
    proof = receipt.get("source_proof") or {}
    if (receipt.get("code") != rule.REVIEW_CODE or receipt.get("rule_version") != rule.VERSION
            or proof.get("rule_version") != rule.VERSION or proof.get("admission") is not False
            or row.get("attribution_kind") != "author" or row.get("attribution_name") is not None
            or row.get("diagnostics") != [PRODUCT_SENTIMENT_PENDING]
            or any(row.get(key) != "unknown" for key in (
                "price_direction", "price_implication", "price_level", "direction", "metric_direction",
            ))
            or row.get("page_number") != proof.get("page_number") or row.get("target_product") != proof.get("target_product")
            or row.get("evidence") != proof.get("original_binding")
            or _text(row.get("quote")).rstrip("。") != proof.get("risk_clause")
            or row.get("statement") != proof["risk_clause"] + "。"):
        raise ValueError("The risk review requires the bound single-row warning")
    return receipt


def require_render(row, context):
    if not applies(row):
        return prior.require_render(row, context)
    proof = _receipt(row)["source_proof"]
    text = _text((context or {}).get("text"))
    if (not context or context.get("page_number") != row["page_number"] or not context.get("image_sha256")
            or any(key["text"] not in text for key in (*proof["headers"], proof["product_cell"], proof["other_column"]))
            or text.count(proof["risk_clause"]) != 2):
        raise ValueError("Original risk row, duplicated clause or separate forward column is missing")
    return {"page_number": row["page_number"], SOURCE_MARKER: proof}


def verify_original(row, routed, physical):
    if not applies(row):
        return prior.verify_original(row, routed, physical)
    receipt = _receipt(row)
    old = {**row, **receipt["original_fields"], "code_repairs": row["code_repairs"][:-1],
           "review_status": receipt["original_review_status"], "review_reason": receipt["original_review_reason"],
           "diagnostics": receipt["original_diagnostics"]}
    if rule.prove(old, routed, physical) != receipt["source_proof"]:
        raise ValueError("The original printed volatility warning or its row changed")
    return {"page_number": row["page_number"], SOURCE_MARKER: receipt["source_proof"]}


def ordinary_inputs(rows, pages, pdf, digest, cache):
    current = [row for row in rows if applies(row)]
    legacy = [row for row in rows if not applies(row)]
    result = prior.ordinary_inputs(legacy, pages, pdf, digest, cache) if legacy else ({}, {}, {}, {})
    sources, contexts, images, blockers = result
    if not current:
        return result
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Volatility warning support differs from the original PDF")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in current:
            iid = row["item_id"]
            number = row["page_number"]
            try:
                physical = doc[number - 1]
                source = verify_original(row, pages[number], physical)
                if number not in contexts:
                    raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                    checksum = hash_bytes(raw).hexdigest()
                    image = cache / f"{number}-{checksum}.png"
                    if not image.exists():
                        write_bytes_atomic(image, raw)
                    if sha256(image) != checksum:
                        raise ValueError("Original volatility risk page image differs")
                    contexts[number] = {"page_number": number, "text": physical.get_text(), "image_sha256": checksum}
                    images[number] = str(image)
                if source != require_render(row, contexts[number]):
                    raise ValueError("Volatility warning review bindings differ")
                sources[iid] = source
            except (ValueError, OSError, TypeError, IndexError, KeyError) as error:
                blockers[iid] = str(error)
    return result
