"""Bind a complete physical forecast to native author prose."""

from dataclasses import replace
from functools import lru_cache
import re

from .native_driver_eligibility import eligible_state
from .historical_driver_fields import retained_driver_fields
from .historical_price_field_correction import _close_native_neighbors, _NATIVE
from .historical_single_fundamental_view import _ATTRIBUTION, _MARKET, _author_anchor, _owner_pattern, _parse
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_direction_claims import _continues_previous_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .physical_observation_scope import _title_anchors
from .price_read_protection import UNPROVEN

VERSION = "native-physical-forecasts-v1"
_TOPICS = {"supply", "demand", "inventory"}
_PERIODS = {
    "下一周": "short_term", "下周": "short_term", "本周": "short_term", "短期": "short_term",
    "短期内": "short_term", "近期": "short_term", "中期": "medium_term", "下月": "short_term",
    "下个月": "short_term",
}
_CUE = re.compile(r"预计|预期|有望|可能|或将|将|下周|下月|短期|中期|后续|后期|[一二三四]季度")
_PHYSICAL = re.compile(r"供应|供给|产量|产能|排产|开工|发运|到港|进口|出口|需求|消费|订单|库存|累库|去库|仓单")
_REVIEW_RISK = re.compile(r"做多|做空|买入|卖出|策略|交易建议|套利|止损|止盈|盈利|利润|加工费|采购价")
_CONTINUATION = re.compile(r"^(?:但|不过|然而|若|如果|倘若|否则|除非|相反|反之|因此|从而|因而|由此|这将|进而|这一|该判断|上述)")
_BRACKET = re.compile(r"^(?:【(?:供应展望|供给展望|需求展望|库存展望|展望)】[：:]?|(?:供应展望|供给展望|需求展望|库存展望|展望)[：:])")
_EDITORIAL = re.compile(r"^(?:综合来看|整体来看|总体来看|总体来说|综上所述|基本面总体)")
_TERMINAL = "。！？!?"
_LIMIT_TAIL = re.compile(r"^(?:其)?(?:库存|供给|供应|需求)(?:变动|变化|增量|减量|累积|去化|回升|回落|减少|增加)?(?:幅度|空间|压力|风险)(?:仍|相对)?有限$")
_CAUSAL = re.compile(r"^(?:随着|伴随|由于|受|考虑到)(?P<cause>[^，,；;]{5,60})$")
_BAD_CAUSE = re.compile(r"若|如果|一旦|反之|不排除|尚未确定|取决于|市场|情绪|预期|计划外")
_LABEL = re.compile(r"^(?:【)?(?:供应端|供给端|需求端|库存方面|基本逻辑)(?:】)?[:：]")


def surface(row, products=None):
    topic = row.get("topic_slot")
    if (not eligible_state(row)
            or topic not in _TOPICS or row.get("stance_type") != "fundamental_driver"
            or row.get("assertion_role") != "forecast_or_view" or row.get("attribution_kind") != "author"
            or row.get("strategy_action") not in {None, "none"}
            or row.get("price_level") not in {None, "unknown"}
            or any(row.get(k) for k in ("contract", "entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg",
                                       "horizon_start", "horizon_end"))):
        return "outside_native_physical_forecast_scope", None
    source = row.get("evidence") or {}
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if target not in PRODUCT_CATALOG or source.get("source_kind") not in _NATIVE or not source.get("bboxes"):
        return "unproved_target_or_native_route", None
    quote = _text(row.get("quote")).rstrip(_TERMINAL)
    if (not 5 <= len(quote) <= 105 or not _PHYSICAL.search(quote) or not _CUE.search(quote)
            or _EDITORIAL.search(quote) or _MARKET.search(quote) or _REVIEW_RISK.search(quote)
            or _ATTRIBUTION.search(quote) or re.search(r"[。！？!?]", quote)):
        return "outside_short_physical_forecast", None
    if set(detect_page_products({"text": quote})) - {target}:
        return "competing_products", None
    window = _window(source.get("matched_text") or "", quote)
    if not window or not _reading(_text(window[0]).rstrip(_TERMINAL), topic, target):
        return "unproved_physical_forecast_predicate", None
    return "physical_forecast_surface", {"product": target, "topic": topic, "quote": quote}


@lru_cache(maxsize=8192)
def _structures(literal, topic, target):
    direct = _parse(literal, topic, target, implicit=False)
    return frozenset(direct or _parse(literal, topic, target, implicit=True))


