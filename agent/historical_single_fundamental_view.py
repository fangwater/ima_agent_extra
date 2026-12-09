"""Recover complete named physical forecasts without asserting a traded-price view."""

from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
import re

from .bound_interval_claim import _literal_span, _window
from .historical_driver_fields import retained_driver_fields
from .historical_view_fields import _proof, _text
from .luna_digest_v2_router import bind_quote_to_page
from .historical_view_recovery import DIAGNOSTIC, _METRICS, _preceding_native_context
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products

VERSION = "historical-single-fundamental-view-v1"
_TOPICS = {"supply", "demand", "inventory", "cost_profit"}
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_SENTENCE = re.compile(r"[。！？!?]")
_MARKET = re.compile(
    r"价格|期价|股价|油价|煤价|矿价|钢价|蛋价|糖价|铝价|铜价|盘面|现货价|期货价|"
    r"市场走势|行情|估值|升贴水|价差|基差|裂解|利多|利空|利好|利淡|偏多|偏空|多配|空配|"
    r"逢高|逢低|套利|套保|看多|看空|止盈|止损|做多|做空|支撑|承压|压制|驱动|拖累|"
    r"涨幅|跌幅|上涨空间|下跌空间"
)
_ATTRIBUTION = re.compile(
    r"据|报道|援引|转述|调查显示|表示|称|认为|市场预计|市场普遍|市场预期|(?:WASDE|USDA|EIA|OPEC|IEA)|[“”「」]"
)
_MODAL = r"大概率将|大概率会|预计将|预期将|仍将|或将|预计|预期|预测|有望|可能|大概率|将|会|或"
_PAST_TIME = {"过去一周", "本周以来", "当周", "上周", "昨日", "昨夜", "近日", "近期", "目前", "当前", "本周", "本月", "今年"}
_FUTURE_TIME = {"下周", "下月", "下个月", "明年", "未来", "未来一段时间", "后期", "后续"}
_WEAK_MODAL = {"有望", "可能", "或", "或将"}
_TIME = (
    r"短期内|短期|中长期|中期|长期|后续|后期|未来一段时间|未来|本周|下周|下个月|下月|本月|"
    r"明年|今年|节后|节前|上半年|下半年|过去一周|本周以来|当周|上周|昨日|昨夜|近日|近期|目前|当前|[一二三四]季度|\d{1,2}月(?:份|[上下中]旬)?|"
    r"20\d{2}年(?:[一二三四]季度|上半年|下半年|\d{1,2}月)?|"
    r"20\d{2}/\d{2}(?:年度|榨季)"
)
_SCOPE = r"国内|海外|全球|全国|中国|美国|巴西|印尼|国产|进口"
_NOUN_SIDE = (
    r"社会|商业|企业|工厂|港口|沿海|样本企业|厂内|下游|终端|表观|实际|日均|"
    r"周度|月度|年度|总|整体|盘面|新疆|原料|成品|冷库|下游市场|进口|出口|市场|消费"
)
_DETAIL = r"进一步|显著|明显|小幅|大幅|略有|略|有所|逐步|缓慢|继续|持续|仍然|仍|总体|整体|季节性|环比|同比|迎来|边际"
_NEGATION = re.compile(r"未必|并非|不是|尚未|无望|未能|不排除|不一定|仍未|没有|无法|不会|不再|难以|难改")
_CONDITION = re.compile(r"^(?:若|如果|一旦|假如)(?P<condition>[^，,。；;]{3,40})[，,]")
_CAUSAL = re.compile(r"^(?:随着|受|考虑到|由于|在)(?P<context>[^，,。；;]{3,45})[，,]")
_CONTEXT_PHYSICAL = re.compile(r"检修|投产|复产|开工|产量|供应|需求|库存|采购|到港|发运|进口|出口|减产|排产|补库|去库|经营|产线|消费")
_FRAME = re.compile(
    r"^(?:(?P<period>短期|短期内|中期|长期)(?:来看)?[，,])?"
    r"(?P<background>(?:(?:终端|下游)(?:需求)?(?:或有|可能有|有望出现)(?:抢出口|备货|补库)(?:表现|行为)?|"
    r"(?:[^，,、；;]{2,9})?需求预期改善[，,、]?(?:且)?产销放量))[，,、]"
)
_CONDITION_INNER = re.compile(r"若|如果|一旦|反之|但|不过|除非|没有|不及|[、：:]")
_CLAUSE_LEAD = re.compile(r"^(?:(?:展望|基本面展望|供应展望|需求展望|库存展望|加工费展望|总体来看|综合来看)[：:，,])")
_PHYSICAL_CUE = re.compile(r"产量|供应|供给|需求|消费|库存|港库|厂库|累库|去库|仓单|加工费|开工率|排产|发运|到港|利润|成本")
_FORWARD_CUE = re.compile(_MODAL + "|" + _TIME)
_COMPARISON_SUFFIX = re.compile(r"^\d+(?:\.\d+)?(?:[-–—~～至到]\d+(?:\.\d+)?)?(?:个百分点|百分点|万吨|吨|万桶/日|万桶|手|元/吨|%)(?:左右|附近)?$")


