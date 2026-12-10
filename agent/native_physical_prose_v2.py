"""Read author prose about physical quantities without implying a price outcome."""

from functools import lru_cache
import re

from .historical_driver_fields import retained_driver_fields
from .historical_price_field_correction import _NATIVE, _close_native_neighbors
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_direction_claims import _continues_previous_page
from .native_driver_eligibility import eligible_state
from .native_line_visibility import native_line_visibility
from .native_scope_binding import product_scope
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof

VERSION = "native-physical-prose-v2"
_METRICS = {
    "supply": r"供应(?:量|压力)?|供给(?:量|压力)?|产量|产能|排产|开工率|开工|负荷|发运(?:量)?|到港(?:量)?|进口(?:量)?|出口(?:量)?|存栏|屠宰量",
    "demand": r"需求(?:量)?|表观消费|表需|消费(?:量)?|销量|订单(?:量)?|采购量|采购需求|提货量|成交量",
    "inventory": r"库存(?:量)?|仓单(?:量)?|社库|厂库|港库|去库|累库|补库",
    "cost_profit": r"成本|利润|毛利|净利|加工费|亏损|盈利",
}
_MOVEMENTS = {
    "up": r"改善|回升|增加|增长|上升|提升|扩大|回补|上行|走高|抬升|修复|抬高|好转",
    "down": r"回落|减少|下降|降低|缩减|下滑|下行|走低|收缩|削弱|转弱|走弱|减弱|下移|萎缩|下调",
    "flat": r"持平|持稳|稳定|平稳|维持不变",
}
_STATES = r"维持.{0,5}(?:高位|低位)|仍处.{0,5}(?:高位|低位)|偏高|偏低|偏弱|疲软|疲弱|不佳|不足|偏强|旺盛|充足|宽松|紧张|有限|尚可|低迷|承压|高位运行|低位运行|缺口|有压力"
_FLOW = {"inventory": {"loose_or_build": r"累库|累积|累积库存", "tight_or_draw": r"去库|去化|消化"}}
_TERMINAL = "。！？!?"
_SENTENCE = re.compile(r"[。！？!?]")
_MARKET = re.compile(
    r"价|盘面|期货|合约|行情|基差|月差|升水|贴水|估值|利率|收益率|绝对值|走势|跟涨|跟跌|"
    r"利[多空好淡]|偏[多空]|看[多空涨跌]|上涨|下跌|跌幅|涨幅|反弹|回调|震荡|提振|多空|交投氛围|"
    r"(?:涨|跌|上行|下行)空间|(?:基本面|成本|供需)驱动(?:仍然|仍|依旧)?(?:向上|向下|偏强|偏弱)|趋势(?:仍|或|将)?偏[强弱]|"
    r"[远近]月(?:预期|预计).{0,5}(?:强|弱|高|低)|"
    r"做[多空]|止[损盈]|逢[高低]|入场|套[利保]|交易|策略|买入|卖出|提涨|提降|"
    r"支撑(?!.{0,4}(?:需求|供应|供给|产量|消费|订单|库存))|压制(?!需求|产量|供应|供给|消费)"
)
_SOURCE = re.compile(
    r"(?:据|根据).{0,20}(?:称|表示|报道|统计|调查|数据显示|预计|预测)|"
    r"报道|援引|转述|(?:调查|调研|数据|统计|报告)显示|表示|披露|消息称|市场(?:普遍)?(?:预计|预估|预期|认为|观点)|"
    r"业内(?:预计|预测|称)|(?:WASDE|USDA|EIA|OPEC|IEA|Mysteel)|[“”「」]", re.I
)
_CLAUSE = re.compile(r"[^，,；;。！？!?]+")
_DEPENDENT = re.compile(r"^(?:但|不过|然而|其中|其(?:中|他|余|本身)?[、，,：:]|否则|反之|因此|从而|由此|这(?:也|将|使)|该|上述)")
_BROKEN_START = re.compile(r"^[月日年](?:份|开始|以来|起|至|末|初|上旬|中旬|下旬)")
_DOWNSTREAM_PRODUCT = re.compile(r"铝箔|电池箔|铝棒|铝型材|铜箔|铜杆|铜管")
_CONDITION = re.compile(r"若|如果|一旦|只要|除非|倘若|假如|前提|取决于|在.{3,60}(?:情况下|背景下)")
_CONDITION_CLAUSE = re.compile(r"^(?:(?:若|如果|一旦|只要|除非|倘若|假如)[^，,]{4,70}|在[^，,]{3,60}(?:情况下|背景下))(?=[，,])")
_OPEN_TAIL = re.compile(r"需要关注|有待观察|尚待确认|从而$|进一步$|意味着$|取决于$|或者$|以及$|但$|若$")
_HEADING = re.compile(
    r"^(?:(?:\d{1,2}[、.．])|[【\[])?"
    r"(?:基本面(?:分析)?|供需(?:分析)?|逻辑分析|基本逻辑|供应(?:端|方面)?|供给(?:端|方面)?|"
    r"需求(?:端|方面)?|消费端|库存(?:端|方面)?|成本(?:端|方面)?|利润(?:端|方面)?)"
    r"(?:[】\]])?[:：]"
)
_NEGATED = re.compile(r"未|不|难|无|放缓|增幅|降幅|速度|压力|空间")
_SCOPE_OR_WATCH = re.compile(r"^(?:(?:中长期|中期|短期|后续|近期)?(?:需|仍须)?关注|警惕|风险提示|建议|例如|假设|假定|情景|敏感性)")
_TIME = re.compile(r"20\d{2}年|[0-9]{1,2}月(?:上旬|中旬|下旬|份)?|[一二三四]季度|当周|近期|短期内?|中长期|中期|长期|"
                   r"[上下]半年|[上下本][周月年]|后[续期]|未来|节[前后]")
