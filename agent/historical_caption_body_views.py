"""Recover a bounded view section physically separated from a chart credit."""

import re

import pymupdf

from .historical_driver_fields import retained_driver_fields
from .historical_single_fundamental_view import _author_anchor
from .historical_view_fields import _proof, _text
from .luna_digest_v2_contract import _resolve_single_symbol
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .view_driver_cells import _ROW_TARGETS

VERSION = "historical-caption-body-views-v1"
DIAGNOSTIC = "footnote_not_analyst_view"
_CREDIT = re.compile(r"(?:资料来源|数据来源|信息来源)[:：][^。；;]{3,60}")
_STRATEGY = re.compile(r"【?(?:策略推荐|策略建议|操作建议|交易策略)】?[:：]?")
_RISK = re.compile(r"【?风险提示】?[:：]?")
_MONITOR = re.compile(r"关注(?:[^。！？；;]{4,55})")
_ACTIONS = {
    "观望": ("wait_and_see", None), "观望为主": ("wait_and_see", None),
    "多单持有": ("hold", None), "空单持有": ("hold", None),
    "反弹偏空": ("short", "反弹"), "回调偏多": ("long", "回调"),
    "逢高空": ("short", "逢高"), "逢低多": ("long", "逢低"),
    "区间内高抛低吸": ("range_trade", "区间内"),
}
_PERIOD = {"": "unspecified", "短期": "short_term", "中期": "medium_term"}
_TRADE_LIMITS = ("contract", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg")
_RULE_ACTION = "authored_strategy_below_chart_credit"
_RULE_RISK = "authored_monitoring_below_chart_credit"


def _canonical(value):
    return _ROW_TARGETS.get(_text(value).casefold())


def _heading_product(label):
    canonical = _canonical(label)
    if canonical:
        return canonical
    if not re.fullmatch(r"[A-Z]{1,3}", label):
        return None
    products = [key for key in PRODUCT_CATALOG if _resolve_single_symbol(key) == label.lower()]
    return products[0] if len(products) == 1 else None


def _owner(page, target):
    owners = []
    for block in page.get("blocks", []):
        if not block.get("bbox") or not .055 <= block["bbox"][1] <= .18:
            continue
        match = re.fullmatch(r"([^:：]{1,14})[:：]([^。；;]{2,35})", _text(block["text"]))
        if match and (product := _heading_product(match[1])):
            owners.append((product, block))
    return owners[0][1] if len(owners) == 1 and owners[0][0] == target else None


def _clipped_lines(physical, block):
    if physical.rotation:
        return []
    width, height = physical.rect.width, physical.rect.height
    bound = block["bbox"]
    lines = []
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for part in physical.get_text("dict", flags=flags)["blocks"]:
        for line in part.get("lines", ()):
            box = [round(v / (width if i % 2 == 0 else height), 6) for i, v in enumerate(line["bbox"])]
            content = "".join(span["text"] for span in line["spans"]).strip()
            if content and all(
                bound[i % 2] - .002 <= coord <= bound[2 + i % 2] + .002 for i, coord in enumerate(box)
            ):
                lines.append({"text": content, "bbox": box})
    lines.sort(key=lambda line: (round(line["bbox"][1], 4), line["bbox"][0]))
    if _text("\n".join(line["text"] for line in lines)) != _text(block["text"]):
        return []
    return lines


def _section(lines, quoted, role):
    source = _text("\n".join(line["text"] for line in lines))
    if source.count(quoted) != 1:
        return None
    index = source.index(quoted)
    headings = list(((_RISK if role == "risk" else _STRATEGY)).finditer(source, 0, index))
    if not headings:
        return None
    heading = headings[-1]
    prefix = source[heading.end():index]
    after = source[index + len(quoted):]
    if role == "risk":
        if prefix or after.strip("。"):
            return None
    elif (
        prefix and prefix[-1] not in "。；;" or
        after and not re.match(r"^[。；;]*(?:$|【风险提示】|风险提示[:：]|【)", after)
    ):
        return None
    return heading[0], heading.start(), index + len(quoted)


def _slice_lines(lines, begin, end):
    affected, start = [], 0
    for line in lines:
        stop = start + len(_text(line["text"]))
        if start < end and stop > begin:
            affected.append(line)
        start = stop
    return affected


def _union(lines):
    return [min(l["bbox"][0] for l in lines), min(l["bbox"][1] for l in lines),
            max(l["bbox"][2] for l in lines), max(l["bbox"][3] for l in lines)]


def _semantics(row, quote):
    literal = quote.rstrip("。")
    role = row.get("stance_type")
    if role == "risk_watch" and row.get("topic_slot") == "risk" and row.get("assertion_role") in {"risk_factor", "monitoring"}:
        if (
            not _MONITOR.fullmatch(literal) or re.search(r"预计|若|如果|将|宏观利好|利空|承压|观点|策略", literal)
            or row.get("horizon_text") or row.get("condition_text") or row.get("horizon_bucket") != "unspecified"
            or row.get("strategy_action") != "none" or row.get("price_implication") != "unknown"
        ):
            return None
        return "risk", {"direction": "unknown", "metric_direction": "unknown", "price_direction": None}
    if role != "trading_strategy" or row.get("topic_slot") not in {"price", "other"}:
        return None
    match = re.fullmatch(r"(短期|中期)?(.+)", literal)
    period, action = match[1] or "", match[2]
    if action not in _ACTIONS or row.get("assertion_role") != "forecast_or_view":
        return None
    expected, condition = _ACTIONS[action]
    if (
        _text(row.get("horizon_text")) != period or row.get("horizon_bucket") != _PERIOD[period]
        or row.get("strategy_action") != expected or row.get("condition_text") not in {None, condition}
    ):
        return None
    return "strategy", {"condition_text": condition, "direction": "unknown", "metric_direction": "unknown",
                        "price_direction": None, "price_implication": "unknown"}


def analyze(row, evidence, page, pages, physical):
    if (
        row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [DIAGNOSTIC]
        or row.get("attribution_kind") != "author" or row.get("page_number") != page.get("page_number")
        or row.get("price_level") not in {None, "unknown"}
        or any(row.get(key) for key in (*_TRADE_LIMITS, "horizon_start", "horizon_end"))
        or not evidence or evidence.get("source_kind") != "native_block" or len(evidence.get("block_ids", [])) != 1
    ):
        return "unsupported_row", None
    target = _canonical(row["target_product"])
    owner = _owner(page, target)
    if not owner or not _clipped_lines(physical, owner):
        return "unproved_or_conflicting_product_heading", None
    quote = _text(row["quote"])
    semantic = _semantics(row, quote)
    if not semantic:
        return "unsupported_semantics", None
    role, fields = semantic
    byline = _author_anchor(row.get("attribution_name"), pages)
    if byline is None:
        return "authorship_unproved", None
    original = _proof(row, page, evidence)
    if not original:
        return "original_binding_unproved", None
    block = next(b for b in page.get("blocks", []) if b["id"] == original["block_ids"][0])
    lines = _clipped_lines(physical, block)
    if not lines or not _CREDIT.fullmatch(_text(lines[0]["text"])):
        return "caption_not_separate_physical_line", None
    section = _section(lines, quote, role)
    if not section or section[1] <= len(_text(lines[0]["text"])):
        return "no_complete_authored_section", None
    label, start, end = section
    supported = _slice_lines(lines, start, end)
    if not supported or lines[0] in supported:
        return "caption_overlaps_section", None
    # Bind the original quote to the physically bounded authored section. This
    # derived page remains an explicit input to the standard projector.
    derived = {**block, "text": "\n".join(line["text"] for line in supported), "bbox": _union(supported)}
    derived_page = {**page, "blocks": [derived if b["id"] == block["id"] else b for b in page["blocks"]]}
    bound = _proof(row, derived_page)
    if not bound or bound["block_ids"] != original["block_ids"]:
        return "authored_quote_not_uniquely_bound", None
    return "proved", {
        "rule": _RULE_RISK if role == "risk" else _RULE_ACTION, "rule_version": VERSION,
        "fields": {**fields, "statement": row["quote"].strip(), **retained_driver_fields(row, quote)},
        "evidence": bound,
        "source_proof": {"target": target, "top_product_block": owner, "chart_credit": lines[0],
                         "section_label": label, "source_lines": supported,
                         "original_binding": original, "author_anchor": byline},
        "proof_page": derived_page,
    }
