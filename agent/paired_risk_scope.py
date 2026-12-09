"""Recover separately printed risk scenarios from a product's native outlook page."""

import re

import pymupdf

from .historical_driver_fields import retained_driver_fields
from .historical_risk_watch import _canonical, _header, _overlap, _RISK_NOUN, TARGET_CONFLICT
from .historical_view_fields import _proof, _text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "paired-risk-scope-v1"
REASON = "paired_risk_scope_awaiting_independent_review"
_HEADING = re.compile(r"核心观点[-—](.+)")
_PAIRED = re.compile(
    r"[•◆◼▪➢✓⚫●\-\ue000-\uf8ff]*(?:风险提示|风险因素|风险点)[:：]"
    r"(?P<up>上行风险[:：](?P<up_driver>[^；;。！？?!:：]+))[；;]"
    r"(?P<down>下行风险[:：](?P<down_driver>[^；;。！？?!:：]+))。?"
)
_UNSAFE_DRIVER = re.compile(
    r"根据|据称|表示|认为|来源|报道|[“”「」]|预计|预期|将|可能|有望|建议|操作|止损|止盈|"
    r"做多|做空|看多|看空|承压|支撑|盘面|主力合约|如果|若|一旦"
)


def _pair(row):
    evidence = row.get("evidence") or {}
    pair = _PAIRED.fullmatch(_text(evidence.get("matched_text")))
    if pair and all(_RISK_NOUN.search(pair[key]) and not _UNSAFE_DRIVER.search(pair[key])
                    for key in ("up_driver", "down_driver")):
        quote = _text(row.get("quote")).rstrip("。")
        if quote in {pair["up"], pair["down"]}:
            return pair, "up" if quote == pair["up"] else "down"
    return None


def surface(row):
    return (
        row.get("review_status") == "needs_code_repair"
        and row.get("diagnostics") == [TARGET_CONFLICT]
        and row.get("stance_type") == "risk_watch" and row.get("topic_slot") == "risk"
        and row.get("assertion_role") in {"risk_factor", "monitoring"}
        and row.get("attribution_kind") == "author" and not row.get("attribution_name")
        and row.get("strategy_action") in {None, "none"}
        and row.get("price_direction") is None and row.get("price_level") in {None, "unknown"}
        and row.get("horizon_bucket") in {None, "unspecified"}
        and not any(row.get(key) for key in ("horizon_text", "condition_text"))
        and all(row.get(key) is None for key in (
            "contract", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg",
            "horizon_start", "horizon_end",
        ))
        and (row.get("evidence") or {}).get("source_kind") == "native_block"
        and bool(_pair(row))
    )


def _crop(physical, box):
    x0, y0, x1, y1 = box
    width, height = physical.rect.width, physical.rect.height
    return _text(physical.get_textbox((x0 * width - .35, y0 * height - .35,
                                      x1 * width + .35, y1 * height + .35)))


def prove(row, page, physical):
    if (not surface(row) or physical.rotation or physical.number + 1 != row["page_number"]
            or page["page_number"] != row["page_number"]):
        return None
    original = _proof(row, page, row["evidence"])
    if not original or original["source_kind"] != "native_block" or len(original["block_ids"]) != 1:
        return None
    blocks = [block for block in page["blocks"] if block.get("bbox")]
    block = next((b for b in blocks if b["id"] == original["block_ids"][0]), None)
    if not block or _text(block["text"]) != _text(original["matched_text"]):
        return None
    if _text(original["matched_text"]) != _text(row["evidence"]["matched_text"]):
        return None
    risk_box = block["bbox"]
    title = [
        (b, _HEADING.fullmatch(_text(b["text"]))) for b in blocks
        if b["bbox"][3] <= risk_box[1] and _overlap(b["bbox"], risk_box) > 0
    ]
    titles = [(b, match) for b, match in title if match]
    if len(titles) != 1:
        return None
    (heading, match), = titles
    target = _canonical(match[1])
    if not target or target != row["target_product"] or heading["bbox"][1] > .22:
        return None
    if any(_header(b) not in {None, target} for b, _ in title if b is not heading):
        return None
    source = _text(physical.get_text())
    for b in (heading, block):
        text = _text(b["text"])
        if source.count(text) != 1 or _crop(physical, b["bbox"]) != text:
            return None
    pair, role = _pair(row)
    if any(target in pair[key] for key in ("up_driver", "down_driver")):
        return None
    allowed = {"unknown", None}
    implication = {"up": "bullish", "down": "bearish"}[role]
    if (row.get("direction") not in allowed | {role}
            or row.get("metric_direction") not in allowed | {role}
            or row.get("price_implication") not in allowed | {implication}):
        return None
    return {
        "product_heading": heading, "target_product": target, "risk_section": block,
        "page_number": row["page_number"], "risk_label": "上行风险" if role == "up" else "下行风险",
        "risk_driver": pair[role + "_driver"], "paired_quote": pair["down" if role == "up" else "up"],
        "original_binding": original,
    }


def correct(row, proof):
    from .luna_digest_v2_contract import build_template_statement

    corrected = {
        **row,
        **retained_driver_fields(row, proof["risk_driver"]),
        "statement": row["quote"], "subject": proof["target_product"] + proof["risk_label"],
        "direction": "unknown", "metric_direction": "unknown", "price_implication": "unknown",
        "review_status": "review_required", "review_reason": REASON, "diagnostics": [],
        "code_repairs": [*(row.get("code_repairs") or ()), {
            "code": "bound_paired_risk_scope", "rule_version": VERSION, "source_proof": proof,
            "original_diagnostics": row["diagnostics"],
        }],
    }

    return {**corrected, "template_statement": build_template_statement(corrected)}


def review_source(row):
    if row.get("review_reason") == REASON:
        for repair in reversed(row.get("code_repairs") or ()):
            if repair.get("rule_version") == VERSION:
                proof = repair["source_proof"]
                return {k: proof[k] for k in ("product_heading", "risk_label", "risk_driver", "paired_quote")}
    return {}


def reconcile_initial_views(rows, pages, pdf, digest):
    candidates = [(index, row) for index, row in enumerate(rows)
                  if row["page_number"] in pages and surface(row)]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Paired risk PDF differs from its pinned source")
    revised = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for index, row in candidates:
            number = row["page_number"]
            if 1 <= number <= len(source) and (proof := prove(row, pages[number], source[number - 1])):
                revised[index] = correct(row, proof)
    return revised
