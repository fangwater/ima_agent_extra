"""Recover complete source-stated price outlooks with identifiable physical drivers."""

import re

from .historical_driver_price_claims import _exact_target, _native_owned_heading
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products

VERSION = "historical-forward-price-view-v1"
_DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
_TOPICS = {"supply", "demand", "cost_profit", "inventory"}
_HORIZONS = {
    "短期": "short_term", "短期内": "short_term", "本周": "short_term", "下周": "short_term",
    "中期": "medium_term", "长期": "long_term", "中长期": "long_term",
}
_HORIZON = re.compile("|".join(sorted(_HORIZONS, key=len, reverse=True)))
_SEPARATORS = r"[。!?！？；;，,]"
_END = "。!?！？；;"
_MODAL = r"预计|预判|有望|可能|或将|仍将|将继续|将"
_PRICE = {
    "震荡偏弱": ("down", "bearish"), "弱势震荡": ("down", "bearish"), "偏弱震荡": ("down", "bearish"),
    "稳中偏弱": ("down", "bearish"), "偏弱": ("down", "bearish"),
    "震荡下行": ("down", "bearish"), "下跌": ("down", "bearish"),
    "下行": ("down", "bearish"), "回落": ("down", "bearish"),
    "震荡偏强": ("up", "bullish"), "偏强震荡": ("up", "bullish"),
    "稳中偏强": ("up", "bullish"), "偏强": ("up", "bullish"),
    "上涨": ("up", "bullish"), "上行": ("up", "bullish"),
    "区间震荡": ("range", "range"), "宽幅震荡": ("range", "range"),
    "窄幅震荡": ("range", "range"), "震荡": ("range", "range"),
    "高位震荡": ("range", "range"), "低位震荡": ("range", "range"),
}
_LANE = r"期现货价格|期现价格|现货价格走势|期货价格走势|价格走势|现货价格|期货价格|现货价|期货价|期价|盘面|价格|现货|走势|价"
_FOREIGN = re.compile(
    r"(?:机构|券商|贸易商|交易员|公司|市场|协会|交易所|银行|调查|统计局)(?:普遍)?(?:预计|预期|认为|判断|表示|称)"
    r"|据(?:悉|报道|调查|统计)|援引|引述|来源[:：]|传闻|分析师(?:表示|称)|[“”「」『』]"
)
_TABLE = re.compile(r"目录|观点与策略|投资评级说明|免责声明|图表\d+[：:]|(?:数据|资料)来源[:：]")
_CONDITION = re.compile(r"若|如果|一旦|假如|假设|除非|否则|取决于|前提是|在[^，,。；;]{2,20}的情况下")
_COUNTER = re.compile(
    r"但|然而|相反|转而|反之|先.{0,16}后|两个方向|两种情形|多空|不排除|"
    r"难以(?:继续|上涨|下跌)|(?:上涨|下跌|上行|下行)空间(?:有限|受限)"
)
_BACKWARD = re.compile(r"昨日|前日|昨夜|上周|已经|曾经|收(?:盘|涨|跌)|截至|盘中")
_TOPIC_CUES = {
    "supply": r"供应|供给|供需|产能|产量|投产|检修|减产|出栏|到港|发运|开工",
    "demand": r"需求|供需|消费|成交|采购|订单|提货|备货|补库",
    "inventory": r"库存|仓单|去库|累库",
    "cost_profit": r"成本|利润|盈利|加工费|亏损",
}
_SIGNALS = {
    "weak_balance": r"供需(?:格局|基本面)?(?:仍|持续|延续)?偏弱|供需偏弱格局|维持弱平衡",
    "weak_demand": r"需求(?:延续|持续|仍然|仍|表现|较)?(?:不足|偏弱|乏力|疲软|疲弱|欠佳|不佳)|需求弱势",
    "strong_demand": r"需求(?:延续|持续|仍然|仍)?(?:回暖|改善|增强|回升|向好)",
    "stock_build": r"(?:库存|仓单)[^，,。；;]{0,6}(?:增加|累积|累库|攀升)|累库(?:继续|延续)?",
    "stock_draw": r"(?:库存|仓单)[^，,。；;]{0,6}(?:减少|下降|去化|去库)|去库(?:继续|延续)?",
    "stock_high": r"(?:库存|仓单)[^，,。；;]{0,4}(?:高企|处于高位|居高)|高库存",
    "stock_low": r"(?:库存|仓单)[^，,。；;]{0,4}(?:偏低|处于低位|降至低位)|低库存",
    "supply_loose": r"(?:供应|供给)[^，,。；;]{0,5}(?:充足|充裕|宽松|过剩)",
    "supply_tight": r"(?:供应|供给)[^，,。；;]{0,5}(?:偏紧|趋紧|紧张|收紧)",
    "supply_cut": r"(?:供应|供给|产量)[^，,。；;]{0,6}(?:收缩|下降|回落|减少)",
    "supply_increase": r"(?:供应|供给|产量)[^，,。；;]{0,6}(?:增加|回升|上升|增多)",
    "cost_fall": r"(?:成本|原料价格)[^，,。；;]{0,6}(?:下降|下移|下跌|走弱|回落)|成本拖累",
    "cost_rise": r"(?:成本|原料价格)[^，,。；;]{0,6}(?:上涨|上行|上移|提升|抬升)",
    "profit_fall": r"(?:利润|盈利)[^，,。；;]{0,6}(?:收窄|压缩|减少|回落|下降)",
    "profit_rise": r"(?:利润|盈利)[^，,。；;]{0,6}(?:回升|修复|改善|上升)",
}
_COMPARABLE_UPSTREAM = re.compile(
    r"^原料端(?P<names>铁矿(?:石)?[、和及]焦煤|焦煤[、和及]铁矿(?:石)?)价格走弱"
    r"[，,]对钢价形成(?:一定)?成本拖累$"
)
_RELEASE_UNITS = {"native_block", "native_adjacent_blocks", "native_multi_blocks", "ocr_line", "ocr_adjacent_lines"}


