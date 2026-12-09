"""Prove a volatility warning in a weekly product outlook row from original vectors."""

import re

import pymupdf

from .historical_view_fields import _text
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .morning_outlook_rows import _cell, _center, _contains, _lines, _rulings, _target
from .native_line_visibility import native_line_visibility
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING, UNPROVEN

VERSION = "ruled-two-sided-volatility-risk-v1"
REVIEW_CODE = "bound_two_sided_volatility_risk"
REVIEW_REASON = "two_sided_volatility_risk_pending_review"
_HEADERS = {
    ("品种", "主要观点", "本周策略", "上周策略"): {"risk": 1, "repetition": 2, "other": 3},
    ("品种", "本周期货建议", "主要逻辑", "未来1个月定性分析"): {"risk": 1, "repetition": 2, "other": 3},
}
_TRIGGER = re.compile(
    r"^随着(?P<policy>监管(?:加强|强化)(?:风险控制|风控)(?:措施)?)"
    r"[，,]?(?P<side>多头|空头)在(?P<premise>(?:已经|已)?积累(?:了)?(?:较大|大量)?(?:获利|浮盈))时"
    r"(?P<modality>可能|或)(?P<action>逢高止盈|逢低止盈|获利了结)(?:导致|加大|放大|加剧|带来)"
    r"(?P<horizon>短期内?|中期|长期)(?P<warning>(?:价格|期价|盘面)双向(?:高)?波动风险(?:较大|加大|放大|加剧|较高))$"
)
_BREAK = re.compile(r"[。！？；;!?]")
_ADVICE = re.compile(r"^[，,](?:建议|宜|需|操作上)")
_RISK_ONLY_SUMMARY = re.compile(
    r"监管(?:风控|风险控制)(?:加强|强化)[且，,]多头(?:获利|浮盈)较大[，,]"
    r"(?P<horizon>短期内?|中期|长期)(?:价格|期价|盘面)双向(?:高)?波动风险较大[。]?"
)
def _one(items):
    found = list(items)
    return found[0] if len(found) == 1 else None


def candidate(row):
    return (row.get("review_status") in {"needs_code_repair", "ready_for_review"}
            and row.get("diagnostics") == [UNPROVEN] and row.get("topic_slot") == "risk"
            and row.get("stance_type") == "risk_watch" and row.get("assertion_role") == "risk_factor"
            and row.get("attribution_kind") == "author" and not row.get("attribution_name")
            and row.get("price_direction") == "range" and row.get("price_implication") == "two_sided"
            and row.get("strategy_action") in {None, "none"} and row.get("price_level") in {None, "unknown", "high"}
            and not any(row.get(k) for k in ("condition_text", "contract", "long_leg", "short_leg",
                                            "horizon_start", "horizon_end", "entry_zone", "stop_loss", "target_zone"))
            and (row.get("evidence") or {}).get("source_kind") in {"native_block", "native_adjacent_blocks", "native_multi_blocks"})


def _header_rect(physical, line):
    px, py = _center(line["box"]), _center(line["box"], axis=1)
    return _one(tuple(d["rect"]) for d in physical.get_drawings()
                if d["type"] == "f" and d.get("fill") and len(d["items"]) == 1
                and d["items"][0][0] == "re" and d["rect"].x0 < px < d["rect"].x1
                and d["rect"].y0 < py < d["rect"].y1 and 5 < d["rect"].height < .10*physical.rect.height)


def _columns(physical, lines):
    anchor = _one(line for line in lines if line["text"] == "品种"
                  and line["box"][1] < .22*physical.rect.height)
    if not anchor:
        return None
    level = _center(anchor["box"], axis=1)
    headers = [line for line in lines if abs(_center(line["box"], axis=1) - level) <= 2]
    layouts = []
    for labels, roles in _HEADERS.items():
        select = [_one(line for line in headers if line["text"] == label) for label in labels]
        if not all(select):
            continue
        rects = [_header_rect(physical, line) for line in select]
        if (not all(rects) or any(abs(a[2] - b[0]) > 1 for a, b in zip(rects, rects[1:]))
                or len({round(rect[3], 1) for rect in rects}) != 1):
            continue
        layouts.append((select, rects, roles))
    return _one(layouts)


def _same_row(physical, lines, headers, columns, target):
    centers = [_center(header["box"]) for header in headers]
    rules = [rect for rect in _rulings(physical, *centers[1:])
             if rect[1] >= columns[0][3] - 1 and rect[0] < centers[0] < rect[2]]
    left, _, right, _ = columns[0]
    owners = [line for line in lines if _target(line["text"]) == target or line["text"] == target]
    owner = _one(line for line in owners if left < _center(line["box"]) < right
                 and line["box"][1] >= columns[0][3])
    if not owner:
        return None
    bounding = _one((a, b) for a, b in zip(rules, rules[1:]) if a[1] < owner["box"][1] < owner["box"][3] < b[1])
    if not bounding:
        return None
    top, bottom = (rule[1] for rule in bounding)
    cells = []
    anchors = []
    for x0, _, x1, _ in columns:
        within = sorted((line for line in lines if x0 < _center(line["box"]) < x1
                         and top < _center(line["box"], axis=1) < bottom), key=lambda line: line["box"][1])
        if not within or any(
            not _contains((x0, top, x1, bottom), line["box"], margin=1)
            and not (line["text"].endswith(("，", "。"))
                     and _contains((x0, top, x1 + 3, bottom), line["box"], margin=1))
            for line in within
        ):
            return None
        anchors.extend(_cell(physical, [line]) for line in within)
        cells.append(_cell(physical, within))
    if cells[0]["text"] != owner["text"] or not all(native_line_visibility(physical, anchors)):
        return None
    return cells, bounding


