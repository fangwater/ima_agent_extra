"""Parse complete named physical drivers paired with their priced conclusion."""

import re

from .historical_view_fields import _author_forecast, _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "historical-driver-price-claims-v1"
_DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
_PERIODS = {
    "": "unspecified", "短期": "short_term", "短期内": "short_term", "中期": "medium_term",
    "长期": "long_term", "本周": "short_term", "下周": "short_term",
}
_SURFACES = {
    "supply": (
        ("supply", "供给端|供应端|供给|供应", "ample", "充足|充裕|宽松", "loose_or_build"),
        ("supply", "供给端|供应端|供给|供应", "tight", "趋紧|收紧", "tight_or_draw"),
        ("supply", "供给端|供应端|供给|供应", "tight_level", "偏紧|紧张", "tight_or_draw"),
        ("supply", "供给量|供应量|产量", "rising", "增加|上升|回升", "up"),
        ("supply", "供给量|供应量|产量", "falling", "减少|下降|回落", "down"),
    ),
    "demand": (
        ("demand", "需求|消费需求", "weak", "偏弱|疲软|疲弱", "down"),
        ("demand", "需求|消费需求", "improving", "改善|回暖", "up"),
        ("demand", "需求|消费需求", "declining", "回落|下滑|下降", "down"),
    ),
    "inventory": (
        ("inventory", "库存|港口库存|厂内库存", "building", "增加|累积|累库|积累", "loose_or_build"),
        ("inventory", "库存|港口库存|厂内库存", "drawing", "减少|去化|去库", "tight_or_draw"),
        ("inventory", "库存|港口库存|厂内库存", "low_level", "处于低位|位于低位|偏低|低位", "tight_or_draw"),
        ("inventory", "库存|港口库存|厂内库存", "high_level", "居高|处于高位|位于高位|偏高|高企", "loose_or_build"),
    ),
    "cost_profit": (
        ("cost", "成本", "rising", "上升|上涨|抬升|走高", "up"),
        ("cost", "成本", "falling", "下降|回落|走低", "down"),
        ("profit", "利润|盈利", "improving", "修复|改善", "up"),
        ("profit", "利润|盈利", "contracting", "收窄|压缩", "down"),
    ),
}
_MODAL = {"": "asserted", "预计": "forecast", "预计将": "forecast", "将": "forecast",
          "有望": "possible", "可能": "possible", "或": "possible", "或将": "possible"}
_PRICE = {
    "承压下行": ("pressure_fall", "down"), "承压走弱": ("pressure_fall", "down"),
    "下行": ("fall", "down"), "下跌": ("fall", "down"), "回落": ("fall", "down"),
    "上涨": ("rise", "up"), "上行": ("rise", "up"),
    "偏强": ("strong", "up"), "偏弱": ("weak", "down"),
    "承压": ("under_pressure", "down"), "承压运行": ("under_pressure", "down"),
    "受到支撑": ("supported", "up"), "获支撑": ("supported", "up"), "有支撑": ("supported", "up"),
    "获得支撑": ("supported", "up"), "形成支撑": ("supported", "up"),
    "提供支撑": ("supported", "up"),
}
_RISK = re.compile(
    r"若|如果|一旦|除非|否则|但|不过|然而|尽管|取决于|注意|关注|当[^，,。]{1,24}时|"
    r"未必|不再|并非|不一定|未能|可能性|有限|"
    r"据|援引|报道称|调查显示|表示|认为|[“”「」]|昨日|上周|昨夜|已于|此前"
)
_END = "。！？!?；;"
_PRICE_FIELDS = {"up": "bullish", "down": "bearish"}


def _alternatives(values):
    return "|".join(re.escape(v) for v in sorted(values, key=lambda v: (-len(v), v)))


def _exact_target(target):
    canonical = PRODUCT_SYNONYMS.get(target, target)
    if canonical not in PRODUCT_CATALOG:
        return ""
    names = {canonical, target, *(alias for alias, name in PRODUCT_SYNONYMS.items() if name == canonical)}
    return _alternatives({name for name in names if len(name) >= 2 or name == canonical})