def _alternatives(values):
    return "|".join(re.escape(x) for x in sorted(values, key=lambda value: (-len(value), value)))


def _signals(text):
    hits = {name for name, predicate in _SIGNALS.items() if re.search(predicate, text)}
    if "weak_demand" in hits and ({"stock_build", "supply_loose"} & hits):
        hits.add("weak_balance")
    return hits


def _final_price(text, owner):
    lane = rf"(?P<market>{_LANE})?"
    label = rf"(?P<signal>{_alternatives(_PRICE)})"
    mod = rf"(?P<modal>{_MODAL})"
    time = rf"(?P<time>{_HORIZON.pattern})?"
    instrument = rf"(?P<owner>{owner})?"
    end = rf"(?:仍|延续|继续|维持|以){{0,3}}{label}(?:走势|运行|态势|为主)?"
    heads = (
        rf"{time}{instrument}{lane}{mod}",
        rf"{mod}{time}{instrument}{lane}",
        rf"{instrument}{lane}{time}{mod}",
        rf"{instrument}{lane}{mod}{time}",
        rf"{mod}{instrument}{lane}{time}",
    )
    for head in heads:
        match = re.fullmatch(rf"(?:因此|故|综合来看|总体来看)?{head}{end}", text)
        if match:
            before_label = text[:match.start("signal")]
            if re.search(r"延续|继续|维持|仍", before_label) is not None:
                continuation = True
            else:
                continuation = False
            market = match["market"] or ""
            market = (
                "spot_and_futures" if market.startswith("期现") else
                "spot" if market.startswith("现货") else
                "futures" if market.startswith("期") or market == "盘面" else "unspecified"
            )
            direction, implication = _PRICE[match["signal"]]
            modality = "possible" if match["modal"] in {"有望", "可能", "或将"} else "forecast"
            return {
                "direction": direction, "implication": implication, "market": market,
                "shape": match["signal"], "modality": modality, "period": match["time"] or "",
                "continuation": continuation, "named": bool(match["owner"]),
            }
    return None