_HORIZON = {"近期": "short_term", "短期": "short_term", "短期内": "short_term",
            "中期": "medium_term", "长期": "long_term", "中长期": "long_term"}


@lru_cache(maxsize=8)
def _carrier(topic):
    return re.compile(_METRICS[topic])


@lru_cache(maxsize=512)
def _owner(target):
    return re.compile(rf"(?:{_owner_pattern(target)})", re.I)


def _sentence(raw, quote):
    """Map the minimum complete source window back to its original whitespace."""
    normalized = _text(raw)
    if not quote or normalized.count(quote) != 1:
        return None
    start = normalized.index(quote)
    end = start + len(quote)
    left = max(normalized.rfind(mark, 0, start) for mark in _TERMINAL) + 1
    if normalized[end - 1] not in _TERMINAL:
        right = min((p for mark in _TERMINAL if (p := normalized.find(mark, end)) >= 0), default=-1)
        if right < 0:
            return None
        end = right + 1
    coordinates = [i for i, character in enumerate(raw) for _ in _text(character)]
    if len(coordinates) != len(normalized):
        return None
    return raw[coordinates[left]:coordinates[end - 1] + 1], normalized[:left], normalized[end:]


def _metric_readings(body, topic):
    readings = []
    flow = _FLOW.get(topic, {})
    for match in _CLAUSE.finditer(body):
        clause = match.group()
        for carrier in _carrier(topic).finditer(clause):
            tail = clause[carrier.end():carrier.end() + 28]
            # A new measured quantity ends the current predicate's scope.
            next_head = min((head.start() for slot in _METRICS for head in _carrier(slot).finditer(tail)), default=len(tail))
            if topic == "inventory" and tail[:next_head].strip() and next_head < len(tail):
                if re.match(r"累库|去库|补库", tail[next_head:]):
                    next_head += 2
            predicate = tail[:next_head]
            if carrier.group() in {"累库", "去库", "补库"}:
                predicate = carrier.group() + predicate
            motions = {direction for direction, pattern in {**_MOVEMENTS, **flow}.items() if re.search(pattern, predicate)}
            state = re.search(_STATES, predicate)
            # The direction of the rate, risk, or pressure is not the direction of the measured stock or flow.
            blocked = bool(_NEGATED.search(predicate) or re.search(r"压力|亏损", carrier.group()))
            if not motions and not state:
                continue
            if state or blocked or len(motions) != 1:
                direction = "unknown"
            else:
                direction, = motions
            readings.append({"carrier": carrier.group(), "predicate": predicate, "direction": direction, "clause": clause})
    return readings


def _reading(literal, topic, target, row):
    body = _HEADING.sub("", _text(literal), count=1)
    if (not 10 <= len(body) <= 260 or _MARKET.search(body) or _SOURCE.search(body)
            or _DEPENDENT.search(body) or _SCOPE_OR_WATCH.search(body) or _OPEN_TAIL.search(body.rstrip(_TERMINAL))
            or _BROKEN_START.search(body) or _DOWNSTREAM_PRODUCT.search(body)
            or set(detect_page_products({"text": body})) - {target}):
        return None
    if re.search(rf"(?:{_owner_pattern(target)})(?:上行|下行)?压力", body, re.I):
        return None
    original_condition = _text(row.get("condition_text"))
    condition = _CONDITION_CLAUSE.match(body)
    if _CONDITION.search(body) and (not condition or _CONDITION.search(body[condition.end():])):
        return None
    if original_condition and (not condition or condition.group() != original_condition):
        return None
    # The condition does not prove the outcome it conditions.
    outcome = body[condition.end() + 1:] if condition else body
    readings = _metric_readings(outcome, topic)
    if not readings:
        return None
    first = _CLAUSE.search(outcome)
    explicit = bool(first and _owner(target).search(first.group()))
    if not explicit and _owner(target).search(body):
        # A late mention may be a different sentence's owner or a comparison.
        return None
    if explicit and re.search(r"相比|比较|相较|对比|替代|相关性|联动", body):
        return None
    if any(_DEPENDENT.search(sentence) for sentence in _SENTENCE.split(body)[1:]):
        return None
    directions = {item["direction"] for item in readings}
    metric_direction = next(iter(directions)) if len(directions) == 1 else "unknown"
    if topic == "cost_profit" and len({item["carrier"] for item in readings}) != 1:
        metric_direction = "unknown"
    return {"readings": readings, "explicit_owner": explicit, "condition": condition.group() if condition else None,
            "direction": metric_direction}


