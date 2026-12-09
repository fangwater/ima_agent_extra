"""Evidence-bound field repairs used by the extraction runner and historical replay."""
from __future__ import annotations

import re

from .luna_digest_v2_router import bind_quote_to_page, compact_text, detect_page_products, normalize_binding_text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS

DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_SENTENCE_BREAK = re.compile(r"[。！!？?]")
_EXCLUDED = re.compile(
    r"免责声明|风险提示|仅供参考|投资建议|不构成|历史表现|历史数据|"
    r"据|援引|转述|报道称|调查显示|券商|证券|机构|公司预计|公司认为|市场认为|市场预期|市场预计|"
    r"分析师|交易员|贸易商|参与者|消息人士|传闻|称[：:]|表示|认为|判断|[“”「」『』]|"
    r"IEA|EIA|OPEC(?:\+)?(?:预计|预测)|市场(?:仍|也|普遍)?(?:预期|预计|关注)|"
    r"若|如果|一旦|假如|假设|除非|前提|取决于|视情况|未必|并非|不是|不会|不能|"
    r"难以|无望|不再|未见|未现|未出现|没有|尚未|并未|有待|担忧|或否|"
    r"不代表|不意味着|谈不上|不等于|并不|并无|未能|不一定|尚无|"
    r"不(?:足|及|构成|支持|支撑|排除|会|将)|无(?:力|法|意|明显|实质|支撑)|"
    r"(?:此前|昨日|上周|上月|去年|曾经|过去)|"
    r"先.{0,10}后.{0,10}(?:升|降|减|增|紧|松|回落|企稳)|反之|两极|互现|"
    r"(?:兑现|投产|到港|发布)前|(?:落地|发酵|解除|复产|释放)后"
)
_PRICE_OR_TRADING = re.compile(
    r"价(?!差)|期价|现货(?!基差|贴水|升水)|盘面|期货(?!基差|贴水|升水)|合约|估值|走势|"
    r"牛市|熊市|上涨|下跌|反弹|回调|上方空间|下方空间|下行空间|上行空间|涨跌|"
    r"涨幅|跌幅|领涨|领跌|看涨|看跌|提降|挺价|跌势|涨势|价差|报价|"
    r"做多|做空|多头|空头|利多|利空|偏多|偏空|看多|看空|压制|跟随原料|"
    r"买盘|卖盘|追涨|杀跌|止损|止盈|支撑|拖累|结构性机会|交易逻辑|"
    r"持多|持空|试多|试空|短多|短空|逢高|逢低|观望|止盈|入场|仓位|单边"
)
_FORWARD = re.compile(
    r"预计|预期|后期|后续|展望|有望|或将|或继续|短期|中长期|中期|"
    r"仍将|将继续|将维持|将持续|将延续|未来|明年|下周|下月|后市|往后"
)
_CONTINUATION = re.compile(r"延续|继续|持续|维持")
_QUALIFIER = (
    r"(?:方面[，,:：]?|规模|数量|总量|格局|短期|中期|后续|总体|整体|呈现|保持|"
    r"有望|或将|延续|预计|继续|持续|进一步|明显|大幅|小幅|逐步|显著|加速|"
    r"仍将|将|仍然|仍|有所|边际|将会|快速|面临|承|压力|[，,:：]){0,5}"
)
# Each signature describes a specific metric and a single compatible direction.
# First alternatives in a signature are synonyms, not independent metrics.
_METRICS = {
    "supply": (
        ("supply", "flat", r"供(?:给|应)(?:端)?", r"持稳|稳定|平稳", ""),
        ("balance", "loose_or_build", "", r"(?:预计|有望|将|延续|维持|仍将){1,3}过剩格局", ""),
        ("balance", "loose_or_build", r"供(?:给|应|需)(?:面)?", r"过剩|供大于求|偏宽松|宽松|富余|充裕|充足", ""),
        ("balance", "loose_or_build", "", r"过剩", r"(?:全球|国内|海外).*(?:供给|供应|供需|需求)"),
        ("balance", "loose_or_build", "", r"供强需弱|供过于求|供大于求", ""),
        ("balance", "tight_or_draw", r"供(?:给|应|需)(?:面)?", r"偏紧|收紧|紧张|趋紧|紧缺|短缺", ""),
        *(
            (metric, direction, subject, predicate, "")
            for metric, subject in (
                ("production", r"产量"), ("slaughter", r"出栏量?"),
                ("arrivals", r"到港量"), ("shipments", r"发运量"),
            )
            for direction, predicate in (
                ("up", r"回升|增加|提升|增长|增多|走高"),
                ("down", r"回落|减少|下滑|降低|下降|走低"),
            )
        ),
    ),
    "demand": (
        ("demand", "flat", r"需求", r"持稳|平稳", ""),
        *(
            (metric, direction, subject, predicate, "")
            for metric, subject in (("demand", r"需求"), ("consumption", r"消费"))
            for direction, predicate in (
                ("up", r"回暖|改善|回升|增长|增强|走强|增加|恢复"),
                ("down", r"萎缩|回落|下降|走弱|转弱|减少|疲弱|偏弱|低迷|较弱|乏力|不振"),
            )
        ),
    ),
    "inventory": (
        ("stock", "loose_or_build", r"库存|港库|厂库", r"累积|累库|攀升|增加|回升|上升|增长|高企", ""),
        ("stock", "loose_or_build", "", r"累库", ""),
        ("stock", "tight_or_draw", r"库存|港库|厂库", r"去化|下滑|下降|减少|回落", ""),
        ("stock", "tight_or_draw", "", r"去库", ""),
        ("warrants", "loose_or_build", r"仓单", r"累积|增加|回升|上升|增长", ""),
        ("warrants", "tight_or_draw", r"仓单", r"去化|下滑|下降|减少|回落", ""),
    ),
    "cost_profit": (
        ("cost", "up", r"成本", r"抬升|升高|增加|抬高|回升|上升|走高|上移|攀升", ""),
        ("cost", "down", r"成本", r"下降|回落|降低|走低|下移|下行", ""),
        ("profit", "up", r"利润|盈利", r"修复|改善|扩大|回升|上行|增加|提升", ""),
        ("profit", "down", r"利润|盈利", r"压缩|下降|回落|收窄|下行|走低", ""),
    ),
    "basis_spread": (
        ("basis", "down", r"基差(?!报价)", r"走弱|偏弱|回落|下行|下降", ""),
        ("basis", "up", r"基差(?!报价)", r"走强|偏强|回升|上行|上升", ""),
        ("premium", "up", r"升水", r"扩大|走阔|扩张", ""),
        ("premium", "down", r"升水", r"收窄|缩小", ""),
        ("discount", "down", r"贴水", r"扩大|走阔|扩张", ""),
        ("discount", "up", r"贴水", r"收窄|缩小", ""),
    ),
}
_QUOTE_STYLE = str.maketrans("，；：！？（）", ",;:!?()")
_SCOPE = re.compile(
    r"全球|国内|海外|港口|厂内|社会库存|商业库存|"
    r"20\d{2}年|(?:上|下)半年|第?[一二三四1234]季度|(?:近|远)[期月]"
)
_UNCERTAIN = re.compile(r"或将|可能|或有|有望|预计|预期|预料|或(?=继续|承压|走弱|支撑)")
_SECONDARY_METRIC = re.compile(r"加工费|冶炼费|利润|发运量|出栏量|产能利用率|新增产能")
_PARTIAL_END = re.compile(r"(?:预计|预期|导致|造成|面临|走向|库存持续|供需持续|供应持续|需求持续)$")
_MONTH = re.compile(r"(?:\d{1,2}[-~至、])?\d{1,2}月")
INVENTORY_PRICE_PRESSURE_CODE = "bound_inventory_price_pressure"
_INVENTORY_BUILD = re.compile(r"累库|(?:库存|仓单|港库|厂库)[^，,。；;]{0,18}(?:累积|累增|增加|攀升|回升)")
_PRICE_PRESSURE_END = r"(?:价格|期价|价)(?:仍|继续|将|或将|维持)?承压(?:运行|下行|偏弱(?:运行|走势)?)?[。.]?"
_COMPLEX_PRESSURE = re.compile(r"若|如果|一旦|但|不过|然而|虽然|尽管|同时|而|反之|可能|或有|未必|并非|不是|不足以|不代表|不意味着|多空|双向|先.{0,8}后|[；;]|[“”]")
_PRESSURE_PREFIX_CONFLICT = re.compile(r"若|如果|一旦|据|援引|转述|上周|上月|昨日|此前|但|不过|然而|虽然|并非|未必|不一定|可能性|不大|有限")
_INVENTORY_OWNER_PREFIX = r"(?:OECD|LME|上期所|国内|全球|海外|油厂)?(?:商业|社会|港口|厂内)?"
_INVENTORY_OWNER_SUFFIX = r"(?:锭)?(?:商业|社会|港口|厂内)?(?:库存|仓单)?"
_INVENTORY_POSITIVE_CHANGE = r"(?:延续|继续|持续|逐步|不断)?(?:累库|累积|累增|增加|攀升|回升)"


