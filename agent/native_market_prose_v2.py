"""Replay named price judgments and price effects in native causal prose."""

from functools import lru_cache
import re

from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import _DRIVER_TOPIC, _NATIVE, _proven_quote, _table_contaminated
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_direction_claims import _continues_previous_page
from .native_driver_eligibility import eligible_state
from .native_scope_binding import product_scope
from .native_claim_bylines import _visible
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-market-prose-v2"
_END = "。！？!?"
_UNIT = re.compile(r"[。！？!?；;]")
_CLAUSE = re.compile(r"[，,]")
_TIME = r"短期内|短期|中长期|中期|长期|近端|远期|近期|后续|后期|后市|未来|下周|本周|[一二三四]季度|[上下]半年|(?:1[0-2]|[1-9])月份?"
_FORECAST = r"我们预计|我们判断|我们认为|预计|预判|大概率|有望|或将|料将|料仍|仍将|将会|可能|恐将|倾向于|仍会|或|将"
_PERIODS = {"短期": "short_term", "短期内": "short_term", "下周": "short_term", "近期": "short_term",
            "中期": "medium_term", "长期": "long_term", "中长期": "long_term", "远期": "long_term"}
_FORWARD_PERIOD = re.compile(r"短期内|短期|中长期|中期|长期|近端|远期|后续|后期|后市|未来|下周")
_TIME_FRAME = re.compile(rf"^(?:(?:[1-9]|[一二三四五六七八九十])、)?(?:但|从)?(?P<period>{_TIME})(?:来看|而言|展望|来看待|观察)?$")
_CONDITION = re.compile(r"^(?:若|如果|一旦|倘若|只要|在)[^，,。；;]{3,65}$")
_CONDITION_CUE = re.compile(r"若|如果|一旦|倘若|除非|只有|只要|否则|取决于|前提(?:下|是)|在[^，,。]{2,40}(?:情况下|条件下)")
_TURNS = re.compile(r"^(?:但|不过|然而|反之|相反|否则|若|如果|一旦|倘若|只有|除非|与此同时|一方面|另一方面)")
_ATTRIBUTION = re.compile(
    r"(?:据|根据)[^，,。]{1,40}(?:数据|报告|统计|预测|预计|透露|消息)|"
    r"市场(?:预计|预期|认为)|业内(?:人士|预计|预期)|表示|称[:：，,]|透露|外媒|援引|报道|"
    r"(?<!我们)认为|[“”「」]|(?<!我们)判断[:：]"
)
_NEGATED = re.compile(r"不(?:会|再|是|可能|足以|一定|能|具备)|无(?:法|力)|未(?:必|能|见明显|对)|并非|尚(?:未|不能)|难(?:以|有)|"
                      r"从未|不足|未有|或无|没有|可能性较低|空间不足")
_TRADE = re.compile(r"买入|卖出|止盈|止损|做多|做空|逢高|逢低|轻仓|重仓|空单|多单|可介入|配仓|套保|建议|策略[:：]")
_CONTRACT = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,3}[0-9]{3,4})(?![A-Za-z0-9])|主力合约|[0-9]{1,2}月合约|近月合约|远月合约")
_PAST = re.compile(r"昨日|昨夜|上周|上月|去年|收盘|收报|夜盘|盘中|截至|已经|曾经|一度|本周以来")
_PREMISE = re.compile(r"供给|供应|产量|产能|减产|增产|检修|投产|复产|开工|到港|进口|需求|消费|订单|采购|库存|累库|去库|仓单|利润|成本|政策|关税|宏观|情绪|资金|旺季|淡季")
_TOPICS = {
    "supply": re.compile(r"供给|供应|产量|产能|减产|增产|检修|投产|复产|开工|进口|到港"),
    "demand": re.compile(r"需求|消费|订单|采购|备货|成交"),
    "inventory": re.compile(r"库存|累库|去库|仓单"),
    "cost_profit": re.compile(r"利润|成本|加工费"),
    "policy": re.compile(r"政策|关税|配额|税率|制裁"),
}
_LINK = re.compile(r"(?P<link>有望|或将|预计|可能|料将|将|或)?(?:进一步|持续|一定程度上)?"
                   r"(?:使得|促使|导致|带动|推动|驱动|压制|支撑|拖累|令|提振|限制|抑制|制约|从而|因此|因而|则)")