@dataclass(frozen=True)
class Metric:
    name: str
    noun: str
    predicates: str
    direction: str


@dataclass(frozen=True)
class Structure:
    metric: str
    direction: str
    predicate_kind: str
    owner: str
    modal: str
    time: str
    scope: str
    noun_scope: str
    details: str
    amount: str
    condition: str
    premise: str


def _metrics(topic):
    existing = tuple(
        Metric(name, subject, predicate, direction)
        for name, direction, subject, predicate, context in _METRICS[topic] if not context and subject
    )
    additions = {
        "supply": (
            Metric("production", "排产(?:量)?|日产量|日均产量", "增加|回升|恢复|提升|增长", "up"),
            Metric("production", "排产(?:量)?|日产量|日均产量", "减少|回落|下降|下滑", "down"),
            Metric("production", "产量|排产(?:量)?", "维持稳定|持平|保持平稳|持稳", "flat"),
            Metric("supply_pressure", "供应压力|供给压力", "削弱|减弱|减轻|缓解", "down"),
            Metric("supply", "供应(?:量)?|供给(?:量)?", "增多|增加|增长|恢复|回升|上升|改善|提升", "up"),
            Metric("supply", "供应(?:量)?|供给(?:量)?", "减少|下降|回落|收缩|下滑", "down"),
        ),
        "demand": (
            Metric("demand", "需求(?:端|量)?|消费需求", "好转|回升|增加|改善|复苏|提振|提升", "up"),
            Metric("demand", "需求(?:量)?|消费需求", "转弱|下滑|回落|下降|减少|走弱", "down"),
            Metric("consumption", "消费量", "好转|增加|增长|回升|上升", "up"),
            Metric("consumption", "消费量", "转弱|下滑|回落|下降|减少", "down"),
        ),
        "inventory": (
            Metric("stock", "库存量?|港库|厂库", "累库|累积|累增|增加|回升|回补|攀升", "loose_or_build"),
            Metric("stock", "库存量?|港库|厂库", "去化|去库|下降|减少|回落|下滑", "tight_or_draw"),
            Metric("stock", "库存量?|港库|厂库", "维持稳定|持平|保持平稳|持稳", "flat"),
            Metric("stock", "", "累库", "loose_or_build"),
            Metric("stock", "", "去库|去库存", "tight_or_draw"),
        ),
        "cost_profit": (
            Metric("fee", "(?:现货)?加工费", "恢复|修复|回升|扩大|扩张|上升|抬升|改善", "up"),
            Metric("fee", "(?:现货)?加工费", "收窄|回落|下降|压缩|走低|收缩", "down"),
            Metric("fee", "(?:现货)?加工费", "持平|平稳|维持稳定|保持平稳|持稳", "flat"),
        ),
    }[topic]
    return (*existing, *additions)


