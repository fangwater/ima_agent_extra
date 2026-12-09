"""Source-bound screen for an unpriced, delayed fundamental effect.

The rule marks a directional label for review; it never supplies a replacement
price direction. It is intentionally narrower than a general semantic checker.
"""
from __future__ import annotations

import re

from .cached_view_evidence import bind_unique_cached_view_quote
from .luna_digest_v2_router import bind_quote_to_page, compact_text


VERSION = "delayed-fundamental-price-v1"
DIAGNOSTIC = "fundamental_delay_without_price_claim"

_DELAYED_EFFECT = re.compile(
    r"(?:需求|供应|供给|消费|产量|减产|增产)[^。！？；;]{0,30}"
    r"(?:减量|增量|收缩|恢复|下降|增加|兑现|落地|体现)[^。！？；;]{0,20}"
    r"(?:实质|实际)?(?:兑现|落地|体现)[^。！？；;]{0,8}"
    r"(?:仍需等待|尚需等待|需要等待|有待|要到|需至)"
    r"(?:20\d{2}年)?(?:\d{1,2}月|[一二三四1-4]季度|上半年|下半年|明年|后续|未来)"
)
_PRICE_EFFECT = re.compile(
    r"(?:价格|期价|现货价|盘面|行情|走势|价差|基差|涨跌|上涨|下跌|上行|下行|走强|走弱|偏强|偏弱)"
    r"|(?:对[^。！？；;]{0,12}(?:形成|构成|带来)?(?:支撑|压力|压制|提振|利好|利空))"
)


def is_delayed_fundamental_price_candidate(row: dict) -> bool:
    """Cheap, version-fixed prefilter; call the source binder before action."""
    if (row.get("stance_type") != "fundamental_driver"
            or row.get("topic_slot") not in {"demand", "supply"}
            or row.get("price_implication") not in {"bullish", "bearish"}
            or row.get("assertion_role") != "forecast_or_view"
            or row.get("attribution_kind") != "author"):
        return False
    quote = compact_text(row.get("quote") or "")
    if (not quote or _PRICE_EFFECT.search(quote) or not _DELAYED_EFFECT.search(quote)
            or len(quote) > 180):
        return False
    statement = compact_text(row.get("statement") or "")
    return bool(statement and statement.rstrip("。.!！") in quote.rstrip("。.!！"))


def delayed_fundamental_price_binding(row: dict, page: dict) -> dict | None:
    """Return page evidence only for a unique, same-page original claim."""
    if (not is_delayed_fundamental_price_candidate(row)
            or row.get("page_number") != page.get("page_number")):
        return None
    proof = bind_quote_to_page(row["quote"], page)
    if (not proof or proof.get("source_kind") not in {"native_block", "native_multi_blocks"}
            or not proof.get("block_ids") or not proof.get("bboxes")):
        return None
    # A selected block is not the whole page. The cached index checks every
    # native/OCR source span and rejects a second occurrence elsewhere.
    unique = bind_unique_cached_view_quote(row["quote"], page)
    if (not unique or unique.get("source_kind") != proof["source_kind"]
            or unique.get("block_ids") != proof["block_ids"]
            or unique.get("bboxes") != proof["bboxes"]):
        return None
    # Do not interpret a clipped prefix as a complete claim. The punctuation
    # must exist in the original page, rather than being added by a model.
    if (not compact_text(row["quote"]).endswith(("。", "！", "？"))
            or not compact_text(unique["verbatim_quote"]).endswith(("。", "！", "？"))):
        return None
    quote = compact_text(row["quote"]).rstrip("。.!！")
    matched = compact_text(proof.get("matched_text") or "")
    if matched.count(quote) != 1:
        return None
    evidence = row.get("evidence") or {}
    for key in ("page_number", "source_kind", "block_ids", "bboxes"):
        if key in evidence and evidence[key] != proof.get(key):
            return None
    return {"rule_version": VERSION, "diagnostic": DIAGNOSTIC,
            "page_number": page["page_number"], "source_kind": proof["source_kind"],
            "block_ids": proof["block_ids"], "bboxes": proof["bboxes"],
            "quote": row["quote"], "target_product": row.get("target_product")}
