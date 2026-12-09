"""Require an original raster row before reviewing rewritten physical commentary."""

from . import scanned_daily_comment_scope as rule
from .historical_view_fields import _text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import _encode_png_with_sha, _pixels
from .price_read_protection import PHYSICAL_ONLY
from .scanned_daily_comment_rows import open_page, prove_row

VERSION = "independent-review-v10.16"
SOURCE_KEY = "scanned_daily_comment_source"
NOTE = (
    "核对原图蓝色列头「点评」和「操作建议」，并按同一品种与主力合约的横线定位。"
    "核对「点评」整格的物理观点、观察指标与摘要，不可把右栏独立交易建议计入点评价格判断。"
    "右栏策略仅用于锁定原件栏目边界；如点评原句已有价格或策略含义，应要求修订。\n"
)


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON


def _receipt(row):
    repairs = [r for r in row.get("code_repairs", ()) if r.get("code") == rule.REVIEW_CODE]
    if len(repairs) != 1 or repairs[0].get("rule_version") != rule.VERSION:
        raise ValueError("Scanned daily commentary is missing its scoped correction receipt")
    return repairs[0]


def require_review_source(row, page):
    receipt = _receipt(row)
    proof = receipt["source_proof"]
    layout = proof["layout"]
    contents = _text((page or {}).get("text"))
    if (not applies(row) or row.get("diagnostics") != [PHYSICAL_ONLY] or proof["admission"] is not False
            or row.get("page_number") != layout["page_number"] or (page or {}).get("page_number") != layout["page_number"]
            or (page or {}).get("image_sha256") != layout["original_render"]["sha256"]
            or row.get("direction") != "unknown" or row.get("price_direction") is not None
            or row.get("price_implication") != "unknown" or row.get("statement") != layout["comment"]["text"]
            or any(not _text(line["text"]) in contents for line in (
                *layout["headers"], layout["product"], layout["contract"], layout["comment"], *layout["strategy"]))):
        raise ValueError("Scanned daily commentary requires its original image and complete printed row")
    return {**proof, "page_number": layout["page_number"]}


def verify_original(row, route_page, physical, prepared, views):
    receipt = _receipt(row)
    old = {**row, **receipt["from"], "review_status": receipt["original_review_status"],
           "review_reason": receipt["original_review_reason"], "diagnostics": receipt["original_diagnostics"]}
    layout = receipt["source_proof"]["layout"]
    source = open_page(route_page, prepared["pages"][0], physical, layout["issue"], prepared["parse_config"]["dpi"])
    if rule.decision(old, prove_row(old, source), views) != (receipt["to"], receipt["source_proof"]):
        raise ValueError("Scanned daily commentary differs from its original row")
    return {"page_number": 1, "text": "\n".join(unit["text"] for unit in source["lines"]),
            "image_sha256": layout["original_render"]["sha256"]}


def render_image(physical, row, folder):
    render = _receipt(row)["source_proof"]["layout"]["original_render"]
    image, digest, size = _encode_png_with_sha(_pixels(physical, render["dpi"]), render["dpi"])
    if digest != render["sha256"] or list(size) != render["pixels"]:
        raise ValueError("Original scanned daily commentary rendering differs")
    path = folder / f'1-{digest}.png'
    if not path.exists():
        write_bytes_atomic(path, image)
    if sha256(path) != digest:
        raise ValueError("Stored scanned daily commentary rendering differs")
    return path


def ordinary_review_inputs(rows, pages, pdf, digest, prepared_ref, views, folder):
    import pymupdf

    from .prepare import PYMUPDF_LOCK
    from .scanned_basis_prepared import load_scanned_basis_prepared_ref

    path = local_path(pdf)
    if not prepared_ref or sha256(path) != digest or prepared_ref.get("pdf_sha256") != digest:
        raise ValueError("Scanned daily commentary review source is unavailable")
    _, prepared = load_scanned_basis_prepared_ref(prepared_ref)
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            item_id = row["item_id"]
            try:
                context = verify_original(row, pages[1], document[0], prepared, views)
                if 1 not in images:
                    images[1] = str(render_image(document[0], row, folder))
                source = require_review_source(row, context)
                contexts[1], sources[item_id] = context, source
            except (KeyError, IndexError, ValueError, OSError, TypeError) as error:
                blockers[item_id] = str(error)
    return sources, contexts, images, blockers