def _isolated_clause(text, quote, target):
    if text.count(quote) != 1:
        return None
    left, _, right = text.partition(quote)
    if (left and left != target and left[-1] not in "。！？；;，,:：") or not right:
        return None
    if not _ADVICE.match(right):
        return None
    return _BREAK.split(right, maxsplit=1)[0]


def _statement_supported(row, trigger):
    text = _text(row.get("statement"))
    summary = _RISK_ONLY_SUMMARY.fullmatch(text or "")
    return bool(text == trigger[0] or (
        summary and trigger["side"] == "多头" and summary["horizon"] == trigger["horizon"]
        and trigger["warning"].endswith("较大")
    ))


def prove(row, routed, physical, layout=None):
    if (not candidate(row) or physical.rotation or row.get("target_product") not in PRODUCT_CATALOG
            or row["page_number"] != routed["page_number"] or row["page_number"] != physical.number + 1):
        return None
    target = row["target_product"]
    quote = _text(row["quote"]).rstrip("。")
    trigger = _TRIGGER.fullmatch(quote)
    if not trigger or row.get("horizon_text") != trigger["horizon"] or not _statement_supported(row, trigger):
        return None
    quote_proof = _text(row["evidence"].get("matched_text"))
    if quote_proof.count(quote) != 1:
        return None
    blocks = {b["id"]: b for b in routed.get("blocks", ())}
    ids = row["evidence"].get("block_ids") or []
    if (not ids or any(i not in blocks for i in ids)
            or [blocks[i]["bbox"] for i in ids] != row["evidence"].get("bboxes")
            or _text("".join(blocks[i]["text"] for i in ids)) != quote_proof):
        return None
    lines, columns = layout if layout is not None else read_layout(physical)
    if not columns:
        return None
    header, rects, roles = columns
    resolved = _same_row(physical, lines, header, rects, target)
    if not resolved:
        return None
    cells, rulings = resolved
    risk = cells[roles["risk"]]
    repeat = cells[roles["repetition"]]
    continuation = _isolated_clause(risk["text"], quote, target)
    repeated = _isolated_clause(repeat["text"], quote, target)
    if not continuation or not repeated:
        return None
    old_boxes = row["evidence"]["bboxes"]
    if not any(min(box[3], cell["bbox"][3]) > max(box[1], cell["bbox"][1])
               and min(box[2], cell["bbox"][2]) > max(box[0], cell["bbox"][0])
               for box in old_boxes for cell in (risk, repeat)):
        return None
    return {"rule_version": VERSION, "page_number": row["page_number"], "target_product": target,
            "headers": [_cell(physical, [line]) for line in header], "product_cell": cells[0],
            "risk_cell": risk, "same_risk_in_separate_column": repeat, "other_column": cells[roles["other"]],
            "risk_clause": quote, "conditional_risk": trigger.groupdict(), "separate_advice": continuation,
            "row_rulings": [list(rule) for rule in rulings], "original_binding": row["evidence"], "admission": False}


def read_layout(physical):
    lines = _lines(physical)
    return lines, _columns(physical, lines)


def correct(row, proof, *, queue_review=False):
    fields = {key: "unknown" for key in ("direction", "metric_direction", "price_direction",
                                        "price_implication", "price_level")}
    result = {**row, **fields, "statement": proof["risk_clause"] + "。",
              "review_status": "ready_for_review" if queue_review else "review_required",
              "review_reason": REVIEW_REASON, "diagnostics": [PRODUCT_SENTIMENT_PENDING],
              "code_repairs": [*(row.get("code_repairs") or ()), {
                  "code": REVIEW_CODE, "rule_version": VERSION, "source_proof": proof,
                  "original_fields": {key: row.get(key) for key in (*fields, "statement", "template_statement")},
                  "original_review_status": row["review_status"],
                  "original_review_reason": row.get("review_reason"),
                  "original_diagnostics": row["diagnostics"],
              }]}
    return {**result, "template_statement": build_template_statement(result)}


def reconcile(rows, pages, pdf, digest, active, *, run_review=False):
    candidates = [row for row in rows if candidate(row)
                  and row["page_number"] in active and row["page_number"] in pages]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Volatility risk source differs from the original report")
    corrections, layouts = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as original:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(original):
                continue
            page = original[number - 1]
            if number not in layouts:
                layouts[number] = read_layout(page)
            if proof := prove(row, pages[number], page, layouts[number]):
                corrections[row["item_id"]] = correct(row, proof, queue_review=run_review)
    return [corrections.get(row["item_id"], row) for row in rows]