def _physical(text, topic, owner):
    for metric, subjects, sense, predicates, direction in _SURFACES[topic]:
        result = re.fullmatch(
            rf"(?:叠加|由于|因为|受)?(?P<place>国内外|国内|海外|全球|华东|华北|华南|LME|SHFE)?"
            rf"(?P<owner>{owner})?(?P<subject>{subjects})(?P<modifier>持续|继续|边际|仍然|仍|延续)?"
            rf"(?:均)?(?:{predicates})",
            text,
        )
        if result:
            surface = result["subject"]
            subtype = (
                surface if surface in {"供应量", "供给量", "产量", "港口库存", "厂内库存", "消费需求"}
                else metric
            )
            if subtype in {"供应量", "供给量"}:
                subtype = "supply_volume"
            modifier = {"持续": "continuing", "继续": "continuing", "延续": "continuing",
                        "仍然": "continuing", "仍": "continuing"}.get(result["modifier"], result["modifier"])
            return (metric, subtype, sense, direction, result["place"], modifier), bool(result["owner"])
    return None


def _price(text, owner, period):
    words = _alternatives(_PRICE)
    modal = _alternatives(set(_MODAL) - {""})
    target = rf"(?P<owner>{owner})?"
    market = r"(?P<market>现货价格|期货价格|现货价|期货价|期价|价格|价|盘面)"
    period_re = rf"(?P<period>{re.escape(period)})?" if period else ""
    tail_re = rf"(?P<tail>{re.escape(period)})?" if period else ""
    direct = re.fullmatch(
        rf"(?:导致|使得|带动|推动|因此|令)?(?P<prefix>{modal})?{period_re}{target}{market}"
        rf"{tail_re}(?P<modal>{modal})?(?P<flow>继续|仍然|仍)?(?P<signal>{words})", text,
    )
    if direct:
        if direct["prefix"] and direct["modal"] or period and bool(direct["period"]) == bool(direct["tail"]):
            return None
        market_text = direct["market"]
        category = "spot" if market_text.startswith("现货") else (
            "futures" if market_text.startswith("期") or market_text == "盘面" else "unspecified"
        )
        sense, direction = _PRICE[direct["signal"]]
        return (category, sense, direction, _MODAL[direct["prefix"] or direct["modal"] or ""],
                bool(direct["flow"]), ""), bool(direct["owner"])
    if period:
        return None
    support = re.fullmatch(
        rf"(?:为|对){target}{market}(?:提供|形成|带来)(?P<strength>一定|较强|明显|较好)?支撑", text,
    )
    if not support:
        return None
    market_text = support["market"]
    category = "spot" if market_text.startswith("现货") else (
        "futures" if market_text.startswith("期") or market_text == "盘面" else "unspecified"
    )
    return (category, "supported", "up", "asserted", False, support["strength"] or ""), bool(support["owner"])


def _signature(text, topic, owner, period):
    header = re.match(rf"(?:{owner})[:：]", text)
    clauses = re.split(r"[，,]", text[header.end():] if header else text)
    if len(clauses) != 2 or _RISK.search(text):
        return None
    physical = _physical(clauses[0], topic, owner)
    priced = _price(clauses[1], owner, period)
    if not physical or not priced:
        return None
    return (physical[0], priced[0]), bool(header or physical[1] or priced[1])



def _inherited_context_is_clear(page, proof, preceding):
    if len(preceding.rstrip(_END)) >= 12:
        text = preceding.rstrip(_END)
    else:
        first = proof["bboxes"][0]
        units = page.get("ocr", {}).get("lines", []) if proof["source_kind"].startswith("ocr") else page.get("blocks", [])
        neighbors = []
        for unit in units:
            box = unit.get("bbox")
            if not box or not unit.get("text") or unit.get("is_axis_tick"):
                continue
            if (
                0 <= first[1] - box[3] <= 0.035 and abs(first[0] - box[0]) <= 0.03
                and min(first[2], box[2]) - max(first[0], box[0]) >= 0.6 * min(first[2] - first[0], box[2] - box[0])
            ):
                neighbors.append(unit)
        if len(neighbors) != 1:
            return False
        text = _text(neighbors[0]["text"]) + preceding.rstrip(_END)
    inherited = re.split(r"[。！？!?]", text)[-1]
    return bool(
        inherited and not _RISK.search(inherited)
        and not re.search(r"明年|下月|下季|本月|短期|中期|长期|\d{1,2}月|20\d{2}年", inherited)
    )