def _decompose(text, owner):
    clean = re.sub(r"^(?:观点|展望|小结|总体来看|综合来看)[:：，,]", "", text, count=1)
    if not 16 <= len(clean) <= 240 or _TABLE.search(clean) or _FOREIGN.search(clean) or re.search(r"[…]|\.\.\.", clean):
        return None, "incomplete_or_cited"
    clauses = [clause for clause in re.split(_SEPARATORS, clean) if clause]
    if len(clauses) < 2:
        return None, "no_separate_price_conclusion"
    final = clauses[-1]
    start = clean.rfind(final)
    forecast = _final_price(final, owner)
    if not forecast:
        for prefix in re.finditer(r"背景下|格局下|压力下|情况下", final):
            if candidate := _final_price(final[prefix.end():], owner):
                forecast = candidate
                start += prefix.end()
                break
    if not forecast:
        return None, "no_final_modal_price"
    driver = clean[:start].rstrip("。！？!?；;，,")
    condition = ""
    if cond := re.match(r"(?P<if>若|如果)(?P<text>[^，,。；;]{3,42})[，,]", driver):
        condition = cond["text"]
        driver = driver[cond.end():]
    if _CONDITION.search(driver) or _CONDITION.search(condition):
        return None, "complex_or_inherited_condition"
    if _COUNTER.search(driver):
        # "但难以扭转需求弱势" qualifies the preceding physical facts
        # without introducing a second traded-price conclusion.
        for clause in re.split(_SEPARATORS, driver.replace("但难以扭转需求弱势", "")):
            if not _COUNTER.search(clause):
                continue
            pure_driver_contrast = (
                re.match(r"^但(?:" + "|".join(_TOPIC_CUES.values()) + ")", clause)
                and not re.search(r"价|盘面|走势|多空|先.{0,16}后", clause)
                and not _COUNTER.search(clause[1:])
            )
            if not pure_driver_contrast:
                return None, "multiple_or_adversarial_conclusions"
    if not _signals(driver):
        return None, "physical_driver_unproved"
    if not forecast["named"] and not re.search(owner, driver):
        return None, "target_unanchored"
    return (forecast, driver, condition), ""


def _same_scope(driver, target):
    canonical = PRODUCT_SYNONYMS.get(target, target)
    residual = driver
    if (
        re.search(r"(?:原油|油品)(?:及|和|、)成品油(?:的)?(?:库存|价格|供应)", residual)
        or canonical in {"氧化铝", "镍", "硅铁", "锰硅", "电解铝"}
            and re.search(r"矿价|矿石(?:报价|价格)", residual)
    ):
        return False
    if canonical == "螺纹钢":
        residual = ".".join(
            sentence for sentence in re.split(r"[。!?！？]", driver) if not _COMPARABLE_UPSTREAM.fullmatch(sentence)
        )
    matching_products = {canonical, "钢材"} if canonical == "螺纹钢" and "钢厂" in residual else {canonical}
    if set(detect_page_products({"text": residual})) - matching_products:
        return False
    # Reject other asset prices, past tape and concurrent price results.
    for clause in re.split(_SEPARATORS, residual):
        if re.search(r"焦煤|铁矿(?:石)?", clause) and canonical == "螺纹钢":
            return False
        if re.search(r"(?:价格|期价|盘面|现货)[^，,；;。]{0,8}(?:下跌|上涨|走弱|走强|冲高|回落|反弹)", clause):
            return False
        if _BACKWARD.search(clause) and re.search(r"价|盘面|收益率", clause):
            return False
    return True


def _old_pressure_core(text, owner, expected):
    if (
        expected["direction"] != "down" or expected["market"] != "unspecified"
        or expected["period"] or _FOREIGN.search(text) or _CONDITION.search(text)
        or _COUNTER.search(text) or _BACKWARD.search(text)
    ):
        return None
    match = re.fullmatch(
        rf"(?P<drivers>[^。！？!?]{{4,120}})[，,；;](?:{owner})(?:价格|价)?(?:的)?下行压力(?:仍存|犹存)",
        text,
    )
    if not match:
        return None
    return expected, match["drivers"], ""