def _positive_inventory_clause(text: str, target: str) -> bool:
    """Require a complete named inventory owner followed by an affirmative increase."""
    pattern = (_INVENTORY_OWNER_PREFIX + re.escape(target)
               + _INVENTORY_OWNER_SUFFIX + _INVENTORY_POSITIVE_CHANGE)
    match = re.fullmatch(pattern, text)
    if not match:
        return False
    return "累库" in text or "库存" in text or "仓单" in text


def _preceding_native_context(page: dict, proof: dict, source_prefix: str) -> str | None:
    """Read only contiguous same-column native blocks immediately before a bound quote."""
    first_id = (proof.get("block_ids") or [None])[0]
    blocks = [b for b in page.get("blocks", []) if b.get("id") and b.get("bbox") and b.get("text")]
    current = next((b for b in blocks if b["id"] == first_id), None)
    if current is None:
        return None
    pieces = [source_prefix]
    for _ in range(2):
        box = current["bbox"]
        candidates = []
        for block in blocks:
            other = block["bbox"]
            if (block["id"] != current["id"] and len(other) == 4
                    and 0 <= box[1] - other[3] <= 0.04
                    and abs(box[0] - other[0]) <= 0.03
                    and min(box[2], other[2]) - max(box[0], other[0]) >= 0.5 * min(box[2] - box[0], other[2] - other[0])):
                candidates.append(block)
        if len(candidates) != 1:
            break
        current = candidates[0]
        pieces.insert(0, compact_text(current["text"]))
    context = "".join(pieces)
    # A sentence boundary gives a precise local context; otherwise keep the
    # bounded preceding block chain, never the whole flattened page.
    return _SENTENCE_BREAK.split(context)[-1] if len(context) <= 180 else None