@lru_cache(maxsize=256)
def _owner_pattern(target):
    aliases = {target, *(word for word, product in PRODUCT_SYNONYMS.items()
                         if product == target and len(word) >= 2)}
    return "|".join(
        re.escape(alias) + (r"(?![A-Za-z0-9])" if alias.isascii() else "")
        for alias in sorted(aliases, key=lambda text: (-len(text), text))
    )


@lru_cache(maxsize=1024)
def _patterns(topic, target, implicit):
    owner = rf"(?P<owner>{_owner_pattern(target)})" + ("?" if implicit else "")
    time = rf"(?P<time>{_TIME})"
    modal = rf"(?P<modal>{_MODAL})"
    time_after = rf"(?P<time_after>{_TIME})"
    modal_after = rf"(?P<modal_after>{_MODAL})"
    metric_time = rf"(?P<metric_time>{_TIME})"
    scope = rf"(?P<scope>{_SCOPE})"
    noun_scope = rf"(?P<noun_scope>{_NOUN_SIDE})"
    detail = rf"(?P<detail>(?:(?:{_DETAIL})){{0,3}})"
    heads = (
        rf"{modal}?{time}?{scope}?{owner}{time_after}?的?",
        rf"{time}?{modal}?{scope}?{owner}{time_after}?的?",
        rf"{time}?{scope}?{owner}{time_after}?{modal}?的?",
    )
    patterns = []
    quantity = r"\d+(?:\.\d+)?"
    range_amount = rf"{quantity}(?:[-–—~～至到]){quantity}(?:元/吨|元/公吨)"
    metrics = list(_metrics(topic))
    level_nouns = {
        "supply": "产量|日产量|排产量|产销量|发运量|到港量|进口量|出口量",
        "demand": "需求量|消费量|表观消费量",
        "inventory": "库存量?|仓单量|仓单",
        "cost_profit": "加工费|生产成本|单位利润",
    }
    metrics.append(Metric("forecast_level", level_nouns[topic], "达到|为|维持在|保持在", "unknown"))
    if topic == "cost_profit":
        metrics.append(Metric("fee_band", "加工费", "在|维持在|运行在", "range"))
    for entry in metrics:
        if implicit and not entry.noun:
            continue
        for head in heads:
            noun = rf"{noun_scope}?(?:{entry.noun})" if entry.noun else ""
            tails = (
                rf"{metric_time}?{modal_after}?{detail}(?P<predicate>{entry.predicates})(?P<amount>[^，,；;]*)",
                rf"(?:有|存|存在)?{detail}(?P<predicate>{entry.predicates})(?:预期|的预期|可能)(?P<amount>)",
            )
            if entry.name == "fee_band":
                tails = (rf"{metric_time}?{modal_after}?{detail}(?P<predicate>{entry.predicates})(?P<amount>{range_amount})(?:区间|范围)(?:内)?(?:波动|运行|震荡)",)
            elif entry.name == "forecast_level":
                tails = (rf"{metric_time}?{modal_after}?{detail}(?P<predicate>{entry.predicates})(?P<amount>.+)",)
            for tail in tails:
                patterns.append((entry, re.compile(rf"{head}{noun}{tail}")))
    return patterns


def _predicate_kind(metric, predicate):
    if metric.name == "forecast_level":
        return "level_held" if predicate in {"维持在", "保持在"} else "level_forecast"
    if metric.name == "fee_band":
        return "band_retained" if predicate == "维持在" else "band_forecast"
    if predicate == "高企":
        return "high_level"
    if predicate in {"疲弱", "偏弱", "低迷", "较弱", "乏力", "不振"}:
        return "weak_level"
    if metric.name == "balance":
        if predicate in {"过剩", "供大于求", "供强需弱", "供过于求"}:
            return "surplus"
        if predicate in {"收紧", "趋紧"}:
            return "tightening"
        if predicate in {"紧缺", "短缺"}:
            return "shortage"
        return "tight" if metric.direction == "tight_or_draw" else "loose"
    return "movement"


