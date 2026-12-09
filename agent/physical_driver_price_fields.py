"""Separate a source-proved physical movement from a stated price effect."""

import re
from functools import lru_cache

import pymupdf

from .historical_price_field_correction import _MARKET, _NATIVE, _SCOPE_BLOCKED, _bound_prose, _metrics
from .historical_view_fields import _author_forecast, _proof, _text
from .historical_single_fundamental_view import _owner_pattern
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN

VERSION = "physical-driver-price-fields-v1"
TOPICS = frozenset({"inventory", "supply", "demand", "cost_profit"})
_IMPLICATION = {"up": "bullish", "down": "bearish"}
_SCOPE_RISK = re.compile(r"多头|空头|多方|空方|认为|称|据|研报显示|不及预期|未必|并非|并未|未见|取决于")
_TRANSITION = re.compile(r"^(?:但|不过|然而|相反|尽管|虽然|反之|同时|叠加|并且|以及|且)")
_MOTION = {
    "inventory": {"up": {"up", "loose_or_build"}, "down": {"down", "tight_or_draw"}},
    "supply": {"up": {"up", "loose_or_build"}, "down": {"down", "tight_or_draw"},
               "ample": {"loose_or_build"}, "tight": {"tight_or_draw"}},
    "demand": {"up": {"up", "tight_or_draw"}, "down": {"down", "loose_or_build"},
               "strong": {"up", "tight_or_draw"}, "weak": {"down", "loose_or_build"}},
    "cost_profit": {"up": {"up"}, "down": {"down"}},
}
_END = "。！？!?；;"
_BALANCE = r"供需(?:格局|面|结构)?|基本面|供应压力|供应(?:量|端)?|供给(?:量|端)?"
_FRAME = (r"国内外|国内|全球|目前|当前|后期|短期|长期|中期|中长期|后续|明年|今年|全年|Q[1-4]|[一二三四1-4]季度|[0-9]{1,2}月(?:份)?|预计|预期|或将|或|可能")
_FLOW = r"预期|预计|延续|持续|环比|同比|维持|继续|整体|仍将|仍然|仍|已经|连续|逐步|逐渐|进一步|有所|相对|明显|大幅|小幅|或|可能|将|有|同步"
_STATES = {
    "supply": {"ample": "偏宽松|偏宽裕|偏宽|宽松|宽裕|过剩|转松|供过于求|供大于求", "tight": "偏紧|趋紧|紧张|紧平衡",
               "down": "下降|减少|回落|减弱|缓解|下滑", "up": "上升|增加|回升|扩大|增长|增大|恢复"},
    "demand": {"down": "下降|减少|回落|下滑|萎缩|走弱|转弱", "up": "上升|增加|回升|改善|增长|走强|复苏",
               "strong": "旺盛|强劲", "weak": "偏弱|疲软|疲弱|低迷"},
    "inventory": {"up": "上升|增加|回升|累库|累积|积累|攀升|增长",
                  "down": "下降|减少|回落|去库存|去库|去化|下滑"},
    "cost_profit": {"up": "上升|上行|回升|增加|改善|修复|抬升|走高",
                    "down": "下降|下行|回落|减少|收窄|压缩|下移|走低"},
}
_CARRIERS = {
    "supply": _BALANCE + r"|开工(?:率)?|排产(?:量)?|产能|产量|进口量|出口量|发运量|到港量",
    "demand": r"需求(?:量|端|预期)?|消费(?:量|需求)?|订单量|表观需求",
    "inventory": r"(?:港口|厂内|社会|商业|企业|厂库|总|下游|上游|原料|成品)?(?:库存(?:量)?|仓单(?:量)?)|社库|港库|厂库",
    "cost_profit": r"(?:生产|养殖)?成本(?:重心)?|加工费|利润|盈利",
}
_PHYSICAL_PREFIX = re.compile(r"库存|仓单|开工|产量|供给|供应|消费|需求|竣工|下游|排产")
_PHYSICAL_COMPARISON = re.compile(
    r"(?:地产|房地产)?竣工(?:量)?(?:同比|环比)(?:下跌|上涨)\d+(?:\.\d+)?[%％]"
    r"(?:[，,](?:跌幅|涨幅)(?:再次|有所)?(?:扩大|收窄))?"
)
_NEXT_CLAUSE = re.compile(r"^(?:但|不过|然而|虽然|相反|除非|前提|因此|因而|从而|由此|这将|据|则)")
_PHYSICAL_SECTION = re.compile(r"^(?:基本面上|基本面来看|整体看|总体看|总体来看|从基本面来看)[，,:：]")
_AMOUNT = r"\d+(?:\.\d+)?(?:万吨|吨|万桶|万手|万头|手|个百分点|[%％])"