def _core_match(row, original, old, target):
    expected, body, condition = original
    asserted, old_body, old_condition = old
    if (
        any(expected[k] != asserted[k] for k in ("direction", "implication", "market", "modality"))
        or asserted["continuation"] and not expected["continuation"]
        or old_condition != condition
    ):
        return "old_conclusion_differs"
    shape = {"弱势震荡": "震荡偏弱", "偏弱震荡": "震荡偏弱", "偏强震荡": "震荡偏强"}
    if shape.get(expected["shape"], expected["shape"]) != shape.get(asserted["shape"], asserted["shape"]):
        return "old_conclusion_differs"
    quote_signals, old_signals = _signals(body), _signals(old_body)
    if not old_signals <= quote_signals:
        return "summary_driver_unproved"
    if not _same_scope(old_body, target):
        return "summary_product_conflict"
    horizon = _text(row.get("horizon_text"))
    allowed = _HORIZONS.get(horizon, "unspecified" if not horizon else None)
    if allowed != row.get("horizon_bucket"):
        return "horizon_unproved"
    original_periods = set(_HORIZON.findall(body + condition)) | ({expected["period"]} if expected["period"] else set())
    asserted_periods = set(_HORIZON.findall(old_body + old_condition)) | ({asserted["period"]} if asserted["period"] else set())
    if original_periods != asserted_periods or original_periods != ({horizon} if horizon else set()):
        return "period_differs"
    if re.search(r"\d", body + old_body + condition):
        return "numeric_context_unresolved"
    stored = re.sub(r"^(?:若|如果)", "", _text(row.get("condition_text")))
    if stored != condition:
        return "condition_not_fully_bound"
    return ""


def _basic(row, page=None, pages=None):
    if (
        row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [_DIAGNOSTIC]
        or row.get("topic_slot") not in _TOPICS or row.get("attribution_kind") != "author"
        or row.get("assertion_role") != "forecast_or_view" or row.get("stance_type") != "fundamental_driver"
        or row.get("strategy_action") not in {None, "none"}
        or any(row.get(k) for k in ("contract", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg",
                                   "horizon_start", "horizon_end"))
    ):
        return "incompatible_source_role_or_trade"
    if page is not None and (
        row.get("page_number") != page.get("page_number")
        or (pages is not None and pages.get(page["page_number"]) != page)
    ):
        return "source_page_differs"
    return ""


def _review_text(row):
    if reason := _basic(row):
        return None, reason
    target = row.get("target_product") or ""
    owner = _exact_target(target)
    scope = set(detect_page_products({"text": row.get("subject") or ""}))
    if not owner or scope - {PRODUCT_SYNONYMS.get(target, target)}:
        return None, "product_scope_conflict"
    quote = _text(row.get("quote")).rstrip("。")
    statement = _text(row.get("statement")).rstrip("。")
    source, reason = _decompose(quote, owner)
    if not source:
        return None, reason
    expected, body, condition = source
    old, reason = _decompose(statement, owner)
    if not old and reason == "no_final_modal_price":
        old = _old_pressure_core(statement, owner, expected)
    if not old:
        return None, "summary_" + reason
    if not _same_scope(body + condition, target):
        return None, "different_product_or_price_in_driver"
    if not re.search(_TOPIC_CUES[row["topic_slot"]], body):
        return None, "topic_unproved"
    if reason := _core_match(row, source, old, target):
        return None, reason
    if row.get("price_direction") != expected["direction"] or row.get("price_implication") not in {
        expected["implication"], "unknown",
    }:
        return None, "old_direction_conflicts"
    return (quote, owner, expected, body, condition), ""


def screen(row):
    """Return a reproducible preliminary reason for opening or skipping the page."""
    return _review_text(row)[1]



