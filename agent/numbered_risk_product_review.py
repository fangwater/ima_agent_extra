"""Review input for a numbered risk watch with proven paper ownership."""

from . import numbered_risk_product_scope as rule
from .historical_view_fields import _text
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "independent-review-v10.10"
SOURCE_KEY = "numbered_risk_product_source"
PROMPT = ("含 numbered_risk_product_source 的观点须核对原页品种标题、风险栏和选中的编号整项；"
          "区分风险观察对象、相邻品种和其供应链。逐项核对摘要、风险强度、归属和原文覆盖。"
          "其余编号仅供上下文，不可合入选中条目的摘要。风险栏归属不提供独立价格方向。\n")


def applies(row):
    return (row.get("review_reason") == rule.REVIEW_REASON
            and row.get("diagnostics") == [PRODUCT_SENTIMENT_PENDING])


def _receipt(row):
    return next((repair for repair in reversed(row.get("code_repairs") or ())
                 if repair.get("code") == rule.REVIEW_CODE and repair.get("rule_version") == rule.VERSION), None)


def review_source(row):
    if not applies(row):
        return None
    repair = _receipt(row)
    proof = repair.get("source_proof") if repair else None
    if (not proof or repair.get("unproved_fields") != {} or proof.get("admission") is not False
            or proof.get("page_number") != row.get("page_number") or proof.get("target_product") != row.get("target_product")
            or not proof.get("selected_items") or row.get("price_direction") is not None
            or row.get("price_implication") != "unknown" or row.get("attribution_name")):
        raise ValueError("Numbered risk scope lacks a complete pending-review receipt")
    return {key: proof[key] for key in (
        "page_number", "target_product", "product_heading", "risk_heading", "selected_items", "nearby_numbered_items",
    )}


def require_review_source(row, page):
    """Require the original rendered page and check that its text includes the receipt."""
    source = review_source(row)
    contents = _text((page or {}).get("text"))
    if (not source or not page or source["page_number"] != page.get("page_number") or not page.get("image_sha256")
            or not all(_text(line["text"]) in contents for line in (
                source["product_heading"], source["risk_heading"], *source["selected_items"]))):
        raise ValueError("Numbered risk scope requires the original risk list on its rendered source page")
    return source


def verify_review_source(row, page, physical):
    source = review_source(row)
    if not source:
        return None
    repair = _receipt(row)
    original = {**row, "review_status": repair["original_review_status"],
                "review_reason": repair["original_review_reason"], "diagnostics": repair["original_diagnostics"]}
    if rule.prove(original, page, physical) != repair["source_proof"]:
        raise ValueError("Numbered risk scope no longer matches its original risk list")
    return source


def ordinary_review_inputs(rows, source_pages, pdf, digest, cache):
    """Recheck the archived geometry and render the same source page for review."""
    from hashlib import sha256 as hash_bytes

    import pymupdf

    from .paths import local_path, sha256, write_bytes_atomic
    from .prepare import PYMUPDF_LOCK

    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Numbered risk review PDF differs from the extraction source")
    sources, pages, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            item_id, number = row["item_id"], row["page_number"]
            try:
                physical = document[number - 1]
                source = verify_review_source(row, source_pages[number], physical)
                if number not in images:
                    raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                    checksum = hash_bytes(raw).hexdigest()
                    image = cache / f"{number}-{checksum}.png"
                    if not image.exists():
                        write_bytes_atomic(image, raw)
                    if sha256(image) != checksum:
                        raise ValueError("Numbered risk review page image hash differs")
                    pages[number] = {"page_number": number, "text": physical.get_text("text"), "image_sha256": checksum}
                    images[number] = str(image)
                if require_review_source(row, pages[number]) != source:
                    raise ValueError("Numbered risk rendered source differs")
                sources[item_id] = source
            except (ValueError, OSError, TypeError, KeyError, IndexError) as error:
                blockers[item_id] = str(error)
    return sources, pages, images, blockers
