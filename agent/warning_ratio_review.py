"""Review the printed policy ratio and its distinct measured hog-grain ratio."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import printed_warning_ratio as rule
from .historical_comparison_scope_revision import _verify_native_span
from .historical_view_fields import _text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK

VERSION = "independent-review-v10.17"
SOURCE_KEY = "warning_ratio_source"
NOTE = (
    "核对原页的猪粮比预警等级、明确印刷的比值和比较方向。"
    "预警阈值与同句实测猪粮比分开。阈值按明确印刷的 N:1 表达，"
    "其中数值为 N，实测数仅用于定位原句，不归入该条阈值。\n"
)


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON or rule.PROOF_KEY in row


def _source(row):
    envelope = row.get(rule.PROOF_KEY) or {}
    proof = envelope.get("source_proof") or {}
    original = envelope.get("previous_fields") or {}
    if (
        row.get("item_type") != "fact" or row.get("review_status") != "review_required"
        or row.get("diagnostics") != [] or envelope.get("admission") is not False
        or row.get("review_reason") != rule.REVIEW_REASON
        or proof.get("rule_version") != rule.VERSION or proof.get("evidence") != row.get("evidence")
        or set(original) != {"value"} or proof.get("fields") != {"value": row.get("value")}
    ):
        raise ValueError("Warning ratio requires the pending original threshold proof")
    prior = {**row, **original, "review_status": "needs_code_repair", "diagnostics": [rule.DIAGNOSTIC]}
    return prior, proof, envelope


def review_source(row, page):
    prior, proof, envelope = _source(row)
    if (
        not page.get("image_sha256") or page.get("page_number") != prior["page_number"]
        or _text(page.get("text")).count(_text(proof["source_span"])) != 1
    ):
        raise ValueError("Warning ratio requires the complete source sentence and original page image")
    return {
        **{key: proof[key] for key in (
            "source_span", "threshold_label", "printed_threshold", "separate_observed_level", "ratio_owner", "comparison",
        )},
        "original_pdf_sha256": envelope["pdf_sha256"],
    }


def verify_original(row, routed, physical, digest):
    prior, proof, envelope = _source(row)
    reconstructed = rule.decision(prior, row.get("evidence"), routed)
    crop = _verify_native_span(physical, reconstructed) if reconstructed and not physical.rotation else None
    if (
        envelope.get("pdf_sha256") != digest or prior["page_number"] != physical.number + 1
        or not crop or {**reconstructed, "native_crop": crop} != proof
    ):
        raise ValueError("Warning ratio fields or coordinates differ from the original page")


def ordinary_review_inputs(rows, pages, pdf, digest, cache):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Warning ratio review PDF differs from extraction")
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            iid, number = row["item_id"], row["page_number"]
            try:
                physical = document[number - 1]
                verify_original(row, pages[number], physical, digest)
                if number not in images:
                    raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                    checksum = hash_bytes(raw).hexdigest()
                    image = cache / f"{number}-{checksum}.png"
                    if not image.exists():
                        write_bytes_atomic(image, raw)
                    if sha256(image) != checksum:
                        raise ValueError("Warning ratio review image checksum differs")
                    contexts[number] = {"page_number": number, "text": physical.get_text("text"), "image_sha256": checksum}
                    images[number] = str(image)
                sources[iid] = review_source(row, contexts[number])
            except (ValueError, OSError, TypeError, KeyError, IndexError) as error:
                blockers[iid] = str(error)
    return sources, contexts, images, blockers