def propose_inventory_price_pressure(old: dict, page: dict, report_products=None) -> dict | None:
    """Clear a duplicated price direction when a bound inventory sentence states price pressure."""
    if (old.get("topic_slot") != "inventory" or old.get("metric_direction") != "loose_or_build"
            or old.get("price_direction") != "down" or old.get("price_implication") != "bearish"
            or old.get("stance_type") != "fundamental_driver"
            or old.get("assertion_role") != "forecast_or_view"
            or old.get("attribution_kind") != "author"
            or old.get("strategy_action") not in {None, "none"}
            or old.get("attribution_name")
            or old.get("contract")
            or old.get("price_level") not in {None, "unknown"}
            or old.get("valuation") not in {None, "unknown"}
            or old.get("horizon_start") or old.get("horizon_end")
            or (old.get("horizon_bucket") not in {None, "unspecified"} and not old.get("horizon_text"))
            or any(old.get(key) is not None for key in (
                "condition_text", "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone",
            ))):
        return None
    target = PRODUCT_SYNONYMS.get(old.get("target_product"), old.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return None
    quote = compact_text(old.get("quote") or "")
    statement = compact_text(old.get("statement") or "")
    if (not 12 <= len(quote) <= 170 or not statement or _COMPLEX_PRESSURE.search(quote)
            or _COMPLEX_PRESSURE.search(statement)
            or not quote.endswith("。") or quote.count("。") != 1 or statement.count("。") != 1
            or re.match(r"^[^，,。]{1,8}[:：]", quote)
            or not _INVENTORY_BUILD.search(quote) or not _INVENTORY_BUILD.search(statement)):
        return None
    names = {target, *(alias for alias, value in PRODUCT_SYNONYMS.items() if value == target)}
    anchor = "(?:" + "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n))) + ")"
    pressure = re.compile(anchor + _PRICE_PRESSURE_END)
    quote_clauses = re.fullmatch(r"([^，,。]+)[，,]([^，,。]+)[。]", quote)
    statement_clauses = re.fullmatch(r"([^，,。]+)[，,]([^，,。]+)[。]", statement)
    if (not quote_clauses or not statement_clauses
            or quote_clauses[2] != statement_clauses[2]
            or not pressure.fullmatch(quote_clauses[2])
            or not pressure.fullmatch(statement_clauses[2])
            or set(detect_page_products({"text": quote})) != {target}
            or set(detect_page_products({"text": statement})) != {target}):
        return None
    quote_metric = quote_clauses[1].removesuffix("节奏")
    statement_metric = statement_clauses[1]
    adds_forecast = statement_metric.startswith("预计") and not quote_metric.startswith("预计")
    if adds_forecast:
        statement_metric = statement_metric[2:]
    if (statement_metric != quote_metric
            or not _positive_inventory_clause(quote_metric, target)
            or not _positive_inventory_clause(statement_metric, target)):
        return None
    proof = bind_quote_to_page(old.get("quote") or "", page)
    if not proof or not proof.get("bboxes") or proof["source_kind"] not in _NATIVE:
        return None
    source = compact_text(proof["matched_text"])
    if source.count(quote) != 1 or re.search(r"目录|目 录|免责声明|仅供参考", source):
        return None
    raw_prefix, _, suffix = source.partition(quote)
    prefix = _preceding_native_context(page, proof, raw_prefix)
    if prefix is None:
        return None
    if (_PRESSURE_PREFIX_CONFLICT.search(prefix)
            or (prefix and not prefix.endswith(("过剩，", "累库，", "增加，", "累积，")))
            or set(detect_page_products({"text": prefix})) - {target}
            or suffix.startswith(("的可能性不大", "但并未", "但未", "不过并未"))):
        return None
    if adds_forecast:
        if "预计" not in prefix:
            return None
    if old.get("horizon_text") and compact_text(old["horizon_text"]) not in prefix:
        return None
    if any(quote in compact_text(block.get("text") or "") for block in page.get("blocks", [])
           if block.get("id") not in proof["block_ids"]):
        return None
    return {"price_direction": None}


