"""Prove a quoted observation about one physical metric and product."""

import re
from functools import lru_cache

from .historical_price_field_correction import _MARKET, _NATIVE, _SCOPE_BLOCKED, _bound_prose
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN

VERSION = "source-bound-physical-observation-v1"
_POLICY_RISK = re.compile(
    r"预计|预期|展望|后市|后续|未来|后期|短期|中长期|中期|长期|下[周月]|有望|"
    r"可能|或|将|有待|看待|关注|风险|不确定|取决于|若|如果|除非|"
    r"建议|交易|操作|配置|头寸|增仓|减仓|多头|空头|期现|[易难][涨跌]|涨|跌|"
    r"据|报道|表示|认为|显示|透露|来源|传闻|[“”「」]"
)
_METRICS = {
    "inventory": {
        "inventory": r"库存(?:量)?|社会库存|总库存|样本库存",
        "warehouse_receipts": r"仓单(?:量)?|注册仓单",
        "plant_inventory": r"企业库存|厂库|工厂库存",
        "port_inventory": r"港口库存|港库",
    },
    "supply": {
        "production": r"产量|日均产量|周度?产量|月度?产量",
        "supply": r"供给(?:量)?|供应(?:量)?",
        "run_rate": r"开工率|开工负荷|装置负荷|装置开工率",
        "shipments": r"发运(?:量)?",
        "arrivals": r"到港(?:量)?",
        "imports": r"进口(?:量)?",
        "balance": r"供需(?:格局|结构|面)?|供给(?:格局|面)|供应(?:格局|面)",
    },
    "demand": {
        "demand": r"需求(?:量)?",
        "apparent_demand": r"表观需求|表需",
        "consumption": r"消费(?:量)?",
        "orders": r"订单(?:量)?",
        "purchases": r"采购(?:量)?",
    },
}
_MOVEMENTS = {
    "up": r"增加|增多|上升|增长|回升|提升|提高|攀升|扩大|抬升|积累|累积|累库|累增|放量|增量",
    "down": r"减少|下降|下滑|回落|收缩|降低|缩减|去库存|去化|去库|降库|缩量|减量",
}
_BALANCE = {
    "loose_or_build": r"偏宽松|宽松|宽裕|过剩|由紧转松|趋松|转松|供过于求|供大于求",
    "tight_or_draw": r"偏紧|紧张|由松转紧|趋紧|转紧|紧平衡|供不应求",
}
_INVENTORY_ONLY = {"积累", "累积", "累库", "累增", "去库存", "去化", "去库", "降库"}
_TIME = r"当前|目前|昨日|昨天|昨[日夜]|本周|上周|本月|上月|近日|近期|当周|周内|截至\d{1,2}月\d{1,2}日"
_REGION = r"国内|海外|全国|全球|华东|华南|华北|北方|南方|下游|上游|主要|样本|终端"
_FLOW = r"已经|开始|继续|进一步|持续|延续|逐步|正在|仍在|仍|有所|略有|再度|整体"
_SCALE = r"小幅|明显|显著|大幅|快速|缓慢|略微|略"
_COMPARISON = r"较上周|较前周|较上月|较前月|较去年同期|同比|环比"
_AMOUNT = r"\d+(?:\.\d+)?(?:个百分点|万(?:吨|桶|手|头|羽)|吨|千克|手|桶|[%％])"
_HEAD = re.compile(r"^(?:核心观点|基本面分析|基本面跟踪|供需跟踪|供需分析)[-—:：](.+)$")
_REPORT = re.compile(r"^(.+?)(?:期货|市场|产业)?(?:日报|周报|月报|早报|晨报|跟踪报告|研究报告)$")
_SECTION = re.compile(r"^(?:【)?(?:供应|供给|供需|需求|库存|产量|开工)(?:端|方面|来看)?(?:】|[:：])")


@lru_cache(maxsize=512)
def _pattern(topic, target):
    metrics = "|".join(rf"(?P<{name}>{terms})" for name, terms in _METRICS[topic].items())
    carrier = rf"(?:{metrics})"
    if topic == "inventory":
        carrier += rf"|(?=(?:{_FLOW}|{_SCALE}){{0,3}}(?:累库|去库|降库))"
    moves = {**_MOVEMENTS, **(_BALANCE if topic == "supply" else {})}
    direction = "|".join(rf"(?P<{name}>{terms})" for name, terms in moves.items())
    return re.compile(
        rf"(?P<time>{_TIME})?(?:[，,])?(?P<region>{_REGION})?"
        rf"(?P<owner>{_owner_pattern(target)})?(?:的|[:：])?(?P<region_after>{_REGION})?"
        rf"(?:{carrier})(?P<time_after>{_TIME})?(?P<comparison>{_COMPARISON})?"
        rf"(?P<flow>(?:{_FLOW}|维持|保持|偏向){{0,2}})(?P<scale>{_SCALE})?(?:{direction})"
        rf"(?P<change>{_AMOUNT})?(?:至(?P<level>{_AMOUNT}))?(?P<end>格局延续|格局不变|状态不变|不改|未改|格局|状态)?",
        re.I,
    )