def eligible(row):
    diagnostics = row.get("diagnostics")
    price = row.get("price_direction")
    return (
        row.get("review_status") == "needs_code_repair"
        and row.get("topic_slot") in TOPICS and _author_forecast(row)
        and (diagnostics == [UNPROVEN] and price in _IMPLICATION
             or diagnostics == [PHYSICAL_ONLY] and price in {None, "unknown"})
        and row.get("price_implication") in _IMPLICATION.values()
        and (row.get("evidence") or {}).get("source_kind") in _NATIVE
        and bool((row.get("evidence") or {}).get("bboxes"))
    )


@lru_cache(maxsize=256)
def _effect_patterns(product):
    # Use an explicit price object, distinct from demand, processing margins,
    # price spreads and standalone price outlooks.
    price = rf"(?:{_owner_pattern(product)})(?:价格|价)"
    cause = r"因此|从而|因而|由此|因此也|这将|使得|导致|带动|推动|令"
    effect = {
        "bullish": rf"(?:支撑|提振){price}|(?:对|为){price}(?:形成|提供|构成|带来)(?:一定)?(?:底部)?支撑",
        "bearish": rf"(?:压制|拖累){price}|对{price}(?:形成|构成|带来)(?:一定)?压力|(?:{cause}){price}(?:仍|继续)?承压",
    }
    return tuple((side, re.compile(rf"(?P<physical>.+?)[，,]?(?:{cause})?(?P<effect>{pattern})$", re.I))
                 for side, pattern in effect.items())


def _split(text, product):
    if not 6 <= len(text) <= 240 or _SCOPE_BLOCKED.search(text) or _SCOPE_RISK.search(text) or _TRANSITION.match(text):
        return None
    core = text.rstrip(_END)
    if not _MARKET.search(core):
        return core, None, None
    for side, expression in _effect_patterns(product):
        if match := expression.fullmatch(core):
            if re.search(r"[。！？!?；;]", match["physical"]):
                continue
            return match["physical"], side, match["effect"]
    return None


@lru_cache(maxsize=1024)
def _one_predicate(topic, product):
    states = "|".join(rf"(?P<{state}>{words})" for state, words in _STATES[topic].items())
    owner = _owner_pattern(product)
    frame = rf"(?:{_FRAME}){{0,5}}"
    flow = rf"(?:{_FLOW}){{0,5}}"
    carrier = _CARRIERS[topic]
    if topic == "inventory":
        carrier = rf"{carrier}|(?=(?:{_FLOW}|进入|阶段性){{0,8}}(?:去库|累库))"
    return re.compile(
        rf"{frame}(?P<owner>{owner})?[:：]?{frame}(?:的)?(?P<carrier>{carrier})"
        rf"{frame}{flow}(?:处于|维持在|边际|进入(?:阶段性)?)?(?:{states})(?P<amount>{_AMOUNT})?"
        rf"(?:阶段|周期|通道|状态|局面|格局|预期|趋势)?(?:持续|延续)?", re.I,
    )


def _parsed_motion(text, product, topic):
    match = _one_predicate(topic, product).fullmatch(text)
    if match:
        carrier = match["carrier"]
        state = next(key for key in _STATES[topic] if match[key])
        if carrier in {"供需", "供需格局", "供需面", "供需结构", "基本面"}:
            # A balance description is not a physical quantity increasing
            # or decreasing. Recognize only the explicitly stated state.
            if state not in {"ample", "tight"} or match[state] in {"偏弱", "转弱"}:
                return None
        if topic == "supply" and state in {"ample", "tight"} and not re.fullmatch(_BALANCE, carrier):
            return None
        return carrier or topic, state, match["amount"], bool(match["owner"])
    parsed = _metrics(text, product)
    if parsed and len(parsed[0]) == 1 and parsed[0][0][0] == topic:
        return topic, parsed[0][0][1], None, parsed[1]
    return None


