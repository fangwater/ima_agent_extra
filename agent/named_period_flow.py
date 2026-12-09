"""Bind a weekly production change to a printed single-product supply breakdown."""

from decimal import Decimal
import re

from .historical_comparison_scope_revision import _verify_native_span
from .historical_fact_fields import _matches_scalar
from .historical_percentage_change import text
from .luna_digest_v2_router import bind_quote_to_page, compact_text

VERSION = "printed-weekly-production-breakdown-v1"
REVISION = "revision-projection-v1-weekly-production-breakdown"
DIAGNOSTIC = "comparison_frequency_not_explicit"
PROOF_KEY = "weekly_production_breakdown_proof"
REVIEW_REASON = "weekly_production_breakdown_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "weekly_production_reprojection_required"
DERIVED_NULL_FIELDS = ()
UNPROVED = "weekly_total_and_components_not_proved_on_original_page"

_PRODUCT = "碳酸锂"
_LABEL = "周度产量环比"
_QUANTITY = r"(?P<verb>增加|减少|下降)(?P<amount>\d+(?:\.\d+)?)吨至(?P<level>\d+(?:\.\d+)?)吨"
_TOTAL = re.compile(r"\d+\.供给端,(?P<total>" + _LABEL + _QUANTITY + r"),其中")
_COMPONENT = re.compile(r"(?P<process>锂辉石|锂云母|盐湖|回收|锂渣)提锂环比" + _QUANTITY)
_ISSUE = re.compile(_PRODUCT + r"日报\(20\d\d年\d{1,2}月\d{1,2}日\)")


def plausible(row):
    return (
        row.get("page_number") == 1 and row.get("kind") == "observed"
        and row.get("review_status") in {"needs_code_repair", "ready_for_review"}
        and row.get("measure_type") == "absolute_change" and row.get("metric_category") == "production"
        and row.get("unit") == "吨" and row.get("canonical_product") == _PRODUCT
        and row.get("subject") in {_PRODUCT, _PRODUCT + "周度产量"}
        and row.get("metric") in {"周度产量变化", "产量变化"}
        and row.get("source_role") in {None, "unknown"} and not row.get("source_name")
        and not any(row.get(key) for key in ("asof", "region", "price_basis"))
        and row.get("scope_kind") in {None, "unspecified"} and row.get("period_text") in {None, "周度"}
        and row.get("comparison_basis_text") in {None, "环比", _LABEL}
        and _LABEL in text(row.get("quote"))
        and (DIAGNOSTIC in (row.get("diagnostics") or ())
             or row.get("comparison_kind") in {None, "unknown", "explicit_reference", "mom", "dod"})
    )


def _physical_block(block, page):
    box = block.get("bbox")
    if not box or len(box) != 4:
        return None
    crop = _verify_native_span(page, {"evidence": {"bboxes": [box]}, "source_span": block["text"]})
    if crop and compact_text(crop) == compact_text(block["text"]):
        return {"block_id": block["id"], "bbox": box, "native_crop": crop}
    return None


def _change(match):
    amount = Decimal(match["amount"])
    return amount if match["verb"] == "增加" else -amount


def _components(source, total):
    body = re.match(r"([^。;]+)[。;]", source[total.end():])
    if not body:
        return None
    items = [_COMPONENT.fullmatch(part) for part in body[1].split(",")]
    if not all(items) or len(items) < 2 or len({item["process"] for item in items}) != len(items):
        return None
    if (sum(_change(item) for item in items) != _change(total)
            or sum(Decimal(item["level"]) for item in items) != Decimal(total["level"])):
        return None
    return [item.groupdict() for item in items]


def proof(row, page, pdf_page, digest, prepared_ref=None):
    if not plausible(row) or page.get("page_number") != 1 or pdf_page.number != 0 or pdf_page.rotation:
        return None
    blocks = page.get("blocks") or []
    # Two separate printed headings establish the product. Their date is the issue date.
    if (len(blocks) < 3 or text(blocks[0]["text"]) != _PRODUCT + "日报"
            or not _ISSUE.fullmatch(text(blocks[1]["text"]))):
        return None
    starts = [i for i, b in enumerate(blocks) if _TOTAL.match(text(b["text"]))]
    quote = compact_text(row["quote"])
    if (len(starts) != 1 or starts[0] < 2
            or compact_text("".join(b["text"] for b in blocks)).count(quote) != 1):
        return None
    start = starts[0]
    evidence = row.get("evidence") or {}
    if (evidence.get("source_kind") != "native_block" or evidence.get("block_ids") != [blocks[start]["id"]]
            or bind_quote_to_page(row["quote"], page) != evidence):
        return None
    lines = []
    source = ""
    for block in blocks[start:]:
        box = block.get("bbox")
        if (not box or lines and (box[1] < lines[-1]["bbox"][3] or box[0] >= lines[-1]["bbox"][2]
                                  or box[2] <= lines[-1]["bbox"][0])):
            return None
        lines.append(block)
        source += text(block["text"])
        if re.search(r"[。;]", source):
            break
    total = _TOTAL.match(source)
    parts = _components(source, total)
    if not parts:
        return None
    movement, _, _ = total["total"].partition("至")
    allowed = {movement, total["total"]}
    if (text(row["quote"]).removeprefix("供给端,") not in allowed
            or text(row.get("statement")).rstrip("。").removeprefix(_PRODUCT) not in allowed
            or not _matches_scalar(row, total["amount"], "吨", sign=1 if total["verb"] == "增加" else -1)):
        return None
    crops = [_physical_block(block, pdf_page) for block in [*blocks[:2], *lines]]
    if (not all(crops) or crops[0]["bbox"][3] > crops[1]["bbox"][1]
            or crops[1]["bbox"][3] > crops[2]["bbox"][1]):
        return None
    return {
        "rule_version": VERSION, "rule": "printed_weekly_total_and_matching_process_breakdown",
        "source_span": row["quote"], "evidence": evidence, "printed_blocks": crops,
        "components": parts, "total": total.groupdict(),
        "fields": {"comparison_kind": "wow", "comparison_basis_text": _LABEL},
    }