def _parse(text, topic, target, *, implicit=False):
    if not 4 <= len(text) <= 112 or _ATTRIBUTION.search(text):
        return set()
    text = _CLAUSE_LEAD.sub("", text, count=1)
    condition = ""
    premise = ""
    if condition_match := _CONDITION.match(text):
        condition = condition_match["condition"]
        if _CONDITION_INNER.search(condition):
            return set()
        text = text[condition_match.end():]
    elif frame_match := _FRAME.match(text):
        premise = frame_match["background"]
        premise = re.sub(rf"^(?:{_owner_pattern(target)})(?=需求预期)", "", premise)
        premise = re.sub(r"[，,、]|且", "", premise)
        frame_period = frame_match["period"] or ""
        text = text[frame_match.end():]
        if frame_period:
            text = frame_period + text
    elif causal_match := _CAUSAL.match(text):
        premise = causal_match["context"]
        if _CONDITION_INNER.search(premise) or not _CONTEXT_PHYSICAL.search(premise) or _MARKET.search(premise):
            return set()
        text = text[causal_match.end():]
    if _NEGATION.search(text) or re.search(r"若|如果|一旦|假如|[，,；;]", text):
        return set()
    # The only occurrence of 盘面 admitted is the explicitly named fee, not a
    # futures price. Physical 供需 and inventory verbs never imply a market call.
    if _MARKET.search(text.replace("盘面加工费", "加工费")) or _MARKET.search(condition):
        return set()
    structures = set()
    named_label = re.match(rf"^(?:【(?P<bracket>{_owner_pattern(target)})】|(?P<owner>{_owner_pattern(target)})[:：])", text)
    external_name = (named_label["owner"] or named_label["bracket"]) if named_label else ""
    if named_label:
        text = text[named_label.end():]
    for metric, pattern in _patterns(topic, target, implicit or bool(external_name)):
        match = pattern.fullmatch(text)
        if not match:
            continue
        groups = match.groupdict()
        markers = {groups.get("modal_after"), groups["modal"]} - {None}
        if not groups["amount"]:
            if text.endswith("预期"):
                markers.add("预期")
            elif text.endswith("可能"):
                markers.add("可能")
        periods = {item for key in ("time", "time_after", "metric_time") if (item := groups.get(key))}
        if len(periods) > 1:
            continue
        period = next(iter(periods), "")
        if not markers and period not in _PAST_TIME | _FUTURE_TIME:
            continue
        amount = groups["amount"] or ""
        if amount and metric.name != "fee_band" and not _COMPARISON_SUFFIX.fullmatch(amount):
            continue
        if amount and metric.name != "fee_band" and (
            "百分点" in amount or ("元/吨" in amount and topic != "cost_profit")
            or (metric.name == "forecast_level" and "%" in amount)
        ):
            continue
        if metric.name == "fee_band":
            low, high = map(Decimal, re.findall(r"\d+(?:\.\d+)?", amount))
            if low >= high:
                continue
        if amount and metric.direction == "flat":
            continue
        if metric.name == "forecast_level" and not markers:
            continue
        structures.add(Structure(
            metric.name, metric.direction, _predicate_kind(metric, groups["predicate"]),
            groups["owner"] or external_name,
            ("observed_change" if not markers and period in _PAST_TIME else
             "possible" if markers & _WEAK_MODAL else "forecast"),
            period, groups["scope"] or "", groups.get("noun_scope") or "",
            groups["detail"], amount, condition, premise,
        ))
    return structures


def _sentence(quote, evidence):
    source = _text(evidence.get("matched_text"))
    if source.count(quote) != 1 or _SENTENCE.search(quote):
        return "", ""
    prefix, _, suffix = source.partition(quote)
    left = _SENTENCE.split(prefix)[-1]
    right = _SENTENCE.split(suffix, maxsplit=1)[0]
    after = _SENTENCE.split(suffix, maxsplit=1)
    next_clause = _SENTENCE.split(after[1], maxsplit=1)[0] if len(after) > 1 else ""
    return left + quote + right, next_clause