def _native_owned_heading(row, page, archived, quote, owner):
    """Use physical native heading coordinates with a nearby signed section."""
    if not re.match(rf"(?:{owner})[:：]", quote):
        return None
    blocks = [block for block in page.get("blocks", []) if block.get("bbox") and block.get("text")]
    matches = [block for block in blocks if quote in _text(block["text"])]
    if len(matches) != 1 or _text(matches[0]["text"]).rstrip("。") != quote:
        return None
    title = matches[0]
    box = title["bbox"]
    if not 0.14 <= box[0] < 0.5 < box[2] <= 0.9 or not 0.07 <= box[1] <= 0.27:
        return None
    if any(re.fullmatch(r"(?:目[录錄]|观点与策略)", _text(b["text"])) for b in blocks if b["bbox"][1] < box[1]):
        return None
    nearest = [
        block for block in blocks
        if 0 < block["bbox"][1] - box[3] <= 0.19
        and re.fullmatch(r"[【\[]?(?:基本面跟踪|基本面分析)[】\]]?", _text(block["text"]))
    ]
    if len(nearest) != 1:
        return None
    section = nearest[0]
    credentials = [
        block for block in blocks
        if box[3] < block["bbox"][1] < section["bbox"][1]
        and re.search(r"投资咨询从业资格号[:：][A-Z]\d{5,12}", _text(block["text"]))
    ]
    if len(credentials) != 1:
        return None
    credited_name = _text(row.get("attribution_name"))
    if credited_name and credited_name not in credentials[0]["text"].splitlines():
        return None
    for line in page.get("ocr", {}).get("lines", []):
        other = line.get("bbox")
        if quote not in _text(line.get("text")):
            continue
        if not other or not (
            min(box[2], other[2]) > max(box[0], other[0]) and min(box[3], other[3]) > max(box[1], other[1])
        ):
            return None
    proof = bind_quote_to_page(row["quote"], page)
    if not proof or proof["source_kind"] != "native_block" or proof["block_ids"] != [title["id"]]:
        return None
    if archived and any(archived.get(key) != proof[key] for key in ("page_number", "block_ids", "bboxes")):
        return None
    return proof, {"byline_block": credentials[0]["id"], "body_header_block": section["id"]}

def decision(row, evidence, page, pages):
    if (
        row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [_DIAGNOSTIC]
        or row.get("topic_slot") not in _SURFACES or not _author_forecast(row)
        or row.get("page_number") != page.get("page_number")
        or (pages is not None and pages.get(page["page_number"]) != page)
    ):
        return None
    period = _text(row.get("horizon_text"))
    if row.get("horizon_bucket") != _PERIODS.get(period):
        return None
    owner = _exact_target(row.get("target_product") or "")
    if not owner:
        return None
    quote = _text(row.get("quote")).rstrip("。")
    statement = _text(row.get("statement")).rstrip("。")
    supported = _signature(quote, row["topic_slot"], owner, period)
    asserted = _signature(statement, row["topic_slot"], owner, period)
    if not supported or not supported[1] or not asserted or supported[0] != asserted[0]:
        return None
    physical, priced = supported[0]
    direction = priced[2]
    implication = _PRICE_FIELDS[direction]
    if (
        row.get("price_direction") != direction or row.get("price_implication") not in {implication, "unknown"}
        or row.get("direction") not in {direction, physical[3], "unknown"}
        or row.get("metric_direction") not in {physical[3], "unknown"}
        or row.get("kind") == "forecast" and priced[3] == "asserted" and not period
    ):
        return None
    heading = _native_owned_heading(row, page, evidence, quote, owner)
    if heading:
        proof, scope = heading
    else:
        proof, scope = _proof(row, page, evidence), {}
    if not proof:
        return None
    source = _text(proof.get("matched_text"))
    if source.count(quote) != 1:
        return None
    before, _, after = source.partition(quote)
    if before and before[-1] not in _END or after and after[0] not in _END:
        return None
    if re.match(r"[。！？!?；;]*(?:但|不过|然而|相反|前提|除非|仅限)", after):
        return None
    if quote.startswith("叠加") and not _inherited_context_is_clear(page, proof, before):
        return None
    fields = {
        "statement": (row.get("quote") or "").strip().replace("\n", "").rstrip("。") + "。",
        "metric_direction": physical[3], "price_direction": None, "price_implication": implication,
    }
    if priced[1] in {"under_pressure", "supported"} and row.get("direction") == direction:
        fields["direction"] = physical[3] if physical[3] in {"up", "down"} else "unknown"
    return {
        "fields": {key: value for key, value in fields.items() if row.get(key) != value},
        "rule": "paired_physical_driver_and_explicit_target_price", "rule_version": VERSION,
        "evidence": proof,
        "source_proof": {"physical": list(physical), "priced": list(priced), "period": period, **scope},
    }