_EFFECT_CUE = re.compile(r"支撑|压制|拖累|提振|利多|利空|利好|施压|承压|受限|限制|抑制|制约|压力|空间有限")
_OTHER_PRICE = re.compile(r"价格|期价|现货价|盘面|估值|[铜锌铝铅镍锡钢油糖猪蛋麦]价|"
                          r"(?:期货|现货)(?:上涨|下跌|下行|上行|反弹|走弱|走强|震荡)|"
                          r"(?<!累)(?:涨价|跌价)|上行空间|下行空间|偏强走势|偏弱走势")
_SUBJECT_MARKET = r"期货价格|期货盘面|现货价格|现货价|市场价格|盘面价格|期价|期货|盘面|价格|价|报价|走势"
_IMPLICIT_MARKET = r"期货价格|期货盘面|现货价格|现货价|市场价格|盘面价格|期价|盘面|绝对价格|价格|行情"
_HEAD_LABEL = re.compile(r"^(?:(?:【|\[)(?:期货|期价|盘面|价格)(?:走势|观点|展望|判断)(?:】|\])|(?:期货|期价|盘面|价格)(?:走势|观点|展望|判断)[:：])")
_RISK_OWNER = re.compile(r"(?:上游|下游|竞品|原料|加工费|现货利润|替代|矿端|矿价|焦化|价差|基差|升贴水)(?:价格|盘面|承压|支撑|偏强|偏弱)")
_STRONG = {
    "up": r"震荡(?:偏强|走强|上行|上涨)|偏强(?:震荡|运行)?|企稳(?:回升|反弹)|震荡后回升|走强|上行|上涨|走高|抬升|回升|反弹|上移",
    "down": r"震荡(?:偏弱|走弱|下行|下跌)|偏弱(?:震荡|运行)?|承压(?:下跌|下行|走弱|回落)|下行|下跌|走低|走弱|下探|回落|回调|下挫|下移",
    "range": r"高位窄幅震荡|低位窄幅震荡|(?:高位|低位|宽幅|窄幅|区间|横盘)?震荡|区间波动|横盘整理|横盘",
    "flat": r"持稳|持平|平稳运行|维持稳定|保持稳定",
}
_SIDES = {"up": "bullish", "down": "bearish", "range": "range", "flat": "neutral"}
_MODIFIERS = r"持续|继续|仍然|依然|整体|进一步|大幅|小幅|阶段性|相对|逐步|偏|以|呈现|有望|维持|延续|保持|有所|表现为|进入|趋于|倾向于|呈|重回|随之"
_TAIL = r"(?:运行|走势|态势|趋势|格局|阶段|整理|为主|的格局|概率较大|概率偏高|的概率较大){0,3}"
_LINKED = re.compile(r"(?:因[^，,。；;]{2,26}而|受[^，,。；;]{2,28}影响|在[^，,。；;]{2,20}(?:背景|格局|压力|支撑)下|在震荡中|"
                     r"跟随(?:成本(?:端)?|原料|外盘|情绪|供需转松)|在[0-9.]{1,10}(?:至|~|—|-)[0-9.]{1,10}(?:元/吨|元|点)?(?:之间|区间内|附近))")
_QUALIFIED_EFFECT = r"部分|一定程度的|一定的|一定|一定程度上|较强的|较强|有限的|明显的|明显|阶段性的|阶段性|边际|短暂的|暂时的|暂时"
_MECHANISM = r"提供|形成|构成|带来|给予|产生|呈现"
_LOCATIONS = r"(?:国内|海外|区内|港口|内盘|外盘|华东|华北|华南|西南|西北)?"
_AMBIGUOUS_MARKET = re.compile(r"美豆|马棕|伦(?:铜|铝|锌|铅|镍|锡)|(?<![A-Za-z])(?:LME|CBOT|COMEX)(?![A-Za-z])", re.I)
_BARE_DIRECT = re.compile(r"震荡.{0,2}|(?:高位|低位|窄幅|宽幅|区间)震荡|横盘(?:整理)?|反弹|上涨|下跌|承压下行")
_HEADING = re.compile(r"^[◆●■]*(?:核心观点|行情展望|行情研判|展望后市|主要逻辑|观点|基本面|市场逻辑|结论)[:：]")
_HEADER = re.compile(r"^(?:【(?:行情展望|行情研判|逻辑分析|观点|市场逻辑)】|(?:整体来看|综上所述|总体而言|总体来看)[：:])")
_ALTERNATE_CALL = re.compile(
    rf"(?:{_TIME}|{_FORECAST})[^，,。；;]{{0,18}}(?:震荡|反弹|下探|回落|走强|走弱|上涨|下跌|承压)"
)
_OTHER_EFFECT = re.compile(r"(?:支撑|压制|利好|利空|提振|拖累|限制).{0,14}(?:价格|价|盘面)|"
                           r"(?:价格|价|盘面).{0,14}(?:支撑|压制|利好|利空|提振|承压)")