_PROCESS_METRIC = r"停(?:车|产)比例|检修比例|开工率|开工负荷|生产比例|排产(?:量)?|产量|库存(?:量)?"
_PROCESS_MOTION = r"上升|回升|提升|增加|增长|下降|减少|回落|下滑"
_PROCESS_AMOUNT = r"(?:至\d+(?:\.\d+)?(?:%|万吨|吨|万手)(?:以上|以下)?)?"


@lru_cache(maxsize=512)
def _premise_pattern(target):
    symbol = PRODUCT_CATALOG[target].get("symbol")
    aliases = _owner_pattern(target)
    if symbol and len(symbol) >= 2:
        aliases += rf"|{re.escape(symbol)}(?![A-Za-z0-9])"
    return re.compile(
        rf"(?:目前|当前|近期|本周|上周)?(?P<owner>{aliases})?"
        rf"(?:装置|拉丝|工厂|企业|国内|海外)?(?:{_PROCESS_METRIC})"
        rf"(?:再度|持续|连续|显著|明显|小幅|大幅|继续)?(?:{_PROCESS_MOTION}){_PROCESS_AMOUNT}",
        re.I,
    )


def _observed_premise(body, topic, target):
    clauses = re.split(r"[，,]", body)
    if not 2 <= len(clauses) <= 3:
        return set()
    claims = [_premise_pattern(target).fullmatch(text) for text in clauses[:-1]]
    if any(not claim for claim in claims):
        return set()
    owners = {claim["owner"] for claim in claims if claim["owner"]}
    if len(owners) != 1:
        return set()
    owner, = owners
    premise = "，".join(clauses[:-1])
    return {replace(forecast, owner=forecast.owner or owner, premise=premise)
            for forecast in _structures(clauses[-1], topic, target) if not forecast.premise}


def _reading(full, topic, target):
    if len(full) > 160 or _EDITORIAL.search(full) or _MARKET.search(full) or _ATTRIBUTION.search(full) or _REVIEW_RISK.search(full):
        return None
    if set(detect_page_products({"text": full})) - {target}:
        return None
    body = _LABEL.sub("", _BRACKET.sub("", full), count=1)
    body = re.sub(r"^我们(?=预计|预期|判断)", "", body, count=1)
    shapes = _structures(body, topic, target)
    if not shapes:
        before, comma, after = body.partition("，")
        if not comma:
            before, comma, after = body.partition(",")
        cause = _CAUSAL.fullmatch(before)
        if comma and cause and _PHYSICAL.search(cause["cause"]) and not _BAD_CAUSE.search(cause["cause"]):
            shapes = _structures(after, topic, target)
        if not shapes and comma and _LIMIT_TAIL.fullmatch(after):
            shapes = _structures(before, topic, target)
    if not shapes:
        shapes = _observed_premise(body, topic, target)
    shapes = [s for s in shapes if s.metric not in {"balance", "fundamental", "forecast_level", "fee", "fee_band"}
              and s.modal in {"forecast", "possible"}]
    if len(shapes) != 1:
        return None
    reading, = shapes
    return reading if reading.time or _CUE.search(body) else None


def _window(raw, normalized_quote):
    normalized = _text(raw)
    chars = [i for i, s in enumerate(raw) for _ in _text(s)]
    if normalized.count(normalized_quote) != 1:
        return None
    index = normalized.index(normalized_quote)
    after_quote = index + len(normalized_quote)
    left = max(normalized.rfind(stop, 0, index) for stop in _TERMINAL) + 1
    endings = [hit for stop in _TERMINAL if (hit := normalized.find(stop, after_quote)) >= 0]
    stop = min(endings) + 1 if endings else len(normalized)
    if left == stop:
        return None
    literal = raw[chars[left]:chars[stop - 1] + 1]
    preceding = normalized[:left].rstrip(_TERMINAL)
    following = normalized[stop:]
    return literal, preceding, following


def _title_scope(page, physical, target, evidence):
    top = min(box[1] for box in evidence["bboxes"])
    headings = _title_anchors(page, physical, target, above=top)
    if len(headings) != 1:
        return None
    if set(detect_page_products({"text": physical.get_text()})) - {target}:
        return None
    heading, = headings
    visible = native_literal_lines(
        physical, {"page_number": page["page_number"], "bboxes": [heading["bbox"]]}, heading["quote"]
    )
    return {**heading, "literal_lines": visible} if visible and all(native_line_visibility(physical, visible)) else None


