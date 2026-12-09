"""Bind an explicit supply-balance pressure on the same product's price."""

from __future__ import annotations

import re

from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page, compact_text, detect_page_products

REPAIR_CODE = "bound_supply_balance_price_pressure"
_SECTION = re.compile(r"^[【\[]([^【】\[\]]{1,20})[】\]]$")
_UNSUPPORTED_PREFIX = re.compile(
    r"若|如果|一旦|假设|据|援引|转述|消息称|市场传闻|传闻|否认|质疑|没有证据表明|"
    r"来源[:：]|资料来源|Wind|SMM|机构预计|市场认为|上周|此前|并非|未必|不代表|不意味着"
)
_UNSUPPORTED_SUFFIX = re.compile(
    r"^(?:的说法缺乏依据|的说法并无依据|的可能性不大|的可能性较低|并未|但并未|而并未|"
    r"并不|但不|却未|难以|[?？])"
    r"|^[，,；;][^。！？；;]{0,28}(?:说法缺乏依据|并无依据|上方空间|并未|未必|不代表|不意味着)"
)
_PUBLISHER_ATTRIBUTION = re.compile(r"(?P<firm>[\u4e00-\u9fff]{2,12}期货)(?:研究所|研究中心|研究部|研究院)?\Z")
_ANALYST_NAME = re.compile(r"[\u4e00-\u9fff]{2,4}\Z")
_OCR_HEADERS = ("品种", "趋势研判", "逻辑观点精粹及策略参考")
_SOURCE_CREDIT = re.compile(r"资料来源|数据来源|图表来源|来源[:：]|转载|转引|摘自")


def _product(value):
    return PRODUCT_SYNONYMS.get(value, value)


def _claim(text, product):
    """Parse one complete balance-to-price clause, preserving all qualifiers."""
    text = compact_text(text or "").rstrip("。")
    anchor = re.escape(product)
    pattern = (
        rf"(?P<lead>综合来看)?(?P<before>{anchor})?"
        rf"(?P<balance>(?:供需|供应|供给)(?:过剩|宽松|偏宽松)(?:格局)?)"
        rf"(?P<continuation>仍然|仍|继续|持续)?"
        rf"压制(?P<after>{anchor})?(?P<price>价格|价)"
    )
    match = re.fullmatch(pattern, text)
    if not match or not (match["before"] or match["after"]):
        return None
    return {"balance": match["balance"], "continuation": match["continuation"] or "",
            "price": match["price"], "product": product}


def _box(value):
    return (isinstance(value, (list, tuple)) and len(value) == 4
            and all(type(x) in (int, float) and 0 <= x <= 1 for x in value)
            and value[0] < value[2] and value[1] < value[3])


def _source_lines(page):
    native = [{"id": b.get("id"), "text": b.get("text"), "bbox": b.get("bbox"),
               "confidence": 1.0, "kind": "native_block"} for b in page.get("blocks", [])]
    ocr = [{"id": x.get("ocr_id") or x.get("id"), "text": x.get("text"), "bbox": x.get("bbox"),
            "confidence": x.get("confidence", 0), "kind": "ocr_line"}
           for x in (page.get("ocr") or {}).get("lines", [])]
    return native + ocr


def _publisher_binding(record, page):
    name = record.get("attribution_name")
    if not name:
        return None, True
    firm = _PUBLISHER_ATTRIBUTION.fullmatch(name)
    person = _ANALYST_NAME.fullmatch(name)
    if not firm and not person:
        return None, False
    record_sha = record.get("pdf_sha256")
    host_sha = page.get("pdf_sha256")
    if record_sha and host_sha and record_sha != host_sha:
        return None, False
    cover = page
    if page.get("page_number") != 1:
        cover = page.get("publisher_page")
        claimed_sha = host_sha or record_sha
        if (not isinstance(cover, dict) or cover.get("page_number") != 1
                or not claimed_sha or cover.get("pdf_sha256") != claimed_sha):
            return None, False
    lines = _source_lines(cover)
    hits = []
    for line in lines:
        text = compact_text(line.get("text") or "")
        bbox = line.get("bbox")
        if (not _box(bbox) or bbox[1] >= 0.08 or line["confidence"] < 0.985
                or _SOURCE_CREDIT.search(text)):
            continue
        firm_proved = bool(firm and (
            re.fullmatch(r"(?:ITG|G)?" + re.escape(name), text)
            or re.fullmatch(re.escape(name)
                            + r"20\d{2}年\d{1,2}月\d{1,2}日\d{1,2}:\d{2}"
                            + r"[\u4e00-\u9fff]{2,8}原创" + re.escape(name), text)))
        person_proved = bool(person and re.fullmatch(
            r"(?:研究院|研究员|分析师|作者|撰写人)[:：]" + re.escape(name), text))
        if firm_proved or person_proved:
            hits.append(line)
    if len(hits) != 1:
        return None, False
    hit = hits[0]
    return {"page_number": 1, "line_id": hit["id"], "kind": hit["kind"],
            "text": hit["text"], "bbox": hit["bbox"], "confidence": hit["confidence"]}, True