_OLD_STATUSES = {"fundamental_driver", "price_outlook", "risk_watch"}


def _eligible(row):
    return (
        eligible_state(row) and row.get("stance_type") in _OLD_STATUSES and row.get("topic_slot") in _DRIVER_TOPIC
        and row.get("attribution_kind") == "author" and row.get("assertion_role") == "forecast_or_view"
        and row.get("strategy_action") in {None, "none"}
        and not any(row.get(key) for key in (
            "contract", "entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg", "horizon_start", "horizon_end",
        ))
    )


def _target(row):
    target = row.get("target_product")
    return PRODUCT_SYNONYMS.get(target, target)


@lru_cache(maxsize=512)
def _grammar(target, implicit=False):
    owner = rf"(?:{_owner_pattern(target)})"
    direct_owner = rf"(?P<owner>{owner})(?P<market>{_SUBJECT_MARKET})?"
    market = rf"(?P<priced>{_LOCATIONS}{owner}(?:{_SUBJECT_MARKET}))"
    named_product = rf"(?P<priced>{_LOCATIONS}{owner}(?:{_SUBJECT_MARKET})?)"
    if implicit:
        direct_owner = rf"(?P<owner>)(?P<market>{_IMPLICIT_MARKET})"
        market = rf"(?P<priced>{_IMPLICIT_MARKET})"
    mode = rf"(?:(?P<modal>{_FORECAST}))?"
    time = rf"(?:(?P<period>{_TIME}))?"
    mode_tail = rf"(?:(?P<tail_modal>{_FORECAST}))?"
    time_tail = rf"(?:(?P<tail_period>{_TIME}))?"
    scope = rf"(?:(?P<linked>{_LINKED.pattern}))?"
    predicates = "|".join(f"(?P<{direction}>{terms})" for direction, terms in _STRONG.items())
    price = re.compile(
        rf"(?:{time}{mode}|(?P<before_modal>{_FORECAST})(?P<before_period>{_TIME})?){_LOCATIONS}{direct_owner}"
        rf"(?:的)?(?P<center>运行重心|价格中枢|重心|中枢)?{time_tail}{mode_tail}{scope}"
        rf"(?:(?:{_MODIFIERS})){{0,4}}(?:{predicates}){_TAIL}", re.I,
    )
    time_after = rf"(?:(?P<after_period>{_TIME}))?"
    more = rf"(?:(?:进一步|仍有|仍然|继续|持续|一定程度上|阶段性|明显|仍|有)){{0,3}}"
    level = rf"(?:{_QUALIFIED_EFFECT})?"
    patterns = (
        ("support", "bullish", rf"{time}{mode}{more}(?:支撑|提振|利好|利多){market}"),
        ("pressure", "bearish", rf"{time}{mode}{more}(?:压制|施压于|拖累|打压|利空){market}"),
        ("support", "bullish", rf"{time}{mode}{more}(?:利好|利多){named_product}"),
        ("pressure", "bearish", rf"{time}{mode}{more}利空{named_product}"),
        ("support", "bullish", rf"{time}{mode}{more}对{named_product}{more}(?:{_MECHANISM}){level}利多"),
        ("pressure", "bearish", rf"{time}{mode}{more}对{named_product}{more}(?:{_MECHANISM}){level}利空"),
        ("support", "bullish", rf"{time}{mode}{more}(?:对|为){market}{time_after}{more}(?:{_MECHANISM}){level}(?:支撑|提振|利多)"),
        ("pressure", "bearish", rf"{time}{mode}{more}(?:对|给){market}{time_after}{more}(?:{_MECHANISM}){level}(?:下行压力|压力|压制|利空)"),
        ("support", "bullish", rf"{time}{mode}{market}{time_after}(?:或|可能|仍将|将)?(?:下方)?{more}(?:获得|得到|受到|存在|有望获得|具备)?{level}支撑"),
        ("pressure", "bearish", rf"{time}{mode}{market}{time_after}(?:或|可能|仍将|将)?{more}(?:面临|存在|受到)?{level}(?:承压(?:运行)?|下行压力|压制)"),
        ("ceiling", "bearish", rf"{time}{mode}{more}(?:限制|抑制|制约|压缩){market}(?:的)?(?:上涨|上行|反弹|走强|上方)(?:空间|幅度|弹性|高度)"),
        ("floor", "bullish", rf"{time}{mode}{more}(?:限制|抑制|制约|压缩){market}(?:的)?(?:下跌|下行|回落|下方)(?:空间|幅度|弹性|深度)"),
        ("ceiling", "bearish", rf"{time}{mode}{market}{time_after}(?:的)?(?:上涨|上行|反弹|上方)(?:空间|幅度|高度)(?:或|可能)?(?:有限|受限|受到限制)"),
        ("floor", "bullish", rf"{time}{mode}{market}{time_after}(?:的)?(?:下跌|下行|回落|下方)(?:空间|幅度|深度)(?:或|可能)?(?:有限|受限|受到限制)"),
        ("ceiling", "bearish", rf"{time}{mode}{market}{time_after}(?:的)?(?:上涨|上行|反弹)(?:高点|高度|幅度|空间)(?:或|可能)?(?:有限|受限|受到限制)"),
        ("support", "bullish", rf"{time}{mode}{more}(?:构建|夯实|托住){market}(?:下方|底部)(?:支撑|重心)"),
        ("support", "bullish", rf"{time}{mode}{more}(?:对|对于){market}{time_after}(?:的)?(?:下方|底部)?支撑(?:作用|力度)?(?:仍在|依然存在|仍较强|较为明显|明显增强|继续增强|有所增强)"),
        ("pressure", "bearish", rf"{time}{mode}{more}(?:对|对于){market}{time_after}(?:的)?(?:上方)?(?:压制|压力)(?:仍在|依然存在|仍较强|较为明显|明显加大|继续加大|有所增强)"),
        ("support", "bullish", rf"{time}{mode}{market}{time_after}(?:下方|底部)(?:仍|或|依然)?(?:存在|具有|有|受到){level}支撑"),
        ("pressure", "bearish", rf"{time}{mode}{market}{time_after}(?:上方)?(?:预计|仍|可能)?(?:面临|存在|受到){level}(?:压力|压制)"),
        ("support", "bullish", rf"{time}{mode}{more}(?:对|对于|为){time_after}{market}{more}(?:{_MECHANISM}){level}(?:底部|下方)?支撑"),
    )
    if implicit:
        patterns = (*patterns,
            ("ceiling", "bearish", rf"{time}{mode}{more}(?:限制|抑制|制约|压缩)(?P<priced>)(?:进一步)?(?:上涨|上行|反弹|上方)(?:空间|高点|高度|幅度)"),
            ("floor", "bullish", rf"{time}{mode}{more}(?:限制|抑制|制约|压缩)(?P<priced>)(?:进一步)?(?:下跌|下行|回落|下方)(?:空间|深度|幅度)"),
        )
    effects = tuple((kind, side, re.compile(pattern + "$", re.I)) for kind, side, pattern in patterns)
    return price, effects


