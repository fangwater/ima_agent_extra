"""Resolve single technical levels and outlook cells from evidence on the source page."""

import re
from decimal import Decimal, InvalidOperation

from .fact_page_reconciliation import VERSION as V2_VERSION
from .luna_digest_v2_router import compact_text

VERSION = "page-field-evidence-v1"
V3_VERSION = "page-field-evidence-v3"
V4_VERSION = "page-field-evidence-v4"
V5_VERSION = "page-field-evidence-v5"
V6_VERSION = "page-field-evidence-v6"
V7_VERSION = "page-field-evidence-v7"
V8_VERSION = "page-field-evidence-v8"
V9_VERSION = "page-field-evidence-v9"
V10_VERSION = "page-field-evidence-v10"
CURRENT_VERSION = V10_VERSION
CLAIM_REVIEW_VERSIONS = (V3_VERSION, V4_VERSION, V5_VERSION, V6_VERSION, V7_VERSION, V8_VERSION, V9_VERSION, V10_VERSION)
VERSIONS = (VERSION, V2_VERSION, *CLAIM_REVIEW_VERSIONS)
_HORIZONS = {
    "中线展望": "medium_term",
    "短线展望": "short_term",
    "长期展望": "long_term",
    "短期展望": "short_term",
    "中期展望": "medium_term",
}
_LEVEL = re.compile(
    r"(?:上方|下方)?(?:短期|短线|中期|长期)?(压力|阻力|支撑)(?:位)?(?:关注|在|于)?"
    r"(\d+(?:\.\d+)?)(附近|左右)"
)
_RATINGS = {"震荡": ("range", "range"), "偏强": ("up", "bullish"), "偏弱": ("down", "bearish")}
_TRADE = (
    "contract",
    "condition_text",
    "entry_zone",
    "target_zone",
    "stop_loss",
    "long_leg",
    "short_leg",
    "attribution_name",
    "horizon_start",
    "horizon_end",
)


def single_technical_level(row, evidence):
    if (
        row.get("measure_type") != "range"
        or row.get("metric_category") != "price"
        or row.get("value") is not None
        or row.get("comparison_kind") != "unknown"
        or row.get("unit")
        or row.get("comparison_basis_text")
        or row.get("source_name")
        or row.get("source_role") != "unknown"
        or not evidence
        or not evidence.get("bboxes")
    ):
        return None
    quote = compact_text(row.get("quote") or "").rstrip("。")
    match = _LEVEL.fullmatch(quote)
    proof = compact_text(evidence.get("matched_text") or "")
    if not match or proof.count(quote) != 1:
        return None
    role, number, qualifier = match.groups()
    subject = compact_text(row.get("subject") or "")
    metric = compact_text(row.get("metric") or "")
    statement = compact_text(row.get("statement") or "")
    before, _, after = proof.partition(quote)
    sentence = re.split(r"[。！？；]", before)[-1] + quote + re.split(r"[。！？；]", after)[0]
    if (
        not subject
        or subject not in before
        or subject not in metric
        or role not in metric
        or role not in statement
        or qualifier not in statement
        or number != row.get("raw_value_text")
        or re.search(r"如果|若|一旦|突破|跌破|(?:上|下)破|失守|并非|不是", sentence + statement)
        or re.findall(r"\d+(?:\.\d+)?", statement) != [number]
        or any(other in metric + statement for other in {"支撑", "压力", "阻力"} - {role})
    ):
        return None
    from .luna_digest_v2_labels import PRODUCT_CATALOG

    after_subject = before.rsplit(subject, 1)[1]
    if any(p in after_subject for p in PRODUCT_CATALOG if p != subject and len(p) >= 2):
        return None
    return {"measure_type": "level", "value": number, "kind": "estimate"}


def reported_rate_level(row, evidence):
    """A rate rising *to* 40% states the resulting level, including its unit."""
    if (
        row.get("measure_type") != "rate_change"
        or row.get("unit") not in {"%", "％"}
        or row.get("kind") != "observed"
        or row.get("comparison_basis_text")
        or not evidence
        or not evidence.get("bboxes")
    ):
        return None
    raw = compact_text(row.get("raw_value_text") or "").replace("％", "%")
    if not re.fullmatch(r"\d+(?:\.\d+)?%", raw):
        return None
    try:
        if Decimal(str(row.get("value"))) != Decimal(raw[:-1]):
            return None
    except InvalidOperation:
        return None
    metric = re.sub(r"(?:变化|变动)$", "", row.get("metric") or "")
    if not metric.endswith(("率", "比例", "占比")):
        return None
    quote = compact_text(row.get("quote") or "").replace("％", "%")
    statement = compact_text(row.get("statement") or "").replace("％", "%")
    pattern = re.escape(metric) + r"(?:回升至|上升至|升至|下降至|降至|回落至)" + re.escape(raw)
    if (
        not re.search(pattern + r"[。；;，,]?$", quote)
        or not re.search(pattern + r"[。.]?$", statement)
        or quote not in compact_text(evidence.get("matched_text") or "").replace("％", "%")
        or re.search(r"同比|环比|百分点|预测|预计|可能", statement + quote)
    ):
        return None
    return {"metric": metric, "measure_type": "level", "comparison_kind": "unknown"}