def _production_claim(text, product):
    """Parse a complete domestic capacity → surplus → same-product pressure statement."""
    text = compact_text(text or "").rstrip("。")
    anchor = re.escape(product)
    m = re.fullmatch(
        rf"国内(?:{anchor})?产能持续释放[，、,]"
        rf"(?:供应过剩(?:格局)?|供过于求)延续[，、,]"
        rf"(?:{anchor})?价格承压",
        text,
    )
    return bool(m)


def is_supply_price_pressure_claim(record: dict) -> bool:
    """Identify only this module's explicit same-product price-pressure syntax."""
    product = _product(record.get("target_product"))
    if product not in PRODUCT_CATALOG:
        return False
    quote = compact_text(record.get("quote") or "")
    return bool(_claim(quote, product) or _production_claim(quote, product))


def _tag_patch(record, page, quote, balance, product):
    tags = record.get("driver_tags")
    if tags in (None, []):
        return {}, []
    if not isinstance(tags, list) or any(not isinstance(t, str) for t in tags) or len(tags) != len(set(tags)):
        return None
    allowed = {balance, product}
    if balance.startswith("供需过剩"):
        allowed.add("供需过剩")
    if balance.startswith("供应过剩"):
        allowed.add("供应过剩")
    if balance.startswith("供给宽松"):
        allowed.add("供给宽松")
    if _production_claim(quote, product):
        allowed.add("产能释放")
    remaining = [t for t in tags if t in allowed]
    extras = [t for t in tags if t not in allowed]
    if not extras:
        return {}, []
    # An opposing driver belongs to a later, separate clause in the same
    # product section. Merely seeing its keyword elsewhere on the page is not proof.
    text = compact_text(page.get("text") or "")
    if text.count(quote) != 1:
        return None
    tail = text.partition(quote)[2].split("【", 1)[0][:320]
    removed = []
    for tag in extras:
        if tag == "行业亏损" and re.search(
            rf"^[，,]而{re.escape(product)}价格下跌致使企业行业亏损加剧，开工随之回落，反而支撑",
            tail,
        ):
            removed.append({"tag": tag, "reason": "separate_opposing_loss_clause",
                            "quote": "而" + product + "价格下跌致使企业行业亏损加剧，开工随之回落，反而支撑"})
        elif tag == "成本支撑" and re.search(r"[。；;]因考虑到[^。；;]{0,32}行业成本支撑", tail):
            removed.append({"tag": tag, "reason": "separate_cost_support_clause",
                            "quote": "行业成本支撑"})
        else:
            return None
    return {"driver_tags": remaining}, removed


def _same_row(a, b):
    return min(a[3], b[3]) - max(a[1], b[1]) >= 0.5 * min(a[3] - a[1], b[3] - b[1])