def _effect_prefix(prefix):
    if not prefix:
        return True
    return (
        len(prefix) >= 3 and bool(_PREMISE.search(prefix) or _CONDITION.search(prefix))
        and not (_NEGATED.search(prefix) or _PAST.search(prefix) or _OTHER_PRICE.search(prefix)
                 or _EFFECT_CUE.search(prefix) or _ATTRIBUTION.search(prefix))
    )


def _period(values):
    distinct = {value for value in values if value}
    return next(iter(distinct)) if len(distinct) == 1 else None


def _direct(clause, pattern):
    tries = [(clause, "", None)]
    for link in _LINK.finditer(clause):
        left = clause[:link.start()]
        if _effect_prefix(left):
            tries.append((clause[link.end():], left, link))
    for core, left, link in tries:
        match = pattern.fullmatch(core)
        if not match:
            continue
        data = match.groupdict()
        direction = next(key for key in _STRONG if data[key])
        market, signal = data["market"] or "", data[direction]
        if bool(data["center"]) != (signal in {"上移", "下移"}):
            continue
        if data["linked"] and _NEGATED.search(data["linked"]):
            continue
        explicit = bool(market or data["center"])
        if not explicit and not _BARE_DIRECT.fullmatch(signal):
            continue
        times = [data["period"], data["before_period"], data["tail_period"]]
        if len(set(filter(None, times))) > 1:
            continue
        modal = "".join(filter(None, (data["before_modal"], data["modal"], data["tail_modal"])))
        if link and link["link"]:
            modal = link["link"] + modal
        price_level = "high" if signal.startswith("高位") else "low" if signal.startswith("低位") else "unknown"
        return {"kind": "direction", "direction": direction, "implication": _SIDES[direction],
                "priced": data["owner"] + market, "literal": core, "period": _period(times),
                "modal": modal or None, "price_level": price_level, "prefix": left,
                "has_market": explicit}
    return None