def _price_effect(text: str, anchor: str) -> tuple[str | None, bool]:
    """Recognize an unqualified price effect on an explicitly named product."""
    price = rf"(?:{anchor})(?:期货价格|现货价格|价格|期价|价)"
    patterns = {
        "bearish": rf"{price}(?:持续|继续|将|仍|预计){{0,3}}承压|(?:压制|拖累){price}",
        "bullish": rf"(?:支撑|提振){price}|对{price}(?:仍|继续|将)?(?:形成|提供|构成)支撑",
    }
    effects = set()
    for implication, pattern in patterns.items():
        text, matches = re.subn(pattern, "", text)
        if matches:
            effects.add(implication)
    implicit_price = rf"(?:{anchor})(?:短期|中期|近期|季节性|将|继续|仍|维持){{0,4}}(?:走强|走弱|震荡|坚挺)"
    clear = len(effects) <= 1 and not re.search(implicit_price, text) and not _PRICE_OR_TRADING.search(text)
    return next(iter(effects)) if len(effects) == 1 else None, clear


def _signals(topic: str, sentence: str, anchor: str) -> set[tuple[str, str]]:
    signals = set()
    for metric, direction, subject, predicate, required in _METRICS[topic]:
        if required and not re.search(required, sentence):
            continue
        # The target must be close to a bound metric or an explicit balance conclusion.
        if re.search(
            rf"(?:{anchor})[^。！？；;]{{0,24}}?{subject}{_QUALIFIER}(?:{predicate})",
            sentence,
        ):
            signals.add((metric, direction))
    return signals


