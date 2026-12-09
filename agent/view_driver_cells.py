"""Read complete, explicitly rated driver statements and bind them to their product."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re

from .cached_view_evidence import _explicit_ocr_lines, _signature
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import compact_text

_STYLE = str.maketrans("，；：", ",;:")
_POSITION = re.compile(r"(多空|空头|多头)(?:主力)?(?:持仓)?(?:出现|存在)?(增仓|减仓|分歧)[,;、]"
                       r"(?:市场|行情|持仓信号|信号|判断|预计|观点|价格)*(偏?利多|偏?利空|偏多|偏空|震荡|中性)")
_RATINGS = {"利多": "bullish", "偏利多": "bullish", "偏多": "bullish", "利空": "bearish",
            "偏利空": "bearish", "偏空": "bearish", "震荡": "range", "中性": "neutral"}
_EFFECT = re.compile(
    r"(?:也|并|从而|进而)?(?:将|仍将|或将|可能|预计|有望)?(?:持续|继续|仍|一定程度上)?"
    r"(?:(?:对)?(?P<asset1>近月合约|远月合约|期价|价格|盘面)(?:预计|将|仍)?"
    r"(?:形成|构成|带来|产生|提供|有)?(?:一定|一定的|较强|较大)?(?P<result>支撑|压力|压制|承压)|"
    r"(?P<verb>支撑|提振|压制|拖累)(?P<asset2>近月合约|远月合约|价格|期价|盘面))"
)
_METRIC = re.compile(
    r"(?P<lead>(?:(?:近期|短期|中期|长期|中长期|远期|后期|后续|未来|本周|下周|本月|下月|"
    r"[一二三四]季度|国内|海外|全球|预计|预期|或将|有望|预计将|仍将)[内来看]*[,：:]?){0,4})"
    r"(?P<metric>港口库存|社会库存|厂内库存|库存|仓单|供需|供应端?|供给端?|需求端?|消费|产量|产能|基差|加工费)"
    r"(?P<modifier>(?:方面|格局|状态|水平|规模|端|短期|中期|长期|后续|预计|或将|有望|将|仍|依然|"
    r"继续|持续|维持|保持|延续|进一步|小幅|大幅|逐步|明显|偏|整体|同比|环比){0,8})"
    r"(?P<predicate>过剩|宽松|趋紧|偏紧|紧张|增加|减少|回升|回落|增长|下降|走强|走弱|疲软|疲弱|"
    r"改善|回暖|累库|去库|去化|收窄|走阔|扩大)"
    r"(?P<tail>(?:格局|状态|态势|趋势|预期|延续|预计|将|继续|维持|不改|不变){0,5})"
)
_ASSESSMENT = re.compile(r"预计|预期|或将|将|有望|后期|后续|未来|下周|下月|中长期|远期|格局不改|格局不变")
_QUALIFIERS = re.compile(r"近月|远月|近期|短期|中长期|中期|长期|远期|本周|下周|本月|下月|[一二三四]季度|"
                         r"国内|海外|全球|同比|环比|小幅|大幅|逐步|明显|进一步|持续|继续|延续|可能|有望|或将|预计|预期")
_METRICS = {
    "供需": "supply", "供应": "supply", "供给": "supply", "产能": "supply", "产量": "supply",
    "需求": "demand", "消费": "demand", "库存": "inventory", "港口库存": "inventory",
    "社会库存": "inventory", "厂内库存": "inventory", "仓单": "inventory",
    "基差": "basis_spread", "加工费": "cost_profit",
}
_UP = {"增加", "回升", "增长", "走强", "改善", "回暖", "走阔", "扩大"}
_DOWN = {"减少", "回落", "下降", "走弱", "疲软", "疲弱", "收窄"}


@dataclass(frozen=True)
class Reading:
    topic: str
    subject: str
    change: str
    directions: tuple[str, ...]
    implication: str
    price_subject: str
    qualifiers: tuple[str, ...]


def _text(value):
    return compact_text(value or "").translate(_STYLE).strip().rstrip("。;.")


# Only identical instruments may share a row label. The search catalog also
# has upstream products, foreign benchmarks and spot grades as aliases.
_ROW_ALIASES = {
    "铜": ("沪铜",), "铝": ("沪铝",), "镍": ("沪镍",), "锡": ("沪锡",),
    "铅": ("沪铅",), "锌": ("沪锌",), "黄金": ("沪金",), "白银": ("沪银",),
    "热轧卷板": ("热卷",), "螺纹钢": ("螺纹",), "锰硅": ("硅锰",),
    "铁矿石": ("铁矿",), "天然橡胶": ("天胶", "沪胶"), "棕榈油": ("棕油",),
    "菜油": ("菜籽油",), "菜粕": ("菜籽粕",), "低硫燃料油": ("低硫燃油",),
    "聚氯乙烯": ("PVC",), "乙二醇": ("MEG",), "液化石油气": ("LPG",),
    "PTA": ("精对苯二甲酸",),
}
_ROW_TARGETS = {alias.casefold(): name for name in PRODUCT_CATALOG
                for alias in (name, *_ROW_ALIASES.get(name, ()))}


@lru_cache(maxsize=512)
def _names(target):
    names = (target, *_ROW_ALIASES.get(target, ()))
    return tuple(sorted({v for n in names for v in (n, n.lower())}, key=lambda k: (-len(k), k)))


def _strip_name(text, names):
    for name in names:
        if text.startswith(name):
            return text[len(name):].lstrip(":"), name
    return text, ""


_PAIRED_CHANGE = re.compile(r"主力(多|空)(?:头)?(增|减)(?:仓)?[、,]?(多|空)(?:头)?(增|减)(?:仓)?")
_PAIRED_POSITION = re.compile(
    _PAIRED_CHANGE.pattern + r"[,;、]"
    r"(?:持仓信号|信号|判断|观点)?(偏?利多|偏?利空|偏多|偏空|震荡|中性)"
)


def _position_read(body, combined):
    position = _POSITION.fullmatch(body.replace("主力多头", "多头主力").replace("主力空头", "空头主力"))
    if position and "主力" in body:
        side, change, rating = position.groups()
        direction = {"增仓": "up", "减仓": "down", "分歧": "unknown"}[change]
        return Reading("other", side, change, (direction,), _RATINGS[rating], "", ())

    pair = _PAIRED_POSITION.fullmatch(body) if combined else None
    if pair:
        side1, change1, side2, change2, rating = pair.groups()
        if side1 != side2 and change1 != change2:
            changes = {side1: change1, side2: change2}
            return Reading("other", "多头/空头", changes["多"] + "/" + changes["空"],
                           ("unknown",), _RATINGS[rating], "", ())
    return None


def _read(body, names, *, combined=False):
    position = _position_read(body, combined)
    if position:
        return position
    clauses = re.split("[,;、]", body)
    if len(clauses) > 2:
        return None
    metric = _METRIC.fullmatch(clauses[0])
    if not metric:
        return None
    noun = metric["metric"].removesuffix("端").replace("供给", "供应")
    topic = _METRICS[noun]
    pred = metric["predicate"]
    if noun in {"供需", "供应"} and pred in {"过剩", "宽松", "趋紧", "偏紧", "紧张"}:
        directions = ("loose_or_build",) if pred in {"过剩", "宽松"} else ("tight_or_draw",)
    elif pred in {"去库", "去化", "累库"} and topic == "inventory":
        directions = ("loose_or_build",) if pred == "累库" else ("tight_or_draw",)
    elif pred in _UP | _DOWN:
        up = pred in _UP
        directions = ("up",) if up else ("down",)
        if topic in {"inventory", "supply"}:
            directions += ("loose_or_build" if up else "tight_or_draw",)
    else:
        return None

    implication, asset = "unknown", ""
    if len(clauses) == 2:
        # Drop only an explicitly named instance of this same product before a price noun.
        effect = clauses[1]
        for name in names:
            effect = re.sub(re.escape(name) + r"(?=价格|期价)", "", effect)
        m = _EFFECT.fullmatch(effect)
        if not m:
            return None
        result = m["result"] or m["verb"]
        implication = "bullish" if result in {"支撑", "提振"} else "bearish"
        asset = m["asset1"] or m["asset2"]
    elif not _ASSESSMENT.search(body):
        return None
    qualifiers = tuple("预期" if q in {"预计", "预期"} else q for q in _QUALIFIERS.findall(body))
    return Reading(topic, noun, pred, directions, implication, asset, qualifiers)


def _row_label(cell, units):
    """Find the immediately preceding cell on this row, within the same ROI."""
    x, y, _, bottom = cell["bbox"]
    height = bottom - y
    candidates = []
    for u in units:
        a, top, right, end = u["bbox"]
        h = end - top
        if ((u.get("roi_id"), u.get("roi_kind")) != (cell.get("roi_id"), cell.get("roi_kind"))
                or not 0 <= x - right <= min(.22, 6 * height)
                or min(end, bottom) - max(top, y) < .25 * min(h, height)
                or abs((top + end) - (y + bottom)) > 1.6 * min(h, height)):
            continue
        candidates.append(u)
    if not candidates:
        return None
    candidates.sort(key=lambda u: u["bbox"][2], reverse=True)
    # A "主力合约" subtitle can sit beneath the name. It supplies no product identity.
    names = [u for u in candidates if _text(u["text"]) != "主力合约"]
    if not names or any(abs(names[0]["bbox"][2] - u["bbox"][2]) <= .015 for u in names[1:]):
        return None
    return names[0]


def _locate(quote, body, names, page, *, position=False, heading_markers="", combined=False):
    matches = []
    row_names = (*names, *(n + "主力合约" for n in names)) if position and combined else names
    try:
        ocr = _explicit_ocr_lines(page)
    except (ValueError, TypeError, KeyError):
        return None
    channels = [(page.get("blocks", []), "id", "native_block"), (ocr, "ocr_id", "ocr_line")]
    # Separate OCR cells can follow a hypothetical or attributed table heading.
    if any(re.search(r"情景假设|假设情景|情景分析|情景模拟|历史回顾|交易员观点|受访者观点|"
                     r"(?:据|援引).{0,16}(?:表示|称|认为)|(?:贸易商|交易员)(?:表示|认为)", text)
           for text in (page.get("text") or "", *(u.get("text") or "" for units, _, _ in channels for u in units))):
        return None
    for units, id_key, kind in channels:
        units = [u for u in units if u.get("text") and not u.get("is_axis_tick")]
        if _signature(units, id_key, page["page_number"]) is None:
            return None
        for u in units:
            source = _text(u["text"])
            if not position and quote not in source:
                continue
            # Keep physical line boundaries when a product heading shares a text block.
            lines = [line for raw in u["text"].splitlines() if (line := _text(raw))]
            if heading_markers:
                lines = [line.lstrip(heading_markers) for line in lines]
            if any(re.search(r"假设|假如|如果|一旦|情景|除非|若|并非|否认|此前|昨日|"
                             r"(?:据|援引).{0,18}(?:称|表示|认为|预计)|(?:贸易商|交易员)(?:称|表示)", t)
                   for t in lines):
                continue
            for i, line in enumerate(lines):
                content, prefix = _strip_name(line, names)
                if position:
                    is_rating = _position_read(content, True) if combined else (_POSITION.fullmatch(content) and "主力" in content)
                    if not is_rating:
                        continue
                elif content != body:
                    continue
                label = u if prefix else None
                if not label and i and lines[i - 1].rstrip(":") in row_names:
                    label = u
                if not label and len(lines) == 1:
                    label = _row_label(u, units)
                    if label and _text(label["text"]).rstrip(":") not in row_names:
                        label = None
                if label:
                    # If the quoted name is printed on the previous line it must be
                    # that line, not a neighbouring product elsewhere in this block.
                    if not position and quote != body and not prefix and (not i or lines[i - 1].rstrip(":") not in row_names):
                        continue
                    matches.append({"source_kind": kind, "page_number": page["page_number"],
                                    "block_ids": [u[id_key]], "bboxes": [u["bbox"]], "matched_text": u["text"],
                                    "product_binding": {"block_id": label[id_key], "bbox": label["bbox"], "assessment_text": content,
                                                        "label": prefix or (lines[i - 1].rstrip(":") if label is u else _text(label["text"]).rstrip(":"))}})
    return matches[0] if len(matches) == 1 else None


def bind_position_input_rows(task, page):
    """Carry the source row label alongside each rating into the extraction request."""
    blocks = task.get("blocks") or []
    ocr = task.get("ocr_lines") or []
    lines = {_text(line) for unit in (*blocks, *ocr) for line in unit["text"].splitlines()}
    if "观点" not in lines or not lines.intersection({"主力动向", "主力持仓动向", "主力持仓分析"}):
        return task
    # Prompt annotations must come from the same geometry used for validation.
    # Keep the original quote, source IDs and partially understood rows intact.
    labels = {line.rstrip(":").removesuffix("主力合约").casefold() for line in lines}
    products = {_ROW_TARGETS[label] for label in labels if label in _ROW_TARGETS}
    fields = {"native_block": {}, "ocr_line": {}}
    for product in sorted(products):
        proof = _locate("", "", _names(product), page, position=True, combined=True)
        if proof and _position_read(_text(proof["matched_text"]), True):
            fields[proof["source_kind"]][proof["block_ids"][0]] = proof["product_binding"]["label"]
    result = dict(task)
    for key, units, id_key, kind in (("blocks", blocks, "id", "native_block"),
                                      ("ocr_lines", ocr, "ocr_id", "ocr_line")):
        labels = fields[kind]
        if labels:
            result[key] = [{**u, "row_product": labels[u[id_key]]} if u.get(id_key) in labels else u
                           for u in units]
    return result


_UNRATED_POSITION = re.compile(r"(?:主力(?:空头|多头|多空)|(?:空头|多头|多空)(?:主力)?)(?:持仓)?(?:增仓|减仓|分歧)")


def driver_cell(view, page, *, require_position_rating=False, combined=False):
    """Return source evidence and field edits, or a diagnostic for an ungrounded position row."""
    quote = _text(view.get("quote"))
    target = view.get("target_product") or ""
    canonical = _ROW_TARGETS.get(target.casefold())
    if not quote or len(quote) > 100:
        return None
    names = _names(canonical) if canonical else ()
    body, _ = _strip_name(quote, names)
    if (require_position_rating and (_UNRATED_POSITION.fullmatch(body) or (combined and _PAIRED_CHANGE.fullmatch(body)))
            and (view.get("topic_slot") == "price" or view.get("stance_type") == "price_outlook"
                 or view.get("price_implication") not in {None, "unknown"}
                 or view.get("price_direction") not in {None, "unknown"})):
        summary, _ = _strip_name(_text(view.get("statement")), names)
        # A trading guide can explicitly advise reducing a position without
        # predicting price. Both the instrument heading and action must bind.
        if (body in {"多头减仓", "空头减仓"} and summary == body and view.get("subject") in names
                and view.get("attribution_kind") == "author" and view.get("assertion_role") == "forecast_or_view"
                and view.get("stance_type") == "trading_strategy" and view.get("strategy_action") == "reduce"
                and not any(view.get(k) for k in ("contract", "condition_text", "long_leg", "short_leg",
                                                  "entry_zone", "stop_loss", "target_zone"))
                and re.search(r"交易指引|操作建议|策略建议|交易策略", page.get("text") or "")):
            proof = _locate(quote, body, names, page, heading_markers="◆●▪")
            if proof:
                values = {"price_direction": None, "price_implication": "unknown",
                          "direction": "unknown", "metric_direction": "unknown"}
                return proof, {k: v for k, v in values.items() if view.get(k) != v}, None
        return None, {}, "position_price_call_without_rating"
    reading = _read(body, names, combined=combined)
    if reading is None:
        return None
    position = reading.topic == "other"
    if not position and (view.get("topic_slot") != reading.topic or view.get("stance_type") != "fundamental_driver"):
        return None
    # A second, different rating for this same product is also ambiguous.
    proof = _locate(quote, body, names, page, position=position, combined=combined)
    if not proof:
        return (None, {}, "position_row_product_not_bound") if position else None
    if position and proof["product_binding"]["assessment_text"] != body:
        actual = _read(proof["product_binding"]["assessment_text"], names, combined=combined)
        if actual is not None and actual != reading:
            return proof, {}, "position_signal_conflicts_with_product_row"
        return None, {}, "position_row_product_not_bound"
    if position and quote != body and quote not in _text(proof["matched_text"]):
        return None, {}, "position_row_product_not_bound"
    summary, _ = _strip_name(_text(view.get("statement")), names)
    # The source and summary must independently specify the same side, change,
    # explicit effect, qualifiers, period and price instrument.
    if (_read(summary, names, combined=combined) != reading or view.get("attribution_kind") != "author"
            or view.get("assertion_role") not in ({"forecast_or_view", "monitoring", "risk_factor"} if position else {"forecast_or_view", "monitoring"})
            or view.get("condition_text") or view.get("contract") or view.get("strategy_action") not in {None, "none"}
            or any(view.get(k) for k in ("long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone"))):
        return proof, {}, "driver_cell_summary_or_role_unconfirmed"
    changes = {}
    if position:
        for field, value in (("topic_slot", "other"), ("stance_type", "fundamental_driver")):
            if view.get(field) != value:
                changes[field] = value
    if view.get("price_direction") not in {None, "unknown"}:
        changes["price_direction"] = None
    if view.get("price_implication") != reading.implication:
        changes["price_implication"] = reading.implication
    if position and reading.subject == "多头/空头" and view.get("direction") != "unknown":
        changes["direction"] = "unknown"
    if view.get("metric_direction") not in reading.directions:
        changes["metric_direction"] = reading.directions[0]
    return proof, changes, None

def unsupported_position_evidence(page_number, conflicting_row=None):
    # The original supporting quote belongs to no proven row of this product.
    evidence = {"source_kind": "unbound_product_row", "page_number": page_number,
                "matched_text": "", "block_ids": [], "bboxes": []}
    if conflicting_row:
        evidence.update(source_kind="conflicting_product_row", conflicting_product_row=conflicting_row)
    return evidence