def _effect(clause, patterns):
    choices = []
    for kind, side, pattern in patterns:
        for match in pattern.finditer(clause):
            prefix = clause[:match.start()]
            if not _effect_prefix(prefix) or _NEGATED.search(match[0]):
                continue
            data = match.groupdict()
            times = [data["period"], data.get("after_period")]
            if len(set(filter(None, times))) > 1:
                continue
            choices.append((match.start(), {"kind": kind, "direction": None, "implication": side,
                            "priced": data["priced"], "literal": match[0], "period": _period(times),
                            "modal": data["modal"], "price_level": "unknown", "prefix": prefix,
                            "has_market": True}))
    return min(choices, key=lambda item: item[0])[1] if choices else None


def _condition_and_period(lead, parsed):
    condition = None
    times = [parsed["period"]]
    for i, clause in enumerate(lead):
        if i <= 1 and (frame := _TIME_FRAME.fullmatch(clause)):
            times.append(frame["period"])
            continue
        if _CONDITION_CUE.search(clause):
            if condition or not _CONDITION.fullmatch(clause) or len(_CONDITION_CUE.findall(clause)) != 1:
                return None
            condition = clause
    if len(set(filter(None, times))) > 1:
        return None
    if not any(times) and lead and not condition and not any(_TURNS.match(c) for c in lead[1:]):
        first = re.match(rf"(?:(?:[1-9]|[一二三四五六七八九十])、)?(?:预计)?(?P<period>{_TIME})", lead[0])
        if first and _PREMISE.search(lead[0]) and (parsed["modal"] or _FORWARD_PERIOD.fullmatch(first["period"])):
            times.append(first["period"])
    return condition, _period(times)


def _same_price_clause(clause, target):
    text = _HEADING.sub("", _HEADER.sub("", clause))
    text = re.sub(r"^(?:因此|因而|从而|则|综上|综合来看|总体来说|整体来看)[：:]?", "", text)
    if not text or _ATTRIBUTION.search(text) or _TRADE.search(text) or _CONTRACT.search(text):
        return None
    price, effects = _grammar(target)
    if parsed := _direct(text, price) or _effect(text, effects):
        return {**parsed, "needs_scope": False}
    if _RISK_OWNER.search(text):
        return None
    price, effects = _grammar(target, True)
    if parsed := _direct(text, price) or _effect(text, effects):
        if set(detect_page_products({"text": parsed["literal"]})):
            return None
        return {**parsed, "needs_scope": True}
    if _HEAD_LABEL.match(text):
        # The exact printed label supplies the price subject; the same-page
        # product label must still be proved during PDF binding.
        phrase = _HEAD_LABEL.sub("", text)
        head = _grammar(target, True)[0]
        if parsed := _direct("价格" + phrase, head):
            return {**parsed, "literal": text, "needs_scope": True, "heading": True}
    return None


def _negative_or_competing(piece, target):
    if _CONDITION_CUE.search(piece) or _ATTRIBUTION.search(piece) or _TRADE.search(piece) or _CONTRACT.search(piece):
        return True
    if _OTHER_EFFECT.search(piece):
        return True
    if not _OTHER_PRICE.search(piece):
        return False
    products = set(detect_page_products({"text": piece}))
    return not (_PAST.search(piece) and products and target not in products)