def _expand_ocr_product_paragraph(row, page, evidence):
    quote = _text(row.get("quote"))
    if row.get("target_product") != "螺纹钢" or not quote.startswith("供需偏弱") or not evidence:
        return None
    first_id = (evidence.get("block_ids") or [""])[0]
    lines = [
        line for line in page.get("ocr", {}).get("lines", [])
        if line.get("bbox") and line.get("text") and not line.get("is_axis_tick")
    ]
    current = next((line for line in lines if (line.get("ocr_id") or line.get("id")) == first_id), None)
    if not current or not _text(current["text"]).endswith(quote):
        return None
    units = [current]
    for _ in range(3):
        box = current["bbox"]
        candidates = [
            line for line in lines
            if 0 <= box[1] - line["bbox"][3] <= 0.019
            and abs(box[0] - line["bbox"][0]) <= 0.07
            and line.get("roi_id") == current.get("roi_id")
            and min(box[2], line["bbox"][2]) - max(box[0], line["bbox"][0])
                >= 0.75 * min(box[2] - box[0], line["bbox"][2] - line["bbox"][0])
        ]
        if len(candidates) != 1:
            return None
        current = candidates[0]
        units.insert(0, current)
        paragraph = "\n".join(unit["text"] for unit in units)
        if re.match(r"^螺纹钢(?:维持|仍处于)弱平衡。", _text(paragraph)):
            expanded = {**row, "quote": paragraph}
            proof = _proof(expanded, page)
            if proof and first_id == proof["block_ids"][-1]:
                return expanded, proof
            return None
    return None


def _author_binding(name, page, pages):
    if not name:
        return {}
    cover = (pages or {}).get(1)
    candidates = [page]
    if cover is not None and cover is not page:
        candidates.append(cover)
    for source in candidates:
        matches = []
        for block in source.get("blocks", []):
            if not block.get("bbox") or block["bbox"][1] >= 0.40:
                continue
            text = _text(block.get("text"))
            named_analyst = re.search(
                r"(?:研究员|分析师|期货研究员)[:：]" + re.escape(name) + r"(?:从业资格|期货从业资格|交易咨询资格)",
                text,
            )
            issuer = re.match(re.escape(name) + r"(?:证监许可|投资咨询业务资格)", text)
            if named_analyst or issuer:
                matches.append(block)
        if len(matches) == 1:
            key = matches[0]
            return {"page_number": source["page_number"], "block_id": key["id"], "bbox": key["bbox"]}
    return None

def decision(row, evidence, page, pages):
    """Propose a verifiable replacement from a complete author's source outlook."""
    if _basic(row, page, pages):
        return None
    preliminary, reason = _review_text(row)
    working, proof = row, None
    if not preliminary and reason == "summary_driver_unproved":
        if expanded := _expand_ocr_product_paragraph(row, page, evidence):
            working, proof = expanded
            preliminary, _ = _review_text(working)
    if not preliminary:
        return None
    quote, owner, expected, body, condition = preliminary
    heading = _native_owned_heading(working, page, evidence, quote, owner) if working is row else None
    proof, byline = heading if heading else (proof or _proof(working, page, evidence), {})
    if not proof or proof["source_kind"] not in _RELEASE_UNITS:
        return None
    full = _text(proof.get("matched_text"))
    if full.count(quote) != 1:
        return None
    before, _, after = full.partition(quote)
    section_anchor = (
        proof["source_kind"] in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
        and re.search(r"【(?:市场逻辑|核心观点|行情展望|市场展望)】$", before)
    )
    if before and before[-1] not in _END and not section_anchor or after and after[0] not in _END:
        return None
    if re.match(r"^[。！？!?]*(?:但|然而|不过|若|如果|前提|除非|仅限)", after):
        return None
    if not heading and (name := _text(row.get("attribution_name"))):
        if not (binding := _author_binding(name, page, pages)):
            return None
        byline = {"author_binding": binding}
    fields = {
        "statement": (working.get("quote") or "").strip().replace("\n", "").rstrip("。") + "。",
        "price_direction": None, "price_implication": expected["implication"],
        "direction": "unknown", "metric_direction": "unknown",
        "price_level": {"高位震荡": "high", "低位震荡": "low"}.get(expected["shape"], "unknown"),
        "conviction": "unknown",
        "driver_tags": [tag for tag in (row.get("driver_tags") or []) if _text(tag) and _text(tag) in quote],
    }
    if working is not row:
        fields["quote"] = working["quote"]
    return {
        "fields": {key: value for key, value in fields.items() if row.get(key) != value},
        "rule": "complete_named_source_forward_price_view", "rule_version": VERSION, "evidence": proof,
        "source_proof": {"price_conclusion": expected, "physical_cues": sorted(_signals(body)),
                         "condition": condition, **byline},
    }