def attach_field_pages(pages, pdf, version):
    if version is None:
        return pages
    if version not in VERSIONS:
        raise ValueError(f"Unsupported page field version: {version}")
    result = {n: {**p, "page_field_version": version} for n, p in pages.items()}
    candidates = []
    for n, page in result.items():
        text = "\n".join(b.get("text") or "" for b in page.get("blocks", []))
        if "品种" in text and any(h in text for h in _HORIZONS):
            candidates.append(n)
    if candidates:
        import pymupdf

        from .prepare import PYMUPDF_LOCK, _bbox

        with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
            for n in candidates:
                source = doc[n - 1]
                result[n]["outlook_words"] = [
                    {"id": f"p{n}-w{i}", "text": w[4], "bbox": _bbox(w[:4], source)}
                    for i, w in enumerate(source.get_text("words"))
                ]
    return result


def _aligned(a, b, axis):
    lo, hi = axis, axis + 2
    return min(a[hi], b[hi]) - max(a[lo], b[lo]) >= 0.45 * min(a[hi] - a[lo], b[hi] - b[lo]) > 0


def outlook_cell(row, page):
    words = page.get("outlook_words") or []
    quote = (row.get("quote") or "").strip()
    if (
        not words
        or quote not in _RATINGS
        or row.get("stance_type") != "price_outlook"
        or row.get("attribution_kind") != "author"
        or row.get("assertion_role") != "forecast_or_view"
        or row.get("topic_slot") != "price"
        or row.get("strategy_action") != "none"
        or any(row.get(k) for k in _TRADE)
    ):
        return None
    from .view_driver_cells import _ROW_TARGETS

    def instrument(name):
        return "集运指数（欧线）" if name == "集运" else _ROW_TARGETS.get((name or "").casefold())

    product = row.get("target_product")
    expected = instrument(product)
    if not expected or instrument(row.get("subject")) != expected:
        return None
    headers = [w for w in words if w["text"] in _HORIZONS]
    names = [w for w in words if w["text"] == "品种"]
    if len(names) != 1 or len(headers) != 1:
        return None
    name, header = names[0], headers[0]
    if (
        not _aligned(name["bbox"], header["bbox"], 1)
        or name["bbox"][2] >= header["bbox"][0]
        or row.get("horizon_bucket") not in ("unspecified", _HORIZONS[header["text"]])
    ):
        return None
    header_row = [w["text"] for w in words if _aligned(header["bbox"], w["bbox"], 1)]
    if sorted(header_row) != sorted(("品种", "周观点", header["text"])):
        return None
    # The product and the rating must occupy complete native text blocks.
    # An occurrence in the commentary column cannot supply either table cell.
    blocks = page.get("blocks") or []

    def standalone(w):
        return any(
            (b.get("text") or "").strip() == w["text"]
            and b.get("bbox")
            and all(_aligned(b["bbox"], w["bbox"], axis) for axis in (0, 1))
            for b in blocks
        )

    labels = [
        w
        for w in words
        if _aligned(name["bbox"], w["bbox"], 0)
        and w["bbox"][1] > name["bbox"][3]
        and standalone(w)
        and instrument(w["text"])
    ]
    pairs = []
    for label in labels:
        ratings = [
            w
            for w in words
            if _aligned(header["bbox"], w["bbox"], 0) and _aligned(label["bbox"], w["bbox"], 1)
        ]
        if (
            len(ratings) == 1
            and ratings[0]["text"] == quote
            and standalone(ratings[0])
            and instrument(label["text"]) == expected
            and sum(_aligned(other["bbox"], ratings[0]["bbox"], 1) for other in labels) == 1
        ):
            pairs.append((label, ratings[0]))
    if len(pairs) != 1:
        return None
    label, rating = pairs[0]
    statement = compact_text(row.get("statement") or "").rstrip("。")
    if statement not in {prefix + header["text"] + quote for prefix in ("", label["text"], product)}:
        return None
    direction, implication = _RATINGS[quote]
    if row.get("price_direction") not in (None, "unknown", direction) or row.get("price_implication") not in (
        "unknown",
        implication,
    ):
        return None
    # Reconstruct only the judgment in these cells. Strength, drivers and price
    # levels in neighbouring commentary have no attribution to this rating.
    cells = [name, header, label, rating]
    fields = {
        "subject": label["text"],
        "target_product": label["text"],
        "statement": header["text"] + quote + "。",
        "horizon_text": header["text"][:2],
        "horizon_bucket": _HORIZONS[header["text"]],
        "metric_direction": direction,
        "direction": direction,
        "price_direction": direction,
        "price_implication": implication,
        "conviction": "unknown",
        "price_level": "unknown",
        "driver_tags": [],
    }
    proof = {
        "source_kind": "native_outlook_table",
        "page_number": page["page_number"],
        "matched_text": "\n".join(w["text"] for w in cells),
        "block_ids": [w["id"] for w in cells],
        "bboxes": [w["bbox"] for w in cells],
        "table_cells": dict(zip(("product_header", "horizon_header", "product", "rating"), cells)),
    }
    return fields, proof