def _unit(sentence, target, *, fragment=False):
    clauses = _CLAUSE.split(sentence)
    hits = [(i, value) for i, clause in enumerate(clauses) if (value := _same_price_clause(clause, target))]
    if len(hits) != 1:
        return None
    (index, parsed), = hits
    priced = parsed["priced"]
    if _AMBIGUOUS_MARKET.search(priced) or set(detect_page_products({"text": priced})) - {target}:
        return None
    if target == "铸造铝合金" and "铝合金" in priced and "铸造" not in priced:
        return None
    prefix = parsed.pop("prefix")
    lead = [*clauses[:index], *([prefix] if prefix else [])]
    tail = clauses[index + 1:]
    meta = _condition_and_period(lead, parsed)
    if meta is None:
        return None
    condition, period = meta
    if any(_negative_or_competing(c, target) for c in lead if c != condition):
        return None
    if condition and not _PREMISE.search(condition):
        return None
    if any(_negative_or_competing(c, target) or _TURNS.match(c) or _ALTERNATE_CALL.search(c) for c in tail):
        return None
    if any(_PAST.search(c) for c in lead) and not parsed["modal"]:
        return None
    if parsed["needs_scope"]:
        tail_text = "，".join(tail)
        tail_mentions = set(detect_page_products({"text": tail_text}))
        if _RISK_OWNER.search(sentence) or tail_mentions and (
            _EFFECT_CUE.search(tail_text) or _OTHER_PRICE.search(tail_text)
        ):
            return None
    if parsed["kind"] == "direction":
        if not condition and not parsed["modal"] and not parsed.get("heading") and not (period and _FORWARD_PERIOD.fullmatch(period)):
            return None
        if not parsed["has_market"] and not parsed["modal"]:
            return None
    elif not any(_PREMISE.search(c) for c in lead):
        # An explicitly priced subject may itself express a support/pressure
        # call. A clipped active verb is only a preflight lead for PDF replay.
        directly_priced = parsed["priced"] and re.match(
            rf"(?:(?:{_TIME}|{_FORECAST})){{0,2}}{re.escape(parsed['priced'])}", parsed["literal"],
        )
        if not directly_priced and not fragment:
            return None
    roles = [topic for topic, pattern in _TOPICS.items() if pattern.search("，".join(lead))]
    return {**parsed, "condition": condition, "period": period, "source_roles": roles, "sentence": sentence}


def _paired_scope(quote, target):
    # Two independent opposed calls can share a literal only when both refer
    # to the same printed market and the connecting contrast is explicit.
    units = _UNIT.split(quote.rstrip(_END))
    if len(units) != 1:
        return None
    contrast = list(re.finditer(r"[，,](?:但|不过|而|另一方面|同时)", units[0]))
    if len(contrast) != 1:
        return None
    mark, = contrast
    first = _unit(units[0][:mark.start()], target)
    second = _unit(units[0][mark.end():], target)
    if not first or not second or {first["implication"], second["implication"]} != {"bullish", "bearish"}:
        return None
    if not first["priced"] or first["priced"] != second["priced"] or first["needs_scope"] != second["needs_scope"]:
        return None
    if first["condition"] != second["condition"] or not first["has_market"] or not second["has_market"]:
        return None
    first_direct = first["kind"] == "direction"
    if (second["kind"] == "direction") != first_direct:
        return None
    return {**first, "kind": "direction_pair" if first_direct else "effect_pair", "direction": None,
            "implication": "two_sided", "period": first["period"] if first["period"] == second["period"] else None,
            "price_level": "unknown", "source_roles": sorted(set(first["source_roles"] + second["source_roles"])),
            "focals": [first, second], "sentence": units[0]}


def _scope(quote, target, *, fragment=False):
    if paired := _paired_scope(quote, target):
        return paired
    units = _UNIT.split(quote.rstrip(_END))
    hits = [(i, value) for i, unit in enumerate(units) if (value := _unit(unit, target, fragment=fragment))]
    if len(hits) != 1:
        return None
    (index, parsed), = hits
    context = units[:index] + units[index + 1:]
    for piece in context:
        cited_fact = (_ATTRIBUTION.search(piece) and not _OTHER_PRICE.search(piece) and not _OTHER_EFFECT.search(piece)
                      and not _ALTERNATE_CALL.search(piece) and not _TRADE.search(piece)
                      and not _CONDITION_CUE.search(piece) and bool(re.search(r"公布|数据|统计", piece)))
        if not cited_fact and (_negative_or_competing(piece, target) or _TURNS.match(piece)):
            return None
    if any(_ALTERNATE_CALL.search(piece) for piece in units[index + 1:]):
        return None
    return parsed


def _window(quote, text):
    if text.count(quote) != 1:
        return None
    before, _, after = text.partition(quote)
    left = re.split(r"[。！？!?]", before)[-1]
    ending = re.match(r"[^。！？!?]*[。！？!?]", after)
    if ending is None and after:
        return None
    result = left + quote + (ending[0] if ending else "")
    return result if len(result) <= 560 else None


