"""Bind independent sentiment review to the original cover and complete outlook panel."""

from . import emotion_logic_scope
from .luna_digest_v2_router import normalize_binding_text
from .price_read_protection import PHYSICAL_ONLY

COVER_FIELDS = ("cover_title", "cover_issue", "cover_byline")
PANEL_FIELDS = ("panel_heading", "bullish", "bearish", "logic", "risk")
ANCHORS = COVER_FIELDS + PANEL_FIELDS
NOTE = (
    "含 emotion_logic_source 的观点须对照封面品种、刊期和署名，以及正文同栏的利多、利空、主要逻辑与风险。"
    "情绪震荡或波动不能作为价格震荡、方向或作者交易信号的原文证据。单独核对该观点的各抽取字段，"
    "不得把邻段或其他观点的价格预测并入。程序回执仅供定位。\n"
)


def applies(row):
    return row.get("review_reason") == emotion_logic_scope.REASON


def support_pages(proof):
    return {proof[field]["page_number"] for field in ANCHORS}


def check_review_scope(row, proof, pages, digest):
    """Check the exact pending extraction and require original context on both pages."""
    if (not isinstance(proof, dict) or set(proof) != set(ANCHORS) | {
        "rule_version", "product", "pdf_sha256", "issue_date", "admission",
    } or proof != emotion_logic_scope.review_source(row)
            or proof["rule_version"] != emotion_logic_scope.VERSION
            or proof["product"] != row.get("target_product") or proof["pdf_sha256"] != digest
            or proof["admission"] is not False or row.get("item_type") != "view"
            or row.get("review_status") != "review_required" or row.get("diagnostics") != [PHYSICAL_ONLY]
            or row.get("stance_type") != "fundamental_driver" or row.get("topic_slot") != "other"
            or row.get("attribution_kind") != "author"
            or any(row.get(k) != "unknown" for k in (
                "price_implication", "direction", "metric_direction", "price_level", "conviction",
            ))
            or row.get("price_direction") is not None or row.get("strategy_action") not in {None, "none"}
            or row.get("derived_implication_v1") not in {None, "", "unknown"}):
        raise ValueError("Sentiment logic review requires a complete, non-price pending extraction")
    number = row.get("page_number")
    if type(number) is not int or number <= 1:
        raise ValueError("Sentiment logic review requires separate cover and outlook pages")
    for field in ANCHORS:
        anchor = proof[field]
        page = 1 if field in COVER_FIELDS else number
        bbox = anchor.get("bbox") if isinstance(anchor, dict) else None
        text = anchor.get("text") if isinstance(anchor, dict) else None
        original = pages.get(page, {})
        if (not isinstance(anchor, dict) or anchor.get("page_number") != page
                or not isinstance(bbox, (list, tuple)) or len(bbox) != 4
                or any(type(x) not in (int, float) or not 0 <= x <= 1 for x in bbox)
                or not bbox[0] < bbox[2] or not bbox[1] < bbox[3]
                or not isinstance(text, str) or not text.strip()
                or not original.get("image_sha256")
                or normalize_binding_text(original.get("text", "")).count(normalize_binding_text(text)) != 1):
            raise ValueError(f"Sentiment logic review lacks original text, image or coordinates for {field}")
    if emotion_logic_scope._unproved(row, proof):
        raise ValueError("Sentiment logic review has unproved extraction fields")


def verify_original(row, proof, document, digest):
    """Recompute the column and cover proof from the original physical pages."""
    number = row.get("page_number")
    if not isinstance(proof, dict) or type(number) is not int or not 1 < number <= len(document):
        raise ValueError("Sentiment logic review requires the source proof and original PDF pages")
    page = document[number - 1]
    panel = emotion_logic_scope._panel(page, row.get("evidence") or {}) if not page.rotation else None
    cover = emotion_logic_scope._cover(document, row["target_product"], row.get("attribution_name"), number)
    if not panel or not cover or proof != {
        **cover, **panel, "rule_version": emotion_logic_scope.VERSION, "product": row["target_product"],
        "pdf_sha256": digest, "admission": False,
    }:
        raise ValueError("Sentiment logic review coordinates differ from the original PDF")


def ordinary_review_inputs(rows, pdf, digest, cache):
    """Return valid pending sources and immutable original page attachments for runner review."""
    from hashlib import sha256 as hash_bytes

    import pymupdf

    from .paths import local_path, sha256, write_bytes_atomic
    from .prepare import PYMUPDF_LOCK

    if not rows:
        return {}, {}, {}, {}
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Sentiment logic review PDF differs from the extraction source")
    sources, pages, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            item_id = row["item_id"]
            try:
                proof = emotion_logic_scope.review_source(row)
                verify_original(row, proof, document, digest)
                for number in sorted(support_pages(proof)):
                    if number in images:
                        continue
                    physical = document[number - 1]
                    raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                    checksum = hash_bytes(raw).hexdigest()
                    image = cache / f"{number}-{checksum}.png"
                    if not image.exists():
                        write_bytes_atomic(image, raw)
                    if sha256(image) != checksum:
                        raise ValueError("Sentiment logic review original page render hash differs")
                    pages[number] = {"page_number": number, "text": physical.get_text("text"),
                                     "image_sha256": checksum}
                    images[number] = str(image)
                check_review_scope(row, proof, pages, digest)
                sources[item_id] = proof
            except (ValueError, OSError, TypeError, KeyError) as error:
                blockers[item_id] = str(error)
    return sources, pages, images, blockers
