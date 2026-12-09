"""Prepare review from the original scanned option panel and its pinned OCR cells."""

from collections.abc import Mapping
from hashlib import sha256 as hash_bytes
import re

import pymupdf

from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK, _encode_png_with_sha, _pixels
from .scanned_basis_prepared import load_scanned_basis_prepared_ref
from .scanned_option_volatility_reference import VERSION as SOURCE_VERSION, source_cells

VERSION = "independent-review-v10.11"
REASON = "option_volatility_reference_awaiting_independent_review"
PROOF_KEY = "option_volatility_reference_proof"
SOURCE_KEY = "option_volatility_reference_source"
PROMPT = ("含 option_volatility_reference_source 的事实须对照同一张原始扫描页，核对完整原句、期权品种、"
          "交易合约，以及加权隐波率、年平均隐波率各自的列头和单元格。"
          "原句的均值参考数字与当前加权隐波率是不同字段。核对原句所说的相对均值位置与独立表格关系，"
          "两者不符时请明示证据差异，不用表格改写原句。不可把均值参考数值作为已观察的当前隐波率。\n")
_FIELDS = {"value", "measure_type", "raw_value_text", "comparison_kind", "comparison_basis_text"}
_ANCHORS = {"product_heading", "issue_date", "claim", "row_heading", "weighted_heading", "mean_heading",
            "product", "contract", "weighted", "annual_mean"}
_HASH = re.compile(r"[a-f0-9]{64}")


def applies(row):
    return row.get("review_reason") == REASON or row.get(PROOF_KEY) is not None


def _material(row, source=None):
    envelope = row.get(PROOF_KEY) if source is None else source
    if (not isinstance(envelope, Mapping) or row.get("item_type") != "fact"
            or row.get("review_status") not in {"ready_for_review", "review_required"}
            or row.get("review_reason") != REASON or row.get("diagnostics") != [] or row.get("unit") is not None
            or envelope.get("admission") is not False or not _HASH.fullmatch(envelope.get("pdf_sha256") or "")):
        raise ValueError("Option volatility reference lacks a pending original source receipt")
    proof = envelope.get("source_proof")
    if not isinstance(proof, Mapping):
        raise ValueError("Option volatility reference original source is missing")
    option = proof.get("option_reference")
    previous = envelope.get("previous_fields")
    fields = proof.get("fields")
    if (not isinstance(previous, Mapping) or not _FIELDS <= previous.keys()
            or not isinstance(fields, Mapping) or not _FIELDS <= fields.keys()
            or any(row.get(k) != v for k, v in fields.items())
            or row.get("evidence") != proof.get("evidence")
            or not isinstance(option, Mapping) or option.get("version") != SOURCE_VERSION
            or option.get("admission") is not False or option.get("page_number") != row.get("page_number")
            or not isinstance(option.get("anchors"), Mapping) or option["anchors"].keys() != _ANCHORS):
        raise ValueError("Option volatility reference fields or page coordinates differ from the pinned correction")
    return envelope, proof, option


def review_source(row, page, source=None):
    """Extract the exact narrative and two separately anchored volatility cells."""
    envelope, _, option = _material(row, source)
    render = option["original_render"]
    if (not page or page.get("page_number") != option["page_number"]
            or page.get("image_sha256") != render.get("sha256")):
        raise ValueError("Option volatility review requires the same original scan given to OCR")
    wording = option["anchors"]["claim"]["text"]
    return {
        "source_sentence": wording, "product": option["product"], "symbol": option["symbol"],
        "contract": option["anchors"]["contract"]["text"], "issue_date": option["issue_date"],
        "printed_benchmark_ratio": option["printed_benchmark_ratio"],
        "annual_mean_percent": option["annual_mean_percent"], "weighted_value_percent": option["weighted_value_percent"],
        "narrative_side": option["narrative_side"], "weighted_table_side": option["weighted_table_side"],
        "anchors": option["anchors"], "original_render": render, "pdf_sha256": envelope["pdf_sha256"],
        "prepared_sha256": envelope["source_proof"]["prepared_ref"]["sha256"],
    }


def verify_original(row, source_page, physical, digest, source=None):
    """Recompute the original scalar's source cells using the frozen parse and PDF."""
    envelope, proof, option = _material(row, source)
    reference = proof.get("prepared_ref")
    if (not isinstance(reference, Mapping) or envelope["pdf_sha256"] != digest
            or reference.get("pdf_sha256") != digest):
        raise ValueError("Option volatility source and prepared OCR identify a different PDF")
    original = {**row, **envelope["previous_fields"]}
    if original["unit"] is not None or original["measure_type"] not in {"level", "qualitative_state"}:
        raise ValueError("Option volatility original reference is missing or changed")
    from . import named_option_volatility_state, option_volatility_state

    if proof.get("rule_version") == named_option_volatility_state.VERSION:
        if (not named_option_volatility_state.candidate(original) or proof.get("source_diagnostics") != []
                or option_volatility_state.prove_reference(
                    original, source_page, physical, digest, reference,
                    named_option_volatility_state._agrees, named_option_volatility_state.VERSION,
                ) != proof):
            raise ValueError("Option volatility named subject, metric or original statement is unproved")
        return option
    if proof.get("rule_version") != option_volatility_state.VERSION:
        raise ValueError("Option volatility source rule version is unsupported")
    _, prepared = load_scanned_basis_prepared_ref(reference)
    number = row["page_number"]
    if not 1 <= number <= len(prepared["pages"]):
        raise ValueError("Option volatility proof is outside the original parse")
    if source_cells(original, source_page, prepared["pages"][number - 1], physical, option["issue_date"],
                    prepared["parse_config"]["dpi"]) != option:
        raise ValueError("Option volatility source sentence, column anchoring or original render differs")
    return option


def render_image(physical, option, folder):
    """Render losslessly at the exact OCR dimensions and retain a verified attachment."""
    render = option["original_render"]
    dpi = render["dpi"]
    raw, checksum, dimensions = _encode_png_with_sha(_pixels(physical, dpi), dpi)
    if checksum != render["sha256"] or list(dimensions) != render["pixels"] or hash_bytes(raw).hexdigest() != checksum:
        raise ValueError("Option volatility review render differs from the OCR scan")
    image = folder / f"{physical.number + 1}-{checksum}.png"
    if not image.exists():
        write_bytes_atomic(image, raw)
    if sha256(image) != checksum:
        raise ValueError("Option volatility original page image checksum differs")
    return image


def ordinary_review_inputs(rows, source_pages, pdf, digest, cache):
    """Prepare ordinary queue material, leaving broken source entries pending."""
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Option volatility review PDF differs from the extraction source")
    answers, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            item_id, number = row["item_id"], row["page_number"]
            try:
                physical = document[number - 1]
                source_page = source_pages[number]
                option = verify_original(row, source_page, physical, digest)
                image = render_image(physical, option, cache)
                context = {"page_number": number,
                           "text": "\n".join(line["text"] for line in source_page.get("ocr_lines", ())),
                           "image_sha256": option["original_render"]["sha256"]}
                answers[item_id] = review_source(row, context)
                contexts[number] = context
                images[number] = str(image)
            except (ValueError, OSError, TypeError, KeyError, IndexError) as error:
                blockers[item_id] = str(error)
    return answers, contexts, images, blockers