_FULL_CAUSE = re.compile(r"^(?:伴随|随着|由于|受|考虑到)(?:[^。！？；;]{4,95})$")
_INVENTORY_TAIL = re.compile(
    r"^(?P<period>本周|当周|上周)(?:厂家|企业|样本企业|社会|商业|工厂)库存(?:为|达到)"
    r"\d+(?:\.\d+)?(?P<unit>万吨|吨|万重箱|重箱)[，,]"
    r"较上周(?P<change>下降|回落|减少|增加|回升|上升)\d+(?:\.\d+)?(?P=unit)"
    r"(?:[，,](?:年同比|月同比|月环比|同比|环比|月)(?:增幅|降幅|增加|减少|下降|上升)"
    r"[+−-]?\d+(?:\.\d+)?%){0,2}$"
)
_MONITOR = re.compile(r"^(?:继续|持续|仍需)?关注(?:[^。！？；;]{4,35})$")
_CONTEXT_STOP = re.compile(
    r"但|不过|然而|同时|反之|如果|若|一旦|除非|假设|否则|取决于|不及|未必|受制于|不排除|"
    r"相比|好于|弱于|强于|偏强运行|偏弱运行|高位运行|低位运行|震荡运行|跟随"
)


def scoped_structure(full, original, topic, target):
    """Prove the named original predicate, retaining every surrounding clause."""
    direct = _parse(full, topic, target, implicit=False)
    if direct:
        return direct
    if not full or full.count(original) != 1 or len(full) > 160:
        return set()
    before, _, after = full.partition(original)
    if (before and before[-1] not in "，,；;") or (after and after[0] not in "，,；;"):
        return set()
    premise = before.rstrip("，,；;")
    tail = after.lstrip("，,；;")
    contextual = [text for text in (premise, tail) if text]
    if not contextual or any(
        _CONTEXT_STOP.search(text) or _ATTRIBUTION.search(text) or _MARKET.search(text)
        or not _CONTEXT_PHYSICAL.search(text)
        for text in contextual
    ):
        return set()
    if premise and _FORWARD_CUE.search(premise) and not _FULL_CAUSE.fullmatch(premise):
        return set()
    parsed = _parse(original, topic, target, implicit=False)
    if not tail or _MONITOR.fullmatch(tail):
        return parsed
    inventory_tail = _INVENTORY_TAIL.fullmatch(tail)
    if not inventory_tail or premise or len(parsed) != 1:
        return set()
    item, = parsed
    sign = "tight_or_draw" if inventory_tail["change"] in {"下降", "回落", "减少"} else "loose_or_build"
    if (
        item.metric != "stock" or item.modal != "observed_change" or item.direction != sign
        or item.time != inventory_tail["period"] or item.time not in {"本周", "当周"}
    ):
        return set()
    return parsed


def _period(text):
    return re.sub(r"(?<=\d)月份$", "月", text)


def _condition_agrees(source, stated):
    if source == stated:
        return True
    if not source or not stated:
        return False
    # Keep the source's bounded quarter and exact condition. A summary can
    # have dropped only the leading quarter, or used 继续/持续 interchangeably.
    source = source.replace("持续", "继续")
    stated = stated.replace("持续", "继续")
    stripped = re.sub(r"^[一二三四]季度", "", source)
    return stated in {source, stripped}


def _same_meaning(source, stated):
    modal_agrees = source.modal == stated.modal or (source.modal == "possible" and stated.modal == "forecast")
    return (
        modal_agrees
        and _condition_agrees(source.condition, stated.condition)
        and (source.metric, source.direction, source.predicate_kind, _period(source.time), source.premise)
        == (stated.metric, stated.direction, stated.predicate_kind, _period(stated.time), stated.premise)
        and stated.scope in {"", source.scope}
        and stated.noun_scope in {"", source.noun_scope}
        and (stated.amount == source.amount if source.metric in {"fee_band", "forecast_level"}
             else stated.amount in {"", source.amount})
        and stated.details in {"", source.details}
    )