def _routed_anchor(page, physical, original, target, previous, following):
    if not previous and min(box[1] for box in original["bboxes"]) <= .15 and _continues_previous_page(physical):
        return None
    if (following and _CONTINUATION.search(following)) or re.search(r"(?:据[^。]{0,18}称|市场预计|业内预计)$", previous):
        return None
    for bbox in original["bboxes"]:
        for table in page.get("tables", ()):
            bounds = table.get("bbox")
            if bounds and min(bounds[3], bbox[3]) > max(bounds[1], bbox[1]) and min(bounds[2], bbox[2]) > max(bounds[0], bbox[0]):
                return None
    if page.get("inline_view_tables") and not page.get("tables"):
        return None
    width, height = physical.rect.width, physical.rect.height
    neighbors = []
    for block in _close_native_neighbors(page, original):
        x0, y0, x1, y1 = block["bbox"]
        literal = _text(physical.get_textbox((x0 * width - .35, y0 * height - .35, x1 * width + .35, y1 * height + .35)))
        if literal != _text(block["text"]) or _CONTINUATION.search(literal):
            return None
        if not previous and _ATTRIBUTION.search(literal) and y1 <= min(box[1] for box in original["bboxes"]) and not literal.endswith("。"):
            return None
        if set(detect_page_products({"text": literal})) - {target} and not literal.endswith("。"):
            return None
        neighbors.append({"block_id": block["id"], "literal": literal, "bbox": block["bbox"]})
    return neighbors


def analyze(row, page, physical, products=None):
    status, candidate = surface(row, products)
    if not candidate:
        return status, None
    if physical.rotation or page["page_number"] != row["page_number"] or physical.number + 1 != row["page_number"]:
        return "unproved_physical_page", None
    author = _author_anchor(row.get("attribution_name"), {page["page_number"]: page})
    if author is None:
        return "original_author_name_unproved", None
    if author:
        anchors = author.get("copyright_anchors", [author])
        for anchor in anchors:
            if anchor["evidence"]["page_number"] != physical.number + 1:
                return "original_author_glyph_alignment_unproved", None
            lines = native_literal_lines(physical, anchor["evidence"], anchor["quote"])
            if not lines or not all(native_line_visibility(physical, lines)):
                return "original_author_glyph_alignment_unproved", None
    original = _proof(row, page, row["evidence"])
    if not original or _text(original["matched_text"]) != _text(row["evidence"]["matched_text"]):
        return "unproved_original_binding", None
    window = _window(original["matched_text"], candidate["quote"])
    if not window:
        return "unproved_complete_sentence", None
    literal, previous, following = window
    normalized = _text(literal).rstrip(_TERMINAL)
    target, topic = candidate["product"], candidate["topic"]
    reading = _reading(normalized, topic, target)
    if not reading:
        return "unproved_physical_forecast_predicate", None
    # Never make a conditional original unconditional through clipped prose.
    if row.get("condition_text") and not reading.condition:
        return "previous_condition_not_located", None
    if not literal.endswith(tuple(_TERMINAL)):
        return "missing_printed_sentence_end", None
    exact = _proof({**row, "quote": literal}, page)
    if not exact or not set(exact["block_ids"]) <= set(original["block_ids"]):
        return "complete_quote_not_rebound", None
    title = None
    if not reading.owner:
        title = _title_scope(page, physical, target, exact)
        if not title:
            return "same_product_title_unproved", None
    neighbors = _routed_anchor(page, physical, original, target, previous, following)
    if neighbors is None:
        return "neighbor_scope_or_table_contamination", None
    lines = native_literal_lines(physical, exact, literal)
    if not lines:
        return "original_glyph_alignment_unproved", None
    ink = None
    if not all(native_line_visibility(physical, lines)):
        ink = watermarked_native_line_proof(physical, lines)
        if not ink:
            return "original_glyph_visibility_unproved", None
    fields = {
        "quote": literal, "statement": _text(literal), "direction": "unknown", "price_direction": None,
        "price_implication": "unknown", "metric_direction": reading.direction,
        "horizon_text": reading.time or None, "horizon_bucket": _PERIODS.get(reading.time, "unspecified"),
        "condition_text": reading.condition or None,
        **retained_driver_fields(row, literal),
    }
    return "physical_forecast_pending_review", {
        "rule_version": VERSION, "fields": fields, "source_evidence": exact, "original_evidence": original,
        "structure": reading.__dict__, "native_lines": lines, "watermark_proof": ink,
        "title_anchor": title, "author_anchor": author, "neighbors": neighbors, "admission": False,
    }
