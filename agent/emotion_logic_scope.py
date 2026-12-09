"""Bind a statement about sentiment to its own paragraph in a daily outlook."""
from datetime import date
import io
import math
import re

import pymupdf
from PIL import Image

from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN

VERSION = "emotion-logic-scope-v1"
REASON = "sentiment_logic_awaiting_independent_review"
PARTIAL_REASON = "sentiment_logic_extraction_fields_unproved"
_HEADINGS = ("利多", "利空", "主要逻辑", "主要风险点")
_BALANCE = r"(?:供需|供需格局)(?:处于|呈)?(?P<balance>紧平衡|平衡|偏紧|宽松)(?:状态)?(?:下)?"
_CAUSE = r"(?P<cause>消息面|政策消息|宏观消息)"
_MOOD = r"(?:市场|交易)?情绪(?P<motion>震荡|波动)"
_SOURCE = re.compile(_BALANCE + r"[,，]" + _CAUSE + r"(?:引发|带来|导致)(?:的)?" + _MOOD + "。")
_SUMMARY = re.compile(_BALANCE + r"[,，]" + _CAUSE + r"(?P<qualifier>可能|容易|易|主要|将)?(?:引发|带来|导致)(?:的)?"
                      + _MOOD + "。?")
_COVER_DATE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_BYLINE = re.compile(r"([\u4e00-\u9fff]{2,20}(?:研究院|研究所|投资咨询部|研究中心))([\u4e00-\u9fff]{2,4})")
_TRADE_FIELDS = ("contract", "condition_text", "entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg",
                 "horizon_start", "horizon_end", "horizon_text")


def _text(value):
    return normalize_binding_text(value or "").strip()


def _content(text):
    return re.sub(r"^主要逻辑[:：]", "", _text(text))


def surface(row):
    """Only isolated balance/sentiment assertions can refute stored price fields."""
    return (
        row.get("review_status") in {"ready_for_review", "needs_code_repair", "code_validated"}
        and row.get("diagnostics") in ([], [UNPROVEN])
        and row.get("target_product") in PRODUCT_CATALOG
        and row.get("attribution_kind") == "author"
        and row.get("stance_type") in {"fundamental_driver", "price_outlook"}
        and row.get("assertion_role") in {"forecast_or_view", "monitoring"}
        and row.get("strategy_action") in {"none", None}
        and row.get("topic_slot") in {"other", "price", "demand", "supply"}
        and row.get("horizon_bucket") in {"unspecified", None}
        and not any(row.get(k) for k in _TRADE_FIELDS)
        and (row.get("evidence") or {}).get("source_kind") == "native_block"
        and bool(_SOURCE.fullmatch(_content(row.get("quote"))))
        and (row.get("stance_type") == "price_outlook" or row.get("price_direction") in {"range", "up", "down", "flat"}
             or row.get("price_implication") not in {None, "unknown"} or row.get("direction") == "range")
    )


def _blocks(page):
    blocks = [(tuple(block[:4]), _text(block[4])) for block in page.get_text("blocks") if block[6] == 0]
    return sorted((block for block in blocks if block[1]), key=lambda block: (block[0][1], block[0][0]))


def _cell(page, block):
    (left, top, right, bottom), text = block
    crop = page.get_textbox((left - .35, top - .35, right + .35, bottom + .35))
    if _text(crop) != text:
        return None
    width, height = page.rect.width, page.rect.height
    return {"text": text, "bbox": [left / width, top / height, right / width, bottom / height],
            "page_number": page.number + 1}