def screen(row):
    if row.get("diagnostics") != [DIAGNOSTIC] or row.get("topic_slot") not in _TOPICS:
        return "outside_target_diagnostic_or_topic"
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE:
        return "not_native_source"
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return "unknown_product"
    if (
        row.get("attribution_kind") != "author" or row.get("assertion_role") != "forecast_or_view"
        or row.get("stance_type") != "fundamental_driver" or row.get("strategy_action") not in {None, "none"}
        or row.get("price_level") not in {None, "unknown"} or any(row.get(k) for k in (
            "contract", "entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg",
        ))
    ):
        return "outside_author_fundamental_forecast"
    quote = _text(row.get("quote")).rstrip("。！？!?")
    statement = _text(row.get("statement")).rstrip("。！？!?")
    if not quote or not statement or not _PHYSICAL_CUE.search(quote) or len(quote) > 112:
        return "outside_single_physical_predicate"
    if _MARKET.search(quote.replace("盘面加工费", "加工费")) or _MARKET.search(statement.replace("盘面加工费", "加工费")):
        return "market_conclusion_or_price_effect"
    if not _FORWARD_CUE.search(quote + statement):
        return "missing_forward_anchor"
    if not re.search(_owner_pattern(target), _text(evidence.get("matched_text"))):
        return "owner_missing_from_bound_source"
    return "candidate"


def _author_anchor(name, pages):
    if not name:
        return {}
    name = _text(name)
    cover = pages.get(1, {})
    byline = re.compile(rf"^(?:(?:分析师|研究员|作者|撰写人|研究院|研究团队)[:：])?{re.escape(name)}$")
    for block in cover.get("blocks", ()):
        lines = (block.get("text") or "").splitlines()
        if block.get("bbox") and block["bbox"][1] < .25 and any(byline.fullmatch(_text(line)) for line in lines):
            evidence = bind_quote_to_page(block["text"].strip(), cover)
            if evidence and evidence.get("bboxes"):
                return {"quote": block["text"].strip(), "evidence": evidence}
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,20}(?:研究院|研究所|金融研究所)", name):
        return None
    publisher = re.sub(r"(?:研究院|金融研究所|研究所)$", "", name)
    for number in sorted(pages, reverse=True)[:4]:
        page = pages[number]
        text = _text(page.get("text")) or _text("\n".join(block["text"] for block in page.get("blocks", ())))
        quoted_name = re.compile(rf"注明出处为[“\"]{re.escape(name)}[”\"]")
        publisher_label = publisher + "有限公司版权所有"
        if "免责声明" not in text or not quoted_name.search(text) or publisher_label not in text:
            continue
        note = quoted_name.search(text)[0]
        anchors = []
        for normal in (note, publisher_label):
            literal = _literal_span(normal, page)
            proof = bind_quote_to_page(literal, page) if literal else None
            if not proof or proof["source_kind"] not in _NATIVE or not proof.get("bboxes"):
                break
            anchors.append({"quote": literal, "evidence": proof})
        if len(anchors) == 2:
            return {"publisher": publisher, "copyright_anchors": anchors}
    return None