def _ocr_production_binding(page, quote, product, proof):
    lines = [x for x in _source_lines(page) if x["kind"] == "ocr_line"
             and _box(x.get("bbox")) and x.get("confidence", 0) >= 0.985]
    matches = [x for x in lines if compact_text(x["text"] or "") == quote]
    if len(matches) != 1 or proof.get("block_ids") != [matches[0]["id"]]:
        return None
    source = matches[0]
    y = source["bbox"]
    products = [x for x in lines if compact_text(x["text"] or "") == product
                and x["bbox"][2] < y[0] and _same_row(x["bbox"], y)]
    trends = [x for x in lines if compact_text(x["text"] or "") in {"震荡", "看空"}
              and products and products[0]["bbox"][2] < x["bbox"][0] < x["bbox"][2] < y[0]
              and _same_row(x["bbox"], y)]
    if len(products) != 1 or len(trends) != 1:
        return None
    headers = {}
    for header in _OCR_HEADERS:
        candidates = [x for x in lines if compact_text(x["text"] or "") == header
                      and x["bbox"][3] < y[1] and y[1] - x["bbox"][3] < 0.15]
        if len(candidates) != 1:
            return None
        headers[header] = candidates[0]
    if not (headers["品种"]["bbox"][0] < headers["趋势研判"]["bbox"][0]
            < headers["逻辑观点精粹及策略参考"]["bbox"][0]
            and abs(headers["品种"]["bbox"][0] - products[0]["bbox"][0]) < 0.06
            and abs(headers["趋势研判"]["bbox"][0] - trends[0]["bbox"][0]) < 0.06
            and abs(headers["逻辑观点精粹及策略参考"]["bbox"][0] - y[0]) < 0.12):
        return None
    return {"product": {"line_id": products[0]["id"], "bbox": products[0]["bbox"], "text": product},
            "overall_trend": {"line_id": trends[0]["id"], "bbox": trends[0]["bbox"],
                              "text": trends[0]["text"]},
            "logic": {"line_id": source["id"], "bbox": y, "text": source["text"],
                      "confidence": source["confidence"]},
            "headers": {name: {"line_id": x["id"], "bbox": x["bbox"]} for name, x in headers.items()}}


def _section_owner(page, block):
    """Read the nearest prior same-column product section, never a page title."""
    bbox = block["bbox"]
    headers = []
    for candidate in page.get("blocks", []):
        other = candidate.get("bbox")
        if (not _box(other) or other[3] >= bbox[1]
                or abs(other[0] - bbox[0]) > 0.05):
            continue
        match = _SECTION.fullmatch(compact_text(candidate.get("text") or ""))
        if match:
            headers.append((other[3], candidate, match[1]))
    if not headers:
        return None
    _, header, name = max(headers, key=lambda row: row[0])
    return {"block_id": header["id"], "text": header["text"].strip(),
            "bbox": header["bbox"], "product": _product(name)}


def _adjacent_prefix(page, block):
    """Expose only an immediately continuous same-column line before this source block."""
    bbox = block["bbox"]
    candidates = []
    for other in page.get("blocks", []):
        box = other.get("bbox")
        if (other.get("id") != block.get("id") and _box(box)
                and not _SECTION.fullmatch(compact_text(other.get("text") or ""))
                and 0 <= bbox[1] - box[3] <= 0.025
                and abs(box[0] - bbox[0]) <= 0.04
                and min(box[2], bbox[2]) - max(box[0], bbox[0]) >= 0.5 * min(box[2] - box[0], bbox[2] - bbox[0])):
            candidates.append((bbox[1] - box[3], other))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0])
    if len(candidates) > 1 and abs(candidates[0][0] - candidates[1][0]) < 0.003:
        return None
    return compact_text(candidates[0][1].get("text") or "")