def _cover(document, product, signer, page_number):
    cover = document[0]
    if cover.rotation or not 1 < page_number <= len(document):
        return None
    title_pattern = re.compile(re.escape(product) + r"(?:期货)?(?:早报|日报|周报)")
    blocks = _blocks(cover)
    table = {}
    for key, pattern in (("cover_title", title_pattern), ("cover_issue", _COVER_DATE), ("cover_byline", _BYLINE)):
        matches = [b for b in blocks if pattern.fullmatch(b[1])]
        if len(matches) != 1 or not (cell := _cell(cover, matches[0])):
            return None
        table[key] = cell
    title, issue, byline = (table[key] for key in ("cover_title", "cover_issue", "cover_byline"))
    if not title["bbox"][3] < issue["bbox"][1] < issue["bbox"][3] < byline["bbox"][1]:
        return None
    signed = _BYLINE.fullmatch(byline["text"])
    if signer and _text(signer) not in {signed[0], signed[1], signed[2]}:
        return None
    try:
        day = date(*map(int, _COVER_DATE.fullmatch(issue["text"]).groups())).isoformat()
    except ValueError:
        return None
    # In a concatenated report, a second issue title or another standalone
    # publication date between the cover and the outlook breaks the link.
    for n in range(1, page_number - 1):
        if any(_COVER_DATE.fullmatch(text) or re.fullmatch(r".{1,22}(?:期货)?(?:早报|日报|周报)", text)
               for _, text in _blocks(document[n])):
            return None
    return {**table, "issue_date": day}


def _plain_panel_background(page, rows):
    """Reject extra visible content or an invisible text layer around the logic line."""
    area = pymupdf.Rect(min(row[0][0] for row in rows) - 1, rows[1][0][3],
                        page.rect.width * .97, rows[3][0][1])
    if (any(area.intersects(path["rect"]) for path in page.get_drawings())
            or any(area.intersects(annotation.rect) for annotation in page.annots())
            or any(area.intersects(span["bbox"]) and (span["type"] not in {0, 1} or span["opacity"] != 1)
                   for span in page.get_texttrace())):
        return False
    for image in page.get_image_info(xrefs=True):
        box = pymupdf.Rect(image["bbox"])
        if not area.intersects(box):
            continue
        a, b, c, d, _, _ = image["transform"]
        if (not image["xref"] or b or c or a <= 0 or d <= 0
                or any(abs(x - y) >= .5 for x, y in zip(box, page.rect))):
            return False
        resource = page.parent.extract_image(image["xref"])
        if not resource or resource["smask"]:
            return False
        with Image.open(io.BytesIO(resource["image"])) as pixels:
            crop = (math.floor((area.x0 - box.x0) * pixels.width / box.width),
                    math.floor((area.y0 - box.y0) * pixels.height / box.height),
                    math.ceil((area.x1 - box.x0) * pixels.width / box.width),
                    math.ceil((area.y1 - box.y0) * pixels.height / box.height))
            if pixels.crop(crop).convert("RGB").getextrema() != ((255, 255),) * 3:
                return False
    return True


def _panel(page, evidence):
    blocks = [b for b in _blocks(page)
              if not (b[1] == str(page.number + 1) and b[0][1] > page.rect.height * .85)]
    if len(blocks) != 5 or blocks[0][1] not in {"每日观点", "核心观点", "主要观点"}:
        return None
    rows = blocks[1:]
    if any(not re.fullmatch(re.escape(label) + r"[:：].+", block[1])
           for label, block in zip(_HEADINGS, rows)):
        return None
    lefts = [b[0][0] for b in rows]
    if (max(lefts) - min(lefts) > .012 * page.rect.width
            or any(a[0][3] >= b[0][1] for a, b in zip(blocks, blocks[1:]))
            or not _plain_panel_background(page, rows)):
        return None
    cells = {key: _cell(page, block) for key, block in
             zip(("panel_heading", "bullish", "bearish", "logic", "risk"), blocks)}
    if not all(cells.values()):
        return None
    logic = cells["logic"]
    boxes = evidence.get("bboxes") or []
    if (len(boxes) != 1 or len(boxes[0]) != 4
            or any(abs(a - b) > .00001 for a, b in zip(boxes[0], logic["bbox"]))
            or _text(evidence.get("matched_text")) != logic["text"]):
        return None
    return cells