def _physical_predicates(text, product, topic):
    text = _PHYSICAL_SECTION.sub("", text, count=1)
    if primary := _parsed_motion(text, product, topic):
        return [(topic, *primary[:3])], primary[3]
    parts = re.split(r"[，,、]", text)
    if not 2 <= len(parts) <= 3:
        return None
    metrics = []
    named = False
    for part in parts:
        options = [(key, parsed) for key in sorted(TOPICS)
                   if (parsed := _parsed_motion(part, product, key))]
        if len(options) != 1:
            return None
        key, parsed = options[0]
        metrics.append((key, *parsed[:3]))
        named |= parsed[3]
    # One metric per topic prevents netting opposite motions from
    # independently measured populations, such as warehouse and social stocks.
    keys = {key for key, *_ in metrics}
    if topic not in keys or len(keys) != len(metrics) or not named:
        return None
    return metrics, named


def surface(row):
    if not eligible(row):
        return "outside_pending_driver_scope", None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return "unproved_product", None
    quote, statement = (_text(row.get(key)) for key in ("quote", "statement"))
    if set(detect_page_products({"text": quote + "。" + statement + "。" + _text(row.get("subject"))})) - {target}:
        return "multiple_products", None
    q, s = _split(quote, target), _split(statement, target)
    if not q or not s:
        return "market_outlook_or_ambiguous_scope", None
    if q[1:] != s[1:]:
        return "different_price_effect", None
    physical, implication, effect = q
    topic = row["topic_slot"]
    parsed = _physical_predicates(physical, target, topic)
    summary = _physical_predicates(s[0], target, topic)
    if not parsed or not summary or parsed[0] != summary[0]:
        return "different_or_unproved_physical_predicates", None
    metrics, named = parsed
    _, carrier, motion, _ = next(entry for entry in metrics if entry[0] == topic)
    if row.get("metric_direction") not in _MOTION[topic].get(motion, ()):
        return "multiple_metrics_or_unproved_motion", None
    if implication and (
        row["diagnostics"] != [UNPROVEN] or implication != row["price_implication"]
        or _IMPLICATION.get(row.get("price_direction")) != implication
    ):
        return "price_effect_conflicts_with_original_fields", None
    return "eligible", {"quote": quote, "physical": physical, "product": target,
                        "carrier": carrier, "motion": motion, "quote_names_product": named,
                        "physical_predicates": [list(entry) for entry in metrics],
                        "explicit_effect": effect, "price_implication": implication}


def _named_physical_clause(semantic, left, tail, right, quote):
    # The quoted product owns its own terminal physical predicate. A
    # preceding physical clause may state its premise, including a printed
    # comparison of construction completions. A linked price conclusion,
    # quote fragment, source role or condition prevents this correction.
    if (not semantic["quote_names_product"] or tail or not quote.endswith(tuple(_END))
            or not left.endswith(("，", ","))):
        return None
    following = right[0] if right else ""
    prefix = _PHYSICAL_COMPARISON.sub("竣工变动", left)
    if (not _PHYSICAL_PREFIX.search(prefix) or _MARKET.search(prefix)
            or _SCOPE_BLOCKED.search(prefix) or _SCOPE_RISK.search(prefix)
            or _NEXT_CLAUSE.match(following) or _MARKET.search(following)):
        return None
    other = set(detect_page_products({"text": prefix})) - {semantic["product"]}
    return None if other else quote + following


def _explicit_named_price_line(row, page, physical, semantic):
    if not semantic["explicit_effect"] or physical.rotation:
        return None
    quote = semantic["quote"]
    owner = _owner_pattern(semantic["product"])
    if not re.match(rf"^(?:{owner})[:：]", quote, re.I):
        return None
    evidence = _proof(row, page, row["evidence"])
    if not evidence or evidence["source_kind"] != "native_block":
        return None
    lines = [line for block in physical.get_text("dict")["blocks"] if block["type"] == 0
             for line in block["lines"]]
    reads = [(_text("".join(span["text"] for span in line["spans"])), line["bbox"]) for line in lines]
    hit = [(text, box) for text, box in reads if text == quote]
    if len(hit) != 1:
        return None
    _, box = hit[0]
    width, height = physical.rect.width, physical.rect.height
    normalized = [box[0] / width, box[1] / height, box[2] / width, box[3] / height]
    left, top, right, bottom = evidence["bboxes"][0]
    if not (left - .001 <= normalized[0] < normalized[2] <= right + .001
            and top - .001 <= normalized[1] < normalized[3] <= bottom + .001):
        return None
    for text, other in reads:
        if (other != box and min(other[3], box[3]) - max(other[1], box[1]) >= (box[3] - box[1]) * .5
                and (_MARKET.search(text) or _SCOPE_RISK.search(text))):
            return None
    return {"original": evidence, "checked_context": quote, "neighbor_blocks": [],
            "physically_isolated_named_line": {"bbox": normalized, "text": quote}}