def propose_metric_recovery(old: dict, page: dict, report_products=None) -> dict | None:
    """Return only the two price field changes when an author metric is source-bound."""
    topic = old.get("topic_slot")
    if (
        topic not in _METRICS
        or (old.get("price_direction") in {None, "unknown"}
            and old.get("price_implication") not in {"bullish", "bearish", "neutral", "range"})
        or old.get("stance_type") != "fundamental_driver"
        or old.get("assertion_role") != "forecast_or_view"
        or old.get("attribution_kind") != "author"
        or old.get("strategy_action") not in {None, "none"}
        or old.get("attribution_name")
        or any(old.get(key) is not None for key in (
            "condition_text", "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone",
        ))
    ):
        return None
    target = old.get("target_product") or ""
    target = PRODUCT_SYNONYMS.get(target, target)
    if target not in PRODUCT_CATALOG:
        return None

    quote = compact_text(old.get("quote") or "")
    statement = compact_text(old.get("statement") or "")
    if not _FORWARD.search(quote) or not (_FORWARD.search(statement) or _CONTINUATION.search(statement)):
        return None
    proof = bind_quote_to_page(old.get("quote") or "", page)
    if not proof or not proof.get("bboxes"):
        return None
    if proof["source_kind"] not in _NATIVE:
        from .cached_view_evidence import bind_unique_cached_view_quote
        unique = bind_unique_cached_view_quote(old["quote"], page)
        if not unique or not unique["source_kind"].startswith("ocr") or unique["block_ids"] != proof["block_ids"]:
            return None
    if old.get("target_product") == "铜" and re.search(r"铜矿|铜精矿|精铜|锗", quote + statement):
        return None
    source = compact_text(proof["matched_text"])
    if (not quote or not statement or source.count(quote) != 1 or _PARTIAL_END.search(quote)
            or re.search(r"免责声明|仅供参考|不构成投资建议", source)
            or any(quote in compact_text(block.get("text") or "") for block in page.get("blocks", [])
                   if block.get("id") not in proof["block_ids"])):
        return None
    before, _, after = source.partition(quote)
    context = _SENTENCE_BREAK.split(before)[-1] + quote
    if not _SENTENCE_BREAK.search(quote[-1]):
        context += _SENTENCE_BREAK.split(after)[0]
    subject = compact_text(old.get("subject") or "")
    if any(_EXCLUDED.search(text) for text in (context, statement, subject)):
        return None
    names = {target, *(alias for alias, value in PRODUCT_SYNONYMS.items() if value == target)}
    anchor = "|".join(re.escape(name) for name in sorted(names, key=lambda name: (-len(name), name)))
    scopes = [set(detect_page_products({"text": text})) for text in (quote, context, statement)]
    metric_anchor = anchor
    if any(scope != {target} for scope in scopes):
        # An unnamed metric is usable only in a single-product report with a
        # corroborating source block, same literal claim, and no competing subject.
        if (set(report_products or ()) != {target} or any(scope - {target} for scope in scopes)
                or set(detect_page_products({"text": source})) != {target}
                or statement.rstrip("。") != quote.rstrip("。")):
            return None
        metric_anchor = ""
    if _PRICE_OR_TRADING.search(subject):
        # Subject headings can name price, but the complete evidence must prove
        # the price effect before a mixed heading is preserved.
        if not re.fullmatch(rf"(?:{anchor})?(?:供需|供应|库存|需求)?(?:影响|驱动|及|与|和|、)*(?:{anchor})?(?:价格|期价|价)(?:影响|驱动)?", subject):
            return None
        if not _PRICE_OR_TRADING.search(statement):
            return None
    effects = [_price_effect(text, anchor) for text in (quote, statement, context)]
    if len(set(effects)) != 1 or not effects[0][1]:
        return None
    quoted = _signals(topic, quote, metric_anchor)
    asserted = _signals(topic, statement, metric_anchor)
    quote_months = set(_MONTH.findall(normalize_binding_text(quote)))
    statement_months = set(_MONTH.findall(normalize_binding_text(statement)))
    if (len(quoted) != 1 or quoted != asserted or _signals(topic, context, metric_anchor) != quoted
            or set(_SCOPE.findall(quote)) != set(_SCOPE.findall(statement))
            or statement_months - quote_months
            or set(_SECONDARY_METRIC.findall(statement)) - set(_SECONDARY_METRIC.findall(quote))):
        return None
    _, direction = next(iter(quoted))
    if old.get("metric_direction") != direction or any(
        signal_direction != direction
        for text in (context, statement)
        for _, signal_direction in _signals(topic, text, "")
    ):
        return None
    implication = effects[0][0]
    if implication is not None:
        if (implication != old.get("price_implication")
                or bool(_UNCERTAIN.search(quote)) != bool(_UNCERTAIN.search(statement))
                or old["price_direction"] != {"bullish": "up", "bearish": "down"}[implication]):
            return None
        return {"price_direction": None}
    return {**({"price_direction": None} if old.get("price_direction") not in {None, "unknown"} else {}),
            "price_implication": "unknown"}


def propose_quote_recovery(old: dict, page: dict) -> dict | None:
    """Replace typography only when a unique native source span binds on recheck."""
    if "quote_not_found_on_page" not in (old.get("diagnostics") or ()):
        return None
    quote = compact_text(old.get("quote") or "")
    if len(quote) < 12:
        return None
    normalized = quote.translate(_QUOTE_STYLE)
    normalized_statement = compact_text(old.get("statement") or "").translate(_QUOTE_STYLE)
    if normalized.rstrip("。.!?") != normalized_statement.rstrip("。.!?"):
        return None
    candidates = []
    for block in page.get("blocks", []):
        source = compact_text(block.get("text") or "")
        haystack = source.translate(_QUOTE_STYLE)
        start = haystack.find(normalized)
        if start >= 0:
            if haystack.find(normalized, start + 1) >= 0:
                return None
            candidates.append(source[start:start + len(normalized)])
    if len(candidates) != 1 or candidates[0] == quote:
        return None
    candidate, = candidates
    proof = bind_quote_to_page(candidate, page)
    if not proof or proof["source_kind"] not in _NATIVE or not proof.get("bboxes"):
        return None
    return {"quote": candidate}