def supply_balance_patch(record: dict, page: dict, products=None) -> tuple[dict, dict] | None:
    """Clear redundant direct price direction; retain the stated bearish driver."""
    if (record.get("topic_slot") != "supply"
            or record.get("metric_direction") != "loose_or_build"
            or record.get("price_direction") not in {"down", None, "unknown"}
            or record.get("price_implication") not in {"bearish", "unknown"}
            or record.get("direction") not in {"down", None, "unknown"}
            or record.get("stance_type") != "fundamental_driver"
            or record.get("assertion_role") != "forecast_or_view"
            or record.get("attribution_kind") != "author"
            or record.get("strategy_action") not in {None, "none"}
            or record.get("contract") is not None
            or record.get("price_level") not in {None, "unknown"}
            or record.get("horizon_text") not in {None, ""}
            or record.get("horizon_bucket") not in {None, "unspecified"}
            or any(record.get(k) is not None for k in (
                "condition_text", "long_leg", "short_leg", "entry_zone", "stop_loss",
                "target_zone", "horizon_start", "horizon_end"))):
        return None
    product = _product(record.get("target_product"))
    if product not in PRODUCT_CATALOG or record.get("page_number") not in {None, page.get("page_number")}:
        return None
    quote = compact_text(record.get("quote") or "")
    statement = compact_text(record.get("statement") or "")
    quoted = _claim(quote, product)
    asserted = _claim(statement, product)
    production = not quoted and _production_claim(quote, product) and _production_claim(statement, product)
    if (not (quoted == asserted if quoted else production)
            or set(detect_page_products({"text": quote})) != {product}
            or set(detect_page_products({"text": statement})) != {product}):
        return None
    subject = compact_text(record.get("subject") or "")
    if subject and (set(detect_page_products({"text": subject})) != {product}
                    or re.search(r"精矿|锭|上游|下游", subject)):
        return None
    proof = bind_quote_to_page(record.get("quote") or "", page)
    if (not proof or len(proof.get("block_ids") or []) != 1 or not proof.get("bboxes")
            or proof.get("source_kind") != ("ocr_line" if production else "native_block")):
        return None
    block_id = proof["block_ids"][0]
    row_binding = None
    section = None
    if production:
        row_binding = _ocr_production_binding(page, quote, product, proof)
        if not row_binding:
            return None
    else:
        blocks = [block for block in page.get("blocks", [])
                  if quote in compact_text(block.get("text") or "")]
        if (len(blocks) != 1 or blocks[0].get("id") != block_id
                or compact_text(blocks[0].get("text") or "").count(quote) != 1
                or not _box(blocks[0].get("bbox"))):
            return None
    source = compact_text(proof.get("matched_text") or "")
    if source.count(quote) != 1:
        return None
    before, _, after = source.partition(quote)
    previous = (_adjacent_prefix(page, blocks[0]) if not re.search(r"[。！？；;]", before)
                else "") if not production else ""
    if previous is None:
        return None
    if (before and before[-1] not in "。！？；;") or (after and after[0] not in "，,；;。！!"):
        return None
    if (_UNSUPPORTED_PREFIX.search(before[-80:] + previous[-80:])
            or _UNSUPPORTED_SUFFIX.search(after)
            or re.search(r"目录|免责声明|风险提示|仅供参考", source)):
        return None
    if not production:
        section = _section_owner(page, blocks[0])
        if section and section["product"] != product:
            return None
        if not section and set(_product(p) for p in (products or [])) != {product}:
            return None
    publisher, publisher_valid = _publisher_binding(record, page)
    if not publisher_valid:
        return None
    balance = quoted["balance"] if quoted else "供应过剩格局"
    tag_result = _tag_patch(record, page, quote, balance, product)
    if tag_result is None:
        return None
    tag_changes, removed_tags = tag_result
    old_proof = record.get("evidence")
    if old_proof is not None and (old_proof.get("page_number") != page.get("page_number")
            or old_proof.get("source_kind") != proof["source_kind"]
            or old_proof.get("block_ids") != [block_id]
            or quote not in compact_text(old_proof.get("matched_text") or "")
            or not old_proof.get("bboxes") or not all(_box(b) for b in old_proof["bboxes"])):
        return None
    changes = {}
    if record.get("price_direction") == "down":
        changes["price_direction"] = None
    if record.get("price_implication") == "unknown":
        changes["price_implication"] = "bearish"
    if record.get("direction") == "down":
        changes["direction"] = "unknown"
    changes.update(tag_changes)
    audit = {
        "code": REPAIR_CODE, "scope": "negative_fundamental_driver_only",
        "page_number": page["page_number"], "block_ids": [block_id],
        "bboxes": proof["bboxes"], "matched_text": proof["matched_text"],
        "section": section, "ocr_row": row_binding, "publisher": publisher,
        "balance": balance,
        "continuation": quoted["continuation"] if quoted else "延续",
        "product": product, "removed_driver_tags": removed_tags,
    }
    return changes, audit