def _separate_neighbor_scope(semantic, text, block, bound):
    if (not semantic["quote_names_product"] or not semantic["quote"].endswith(tuple(_END))
            or not _text(bound["matched_text"]).endswith(semantic["quote"])):
        return None
    top, bottom = block["bbox"][1], block["bbox"][3]
    start = min(box[1] for box in bound["bboxes"])
    end = max(box[3] for box in bound["bboxes"])
    if bottom <= start - .006 and re.fullmatch(r"\d+[、.．](?:投资建议|研究结论|基本面分析)", text):
        return "standalone_numbered_heading"
    if top >= end + .006 and re.match(r"^(?:估值角度|估值方面|其他品种)[，,:：]", text):
        products = set(detect_page_products({"text": text}))
        if products and semantic["product"] not in products and not re.search(
            rf"(?:{_owner_pattern(semantic['product'])})|本品种|该品种|其价格|上述|前述|因此|所以|从而", text, re.I,
        ):
            return "separate_pricing_paragraph_naming_other_products"
    return None


def analyze(row, page, physical, report_products=()):
    status, semantic = surface(row)
    if semantic is None:
        return status, None
    if page["page_number"] != row["page_number"] or physical.number + 1 != row["page_number"]:
        return "page_identity_differs", None
    status, binding = _bound_prose(
        row, page, report_products, physical, supported_quote=semantic["physical"], check_neighbors=True,
        scoped_clause=lambda *scope: _named_physical_clause(semantic, *scope),
        neighbor_scope=lambda *scope: _separate_neighbor_scope(semantic, *scope),
    )
    if not binding and status == "table_or_rating_context":
        binding = _explicit_named_price_line(row, page, physical, semantic)
    if not binding:
        return status, None
    if _SCOPE_RISK.search(binding["checked_context"]) or any(
        _SCOPE_RISK.search(block["text"]) for block in binding["neighbor_blocks"]
    ):
        return "neighboring_attribution_or_condition", None
    if semantic["quote_names_product"] or semantic["explicit_effect"]:
        scope = "named_in_quote"
    elif semantic["product"] in detect_page_products({"text": binding["checked_context"]}):
        scope = "named_in_bound_context"
    else:
        physical_products = set(detect_page_products({"text": physical.get_text()}))
        if physical_products != {semantic["product"]}:
            return "same_page_product_unproved", None
        scope = "named_on_single_product_page"
    implication = semantic["price_implication"]
    fields = {"price_direction": None, "price_implication": implication or "unknown"}
    patch = {key: value for key, value in fields.items() if row.get(key) != value}
    return "price_effect_proved" if implication else "physical_motion_only", {
        "code": "bound_physical_driver_price_fields", "rule_version": VERSION,
        "from": {key: row.get(key) for key in patch}, "to": patch,
        "original_diagnostics": row["diagnostics"],
        "original_review_reason": row.get("review_reason"),
        "source_proof": {**semantic, **binding, "product_scope": scope}, "admission": False,
    }


def correct(row, proof):
    has_effect = bool(proof["source_proof"]["explicit_effect"])
    revised = {
        **row, **proof["to"], "diagnostics": [] if has_effect else [PHYSICAL_ONLY],
        "review_status": "review_required" if has_effect else "needs_code_repair",
        "review_reason": ("physical_driver_price_effect_awaiting_independent_review" if has_effect
                          else "physical_motion_price_fields_corrected_awaiting_semantic_review"),
        "code_repairs": [*(row.get("code_repairs") or ()), proof],
    }
    revised["template_statement"] = build_template_statement(revised)
    return revised


def reconcile_initial_views(rows, pages, pdf, digest, report_products):
    candidates = [(i, row) for i, row in enumerate(rows) if row["page_number"] in pages and surface(row)[1]]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Physical driver price-field source PDF checksum differs")
    result = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for index, row in candidates:
            number = row["page_number"]
            if 1 <= number <= len(source):
                _, proof = analyze(row, pages[number], source[number - 1], report_products)
                if proof:
                    result[index] = correct(row, proof)
    return result