def _claim(text, topic, target):
    core = text.rstrip("。")
    match = _pattern(topic, target).fullmatch(core)
    if not match or core.startswith(("，", ",", ":", "：", "的")):
        return None
    if (match["time"] and match["time_after"]) or (match["region"] and match["region_after"]):
        return None
    moves = {**_MOVEMENTS, **(_BALANCE if topic == "supply" else {})}
    direction = next(key for key in moves if match[key])
    verb = match[direction]
    if topic != "inventory" and verb in _INVENTORY_ONLY:
        return None
    metric = next((key for key in _METRICS[topic] if match[key]), "inventory")
    if direction in _BALANCE:
        if metric not in {"supply", "balance"} or match["change"] or match["level"]:
            return None
    elif metric == "balance" or match["end"]:
        return None
    return {
        "metric": metric, "direction": direction, "literal_verb": verb,
        "owner": match["owner"], "time": match["time"] or match["time_after"],
        "region": match["region"] or match["region_after"], "comparison": match["comparison"],
        "flow": match["flow"], "scale": match["scale"], "change": match["change"], "level": match["level"],
        "end": match["end"],
    }


def _observations(text, target):
    text = _SECTION.sub("", text, count=1)
    parts = re.split(r"[，,、；;。]", text.rstrip("。；;"))
    if len(parts) > 3:
        return None
    result = {}
    for clause in parts:
        options = [(topic, proof) for topic in _METRICS
                   if (proof := _claim(clause, topic, target))]
        if len(options) != 1:
            return None
        topic, proof = options[0]
        if topic in result:
            return None
        result[topic] = proof
    return result


def surface(row):
    topic = row.get("topic_slot")
    if (topic not in _METRICS or row.get("review_status") != "needs_code_repair"
            or row.get("diagnostics") not in ([UNPROVEN], [PHYSICAL_ONLY])
            or row.get("stance_type") != "fundamental_driver" or row.get("assertion_role") not in {"forecast_or_view", "monitoring"}
            or row.get("attribution_kind") != "author" or row.get("strategy_action") not in {None, "none"}
            or row.get("price_level") not in {None, "unknown"}
            or any(row.get(k) for k in ("condition_text", "contract", "entry_zone", "target_zone", "stop_loss",
                                       "long_leg", "short_leg", "horizon_start", "horizon_end"))):
        return "outside_physical_observation_scope", None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "not_native_prose", None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return "unproved_product", None
    quote, statement, subject = (_text(row.get(k)) for k in ("quote", "statement", "subject"))
    for text in (quote, statement, subject):
        if _MARKET.search(text) or _SCOPE_BLOCKED.search(text) or _POLICY_RISK.search(text):
            return "non_observation_or_price_scope", None
        if set(detect_page_products({"text": text})) - {target}:
            return "multiple_product_scope", None
    if not 6 <= len(quote) <= 90 or not 6 <= len(statement) <= 90:
        return "outside_single_observation_length", None
    source, summary = _observations(quote, target), _observations(statement, target)
    if not source or not summary or topic not in source or source.keys() != summary.keys():
        return "unproved_single_physical_movement", None
    fields = ("metric", "direction", "time", "region", "comparison", "flow", "scale", "change", "level", "end")
    if any(source[name][k] != summary[name][k] for name in source for k in fields):
        return "physical_scope_added_or_changed_in_summary", None
    direction = source[topic]["direction"]
    alias = {"up": "loose_or_build", "down": "tight_or_draw"}
    if row.get("metric_direction") not in {None, "unknown", direction, alias.get(direction)}:
        return "archived_metric_direction_conflicts", None
    horizon = _text(row.get("horizon_text"))
    if horizon and horizon != source[topic]["time"]:
        return "archived_time_scope_conflicts", None
    return "single_observation", {"source": source, "summary": summary, "target": target, "topic": topic}


def _title_anchors(page, physical, target, *, above=1):
    result = []
    width, height = physical.rect.width, physical.rect.height
    source = _text(physical.get_text())
    for block in page.get("blocks", ()):
        box = block.get("bbox")
        if not box or not 0 <= box[1] < .28 or box[3] > above:
            continue
        x0, y0, x1, y1 = box
        for raw in (block.get("text") or "").splitlines():
            text = _text(raw)
            match = _HEAD.fullmatch(text) or _REPORT.fullmatch(text)
            token = match[1] if match else text
            if not re.fullmatch(_owner_pattern(target), token, re.I):
                continue
            if source.count(text) != 1:
                continue
            crop = _text(physical.get_textbox((x0*width-.35,y0*height-.35,x1*width+.35,y1*height+.35)))
            if crop.count(text) == 1:
                result.append({"page_number":page["page_number"],"block_id":block["id"],"quote":raw,"bbox":box})
    return result


def analyze(row, page, physical, products, *, cover_page, cover):
    status, semantics = surface(row)
    if not semantics:
        return status, None
    target = semantics["target"]
    if (page["page_number"] != row["page_number"]
            or physical.number + 1 != row["page_number"] or cover.number != 0 or cover.rotation):
        return "report_or_page_scope_unproved", None
    status, binding = _bound_prose(row, page, [target], physical, check_neighbors=True)
    if binding is None:
        return status, None
    if _POLICY_RISK.search(binding["checked_context"]) or any(
        _POLICY_RISK.search(block["text"]) for block in binding["neighbor_blocks"]
    ):
        return "nearby_forecast_attribution_or_strategy", None
    if set(detect_page_products({"text": physical.get_text()})) - {target}:
        return "multiple_product_page", None
    top = min(box[1] for box in binding["original"]["bboxes"])
    headings = _title_anchors(page, physical, target, above=top)
    report_scope = {PRODUCT_SYNONYMS.get(p, p) for p in products or ()}
    if not headings and page["page_number"] != 1 and report_scope == {target}:
        headings = _title_anchors(cover_page, cover, target)
    if not headings:
        return "original_product_title_missing", None
    return "physical_observation_pending_review", {**semantics, "binding":binding, "title_anchors":headings,
                                                    "rule_version":VERSION, "admission":False}