def analyze(row, evidence, page, pages):
    status = screen({**row, "evidence": evidence})
    if status != "candidate":
        return status, None
    if row["page_number"] != page.get("page_number") or pages.get(row["page_number"]) != page:
        return "inactive_page", None
    original = _proof(row, page, evidence)
    if not original:
        return "original_binding_not_unique", None
    quote = _text(row["quote"]).rstrip("。！？!?")
    bound_window = _window(row, original, page)
    if not bound_window:
        return "native_sentence_window_not_unique", None
    _, left, right = map(_text, bound_window)
    whole_binding = {"matched_text": left + quote + right}
    full, next_clause = _sentence(quote, whole_binding)
    context = _preceding_native_context(page, original, left)
    if not left and context and context.endswith(("，", ",", "：", ":")) and re.search(
        r"若|如果|一旦|但|不过|据|表示|报道|认为|预计|预期|价格|走势", context,
    ):
        return "condition_or_attribution_in_prior_block", None
    if not full:
        return "cannot_rebuild_one_sentence", None
    if _MARKET.search(full.replace("盘面加工费", "加工费")) or (
        re.match(r"(?:因而|因此|这将|从而|对此|预计对|对其|其价格|由此|故)", next_clause)
        and _MARKET.search(next_clause)
    ):
        return "market_conclusion_or_price_effect", None
    target = PRODUCT_SYNONYMS.get(row["target_product"], row["target_product"])
    if set(detect_page_products({"text": full})) - {target}:
        return "multi_product_context", None
    source_structures = scoped_structure(full, quote, row["topic_slot"], target)
    if len(source_structures) != 1:
        return "named_predicate_shape_unproved", None
    source, = source_structures
    if source.modal == "observed_change" and (
        row.get("kind") != "viewpoint" or source.condition or source.premise
    ):
        return "physical_observation_not_forecast", None
    statement = _text(row["statement"]).rstrip("。！？!?")
    choices = _parse(statement, row["topic_slot"], target, implicit=True)
    matching = {item for item in choices if _same_meaning(source, item)}
    if not matching:
        return "statement_scope_tense_or_polarity_differs", None
    if any(row.get(k) for k in ("horizon_start", "horizon_end")):
        return "horizon_not_explicitly_verified", None
    horizons = _text(row.get("horizon_text"))
    bucket = row.get("horizon_bucket")
    known_bucket = {
        "昨日": "daily", "昨夜": "daily", "本周": "short_term", "下周": "short_term",
        "短期": "short_term", "短期内": "short_term", "中期": "medium_term",
        "长期": "long_term", "中长期": "long_term",
    }.get(source.time)
    horizon_fields = {}
    if not source.time:
        if horizons:
            return "horizon_not_explicitly_verified", None
        horizon_fields["horizon_bucket"] = "unspecified"
    elif horizons and _period(horizons) != _period(source.time):
        # The summary and source already agree on the printed period; the
        # independently generated horizon must not add a conflicting period.
        horizon_fields.update(horizon_text=source.time, horizon_bucket=known_bucket or "unspecified")
    elif not horizons:
        horizon_fields.update(horizon_text=source.time, horizon_bucket=known_bucket or "unspecified")
    elif known_bucket and bucket != known_bucket:
        horizon_fields["horizon_bucket"] = known_bucket
    old_condition = _text(row.get("condition_text"))
    if old_condition and not _condition_agrees(source.condition, re.sub(r"^(?:若|如果|一旦|假如)", "", old_condition)):
        return "condition_not_explicitly_verified", None
    author_anchor = _author_anchor(row.get("attribution_name"), pages)
    if author_anchor is None:
        return "author_name_not_verified_in_header_or_copyright", None
    subject = _text(row["subject"])
    if _MARKET.search(subject.replace("盘面加工费", "加工费")) or set(detect_page_products({"text": subject})) - {target}:
        return "structured_subject_has_different_claim", None

    span = _literal_span(full, page)
    if not span:
        return "actual_sentence_not_verbatim_in_native_route", None
    proof = _proof({**row, "quote": span}, page)
    if not proof or proof["source_kind"] not in _NATIVE:
        return "full_sentence_not_uniquely_rebound", None
    retained = retained_driver_fields(row, full)
    compatible = {"tight_or_draw": {"tight_or_draw", "down"}, "loose_or_build": {"loose_or_build", "up"}}
    metric_direction = row.get("metric_direction")
    if metric_direction not in compatible.get(source.direction, {source.direction}):
        metric_direction = source.direction
    fields = {
        "quote": span, "statement": re.sub(r"\s+", "", span) + "。",
        "metric_direction": metric_direction, "direction": "unknown",
        "price_direction": None, "price_implication": "unknown",
        "condition_text": source.condition or None, **retained, **horizon_fields,
    }
    return "proved", {
        "fields": {key: value for key, value in fields.items() if row.get(key) != value},
        "evidence": proof, "source_span": span, "rule": "named_single_physical_forecast",
        "rule_version": VERSION, "structure": source.__dict__, "author_anchor": author_anchor,
    }


def decision(row, evidence, page, pages):
    return analyze(row, evidence, page, pages)[1]