def surface(row, products=None):
    del products
    topic = row.get("topic_slot")
    if (topic not in _METRICS or not eligible_state(row)
            or row.get("stance_type") != "fundamental_driver" or row.get("assertion_role") != "forecast_or_view"
            or row.get("attribution_kind") != "author" or row.get("strategy_action") not in {None, "none"}
            or row.get("price_level") not in {None, "unknown"}
            or any(row.get(k) for k in ("contract", "entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg",
                                       "horizon_start", "horizon_end"))):
        return "outside_physical_prose_scope", None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    evidence = row.get("evidence") or {}
    if target not in PRODUCT_CATALOG or evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "unproved_physical_prose_target_or_route", None
    quote = _text(row.get("quote"))
    if not 10 <= len(quote) <= 260:
        return "outside_physical_prose_quote_length", None
    window = _sentence(evidence.get("matched_text") or "", quote)
    if not window:
        return "unproved_closed_physical_prose", None
    literal, before, after = window
    reading = _reading(literal, topic, target, row)
    prior_sentence = _SENTENCE.split(before.rstrip(_TERMINAL))[-1]
    if not reading or _SOURCE.search(prior_sentence) or _DEPENDENT.search(after):
        return "unproved_physical_prose_semantics", None
    # Disjoint from the previously published, stricter rules.
    from . import native_metric_claims, native_physical_forecasts
    if native_metric_claims.surface(row)[1] or native_physical_forecasts.surface(row)[1]:
        return "covered_by_specific_physical_surface", None
    return "physical_prose_surface", {"target": target, "window": window, **reading}


def analyze(row, page, physical, products=None):
    status, candidate = surface(row, products)
    if not candidate:
        return status, None
    if physical.rotation or page["page_number"] != row["page_number"] or physical.number + 1 != row["page_number"]:
        return "unproved_physical_page", None
    literal, before, after = candidate["window"]
    archived = _proof(row, page, row["evidence"])
    source = _proof({**row, "quote": literal}, page)
    if not archived or not source or _text(archived["matched_text"]) != _text(row["evidence"]["matched_text"]):
        return "unproved_physical_prose_binding", None
    if not set(source["block_ids"]) <= set(archived["block_ids"]):
        return "physical_sentence_expands_outside_bound_blocks", None
    if not before and min(box[1] for box in source["bboxes"]) <= .16 and _continues_previous_page(physical):
        return "prior_folio_scope_unproved", None
    if page.get("inline_view_tables") and not page.get("tables"):
        return "possible_unlocated_inline_table", None
    for x0, y0, x1, y1 in source["bboxes"]:
        for table in page.get("tables", ()):
            bbox = table.get("bbox")
            if bbox and min(x1, bbox[2]) > max(x0, bbox[0]) and min(y1, bbox[3]) > max(y0, bbox[1]):
                return "physical_prose_overlaps_table", None
    target = candidate["target"]
    if candidate["explicit_owner"]:
        scope = {"product": target, "scope": "named_in_complete_physical_prose", "page_number": row["page_number"]}
    else:
        scope = product_scope({**row, "quote": literal, "evidence": source}, page, physical, products)
        if not scope:
            return "unproved_same_product_heading", None
    for block in _close_native_neighbors(page, source):
        adjacent = _text(block["text"])
        above = block["bbox"][3] <= min(box[1] for box in source["bboxes"])
        if above and not before and _SOURCE.search(adjacent):
            return "neighboring_attribution_unproved", None
        if not above and not after and _DEPENDENT.search(adjacent):
            return "neighboring_continuation_unproved", None
    glyphs = native_literal_lines(physical, source, literal)
    if not glyphs:
        return "unproved_physical_prose_glyphs", None
    watermark = None
    if not all(native_line_visibility(physical, glyphs)):
        watermark = watermarked_native_line_proof(physical, glyphs)
        if not watermark:
            return "unproved_physical_prose_visibility", None
    text = _text(literal)
    old_time = _text(row.get("horizon_text"))
    visible_time = old_time if old_time and old_time in text and _TIME.fullmatch(old_time) else None
    subject = row.get("subject")
    if not subject or _text(subject) not in text:
        subject = row["target_product"]
    fields = {
        "quote": literal, "statement": text, "subject": subject,
        "direction": "unknown", "price_direction": None, "price_implication": "unknown", "price_level": "unknown",
        "metric_direction": candidate["direction"], "condition_text": candidate["condition"],
        "horizon_text": row["horizon_text"] if visible_time else None,
        "horizon_bucket": _HORIZON.get(visible_time, "unspecified"),
        **retained_driver_fields(row, text),
    }
    return "native_physical_prose_pending_review", {
        "rule_version": VERSION, "fields": fields, "source_evidence": source, "archived_evidence": archived,
        "reading": {k: value for k, value in candidate.items() if k != "window"},
        "native_lines": glyphs, "watermark_proof": watermark, "product_scope": scope, "admission": False,
    }