def surface(row, products=None):
    if not _eligible(row):
        return "unsupported_row", None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "not_native", None
    target = _target(row)
    if target not in PRODUCT_CATALOG:
        return "unresolved_product", None
    quote = _text(row.get("quote")).rstrip(_END)
    if not 6 <= len(quote) <= 520 or not re.search(r"价|期货|盘面|走势|震荡|下跌|反弹|上涨|利多|利空|利好|支撑|压力|承压|压制", quote):
        return "no_price_prose", None
    if title := re.match(r"^[◆●■▌]?([^：:，,。]{1,12})[：:]", quote):
        titled_products = set(detect_page_products({"text": title[1]}))
        if titled_products and target not in titled_products:
            return "wrong_priced_heading", None
    bound = _text(evidence.get("matched_text"))
    candidates = [quote]
    if extended := _window(quote, bound):
        if extended.rstrip(_END) != quote:
            candidates.insert(0, extended)
    for candidate in candidates:
        parsed = _headline_read(candidate, target) or _scope(candidate, target, fragment=True)
        if not parsed or parsed["literal"] not in quote or any(
            focal["literal"] not in quote for focal in parsed.get("focals", ())
        ):
            continue
        old_condition = _text(row.get("condition_text"))
        if old_condition and old_condition != parsed["condition"]:
            continue
        old_period = _text(row.get("horizon_text"))
        if old_period and not parsed["period"] and not re.fullmatch(_FORECAST, old_period):
            if not any(focal["period"] == old_period for focal in parsed.get("focals", ())):
                continue
        return "surface_candidate", parsed
    return "unresolved_price_scope", None


@lru_cache(maxsize=512)
def _headline_label(target):
    return re.compile(rf"^(?:[◆●■▌])?(?P<name>{_owner_pattern(target)})(?P<market>期货|盘面|期价)?[：:]", re.I)


def _headline_read(text, target):
    label = _headline_label(target).match(text)
    if not label or len(text) > 122 or any(mark in text for mark in "。！？；;"):
        return None
    reading = _unit(text[label.end():], target)
    if not reading and label["market"]:
        body = text[label.end():]
        nested = _direct("价格" + body, _grammar(target, True)[0])
        if nested:
            reading = {**nested, "literal": body, "kind": "direction", "condition": None,
                       "source_roles": [], "needs_scope": True, "sentence": text}
    if not reading:
        return None
    if set(detect_page_products({"text": text})) - {target}:
        return None
    return {**reading, "headline_product": label["name"],
            "priced": label["name"] + ("盘面" if "盘面" in reading["priced"] else "价格"),
            "needs_scope": False}


def _headline_table_overlap(line, page):
    if page.get("inline_view_tables") and not page.get("tables"):
        return True
    a = line["bbox"]
    return any(b and min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])
               for table in page.get("tables", ()) for b in [table.get("bbox")])


def _printed_headline(row, page, physical, archived, initial):
    target = _target(row)
    selected = _text(row["quote"]).rstrip(_END)
    evidence = row["evidence"]
    matches = [line for line in _paper_lines(physical) if line["text"].count(selected) == 1
               and line["bbox"][1] < .36 and _headline_read(line["text"], target)]
    if len(matches) != 1:
        return None
    line, = matches
    # Widening across complete visible heading labels is allowed, but no
    # source from a different table row or a detached product heading is used.
    if _headline_table_overlap(line, page):
        return None
    a = line["bbox"]
    if not any(b[0] <= a[0] + .002 and b[1] <= a[1] + .002 and b[2] >= a[2] - .002 and b[3] >= a[3] - .002
               for b in evidence.get("bboxes", ())):
        return None
    anchors = _visible(physical, [line])
    if not anchors:
        return None
    result = _headline_read(line["text"], target)
    for key in ("literal", "kind", "direction", "implication"):
        if initial[key] != result[key]:
            return None
    literal = _literal_span(line["text"], page)
    bound = _proof({**row, "quote": literal}, page) if literal else None
    if not bound or not set(bound["block_ids"]) & set(evidence["block_ids"]):
        return None
    if not archived and not _proof(row, page, evidence):
        return None
    return literal, bound, {**result, "heading_lines": anchors, "whole_quote": line["text"]}


