"""Prepare independent review of a bound single-option order from its original page."""

import re
from hashlib import sha256 as hash_bytes
from unicodedata import normalize

import pymupdf

from . import printed_single_option_contract as rule
from .luna_digest_v2_router import normalize_binding_text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK

SOURCE_KEY = "single_option_order_source"
PROMPT = (
    "含 single_option_order_source 的条目须从原图逐一核对品种、交割月原位数字、C/P、行权价及原文买卖动作。"
    "不得根据买卖期权、看涨或看跌权利推断标的期货涨跌、期货交易动作或跨期价差。"
    "核对这条单腿期权指令的摘要、引用和动作范围；无法独立确认时保留待处理。\n"
)


def applies(row):
    return bool((row.get("evidence") or {}).get("option_order"))


def require_review_source(row, page_context):
    """Require exact structured output, original quote region, and pinned page render."""
    receipt = row.get(rule.PROOF_KEY) or {}
    evidence = row.get("evidence") or {}
    order = evidence.get("option_order")
    source = receipt.get("evidence")
    context = page_context or {}
    if (not isinstance(order, dict) or not isinstance(source, dict) or receipt.get("admission") is not False
            or not re.fullmatch(r"[0-9a-f]{64}", receipt.get("original_review_image_sha256") or "")
            or context.get("image_sha256") != receipt["original_review_image_sha256"]
            or context.get("page_number") != row.get("page_number")
            or source.get("page_number") != row.get("page_number") or not source.get("bboxes")
            or {k: v for k, v in evidence.items() if k != "option_order"} != source
            or row.get("quote") != receipt.get("quote") or row.get("diagnostics")):
        raise ValueError("Single-option order review requires the exact original source and rendered page")
    expected = {
        **receipt["option"], "order_side": receipt["option_order_side"],
        "printed_token": receipt["printed_token"], "printed_order_verb": receipt["printed_order_verb"],
        "rule_version": rule.VERSION,
    }
    original = rule.contract_from_text(order.get("printed_token"), row.get("target_product"))
    quote = normalize_binding_text(normalize("NFKC", row["quote"]))
    context_text = normalize_binding_text(normalize("NFKC", context.get("text") or ""))
    if (order != expected or original != receipt["option"] or not quote or context_text.count(quote) != 1
            or row.get("contract") != order.get("normalized_contract")
            or any(row.get(field) != value for field, value in rule._FUTURES_FIELDS.items())):
        raise ValueError("Single-option order fields differ from their physical source")
    return order


def ordinary_review_inputs(rows, pages, pdf, digest, folder):
    """Recheck every eligible original PDF page and attach its immutable review image."""
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Single-option order review PDF checksum differs")
    folder.mkdir(parents=True, exist_ok=True)
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            iid, number = row["item_id"], row["page_number"]
            try:
                if number not in pages or not 1 <= number <= len(document):
                    raise ValueError("Single-option order lies outside the active original route")
                physical = document[number - 1]
                verified = rule.verify_review_source(row, pages[number], physical)
                if verified is None:
                    raise ValueError("Single-option order no longer agrees with the original printed glyphs")
                if number not in contexts:
                    raw = rule.render_review_page(physical)
                    checksum = hash_bytes(raw).hexdigest()
                    dest = folder / f"{number}-{checksum}.png"
                    if not dest.exists():
                        write_bytes_atomic(dest, raw, temp_dir=folder)
                    if sha256(dest) != checksum:
                        raise ValueError("Single-option original-page render checksum differs")
                    contexts[number] = {"page_number": number, "text": physical.get_text("text"),
                                        "image_sha256": checksum}
                    images[number] = str(dest)
                source = require_review_source(row, contexts[number])
                if source != verified:
                    raise ValueError("Single-option order context and rendering differ")
                sources[iid] = source
            except (ValueError, TypeError, IndexError, KeyError, OSError) as error:
                blockers[iid] = str(error)
    return sources, contexts, images, blockers
