"""Require original chart and role evidence for independent position-rating review."""

import pymupdf

from . import position_outlook_grid as rule
from .historical_view_fields import _text
from .luna_digest_v2_router import _page_ocr_lines
from .paths import local_path, sha256, write_bytes_atomic
from .position_outlook_grid_audit import prove
from .prepare import PYMUPDF_LOCK, _encode_png_with_sha, _pixels
from .price_read_protection import PRODUCT_SENTIMENT_PENDING
from .scanned_basis_prepared import load_scanned_basis_prepared_ref

VERSION = "independent-review-v10.23"
SOURCE_KEY = "position_outlook_grid_source"
NOTE = (
    "从原图核对品种、同一行主力多头或空头、增仓减仓或分歧，以及同格独立印刷的利多、利空或震荡评级。"
    "多头或空头表示持仓方，增减仓表示该方数量变化，分歧不表示数量方向。"
    "评级提供价格影响，不宜当成已经观察到的价格变化或操作建议。"
    "如引用封面署名，只核对写明的研究团队，区分栏底的数据来源和末页从业团队名单。\n"
)


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON


def _receipt(row):
    repairs = [item for item in row.get("code_repairs", ()) if item.get("code") == rule.REVIEW_CODE]
    if (not applies(row) or row.get("diagnostics") != [PRODUCT_SENTIMENT_PENDING] or len(repairs) != 1
            or repairs[0].get("rule_version") != rule.VERSION or repairs[0].get("admission") is not False
            or repairs[0].get("unproved_fields")):
        raise ValueError("Position rating still requires source-bound program repair")
    return repairs[0]


def support_pages(source):
    pages = {source["page_number"]}
    if byline := source.get("report_byline"):
        pages.add(byline["cover_page"])
    return pages


def require_review_source(row, contexts):
    receipt = _receipt(row)
    proof = receipt["source_proof"]
    byline = receipt.get("report_byline")
    number = proof["page_number"]
    context = contexts.get(number) or {}
    contents = _text(context.get("text"))
    target = proof["target_binding"]
    printed = (target["product_binding"]["label"], target["matched_text"], proof["geometry"]["opinion_header"]["text"])
    if (row["page_number"] != number or context.get("image_sha256") != proof["frozen_roi"]["sha256"]
            or row["evidence"] != target or any(_text(value) not in contents for value in printed)
            or row.get("metric_direction") != proof["position"]["metric_direction"]
            or row.get("price_implication") != proof["price_rating"]["implication"]
            or row.get("price_direction") != proof["price_rating"]["direction_label"]):
        raise ValueError("Position opinion review requires the original rendered chart row")
    if byline:
        cover = contexts.get(byline["cover_page"]) or {}
        if not cover.get("image_sha256") or _text(byline["signature"]["text"]) not in _text(cover.get("text")):
            raise ValueError("Position opinion review requires the original signed cover")
    return {key: proof[key] for key in ("page_number", "position", "price_rating", "target_binding", "geometry")} | {
        "report_byline": byline, "original_binding": proof["old_binding"],
    }


def verify_original(row, pages, document, prepared):
    receipt = _receipt(row)
    old = {**row, **receipt["from"], "diagnostics": receipt["original_diagnostics"],
           "review_status": receipt["original_review_status"], "review_reason": receipt["original_review_reason"]}
    n = old["page_number"]
    _, proof = prove(old, pages[n], document[n - 1], prepared)
    if proof != receipt["source_proof"] or not proof:
        raise ValueError("Position opinion chart differs from the scoped correction")
    byline = rule.report_byline(document, n, proof)
    if byline != receipt.get("report_byline"):
        raise ValueError("Position opinion authorship differs from the original research team byline")
    source = {"page_number": n, "text": "\n".join(
        [document[n - 1].get_text(), *(unit["text"] for unit in _page_ocr_lines(pages[n]))]),
        "image_sha256": proof["frozen_roi"]["sha256"]}
    return source, byline


def original_contexts(row, pages, document, prepared, folder, existing_images=None):
    chart, byline = verify_original(row, pages, document, prepared)
    n = chart["page_number"]
    recorded = _receipt(row)["source_proof"]["frozen_roi"]
    image = folder / f'{n}-{recorded["sha256"]}.png'
    if not image.exists():
        data, digest, size = _encode_png_with_sha(_pixels(document[n - 1], recorded["dpi"], [0, 0, 1, 1]), recorded["dpi"])
        if digest != recorded["sha256"] or list(size) != recorded["size"]:
            raise ValueError("Position opinion chart image differs from frozen OCR raster")
        write_bytes_atomic(image, data)
    if sha256(image) != recorded["sha256"]:
        raise ValueError("Position opinion chart cache differs")
    contexts, images = {n: chart}, {n: image}
    if byline:
        cover = byline["cover_page"]
        page = document[cover - 1]
        cover_path = (existing_images or {}).get(cover)
        if not cover_path:
            cover_path = folder / f'{cover}.png'
            data = page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
            if cover_path.exists() and cover_path.read_bytes() != data:
                raise ValueError("Position opinion signed cover cache differs")
            if not cover_path.exists():
                write_bytes_atomic(cover_path, data)
        contexts[cover] = {"page_number": cover, "text": page.get_text(), "image_sha256": sha256(cover_path)}
        images[cover] = cover_path
    return contexts, images


def ordinary_review_inputs(rows, source_pages, pdf, digest, prepared_ref, folder):
    path = local_path(pdf)
    if not prepared_ref or prepared_ref.get("pdf_sha256") != digest or sha256(path) != digest:
        raise ValueError("Position opinion review requires the original prepared report")
    _, prepared = load_scanned_basis_prepared_ref(prepared_ref)
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            item_id = row["item_id"]
            try:
                original, paths = original_contexts(row, source_pages, document, prepared, folder)
                sources[item_id] = require_review_source(row, original)
                contexts.update(original)
                images.update({number: str(value) for number, value in paths.items()})
            except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
                blockers[item_id] = str(error)
    return sources, contexts, images, blockers