def _physical_window(physical, quote):
    text = _text(physical.get_text())
    if text.count(quote) != 1:
        return None
    before, _, after = text.partition(quote)
    if not before and _continues_previous_page(physical):
        return None
    expanded = _window(quote, text)
    if not expanded or expanded[-1] not in _END:
        return None
    tail = re.split(r"[。！？!?]", after, maxsplit=2)
    trailing = tail[1] if len(tail) > 1 else ""
    if trailing and (_TURNS.match(trailing) or _TIME_FRAME.match(trailing)):
        return None
    return expanded


def analyze(row, page, physical, products=None):
    reason, initial = surface(row, products)
    if not initial:
        return reason, None
    archived = _proven_quote(row, page, physical)
    norm = _text(row["quote"]).rstrip(_END)
    full = _physical_window(physical, norm)
    headline = None
    if (initial.get("headline_product") or not full or not archived) and hasattr(physical, "rect"):
        headline = _printed_headline(row, page, physical, archived, initial)
    if headline:
        _, _, parsed = headline
        full = parsed["whole_quote"]
        archived = archived or row["evidence"]
    else:
        if not archived:
            return "unproved_original_native_prose", None
        if _table_contaminated(archived, page):
            return "native_price_table_scope", None
        if not full:
            return "complete_printed_prose_unproved", None
        parsed = _scope(full, _target(row))
        compare = ("literal", "priced", "kind", "direction", "implication")
        if not parsed or any(initial[key] != parsed[key] for key in compare) or initial.get("focals") != parsed.get("focals"):
            return "printed_prose_changes_price_scope", None
    for key in ("period", "condition"):
        if initial[key] and initial[key] != parsed[key]:
            return "printed_prose_changes_condition_or_period", None
    if parsed["condition"] and row.get("condition_text") and parsed["condition"] != _text(row["condition_text"]):
        return "printed_prose_changes_archived_condition", None
    quote, source = (headline[0], headline[1]) if headline else (row["quote"], archived)
    if not headline and _text(quote) != full:
        literal = _literal_span(full, page)
        bound = _proof({**row, "quote": literal}, page) if literal else None
        if not bound or not set(bound["block_ids"]) & set(archived["block_ids"]):
            return "expanded_prose_unique_binding_unproved", None
        source = _proven_quote({**row, "quote": literal, "evidence": bound}, page, physical)
        if not source or _table_contaminated(source, page):
            return "expanded_prose_printed_binding_unproved", None
        quote = literal
    target = _target(row)
    if target == "原油" and parsed["priced"] == "油价":
        context = _text(page.get("text"))
        if "原油" not in context or set(detect_page_products({"text": context})) & {"豆油", "菜油", "棕榈油", "燃料油"}:
            return "ambiguous_oil_market", None
    scope = None
    if parsed["needs_scope"]:
        local_lead = parsed["sentence"].partition(parsed["literal"])[0]
        owner_near = re.search(rf"(?:{_owner_pattern(target)})[^，,。]{{0,18}}(?:{_PREMISE.pattern})", local_lead, re.I)
        if owner_near or set(detect_page_products({"text": local_lead})) == {target} and _PREMISE.search(local_lead):
            scope = product_scope({**row, "quote": quote, "evidence": source}, page, physical, products)
        if not scope:
            scope = product_scope({**row, "quote": parsed["literal"], "evidence": source}, page, physical, products)
        if not scope:
            return "implicit_market_owner_unproved", None
    direct = parsed["kind"] in {"direction", "direction_pair"}
    direction = parsed["direction"]
    topic = "price" if direct else row["topic_slot"] if row["topic_slot"] in parsed["source_roles"] else "other"
    fields = {
        "topic_slot": topic, "stance_type": "price_outlook" if direct else "fundamental_driver",
        "subject": parsed["priced"] or "价格", "statement": _text(quote), "quote": quote,
        "direction": direction or "unknown", "metric_direction": direction or "unknown",
        "price_direction": direction, "price_implication": parsed["implication"], "price_level": parsed["price_level"],
        "horizon_text": parsed["period"], "horizon_bucket": _PERIODS.get(parsed["period"], "unspecified"),
        "condition_text": parsed["condition"],
        **retained_driver_fields(row, quote, assessment=parsed["literal"]),
    }
    return "source_bound_candidate", {"rule_version": VERSION, "fields": fields, "admission": False,
            "semantics": {**parsed, "whole_quote": full, "product_scope": scope}, "source_evidence": source, "archived_evidence": archived}
