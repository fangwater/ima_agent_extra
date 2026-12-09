"""Conservative field repair for a high-inventory level in a table logic cell."""
from __future__ import annotations

import re

from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page, compact_text

REPAIR_CODE = "bound_inventory_level_cell"
_HEADERS = ("品种", "近期市场逻辑", "关注要点", "短期判断")
_EXCLUDED_SOURCE = re.compile(r"目录|免责声明|风险提示|[（(]|[）)]|若|如果|一旦|预计|预期|据|称|表示|认为|但|不过|并非|不是|未必|可能|或将|不代表|不意味着|[；;：:]|[“”]")


def _product(value):
    return PRODUCT_SYNONYMS.get(value, value)


def _claim(product, quote, statement):
    """Parse a whole high-level inventory sentence and its faithful restatement."""
    anchor = re.escape(product)
    first = rf"(?:{anchor})?库存处于高位"
    price = rf"{anchor}价格承压"
    pattern = rf"{first}[，,]{price}"
    if not re.fullmatch(pattern, quote) or _EXCLUDED_SOURCE.search(quote):
        return False
    restatements = {quote, product + quote,
                    f"{product}库存处于高位，价格承压"}
    return statement in restatements and not _EXCLUDED_SOURCE.search(statement)


def _box(value):
    return (isinstance(value, (list, tuple)) and len(value) == 4
            and all(isinstance(x, (int, float)) for x in value)
            and 0 <= value[0] < value[2] <= 1 and 0 <= value[1] < value[3] <= 1)


def inventory_level_pressure_fields(record: dict, page: dict) -> tuple[dict, dict] | None:
    """Return a field patch and the original table-cell binding, or no repair.

    The table columns, rather than the flattened native block, establish that
    ``震荡`` belongs to the separate short-term judgment.
    """
    if (record.get("topic_slot") != "inventory"
            or record.get("stance_type") != "fundamental_driver"
            or record.get("assertion_role") != "forecast_or_view"
            or record.get("attribution_kind") != "author"
            or record.get("attribution_name") not in {None, "unknown"}
            or record.get("price_implication") != "bearish"
            or record.get("price_direction") != "down"
            or record.get("metric_direction") not in {"flat", "loose_or_build"}
            or record.get("strategy_action") not in {None, "none"}
            or record.get("contract") is not None
            or record.get("horizon_bucket") not in {None, "short_term", "unspecified"}
            or record.get("horizon_text") not in {None, "短期"}
            or record.get("price_level") not in {None, "unknown", "high"}
            or any(record.get(k) is not None for k in
                   ("condition_text", "long_leg", "short_leg", "entry_zone", "stop_loss",
                    "target_zone", "horizon_start", "horizon_end"))):
        return None
    product_name = _product(record.get("target_product"))
    if product_name not in PRODUCT_CATALOG or _product(record.get("subject")) not in {
            None, product_name, product_name + "库存与价格", product_name + "库存"}:
        return None
    quote = compact_text(record.get("quote") or "").rstrip("。")
    statement = compact_text(record.get("statement") or "").rstrip("。")
    if not _claim(product_name, quote, statement):
        return None
    if record.get("page_number") not in {None, page.get("page_number")}:
        return None
    proof = bind_quote_to_page(record["quote"], page)
    if not proof or proof.get("source_kind") != "native_block" or len(proof.get("block_ids", [])) != 1:
        return None
    block_id = proof["block_ids"][0]
    blocks = [b for b in page.get("blocks", []) if quote in compact_text(b.get("text") or "")]
    if (len(blocks) != 1 or compact_text(blocks[0].get("text") or "").count(quote) != 1
            or re.search(r"目录|免责声明|风险提示", blocks[0].get("text") or "")
            or blocks[0].get("id") != block_id or not _box(blocks[0].get("bbox"))):
        return None
    evidence = record.get("evidence")
    if evidence is not None and (evidence.get("source_kind") != "native_block"
            or evidence.get("page_number") != page.get("page_number")
            or evidence.get("block_ids") != [block_id]
            or quote not in compact_text(evidence.get("matched_text") or "")
            or not evidence.get("bboxes") or not all(_box(b) for b in evidence["bboxes"])):
        return None
    candidates = []
    for table in page.get("tables", []):
        rows = table.get("rows", [])
        headers = [c for row in rows for c in row if c.get("text") in _HEADERS]
        by_header = {c["text"]: c for c in headers if _box(c.get("bbox"))}
        if (len(by_header) != len(_HEADERS) or len(headers) != len(_HEADERS)
                or not all(type(c.get("row")) is int and type(c.get("column")) is int for c in headers)
                or len({c["row"] for c in headers}) != 1):
            continue
        columns = {name: by_header[name]["column"] for name in _HEADERS}
        if len(set(columns.values())) != 4 or not (columns["品种"] < columns["近期市场逻辑"]
                                                    < columns["关注要点"] < columns["短期判断"]):
            continue
        for row in rows:
            if len({c.get("column") for c in row}) != len(row):
                continue
            cells = {c.get("column"): c for c in row}
            product, logic, judgment = (cells.get(columns[name]) for name in
                                          ("品种", "近期市场逻辑", "短期判断"))
            if not all(c and _box(c.get("bbox")) for c in (product, logic, judgment)):
                continue
            if (compact_text(product.get("text") or "") != product_name
                    or compact_text(logic.get("text") or "").rstrip("。") != quote
                    or compact_text(judgment.get("text") or "") != "震荡"):
                continue
            bbox = blocks[0]["bbox"]
            if (len({c.get("row") for c in (product, logic, judgment)}) != 1
                    or type(logic.get("row")) is not int or logic["row"] <= by_header["近期市场逻辑"]["row"]
                    or logic["bbox"][1] < by_header["近期市场逻辑"]["bbox"][3]
                    or not (product["bbox"][2] <= logic["bbox"][0]
                            and logic["bbox"][2] <= judgment["bbox"][0])
                    or not all(abs(c["bbox"][i] - by_header[name]["bbox"][i]) <= 0.005
                               for name, c in (("品种", product), ("近期市场逻辑", logic),
                                               ("短期判断", judgment)) for i in (0, 2))
                    or max(c["bbox"][1] for c in (product, logic, judgment)) >= min(
                        c["bbox"][3] for c in (product, logic, judgment))
                    or not all(bbox[1] < c["bbox"][3] and bbox[3] > c["bbox"][1]
                               and bbox[0] < c["bbox"][2] and bbox[2] > c["bbox"][0]
                               for c in (product, logic, judgment))):
                continue
            candidates.append({"page_number": page["page_number"], "table_id": table.get("id"),
                               "row": logic.get("row"), "block_ids": [block_id],
                               "block_bbox": bbox,
                               "cells": {name: {"text": cell["text"], "bbox": cell["bbox"],
                                                "column": cell["column"]}
                                         for name, cell in (("品种", product),
                                                            ("近期市场逻辑", logic),
                                                            ("短期判断", judgment))},
                               "headers": {name: {"bbox": by_header[name]["bbox"],
                                                  "column": columns[name]} for name in _HEADERS}})
    if len(candidates) != 1:
        return None
    fields = {"metric_direction": "unknown", "price_direction": None}
    if record.get("price_level") == "high":
        fields["price_level"] = "unknown"
    return fields, candidates[0]
