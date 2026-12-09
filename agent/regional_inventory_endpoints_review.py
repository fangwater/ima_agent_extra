"""Require two printed regional inventory levels and a separate computed delta."""

from collections.abc import Mapping
from hashlib import sha256 as hash_bytes
import re

import pymupdf

from . import inventory_endpoint_change, regional_inventory_delta
from .luna_digest_v2_router import normalize_binding_text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK

VERSION = "independent-review-v10.12"
SOURCE_KEY = "regional_inventory_endpoints_source"
NOTE = ("含 regional_inventory_endpoints_source 的事实须对照同一原页的段首和完整城市子句，"
        "核对城市、实物品种、数据提供方、两端日期、两端印刷数值的单位及文字方向。"
        "仅在同段明确时间顺序时核对起日所承接的年份。delta 为期末减期初的程序计算值，"
        "不是印刷数值。不要把全国合计、图轴数值、其他地区或单一端点当成这条城市变化。\n")
_SHA = re.compile(r"[a-f0-9]{64}")
_LOCATION_KEYS = ("section", "source", "comparison_header", "paragraph", "clause", "region", "endpoint_anchor")


def applies(row):
    return row.get("review_reason") == regional_inventory_delta.REVIEW_REASON or regional_inventory_delta.PROOF_KEY in row


def _material(row):
    envelope = row.get(regional_inventory_delta.PROOF_KEY)
    if (not isinstance(envelope, Mapping) or row.get("item_type") != "fact"
            or row.get("kind") != "derived"
            or row.get("review_status") not in {"ready_for_review", "review_required"}
            or row.get("review_reason") != regional_inventory_delta.REVIEW_REASON or row.get("diagnostics") != []
            or envelope.get("admission") is not False or not _SHA.fullmatch(envelope.get("pdf_sha256") or "")):
        raise ValueError("Regional inventory delta is not ready for independent review")
    proof = envelope.get("source_proof")
    if not isinstance(proof, Mapping) or proof.get("rule_version") != regional_inventory_delta.VERSION:
        raise ValueError("Regional inventory delta lacks its pinned source rule")
    endpoints = proof.get("inventory_endpoints")
    normalization = proof.get("normalization")
    fields = proof.get("fields")
    if (not isinstance(endpoints, Mapping) or endpoints.get("rule_version") != inventory_endpoint_change.VERSION
            or endpoints.get("admission") is not False or endpoints.get("page_number") != row.get("page_number")
            or not isinstance(fields, Mapping) or not {"raw_value_text", "comparison_basis_text"} <= fields.keys()
            or not isinstance(normalization, Mapping) or not {"canonical_product", "region", "series_candidate_key"} <= normalization.keys()
            or any(row.get(k) != v for k, v in (dict(fields) | dict(normalization)).items())
            or proof.get("evidence") != row.get("evidence") or endpoints.get("archived_evidence") != row.get("evidence")
            or endpoints["calculation"]["printed"] is not False
            or _delta(endpoints) != inventory_endpoint_change._decimal(row.get("value"))
            or normalize_binding_text(endpoints["raw_endpoint_text"]) != normalize_binding_text(row["raw_value_text"])):
        raise ValueError("Regional inventory source fields differ from the projected fact")
    return envelope, proof, endpoints


def _delta(endpoints):
    first = inventory_endpoint_change._decimal(endpoints["start"]["printed_amount"])
    last = inventory_endpoint_change._decimal(endpoints["end"]["printed_amount"])
    delta = inventory_endpoint_change._decimal(endpoints["calculation"]["value"])
    if first is None or last is None or delta is None or last - first != delta:
        raise ValueError("Regional inventory computed delta differs from the printed endpoint levels")
    return delta


def review_source(row, context):
    envelope, _, endpoints = _material(row)
    if (not context or context.get("page_number") != endpoints["page_number"]
            or not _SHA.fullmatch(context.get("image_sha256") or "")
            or not all(normalize_binding_text(endpoints[key]["text"]) in normalize_binding_text(context.get("text") or "")
                       for key in ("section", "comparison_header", "clause"))):
        raise ValueError("Regional inventory delta requires its complete original paragraph and rendered page")
    return {
        **{key: endpoints[key] for key in _LOCATION_KEYS}, "product": endpoints["product"],
        "dates": endpoints["dates"], "direction": endpoints["direction"],
        "start": endpoints["start"], "end": endpoints["end"], "delta": endpoints["calculation"],
        "original_pdf_sha256": envelope["pdf_sha256"],
    }


def verify_original(row, source_page, physical, digest):
    envelope, proof, endpoints = _material(row)
    previous = envelope.get("previous_fields")
    if (envelope["pdf_sha256"] != digest or not isinstance(previous, Mapping)
            or not {"raw_value_text", "comparison_basis_text"} <= previous.keys()):
        raise ValueError("Regional inventory delta lacks the original extraction fields")
    prior = {**row, **previous, "review_status": "needs_code_repair",
             "diagnostics": [inventory_endpoint_change.DIAGNOSTIC]}
    if regional_inventory_delta.proof(prior, source_page, physical, digest, None) != proof:
        raise ValueError("Regional inventory endpoints or calculated delta do not match the original PDF")
    return endpoints


def ordinary_review_inputs(rows, source_pages, pdf, digest, cache):
    """Prepare the traced source PDF page with its complete dated paragraph."""
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Regional inventory review PDF differs from the extraction source")
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            item_id, number = row["item_id"], row["page_number"]
            try:
                physical = document[number - 1]
                verify_original(row, source_pages[number], physical, digest)
                if number not in images:
                    raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                    checksum = hash_bytes(raw).hexdigest()
                    image = cache / f"{number}-{checksum}.png"
                    if not image.exists():
                        write_bytes_atomic(image, raw)
                    if sha256(image) != checksum:
                        raise ValueError("Regional inventory original page image checksum differs")
                    contexts[number] = {"page_number": number, "text": physical.get_text("text"), "image_sha256": checksum}
                    images[number] = str(image)
                sources[item_id] = review_source(row, contexts[number])
            except (ValueError, OSError, TypeError, KeyError, IndexError) as error:
                blockers[item_id] = str(error)
    return sources, contexts, images, blockers