def prove(row, metadata, physical, products, digest):
    if (not surface(row) or physical.rotation or set(products or ()) != {row["target_product"]}
            or physical.number + 1 != row["page_number"] or metadata.get("page_number") != row["page_number"]):
        return None
    evidence = row["evidence"]
    if bind_quote_to_page(row["quote"], metadata) != evidence:
        return None
    panel = _panel(physical, evidence)
    if not panel or _content(panel["logic"]["text"]) != _content(row["quote"]):
        return None
    if any(t.get("bbox") and min(t["bbox"][2], b[2]) > max(t["bbox"][0], b[0])
           and min(t["bbox"][3], b[3]) > max(t["bbox"][1], b[1])
           for t in metadata.get("tables", ()) for b in evidence["bboxes"]):
        return None
    cover = _cover(physical.parent, row["target_product"], row.get("attribution_name"), row["page_number"])
    if not cover:
        return None
    return {**cover, **panel, "rule_version": VERSION, "product": row["target_product"],
            "pdf_sha256": digest, "admission": False}


def _unproved(row, proof):
    source = _SOURCE.fullmatch(_content(proof["logic"]["text"]))
    summary = _SUMMARY.fullmatch(_content(row.get("statement")))
    gaps = []
    if not summary or any(summary[key] != value for key, value in source.groupdict().items()):
        gaps.append("statement")
    subject = _text(row.get("subject")).removeprefix(row["target_product"])
    if not re.fullmatch(r"(?:(?:供需(?:格局)?|基本面)(?:(?:与|及)(?:市场情绪|情绪|消息面|价格))?|"
                        r"市场情绪|情绪|期?价(?:格)?(?:走势)?|价格走势)?", subject):
        gaps.append("subject")
    allowed_tags = {"供需" + source["balance"], source["cause"], "消息扰动", "情绪扰动", "情绪", "消息情绪",
                    "消息面情绪", "消息面扰动", "情绪震荡", "情绪波动", "市场情绪"}
    if any(tag not in allowed_tags for tag in row.get("driver_tags") or ()):
        gaps.append("driver_tags")
    return gaps


def correct(row, proof):
    gaps = _unproved(row, proof)
    fields = {"stance_type": "fundamental_driver", "topic_slot": "other", "price_direction": None,
              "price_implication": "unknown", "direction": "unknown", "metric_direction": "unknown",
              "price_level": "unknown", "conviction": "unknown"}
    if "statement" not in gaps and _SUMMARY.fullmatch(_content(row["statement"]))["qualifier"]:
        # The cover and the entire labelled line are bound. An added modal is
        # reversible only when all other summary components match that line.
        fields["statement"] = _content(proof["logic"]["text"])
    if row.get("derived_implication_v1") is not None:
        fields["derived_implication_v1"] = None
    if "价" in _text(row.get("subject")) and "subject" not in gaps:
        fields["subject"] = proof["product"] + "供需与市场情绪"
    changed = {key: value for key, value in fields.items() if row.get(key) != value}
    receipt = {"code": "bound_sentiment_logic", "rule_version": VERSION, "source_proof": proof,
               "previous_fields": {key: row.get(key) for key in changed}, "corrected_fields": changed,
               "unproved_fields": gaps, "original_diagnostics": row["diagnostics"]}
    result = {**row, **fields, "review_status": "needs_code_repair" if gaps else "review_required",
              "review_reason": PARTIAL_REASON if gaps else REASON, "diagnostics": [PHYSICAL_ONLY],
              "code_repairs": [*(row.get("code_repairs") or []), receipt]}
    result["template_statement"] = build_template_statement(result)
    return result


def review_source(row):
    if row.get("review_reason") == REASON:
        for step in reversed(row.get("code_repairs") or []):
            if step.get("rule_version") == VERSION and not step.get("unproved_fields"):
                return step["source_proof"]
    return {}


def reconcile(rows, pages, pdf, digest, products):
    candidates = [row for row in rows if row["page_number"] in pages and surface(row)]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Sentiment logic PDF differs from the extraction source")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in candidates:
            n = row["page_number"]
            if not 1 <= n <= len(doc):
                raise ValueError("Sentiment logic page outside original PDF")
            proof = prove(row, pages[n], doc[n - 1], products, digest)
            if proof:
                changes[row["item_id"]] = correct(row, proof)
    return [changes.get(row["item_id"], row) for row in rows]
