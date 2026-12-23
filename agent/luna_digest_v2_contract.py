"""Static dual-track (facts + views) schemas, deterministic projection, and table expansion."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import re
import unicodedata
from typing import Any

from .luna_digest_v2_fact_norm import (
    complete_fact_date, enrich_fact_normalization, resolve_fact_asof, standard_unit,
)
from .luna_digest_v2_labels import (
    COMPOUND_PRODUCT_SPLITS, PRODUCT_CATALOG, PRODUCT_SYNONYMS, _INTERMEDIATE_TO_PARENT,
)
from .luna_digest_v2_router import (
    bind_quote_to_page, compact_text, detect_page_products, normalize_binding_text, stable_item_id,
)
from .report_digest_measure import COMPARISON_KINDS, MEASURE_TYPES
from . import page_field_evidence

VERSION = "luna-digest-v2-contract-v10"
NON_PRICE_DIRECTION_REPAIR_VERSION = "non-price-direction-repair-v1"
NON_PRICE_DIRECTION_REPAIR_V2 = "non-price-direction-repair-v2"
VIEW_OUTPUT_SCHEMA_VERSION = "view-topic-price-direction-v1"
VIEW_GUARD_V1 = "bound-view-guards-v1"
VIEW_GUARD_V2 = "bound-view-guards-v2"
VIEW_GUARD_V3 = "bound-view-guards-v3"
VIEW_GUARD_V4 = "bound-view-guards-v4"
VIEW_GUARD_V5 = "bound-view-guards-v5"
VIEW_GUARD_V6 = "bound-view-guards-v6"
VIEW_GUARD_V7 = "bound-view-guards-v7"
VIEW_GUARD_V8 = "bound-view-guards-v8"
VIEW_GUARD_V9 = "bound-view-guards-v9"
VIEW_GUARD_V10 = "bound-view-guards-v10"
VIEW_GUARD_VERSION = VIEW_GUARD_V10
SUPPLY_GUARD_VERSIONS = (VIEW_GUARD_V8, VIEW_GUARD_V9, VIEW_GUARD_V10)
INVENTORY_GUARD_VERSIONS = (VIEW_GUARD_V7, *SUPPLY_GUARD_VERSIONS)
POSITION_ROW_GUARD_VERSIONS = (VIEW_GUARD_V4, VIEW_GUARD_V5, VIEW_GUARD_V6, *INVENTORY_GUARD_VERSIONS)
DRIVER_GUARD_VERSIONS = (VIEW_GUARD_V2, VIEW_GUARD_V3, *POSITION_ROW_GUARD_VERSIONS)
VIEW_GUARD_VERSIONS = (VIEW_GUARD_V1, *DRIVER_GUARD_VERSIONS)

METRIC_CATEGORIES = [
    "price", "inventory", "supply", "demand", "production",
    "operating_rate", "cost_profit", "basis_spread", "policy", "other", "unknown",
]
TOPIC_SLOTS = [
    "price", "supply", "demand", "inventory", "cost_profit",
    "basis_spread", "policy", "risk", "other",
]
SOURCE_ROLES = [
    "data_producer", "intermediary", "cited_source", "data_product",
    "report_publisher", "unknown",
]
FACT_KINDS = ["observed", "estimate", "derived"]
VIEW_KINDS = ["forecast", "viewpoint"]
DIRECTIONS = ["up", "down", "flat", "range", "unknown"]
PRICE_DIRECTIONS = ["up", "down", "flat", "range", "unknown"]
PRICE_LEVELS = ["high", "low", "middle", "unknown"]
ASSERTION_ROLES = ["forecast_or_view", "monitoring", "risk_factor", "unknown"]
ATTRIBUTION_KINDS = ["author", "cited_source", "unknown"]
STANCE_TYPES = ["price_outlook", "trading_strategy", "fundamental_driver", "risk_watch"]
METRIC_DIRECTIONS = ["tight_or_draw", "loose_or_build", "up", "down", "flat", "range", "unknown"]
PRICE_IMPLICATIONS = ["bullish", "bearish", "neutral", "range", "two_sided", "unknown"]
CONVICTIONS = ["strong", "moderate", "hedged", "unknown"]
STRATEGY_ACTIONS = ["long", "short", "reduce", "hold", "wait_and_see", "range_trade", "spread", "none"]
TRADE_LEVEL_FIELDS = ("entry_zone", "stop_loss", "target_zone")
TRADE_VIEW_FIELDS = (*TRADE_LEVEL_FIELDS, "long_leg", "short_leg")
HORIZON_BUCKETS = ["daily", "short_term", "medium_term", "long_term", "unspecified"]

_NUMBER = re.compile(r"(?<![A-Za-z0-9.])[-+−]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?(?![0-9.])")
_TRADE_NUMBER = re.compile(r"(?:(?<!\d)[+−-])?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:[.．]\d+)?")
_NEGATIVE_CUE = re.compile(r"跌|降|减|缩|回落|下调|下修|亏|负|贴水|缺口")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CONTRACT = re.compile(r"^[A-Za-z]{1,3}\d{2,4}$")
_CHINESE_CONTRACT = re.compile(r"^([\u4e00-\u9fffA-Za-z]+?)\s*(\d{2,4})(?:合约)?$")
_NULL_LITERALS = frozenset({"null", "none", "无", "-", "--", "—"})
_CONDITIONAL_TRIGGER = re.compile(
    r"若|如果|一旦|假如|假设|前提|除非|待|跌破|突破|站稳|企稳后|若能|如若|倘若|如出现|若继续"
)
_FACTUAL_BACKGROUND_PREFIX = re.compile(
    r"^(?:由于|因为|受|目前|当前|短期缺乏|在.{1,30}背景下|随着)"
)
_REVERSAL_CUE = re.compile(r"但|不过|然而|尽管|虽然|反而|逆势|对冲|已被消化|预期差|利空出尽|利多出尽")
_NEGATED_UP_CUE = re.compile(
    r"上行.{0,4}(?:动力不足|空间有限|乏力|受阻)|上涨.{0,3}(?:乏力|动力不足|空间有限)"
    r"|(?:但|不过|然而)[^。！？；\n]{0,40}(?:偏利空|构成利空|形成利空)(?![^。！？；\n]{0,10}(?:出尽|消化|有限|减弱))"
)
_NEGATED_DOWN_CUE = re.compile(
    r"下行.{0,4}(?:动力不足|空间有限|乏力|受阻)|下跌.{0,3}(?:乏力|动力不足|空间有限)"
    r"|(?:但|不过|然而)[^。！？；\n]{0,40}(?:偏利多|构成利多|形成利多)(?![^。！？；\n]{0,10}(?:出尽|消化|有限|减弱))"
)
_META_ABSENCE_VIEW_STMT = re.compile(
    r"未给出.{0,12}(?:结论|观点|判断|建议)|无(?:独立|明确)?(?:结论|观点|判断|建议)|未提及.{0,10}(?:观点|结论)"
)
_STOCK_INDEX_PRODUCTS = frozenset({"股指期货", "沪深300股指", "上证50股指", "中证500股指", "中证1000股指"})
_EQUITY_STOCK_VIEW = re.compile(
    r"(?<!\d)(?:00|30|60|68)\d{4}\.(?:SH|SZ|BJ)\b"
    r"|个股|上市公司|A\s*股.{0,8}(?:股价|股票|标的)|股票推荐|标的推荐"
    r"|建议.{0,8}关注.{0,14}(?:股份|矿业|锂业|稀土|钼业|龙头企业)",
    re.I,
)
_CHANGE_TYPES = {"absolute_change", "relative_change", "rate_change"}
_STRICT_BARE_COMPARISONS = {
    "同比", "环比", "周环比", "月环比", "日环比", "日涨跌", "涨跌",
}
_QUALIFIABLE_CHANGE_METRICS = {
    "日变化", "周变化", "月变化", "环比变化",
}
_BARE_COMPARISONS = _STRICT_BARE_COMPARISONS | _QUALIFIABLE_CHANGE_METRICS
_CONCRETE_UNDERLYING_METRIC = re.compile(
    r"库存|港存|社库|厂库|仓单|累库|去库|增库|减库"
    r"|升贴水|升水|贴水|基差|价差|月差"
    r"|开工率|开炉率|产能利用率|产能|产量|排产|发运|到港|疏港|出库|出货量?|出货率|加工量|新增装机|装机量?"
    r"|消费|表需|进口|出口|销售(?:额|面积|收入|量)?|零售(?:量|额)?|批发(?:量|额)?|订单|投资|增加值|社零"
    r"|屠宰(?:量)?|鲜销率|库容率|冻品率|出栏(?:均重|体重|量)?|均重|体重|存栏|能繁"
    r"|价格|现价|现货价|期货价|收盘价|结算价|成交价|均价|报价|参考价|市场价|出厂价|批发价|零售价|挂牌价|房价|运价"
    r"|(?:铜|铝|锌|铅|镍|锡|金|银|油|矿|煤|钢|猪|蛋|糖|棉|胶|硅|锂|期)价"
    r"|收益率|利率|汇率|指数|利润|成本|加工费|持仓|成交量|成交(?:金)?额|净持仓|余额|担保比例|债务|贷款|同比增速|增速|停产数量|数量"
    r"|\b(?:price|inventory|stocks?|yield|rate|basis|spread|output|volume|orders?|sales|CPI|PPI|PCE|PMI|GDP)\b",
    re.I | re.ASCII,
)
_PHYSICAL_ENTITY_UNIT = re.compile(
    r"^(?:座|台|家|条|辆|车|个|万吨|吨|千吨|亿吨|公斤|千克|kg|蒲式耳|万蒲式耳|亿蒲式耳|万手|手|元/吨|元/克|元/公斤|元/千克|元/湿吨|美元/吨|美元/桶|美元/盎司|万桶|桶|万桶/日|兆瓦|吉瓦|GW|MW|GWh)$",
    re.I,
)
_TABLE_OR_CHART_FOOTNOTE = re.compile(
    r"^\s*(?:注|附注|备注|资料来源|数据来源|信息来源|表注|图注)\s*[:：]"
)
_SOURCE_CAPTION = re.compile(r"^\s*(?:资料来源|数据来源|信息来源)\s*[:：]")
_FOOTNOTE_SUBJECTIVE_CUE = re.compile(
    r"风险|预计|建议|看多|看空|偏强|偏弱|震荡|策略|做多|做空"
)
_NUM_LEVEL_TOKEN = r"\d+(?:\.\d+)?(?:[-−—–－~～]\d+(?:\.\d+)?)?(?:元/吨|美元/吨|美元/盎司|元/克|点)?"
_SUPPORT_LEVEL_CLAUSE = (
    rf"(?:(?<!成本)支撑(?:位|区间|点|线|关注)?[：:为在看关注暂]*{_NUM_LEVEL_TOKEN}"
    rf"|{_NUM_LEVEL_TOKEN}(?:附近|左右|一带|一线|区域)?(?:构成)?(?:关键|重要|短期|下方)?(?<!成本)支撑(?:位|区间|点|线)?)"
)
_RESIST_LEVEL_CLAUSE = (
    rf"(?:(?<!成本)(?<!库存)(?<!供应)(?<!供给)(?<!销售)(?<!资金)(?<!下行)(?<!回调)(?:压力|阻力)(?:位|区间|点|线|关注)?[：:为在看关注暂]*{_NUM_LEVEL_TOKEN}"
    rf"|{_NUM_LEVEL_TOKEN}(?:附近|左右|一带|一线|区域)?(?:构成)?(?:关键|重要|短期|上方)?(?<!成本)(?<!库存)(?<!供应)(?:压力|阻力)(?:位|区间|点|线)?)"
)
_TECH_LEVEL_PAIR = re.compile(
    rf"(?:{_SUPPORT_LEVEL_CLAUSE}[^。！？]{{0,36}}{_RESIST_LEVEL_CLAUSE}"
    rf"|{_RESIST_LEVEL_CLAUSE}[^。！？]{{0,36}}{_SUPPORT_LEVEL_CLAUSE})"
)
_TECH_LEVEL_CLAUSE = re.compile(rf"{_SUPPORT_LEVEL_CLAUSE}|{_RESIST_LEVEL_CLAUSE}")
_FORWARD_STRATEGY_ACTION_CUE = re.compile(
    r"建议|做多|做空|试多|试空|逢低|逢高|止损|止盈|观望|套保|正套|反套|建仓|加仓|减仓|持有|空单|多单|高抛低吸|区间操作|轻仓|布局|看多|看空|偏强|偏弱|预计"
    r"|震荡|有望|延续|宽松|偏紧|回补|反转|风险点在于|空间有限|反弹空间|深跌空间|承压运行"
)
_DURATION_EXTREMUM_UNIT = re.compile(r"^(?:个?月|年|周|天|日|个交易日)$")
_TRUE_DURATION_METRIC = re.compile(
    r"可用天数|周转天数|库存天数|使用天数|停产天数|检修天数|账期|船期|工期|交货期|树龄|库龄|月龄|日龄|保质期|有效期|剩余期限|久期"
)
_PURE_HIST_PRICE_RECAP = re.compile(
    r"^(?:[^，。；]{0,14})?(?:本周|上周|昨日|今日|周内|日内)[^，。；]{0,20}"
    r"(?:延续.{0,6}震荡(?:走势)?|小幅回暖|小幅上涨|小幅下跌|收涨|收跌|大涨|大跌|上涨|下跌|走强|走弱|高位回落|震荡走势)[。；]?$"
)
_SPOT_RECAP_PRICE = re.compile(r"(?:[\u4e00-\u9fff]{1,6}价|现货(?:价格|报价)|港口(?:现货)?报价)[^。；]{0,30}(?:上涨|下跌|上行|下行|上移|回落|走强|走弱|止跌)[^。；]{0,30}(?:现货(?:价格|报价)|港口(?:现货)?报价)")
_SPOT_RECAP_FUTURE = re.compile(r"预计|预估|预测|预判|预期|展望|后市|未来|后续|近期|短期|中期|长期|下周|下月|\d{1,2}月|将|有望|或|料|可能|仍将|若|如果|届时|风险|承压|幅度.{0,4}有限|涨幅有限|跌幅有限|偏空|偏多|对待|建议|策略|期货|期价|盘面|远月|交割|合约")
_NAMED_THIRD_PARTY_FORECAST = re.compile(r"(?:世界铂金投资协会|国际(?:能源署|铜业研究组织))预计([^。；]{0,80})")
_FORECAST_OUTCOME = re.compile(r"供应缺口|供应过剩|需求缺口|需求过剩|产量下降|产量增加|需求增长|需求下降")
_SELF_FORECAST = re.compile(r"我们|本报告|本研究所|本机构|本院|笔者")
_SHORT_SPOT_RECAP = re.compile(
    r"^[\u4e00-\u9fffA-Za-z0-9]{1,12}现货价格(?:震荡)?"
    r"(?:上涨|下跌|上行|下行|走强|走弱|冲高回落|回落|反弹|企稳)[。]?$"
)
_MARKET_REVIEW_SECTION = re.compile(r"(?:本周|上周|今日|昨日|现货|市场|行情)[^。\n]{0,8}(?:回顾|行情)|行情回顾|市场回顾")
_MARKET_FORWARD_SECTION = re.compile(r"展望|预测|预判|策略|观点|建议|后市|下周")
_MARKET_SECTION_HEADING = re.compile(r"(?:[（(]\d+[）)]|[一二三四五六七八九十][、.])[^。\n]{0,24}(?:回顾|展望|行情|策略|观点)|(?:行情回顾|市场回顾|后市展望|评论及策略)")
_MARKET_PAST_PROOF = re.compile(r"(?:本周|上周|昨日|今日|截至|收盘|较[^。]{0,18}(?:上涨|下跌|增加|减少|升|降)|环比|同比|现值|前值)")
_SHORT_RECAP_FORWARD = re.compile(r"预计|预估|预测|预判|预期|展望|后市|未来|后续|下周|下月|将|有望|或|料|可能|若|如果|风险|偏空|偏多|建议|策略|观望")


def _short_spot_recap_in_review(row: dict[str, Any], evidence: dict[str, Any], page: dict[str, Any] | None) -> bool:
    quote = row.get("quote") or ""
    if not page or not _SHORT_SPOT_RECAP.fullmatch(compact_text(quote)):
        return False
    source, needle = compact_text(page.get("text") or ""), compact_text(quote)
    at = source.find(needle)
    if at < 0 or source.find(needle, at + 1) >= 0:
        return False
    headings = list(_MARKET_SECTION_HEADING.finditer(source[:at]))
    if not headings:
        return False
    heading = headings[-1]
    section_text = source[heading.end():at]
    if not _MARKET_REVIEW_SECTION.search(heading.group()) or _MARKET_FORWARD_SECTION.search(heading.group()):
        return False
    # A review heading alone is insufficient: find a measured or dated prior move
    # in the same section, and keep mixed outlook paragraphs unresolved.
    if (not _MARKET_PAST_PROOF.search(section_text[-700:]) or
            (row.get("target_product") or "") not in section_text[-700:] and
            (row.get("target_product") or "") not in heading.group()):
        return False
    matched = compact_text(evidence.get("matched_text") or "")
    if not matched or _SHORT_RECAP_FORWARD.search(matched):
        return False
    target = row.get("target_product") or ""
    return bool(target in quote or target in heading.group() or target in section_text[-700:])


def _misattributed_named_forecast(quote: str, statement: str) -> bool:
    """Require the statement to repeat the named source's local forecast outcome."""
    q = unicodedata.normalize("NFKC", quote)
    s = unicodedata.normalize("NFKC", statement)
    match = _NAMED_THIRD_PARTY_FORECAST.search(q)
    if not match or _SELF_FORECAST.search(s):
        return False
    clause = match.group(1)
    if (_SELF_FORECAST.search(clause) or clause.count("预计") or
            q[match.end():].strip("。； ，,\t\n")):
        return False
    outcomes = set(_FORECAST_OUTCOME.findall(clause))
    years = set(re.findall(r"20\d{2}年", clause))
    if not outcomes or not outcomes.intersection(_FORECAST_OUTCOME.findall(s)):
        return False
    if years and not years.intersection(re.findall(r"20\d{2}年", s)):
        return False
    # Any additional speaker/claim in the quote needs semantic review.
    return bool(re.search(r"预计|预测|预判|将|未来|明年", s))


def _bound_sentence(quote: str, matched_text: str) -> str | None:
    """Recover the whole source sentence when a view quote selects only a clause."""
    source, needle = compact_text(matched_text), compact_text(quote)
    at = source.find(needle) if needle else -1
    if at < 0 or source.find(needle, at + 1) >= 0:
        return None
    left = max((source.rfind(mark, 0, at) for mark in "。！？；"), default=-1) + 1
    ends = [source.find(mark, at + len(needle)) for mark in "。！？；"]
    right = min((end for end in ends if end >= 0), default=len(source))
    return source[left:right]
_FORWARD_VIEW_CUE = re.compile(
    r"预计|预期|展望|后市|短期|中期|长期|未来|支撑|压制|有望|仍将|驱动|导致|关注|建议|看多|看空|偏强|偏弱|策略|逢低|逢高"
)
_ANALYST_SECTION = re.compile(
    r"^\s*[【\[]?(?:核心观点|(?:日内|中期|品种)观点|基本逻辑|产业逻辑|"
    r"市场分析|供需分析|观点总结|后市展望|(?:策略|操作)(?:建议|推荐)|交易策略)"
    r"(?:[】\]]|\s*[:：]|\s*$)"
)
_ANALYST_PARAGRAPH = re.compile(
    r"^\s*(?:"
    r"(?:消费|需求|供应|供给|库存|成本|利润|宏观|基本面|政策)(?:端|方面|层面)\s*[:：]"
    r"|从(?:天气预期|供需|需求|供应|供给|库存|成本|利润|宏观逻辑|宏观层面|基本面|政策)(?:上|层面)?(?:来)?看[，,：:]"
    r")"
)
_EXPLICIT_PRICE_OUTLOOK = re.compile(
    r"^(?:[【\[])?(?:日内|短线|短期|中期|长期|周内|本周|今日|今日日内)"
    r"(?:观点|展望|推荐)(?:[】\]])?[:：]"
    r"|预估|预测|预判|(?<![已曾原])将(?:继续|延续|维持|上涨|下跌|走强|走弱|震荡)"
    r"|(?:本周|周内|今日|日内)[^，。；]{0,16}应(?:偏|以|维持|延续|走|震荡)"
)
_BARE_PRICE_LABEL = re.compile(
    r"(?:(?:日内|周内|本周|今日|昨日|上周|现货|盘面|价格|涨跌|方向|走势|观点|强弱)"
    r"(?:走势|涨跌|方向)?[:：])?"
    r"(?:上涨|下跌|涨|跌|震荡|偏强|偏弱|强势|弱势|看涨|看跌|持平)[。；;]?"
)
_PRICE_LEVEL_CLAUSES = re.compile(r"[，,；;。！？!?]")
_DIRECTION_TOWARD_PRICE_LEVEL = re.compile(
    r"(?<!并非)(?<!不是)(?<!不会)(?:将|或将|料将|有望)"
    r"(?:继续|进一步)?(?:下探|上探|上试)(?:支撑|压力|阻力)"
)
_INDEPENDENT_VIEW_CLAUSE = re.compile(
    r"(?:交易|反映|计价)[^，,；;。！？!?]{1,20}预期"
    r"|(?:供需|供给|需求|库存|成本|政策|消费)[^，,；;。！？!?]{0,14}"
    r"(?:驱动|限制|拖累|提振|改善|好转|恶化|压制|上升|下降)"
    r"|(?:短期|中期|长期)(?:走势)?(?:仍|继续)(?:有|面临)压力"
    r"|(?:上涨|下跌|反弹|回调|走弱|走强)(?:的)?概率(?:在)?(?:增大|上升|下降|提高|降低)"
)
_AUTHOR_PRICE_WORDS = {
    "up": re.compile(r"看涨|上涨|上行|看多|做多|偏多|低多|多头|反弹|走强|偏强|上探|长牛"),
    "down": re.compile(r"看跌|下跌|下行|看空|做空|偏空|高空|空头|回调|走弱|偏弱|下探|阴跌"),
    "range": re.compile(r"震荡|振荡|区间(?:波动|运行)|横盘"),
}
_COMPARISON_PHRASE = re.compile(
    r"同比|环比|[日周月年](?:度)?(?:变化|涨跌|变动)|(?:较|比)(?:上|下|前|后|昨|今|去|同期|此|\d)"
    r"|(?:涨跌|变动)(?:幅度|额)|\b(?:yoy|mom|wow|dod|versus|vs\.?)\b", re.I | re.ASCII
)
_COMPARISON_FREQUENCY = {
    "yoy": (
        r"同比|(?:相比|相较|较|比|高于|低于|强于|弱于|与)(?:于)?(?:(?:去年|上年|20\d{2}年)(?:同期|\d{1,2}月)|去年|上年)"
        r"|(?:相比|相较|较|比|高于|低于)(?:于)?(?:上一(?:榨季|年度|财年|作物年度)|20\d{2}[/-]\d{2,4}\s*(?:榨季|年度|作物年度))"
        r"|(?:高于|低于|高出)同期|(?<![本上当每下前近昨今\d])年[增减]|按年|年率|\b(?:yoy|year[ -]over[ -]year)\b"
    ),
    "mom": (
        r"月(?:度)?环比|(?:相比|相较|较|比)(?:于)?(?:上月|上一月|前一月)"
        r"|(?<![本上当每下前近昨今\d])月(?:度)?(?:涨跌(?:幅)?|增减|变动|变化|持平|[涨跌升降增减]|\s*[+−-]\d)|月率"
        r"|月内(?:累计)?(?:上涨|下跌|涨跌幅?|[涨跌]|\s*[+−-]\d)|单月(?:有所)?(?:上涨|下跌|上升|下降|增加|减少)"
        r"|\b(?:mom|month[ -]over[ -]month)\b"
    ),
    "wow": (
        r"周(?:度)?环比|环比上周(?![一二三四五六日天])"
        r"|(?:相比|相较|较|比|高于|低于|和|与)(?:于)?(?:上周|上一周|前一周|此前一周|上上周|前周|[一1]周前)(?![一二三四五六日天])"
        r"|(?:相比|相较|较|比)(?:于)?上期"
        r"|(?<![本上当每下前近昨今])周(?:度)?(?:(?:大|小幅)?(?:涨跌(?:幅)?|增减|变动|变化|回落|回升|累库|去库|持平|[涨跌升降增减])|[+−-]\d)"
        r"|周度[^\n。！？；]{0,12}(?:上涨|下跌|上升|下降|增加|减少|回升|回落|累库|去库|持平|走强|走弱|收涨|收跌|[+−-]\d)"
        r"|周内(?:涨跌(?:幅)?|增减|变动|变化|回落|回升|累库|去库|持平|上涨|下跌|上升|下降|增加|减少|[涨跌升降增减]|[+−-]\d)"
        r"|周线(?:上行|下行|上涨|下跌|收涨|收跌|[涨跌])"
        r"|(?:第[二三四五六七八九十\d]+周|(?:结束)?连续[一二三四五六七八九十两\d]+周)(?:上涨|下跌|累库|去库|去化|增加|减少|回落|回升)"
        r"|本周[（(][^）)]{3,20}[）)]|\d{1,2}月\d{1,2}日当周"
        r"|单周|全周|\b(?:wow|week[ -]over[ -]week)\b"
    ),
    "dod": (
        r"日(?:度)?环比"
        r"|(?:相比|相较|较|比)(?:于)?(?:昨日|前一日|上一日|上一交易日|上个交易日|上一个交易日|前一交易日|前个交易日|前一个交易日|前日|上日|上一统计日|前一统计日|前收盘(?:价)?|前结算(?:价)?|昨收|昨结)"
        r"|(?<![本上当每下前近昨今\d])日(?:度)?(?:涨跌(?:幅)?|增减|变动|变化|增仓|减仓|持平|[涨跌升降增减])"
        r"|单日|收涨|收跌|平收|收盘(?:价)?(?:涨跌(?:幅)?|上涨|下跌|[涨跌])"
        r"|\b(?:dod|day[ -]over[ -]day)\b"
    ),
}
_ASOF_CUTOFF_DATE = re.compile(r"(?:截至|截止)(?:\d{4}年)?\d{1,2}月\d{1,2}日(?!收盘)")
_DAILY_SESSION_CUE = re.compile(
    r"昨日|今日|当日|本日|日内|隔夜|夜盘|日盘|至收盘|收盘"
    r"|上一交易日|上个交易日|上一个交易日|前一交易日|前一个交易日|前一日"
    r"|(?:\d{4}年)?\d{1,2}月\d{1,2}日(?!\s*(?:当周|至|到|[-—–－~～]))"
)
_SUMMARY_LEAD_MARKET_CUE = re.compile(
    r"指数|主力|合约|期货|期指|盘面|板块|大盘|行业|品种|股票|经济数据"
)
_COMPETING_YOY_CUE = re.compile(
    r"环比|较上月|较上周|较昨日|较前一日|较上一交易日|本周|上周|今日|昨日|另外|但是|不过|然而"
)
_WEEKLY_BARE_BASIS = re.compile(r"周")
_MONTHLY_BARE_BASIS = re.compile(r"近[一三]月|月度|本月|上月")
_DAILY_BARE_BASIS = re.compile(r"当日|今日|昨日|本日|日内|单日|隔夜|夜盘|日盘|收盘|交易日|前一日")
_DAILY_MARKET_CONTEXT = re.compile(
    r"主力(?:合约|期货)?|主连|合约|盘面|期货|期价|收盘|收于|收报|报收|结算价|现货|平均价|均价|报价"
    r"|指数|上证|深证|深成|创业板|沪深|中证|沪指|仓单|持仓|增仓|减仓|升贴水|基差|成交(?:量|额)?|美元兑|兑美元|汇率"
    r"|\b(?:LME|COMEX|SHFE|DCE|CZCE|GFEX|ICE|CBOT|WTI|BRENT|IH|IF|IC|IM)\b",
    re.I | re.ASCII,
)
_BLOCK_TEMPORAL_PREFIX = re.compile(
    r"^(?:[\uf0bf•▪■●◆◇○►\s]*(?:\d+[、.．]|[（(]\d+[)）])?\s*(?:[^，,。！？；\n]{1,12}[：:]\s*)?)"
    r"((?:截至)?(?:\d{4}年)?\d{1,2}月\d{1,2}日(?:夜盘|日盘|收盘|当周)?"
    r"|昨日|今日|当日|隔夜|夜盘|日盘|上一交易日|上个交易日|上一个交易日|本周(?:[（(][^）)]{3,20}[）)])?|上周(?![一二三四五六日天])|当周|\d{1,2}月)"
)
_CONSECUTIVE_MONTH_BASIS = re.compile(r"(?:相比|相较|较|比|与)(?:于)?(\d{1,2})月份?")
_CURRENT_MONTH_CUE = re.compile(r"(?<!\d)(\d{1,2})月份?(?!\s*(?:\d|日|至|到|[-—–－~～]))")
_DAILY_CLOSE_CHANGE = re.compile(
    r"(?:指数|主力(?:合约|期货)?|主连|合约)[^\n。！？]{0,18}(?:收(?:于|至|报)?|报收)\s*\d+(?:\.\d+)?"
    r"(?:点|元(?:/吨|/克|/千克)?|美元(?:/吨|/桶)?)?[，,、\s]*(?:涨|跌|上涨|下跌|涨幅|跌幅|涨跌幅)"
    r"|(?:主力(?:合约|期货)?|盘面)[^\n。！？]{0,12}(?:收涨|收跌|平收|价格[涨跌]\d|涨\d|跌\d|上涨\d|下跌\d)"
)
_WEEKLY_INDEX_SECTOR_CUE = re.compile(
    r"大盘|沪深300|上证综指|深证成指|创业板指|中证500|中证1000|上证50|板块|子行业|行业|因子"
)
_WEEKLY_QUAL_STATE_CUE = re.compile(
    r"累库|去库|减产|增产|震荡|回落|回升|承压|走弱|走强|上升|下降|增加|减少|跌多涨少|收缩|扩大|分化"
)
_OI_CONTINUATION_CUE = re.compile(r"^(?:持仓|成交|主力席位|IM、IC|IF、IH)")
_RATE_METRIC_CUE = re.compile(
    r"开工率|开机率|产能利用率|利用率|流拍率|盈利率|产销率|出货率|收割率|渗透率|换手率|升贴水率|贴水率|占比|比率|比例|收益率|利率|VIX|增速",
    re.I | re.ASCII,
)
_SIGNED_NEG_VERB = re.compile(r"(?:下跌|下降|减少|减仓|回落|下调|调降|降低|跌幅|降幅|缩窄|贴水|周降|日降|月降|降|减|跌)约?[:：为]?$")
_SIGNED_POS_VERB = re.compile(r"(?:上涨|上升|增加|增仓|上调|涨幅|增幅|扩大|升水|周增|日增|月增|增|涨|升)约?[:：为]?$")
_PRIOR_REF_LEVEL_CUE = re.compile(
    r"较(?:上日|前周|上一周|前一周|前一日|上一交易日|上个交易日|上月同期|去年同期|\d{1,2}月均值)的?[（(]?"
)
_NON_DAILY_PERIOD_CONFLICT = re.compile(r"本周|上周(?![一二三四五六日天])|当周|周内|周度|全周|单周|本月|上月|月度")
_BARE_DATE_OR_PERIOD_BASIS = re.compile(
    r"^(?:"
    r"(?:截至)?(?:\d{4}[-/.年])?\d{1,2}[-/.月]\d{1,2}日?(?:收盘|当周)?"
    r"|\d{4}\.\d{1,2}\.\d{1,2}-\d{4}\.\d{1,2}\.\d{1,2}"
    r"|当日|今日|昨日|本日|日内|单日|隔夜|夜盘|日盘|至收盘|收盘"
    r"|上一交易日|上个交易日|上一个交易日|前一交易日|前一个交易日|前一日"
    r"|本周(?:[（(][^）)]{1,20}[）)])?|上周|当周|周度|全周|近一月|近三月"
    r")$"
)
_COMPARISON_PREFIX_CUE = re.compile(r"较|比|相比|相较|同比|环比|高于|低于|高出|强于|弱于|超过")
_WEEKDAY_BASIS = re.compile(r"上周[一二三四五六日天]|星期[一二三四五六日天]|周[一二三四五六日天]")
_TABLE_COMPARISON_FREQUENCY = {"dod": {"日变化", "日涨跌"}, "wow": {"周变化"}}
_PARTIAL_DATE = re.compile(r"(\d{1,2})(?:月(\d{1,2})日?|-(\d{1,2}))")
_NEGATIVE_CHANGE_PREFIX = re.compile(r"(?:下跌|下降|减少|减仓|回落|跌幅|降幅|缩窄)[:：为]?$")
_POSITIVE_CHANGE_PREFIX = re.compile(r"(?:上涨|上升|增加|增仓|涨幅|增幅|扩大)[:：为]?$")
_RANGE_NUMBER = r"[+−-]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?"
_RANGE_INNER_UNIT = r"(?:[%％]|(?:万|亿)?(?:吨|车|元|美元|手|桶|份|家|座|元/吨|美元/吨|美元/桶)?)?"
_NUMBER_RANGE = re.compile(
    rf"(?:(?:0[1-9]|1[0-2])(?=[+−-]))?({_RANGE_NUMBER}){_RANGE_INNER_UNIT}"
    rf"(?:[-−—–－~～]|至|到)(?:升水|贴水)?({_RANGE_NUMBER})(?:[%％]|[\u4e00-\u9fff/／%％A-Za-z]+)?"
)
_SLASH_RANGE = re.compile(
    rf"({_RANGE_NUMBER})[%％]?/({_RANGE_NUMBER})(?:[%％]|[\u4e00-\u9fff/／%％A-Za-z]+)?"
)
_APPROX_CUE = re.compile(r"附近|左右|一带|上下|一线")
_STEADY_LEVEL_CUE = re.compile(r"持平于|维持(?:在)?|稳定在|保持在")
_SUPPORT_RESISTANCE = re.compile(
    rf"支撑(?:位)?[^\d+−\-。；]{{0,5}}?({_RANGE_NUMBER})[^\d。；]{{0,16}}?"
    rf"压力(?:位)?[^\d+−\-。；]{{0,5}}?({_RANGE_NUMBER})"
)
_PARENTHETICAL_DELTA = re.compile(r"[(（]([+−-]\d+(?:\.\d+)?)[)）]")
_PCT_POINT_UNIT = re.compile(r"^(?:个)?(?:pct\.?|pp)$", re.I)
_POINTS_MARKER = re.compile(r"百分点|基点|(?<![a-z])(?:bps?|pct\.?|pp|(?:basis|percentage)\s*points?)(?![a-z])", re.I)
_UNIT_HEADER = r"(?:单位|units?)\s*[:：]\s*"
_SENTENCE_END = re.compile(r"[。！？；;!?\n]")
_COMPARISON_SENTENCE_END = re.compile(
    r"[。！？!?]|\n(?=\s*(?:[•▪■●◆◇○►\uf0bf【]|(?:\d+[、.．]|[（(]\d+[)）])))"
)
_BLOCK_HEADER_COLON = re.compile(r"^([^。！？\n]{1,40}[：:])")
_BLOCK_HEADER_CONTEXT = re.compile(
    r"同比|环比|周度|月度|日度|本周|上周(?![一二三四五六日天])|当周|今日|昨日|当日|日内|隔夜|夜盘|日盘"
    r"|上一交易日|上个交易日|上一个交易日|前一交易日|前一个交易日|前一日"
    r"|(?:截至)?(?:\d{4}年)?\d{1,2}月\d{1,2}日收盘|\d{1,2}月"
)
_CONTRAST_ENTITY_CUE = re.compile(r"另一(?:合约|品种|方面)")
_BREAKDOWN_START_CUE = re.compile(r"^(?:其中|分项|具体|分别|分(?:产品|行业|品种|地区|区域|类型)看)")
_THOUSANDS_DECIMAL = re.compile(r"^[+−-]?\d{1,3}(?:[,，]\d{3})+(?:\.\d+)?$")
_BASIS_PUNCT_NORM = str.maketrans("（）［］【】，：；", "()[][],:;")


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": sorted(props),
        "properties": props,
    }


def _nullable_str() -> dict[str, Any]:
    return {"type": ["string", "null"]}


def page_extraction_schema(*, enforce_view_topic: bool = False) -> dict[str, Any]:
    """100% static schema for dual-track page extraction (prompt-cache friendly)."""
    fact_item = _obj({
        "kind": {"type": "string", "enum": FACT_KINDS},
        "subject": {"type": "string", "minLength": 1},
        "metric": {"type": "string", "minLength": 1},
        "metric_category": {"type": "string", "enum": METRIC_CATEGORIES},
        "raw_value_text": _nullable_str(),
        "value": _nullable_str(),
        "unit": _nullable_str(),
        "measure_type": {"type": "string", "enum": sorted(MEASURE_TYPES)},
        "comparison_kind": {"type": "string", "enum": sorted(COMPARISON_KINDS)},
        "comparison_basis_text": _nullable_str(),
        "period_text": _nullable_str(),
        "asof": _nullable_str(),
        "source_name": _nullable_str(),
        "source_role": {"type": "string", "enum": SOURCE_ROLES},
        "statement": {"type": "string", "minLength": 1},
        "quote": {"type": "string", "minLength": 2},
    })

    view_item = _obj({
        "kind": {"type": "string", "enum": VIEW_KINDS},
        "target_product": {"type": "string", "minLength": 1},
        "stance_type": {"type": "string", "enum": STANCE_TYPES},
        "subject": {"type": "string", "minLength": 1},
        "contract": _nullable_str(),
        "topic_slot": {"type": "string", "enum": TOPIC_SLOTS},
        "metric_direction": {"type": "string", "enum": METRIC_DIRECTIONS},
        "price_implication": {"type": "string", "enum": PRICE_IMPLICATIONS},
        "conviction": {"type": "string", "enum": CONVICTIONS},
        "strategy_action": {"type": "string", "enum": STRATEGY_ACTIONS},
        **{field: _nullable_str() for field in TRADE_VIEW_FIELDS},
        "direction": {"type": "string", "enum": DIRECTIONS},
        "price_direction": {"type": ["string", "null"], "enum": PRICE_DIRECTIONS + [None]},
        "price_level": {"type": "string", "enum": PRICE_LEVELS},
        "horizon_bucket": {"type": "string", "enum": HORIZON_BUCKETS},
        "horizon_text": _nullable_str(),
        "horizon_start": _nullable_str(),
        "horizon_end": _nullable_str(),
        "condition_text": _nullable_str(),
        "driver_tags": {"type": "array", "maxItems": 3, "items": {"type": "string", "minLength": 1}},
        "assertion_role": {"type": "string", "enum": ASSERTION_ROLES},
        "attribution_kind": {"type": "string", "enum": ATTRIBUTION_KINDS},
        "attribution_name": _nullable_str(),
        "statement": {"type": "string", "minLength": 1},
        "quote": {"type": "string", "minLength": 2},
    })
    if enforce_view_topic:
        props = {name: spec for name, spec in view_item["properties"].items() if name != "topic_slot"}
        view_item = {"anyOf": [
            _obj({"topic_slot": {"type": "string", "enum": ["price"]}, **props}),
            _obj({
                "topic_slot": {"type": "string", "enum": [topic for topic in TOPIC_SLOTS if topic != "price"]},
                **props,
                "price_direction": {"type": ["string", "null"], "enum": [None, "unknown"]},
            }),
        ]}

    visual_gap = _obj({
        "title_or_quote": {"type": "string", "minLength": 1},
        "reason": {"type": "string", "minLength": 1},
    })

    return _obj({
        "page_role": {
            "type": "string",
            "enum": ["viewpoint_summary", "data_analysis", "chart_heavy", "mixed", "boilerplate"],
        },
        "facts": {"type": "array", "items": fact_item},
        "views": {"type": "array", "items": view_item},
        "visual_gaps": {"type": "array", "items": visual_gap},
    })


def multi_page_extraction_schema(*, enforce_view_topic: bool = False) -> dict[str, Any]:
    """Static schema for text-only multi-page extraction (zero images, zero heavy table mapping)."""
    base = page_extraction_schema(enforce_view_topic=enforce_view_topic)
    page_entry = _obj({
        "page_number": {"type": "integer", "minimum": 1},
        **base["properties"],
    })
    return _obj({
        "pages": {"type": "array", "items": page_entry},
    })


def multi_page_views_schema(*, enforce_view_topic: bool = False) -> dict[str, Any]:
    """Static schema for text-only views-focused extraction (zero images, zero tables, zero facts)."""
    base = page_extraction_schema(enforce_view_topic=enforce_view_topic)
    page_entry = _obj({
        "page_number": {"type": "integer", "minimum": 1},
        "page_role": base["properties"]["page_role"],
        "views": base["properties"]["views"],
    })
    return _obj({
        "pages": {"type": "array", "items": page_entry},
    })


def scoped_view_patch_schema(*, enforce_view_topic: bool = False) -> dict[str, Any]:
    view = page_extraction_schema(enforce_view_topic=enforce_view_topic)["properties"]["views"]["items"]
    item_id = {"type": "string", "minLength": 1}
    return _obj({
        "patches": {"type": "array", "maxItems": 12, "items": {"anyOf": [
            _obj({"patched_view": view, "item_id": item_id}),
            _obj({"drop_reason": {"type": "string", "minLength": 1}, "item_id": item_id}),
        ]}},
    })


def table_mapping_schema() -> dict[str, Any]:
    """Static schema for semantic annotation of code-extracted native/OCR tables."""
    col_spec = _obj({
        "col_index": {"type": "integer", "minimum": 0},
        "role": {"type": "string", "enum": ["dimension_subject", "dimension_period", "metric_value", "note", "ignore"]},
        "subject": _nullable_str(),
        "metric": _nullable_str(),
        "metric_category": {"type": "string", "enum": METRIC_CATEGORIES},
        "unit": _nullable_str(),
        "measure_type": {"type": "string", "enum": sorted(MEASURE_TYPES)},
        "comparison_kind": {"type": "string", "enum": sorted(COMPARISON_KINDS)},
        "period_text": _nullable_str(),
    })

    return _obj({
        "topic": _nullable_str(),
        "kind": {"type": "string", "enum": FACT_KINDS + ["mixed_unusable"]},
        "header_row_count": {"type": "integer", "minimum": 1, "maximum": 4},
        "default_subject": _nullable_str(),
        "default_unit": _nullable_str(),
        "default_period_text": _nullable_str(),
        "source_name": _nullable_str(),
        "source_role": {"type": "string", "enum": SOURCE_ROLES},
        "columns": {"type": "array", "items": col_spec},
        "skip_reason": _nullable_str(),
    })


def table_visual_schema() -> dict[str, Any]:
    """Static schema for reading corrupted/vector-font tables directly from the page image."""
    row_fact = _obj({
        "subject": {"type": "string", "minLength": 1},
        "metric": {"type": "string", "minLength": 1},
        "metric_category": {"type": "string", "enum": METRIC_CATEGORIES},
        "raw_value_text": {"type": "string", "minLength": 1},
        "value": _nullable_str(),
        "unit": _nullable_str(),
        "measure_type": {"type": "string", "enum": sorted(MEASURE_TYPES)},
        "comparison_kind": {"type": "string", "enum": sorted(COMPARISON_KINDS)},
        "period_text": _nullable_str(),
    })
    return _obj({
        "topic": _nullable_str(),
        "kind": {"type": "string", "enum": FACT_KINDS},
        "default_unit": _nullable_str(),
        "default_period_text": _nullable_str(),
        "source_name": _nullable_str(),
        "source_role": {"type": "string", "enum": SOURCE_ROLES},
        "facts": {"type": "array", "items": row_fact},
    })


def batch_review_schema() -> dict[str, Any]:
    """Static schema for independent Luna review of bound facts and views."""
    view_fields = page_extraction_schema()["properties"]["views"]["items"]["required"]
    decision = _obj({
        "item_id": {"type": "string", "minLength": 1},
        "decision": {"type": "string", "enum": ["verified", "needs_revision", "rejected"]},
        "reason": {"type": "string", "minLength": 1},
        "revision_fields": {"type": "array", "items": {"type": "string", "enum": view_fields}},
    })
    omission = _obj({
        "item_type": {"type": "string", "enum": ["fact", "view"]},
        "subject": {"type": "string", "minLength": 1},
        "quote": {"type": "string", "minLength": 2},
        "reason": {"type": "string", "minLength": 1},
    })
    return _obj({
        "decisions": {"type": "array", "items": decision},
        "omissions": {"type": "array", "items": omission},
    })


def _valid_iso_date(val: str | None) -> bool:
    if val is None:
        return True
    if not isinstance(val, str) or not _ISO_DATE.fullmatch(val):
        return False
    try:
        date.fromisoformat(val)
        return True
    except ValueError:
        return False


_OCR_SPACED_DOT = re.compile(r"(?<=\d)[ \t]*\.[ \t]+(?=\d)|(?<=\d)[ \t]+\.[ \t]*(?=\d)")
_ENUM_LIST_CLAUSE = re.compile(
    r"[1-9]\d?\.\s+\d+(?:[.,]\d+)?\s*"
    r"(?:[%％]|bp|BP|(?:[万亿千百]?[吨元手桶点枚股])|(?:美元|元)/[吨手桶克千克公斤盎司])?\s*[（(]?[\u4e00-\u9fff]"
)


def _collapse_ocr_decimal_space(raw: str, matched_text: str) -> str:
    """Collapse horizontal OCR space around '.' only when bound on a single line and not a list marker."""
    if not raw or "\n" in raw or "\r" in raw or not _OCR_SPACED_DOT.search(raw):
        return raw
    raw_norm = re.sub(r"[ \t\u00a0\u3000]+", " ", raw.strip())
    if not raw_norm:
        return raw
    found_valid_occurrence = False
    for ln in (matched_text or "").splitlines():
        ln_norm = re.sub(r"[ \t\u00a0\u3000]+", " ", ln)
        start = 0
        while True:
            pos = ln_norm.find(raw_norm, start)
            if pos == -1:
                break
            start = pos + 1
            at_clause_start = bool(re.search(r"(?:^|[；;。！？：:])\s*$", ln_norm[:pos]))
            clause_rest = re.split(r"[；;。！？]", ln_norm[pos:], maxsplit=1)[0]
            if at_clause_start and _ENUM_LIST_CLAUSE.match(clause_rest):
                continue
            found_valid_occurrence = True
            break
        if found_valid_occurrence:
            break
    if not found_valid_occurrence:
        return raw
    return _OCR_SPACED_DOT.sub(".", raw)


def _validate_decimal_binding(
    raw: str | None,
    value: str | None,
    matched_text: str,
    *,
    measure_type: str | None = None,
    unit: str | None = None,
) -> list[str]:
    errs = []
    compact_match = normalize_binding_text(matched_text)
    if value is not None:
        try:
            d = Decimal(value)
            if not d.is_finite():
                errs.append("nonfinite_decimal_value")
        except (InvalidOperation, ValueError):
            if isinstance(value, str) and _ISO_DATE.fullmatch(value.strip()):
                errs.append("calendar_date_not_scalar_value")
            else:
                errs.append("invalid_decimal_value")
            return errs
        if not raw or normalize_binding_text(raw) not in compact_match:
            errs.append("raw_value_text_not_in_bound_evidence")
        else:
            raw_for_nums = _collapse_ocr_decimal_space(raw, matched_text)
            if unit and re.search(r"\d", unit):
                c_unit = compact_text(unit).replace("／", "/")
                c_raw_u = compact_text(raw_for_nums).replace("／", "/")
                if c_unit and c_raw_u.lower().endswith(c_unit.lower()) and len(c_raw_u) > len(c_unit):
                    raw_for_nums = c_raw_u[: -len(c_unit)]
            nums = _NUMBER.findall(raw_for_nums)
            if len(nums) != 1 and measure_type == "level" and _PARENTHETICAL_DELTA.search(raw):
                outer_nums = _NUMBER.findall(_PARENTHETICAL_DELTA.sub("", raw))
                if len(outer_nums) == 1:
                    try:
                        outer_d = Decimal(outer_nums[0].replace(",", "").replace("，", "").replace("−", "-"))
                        if outer_d == d:
                            nums = outer_nums
                    except (InvalidOperation, ValueError):
                        pass
            if len(nums) != 1 and measure_type == "level" and (unit is None or compact_text(unit) in (":1", "：1")):
                m_ratio = re.fullmatch(r"\s*([+−-]?\d+(?:\.\d+)?)\s*[:：]\s*1\s*", raw)
                if m_ratio:
                    nums = [m_ratio.group(1)]
            if len(nums) != 1:
                errs.append("raw_value_text_ambiguous_number")
            else:
                try:
                    raw_d = Decimal(nums[0].replace(",", "").replace("，", "").replace("−", "-"))
                    allowed_scales = [Decimal(1)]
                    compact_raw = normalize_binding_text(raw)
                    unit_s = unit or ""
                    if f"{compact_raw}万" in compact_match and not unit_s.startswith("万"):
                        allowed_scales.append(Decimal(10_000))
                    if f"{compact_raw}亿" in compact_match and not unit_s.startswith("亿"):
                        allowed_scales.append(Decimal(100_000_000))
                    has_neg_cue = (
                        measure_type in {"absolute_change", "relative_change", "rate_change"}
                        or bool(_NEGATIVE_CUE.search(compact_match))
                    )
                    matched_exact = any(raw_d * sc == d for sc in allowed_scales)
                    matched_neg = d < 0 and has_neg_cue and any(-raw_d * sc == d for sc in allowed_scales)
                    if not (matched_exact or matched_neg):
                        errs.append("decimal_differs_from_raw_value_text")
                except (InvalidOperation, ValueError):
                    errs.append("raw_value_text_unparseable_decimal")
    elif raw is not None and normalize_binding_text(raw) not in compact_match:
        errs.append("raw_value_text_not_in_bound_evidence")
    return errs


def _finite_decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _range_bounds(raw: str) -> tuple[Decimal, Decimal] | None:
    compact = compact_text(raw)
    match = _NUMBER_RANGE.fullmatch(compact)
    if match:
        first, second = (
            Decimal(bound.replace(",", "").replace("，", "").replace("−", "-"))
            for bound in match.groups()
        )
        return first, second
    slash = _SLASH_RANGE.fullmatch(compact)
    if slash:
        first, second = (
            Decimal(bound.replace(",", "").replace("，", "").replace("−", "-"))
            for bound in slash.groups()
        )
        # Reject calendar month/day or year/crop-year slashes (e.g. 11/25, 2026/27, 2026/2027).
        if not (1 <= first <= 12 and 1 <= second <= 31 and first == int(first) and second == int(second)):
            if not (2000 <= first <= 2099 and (0 <= second <= 99 or 2000 <= second <= 2099)):
                return first, second
    return None


def _change_sign(raw: str, quote: str, matched_text: str) -> int | None:
    """Recognize a direction only when it attaches to the fact's numeric token."""
    raw, quote, matched = map(compact_text, (raw, quote, matched_text))
    if not raw or raw not in quote or raw not in matched:
        return None
    # The binder can return a whole block. Limit sign recovery to the bound quote,
    # including an attached sign omitted from the start of a uniquely located quote.
    offset = matched.find(quote)
    if offset > 0 and matched.count(quote) == 1 and raw == quote[:len(raw)]:
        prefix = matched[:offset]
        sign = re.search(r"(?<![0-9.+−-])[−+-]$", prefix)
        if sign:
            quote = sign[0] + quote
    token = re.compile(rf"(?<![0-9.]){re.escape(raw)}(?![0-9.])")
    directions = []
    for match in token.finditer(quote):
        prefix = quote[:match.start()]
        if re.search(r"\d[+−-]$", prefix):
            directions.append(None)
        elif raw.startswith("+") or prefix.endswith("+"):
            directions.append(1)
        elif raw.startswith(("-", "−")) or prefix.endswith(("-", "−")):
            directions.append(-1)
        elif _POSITIVE_CHANGE_PREFIX.search(prefix):
            directions.append(1)
        elif _NEGATIVE_CHANGE_PREFIX.search(prefix):
            directions.append(-1)
        else:
            directions.append(None)
    return directions[0] if directions and len(set(directions)) == 1 else None


def _locate_quote_span(quote: str, matched_text: str) -> tuple[int, int] | None:
    """Return unique (start, end) character span of quote in matched_text, or None."""
    if not quote or not matched_text:
        return None
    if matched_text.count(quote) == 1:
        start = matched_text.index(quote)
        return start, start + len(quote)
    q_norm = normalize_binding_text(quote)
    if not q_norm:
        return None
    chars: list[str] = []
    idx_map: list[int] = []
    for pos, ch in enumerate(matched_text):
        nc = normalize_binding_text(ch)
        for c in nc:
            chars.append(c)
            idx_map.append(pos)
    joined = "".join(chars)
    if joined.count(q_norm) == 1:
        hit_s = joined.index(q_norm)
        hit_e = hit_s + len(q_norm) - 1
        return idx_map[hit_s], idx_map[hit_e] + 1
    return None


def _fact_date_proof(row: dict[str, Any], matched_text: str) -> tuple[str | None, str]:
    """Use the quote's source sentence and an independently bound period."""
    period = row.get("period_text")
    if period and normalize_binding_text(period) not in normalize_binding_text(matched_text):
        period = None
    quote = row.get("quote") or matched_text
    if normalize_binding_text(quote) not in normalize_binding_text(matched_text):
        return period, ""
    span = _locate_quote_span(quote, matched_text)
    if span is not None:
        orig_s, orig_e = span
        left = _SENTENCE_END.split(matched_text[:orig_s])[-1]
        right = _SENTENCE_END.split(matched_text[orig_e:], maxsplit=1)[0]
        quote = left + matched_text[orig_s:orig_e] + right
    return period, quote


def _expand_unwrapped_block_text(evidence: dict[str, Any], page: dict[str, Any]) -> tuple[str, str]:
    """Reconstruct physically line-wrapped sentences across adjacent native blocks (never crossing `。`).
    Returns (expanded_text, table_header_proof).
    """
    matched_text = evidence.get("matched_text") or ""
    source_kind = evidence.get("source_kind") or ""
    block_ids = evidence.get("block_ids") or []
    table_header = ""

    if source_kind == "table_row" and block_ids:
        tbl_id = block_ids[0]
        for tbl in page.get("tables", []):
            if tbl.get("id") == tbl_id:
                hdr_rows = tbl.get("rows", [])[:2]
                hdr_txt = " ".join(
                    (c.get("text") or "").strip()
                    for r in hdr_rows
                    for c in r
                    if isinstance(c, dict) and (c.get("text") or "").strip()
                )
                return matched_text, hdr_txt

    if source_kind not in {"native_block", "native_adjacent_blocks", "native_multi_blocks"} or not block_ids:
        return matched_text, table_header

    blocks = [b for b in page.get("blocks", []) if (b.get("text") or "").strip()]
    id_to_idx = {b.get("id"): idx for idx, b in enumerate(blocks) if b.get("id")}
    first_idx = id_to_idx.get(block_ids[0])
    last_idx = id_to_idx.get(block_ids[-1])
    if first_idx is None:
        return matched_text, table_header

    # Walk backward up to 3 blocks ONLY while the preceding block is an unwrapped line continuation (no sentence terminator).
    prefix_parts: list[str] = []
    cur = first_idx - 1
    steps = 0
    while cur >= 0 and steps < 3:
        prev_txt = (blocks[cur].get("text") or "").strip()
        if not prev_txt or re.search(r"[。！？!?]\s*$", prev_txt):
            break
        if len(compact_text(prev_txt)) <= 12 and re.match(r"^(?:[【\[]|第[一二三四五六七八九十\d]+[部分章节])", prev_txt):
            break
        prefix_parts.append(prev_txt)
        cur -= 1
        steps += 1
    prefix_parts.reverse()

    # Check if this is a borderless PDF table row (e.g. "沪深300 -1.54% -4.76% -13.90%"):
    # collect up to 6 preceding short header blocks until finding a header row with comparison/period labels.
    if len(re.findall(r"[+−-]?\d+(?:\.\d+)?%", matched_text)) >= 2 and not re.search(r"[。！？]", matched_text):
        for back in range(1, min(12, first_idx + 1)):
            cand = (blocks[first_idx - back].get("text") or "").strip()
            if re.search(r"[。！？]", cand):
                break
            if len(compact_text(cand)) <= 40 and re.search(r"本周|上周|近一月|近三月|近一周|日涨跌|周涨跌|月涨跌|同比|环比|涨跌幅", cand):
                table_header = f"{cand} {table_header}".strip()
                if len(table_header) > 80:
                    break

    expanded = "\n".join([*prefix_parts, matched_text]) if prefix_parts else matched_text
    if last_idx is not None and last_idx + 1 < len(blocks) and not re.search(r"[。！？!?]\s*$", matched_text):
        next_txt = (blocks[last_idx + 1].get("text") or "").strip()
        if next_txt and not re.match(r"^(?:[•▪■●◆◇○►\uf0bf【\[]|(?:\d+[、.．]|[（(]\d+[)）]))", next_txt):
            expanded = expanded + "\n" + next_txt
    return expanded, table_header


def _fact_comparison_context(
    row: dict[str, Any], matched_text: str, *, fallback_text: str = "",
) -> tuple[str, str]:
    """Return (sentence_proof, block_header_proof) within the SAME bound block."""
    quote = row.get("quote") or matched_text
    if not matched_text or normalize_binding_text(quote) not in normalize_binding_text(matched_text):
        return "", ""
    span = _locate_quote_span(quote, matched_text)
    source_for_span = matched_text
    if span is None and fallback_text:
        span = _locate_quote_span(quote, fallback_text)
        source_for_span = fallback_text
    if span is not None:
        orig_s, orig_e = span
        left = _COMPARISON_SENTENCE_END.split(source_for_span[:orig_s])[-1]
        right = _COMPARISON_SENTENCE_END.split(source_for_span[orig_e:], maxsplit=1)[0]
        comp_sentence = left + source_for_span[orig_s:orig_e] + right
    else:
        comp_sentence = quote

    if _CONTRAST_ENTITY_CUE.search(comp_sentence):
        return comp_sentence, ""

    header_parts: list[str] = []
    stripped = matched_text.strip()
    compact_stripped = re.sub(r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff\d])", "", stripped)
    colon_m = _BLOCK_HEADER_COLON.match(compact_stripped)
    has_colon_ctx = bool(colon_m and _BLOCK_HEADER_CONTEXT.search(colon_m.group(1)))
    if has_colon_ctx:
        header_parts.append(colon_m.group(1))
    first_sent = _COMPARISON_SENTENCE_END.split(stripped, maxsplit=1)[0].strip()
    first_compact = re.sub(r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff\d])", "", first_sent)
    same_as_first = normalize_binding_text(first_sent) == normalize_binding_text(comp_sentence)
    is_breakdown = bool(_BREAKDOWN_START_CUE.search(comp_sentence.strip()))
    is_oi_cont = bool(_OI_CONTINUATION_CUE.search(comp_sentence.strip()))
    is_summary_lead = (
        bool(first_sent)
        and not same_as_first
        and bool(_BLOCK_HEADER_CONTEXT.search(first_compact))
        and bool(_SUMMARY_LEAD_MARKET_CUE.search(first_compact))
        and len(compact_text(first_sent)) <= 60
        and not re.search(r"[+−-]?\d+(?:\.\d+)?\s*(?:%|％|元|吨|手|点|美元|万)", first_sent)
    )
    if not same_as_first and first_sent and _BLOCK_HEADER_CONTEXT.search(first_compact):
        if is_breakdown or is_summary_lead:
            header_parts.append(first_sent)

    # Only inherit a block-opening temporal prefix into a later sentence when grounded by a
    # colon header (e.g. "焦煤：截至11月25日收盘"), summary lead, breakdown, or OI continuation.
    temporal_m = _BLOCK_TEMPORAL_PREFIX.match(compact_stripped)
    if temporal_m:
        t_tok = temporal_m.group(1)
        has_topic_colon = bool(re.match(r"^[\uf0bf•▪■●◆◇○►\s]*(?:\d+[、.．]|[（(]\d+[)）])?\s*[^，,。！？；\n]{1,12}[：:]", compact_stripped))
        if same_as_first or has_colon_ctx or has_topic_colon or is_summary_lead or is_breakdown or is_oi_cont:
            if not (_NON_DAILY_PERIOD_CONFLICT.search(comp_sentence) and _DAILY_SESSION_CUE.search(t_tok)):
                header_parts.append(t_tok)

    # Check the immediately preceding sentence inside the same bound block for breakdowns / OI continuation / same-release YoY.
    if span is not None:
        before_parts = [p.strip() for p in _COMPARISON_SENTENCE_END.split(source_for_span[:orig_s]) if p.strip()]
        # Last element of before_parts is the left side of comp_sentence itself if orig_s wasn't right after a terminator.
        left_of_comp = _COMPARISON_SENTENCE_END.split(source_for_span[:orig_s])[-1]
        prev_sents = before_parts[:-1] if left_of_comp.strip() else before_parts
        if prev_sents:
            prev_sent = prev_sents[-1]
            prev_compact = re.sub(r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff\d])", "", prev_sent)
            if is_breakdown and _BLOCK_HEADER_CONTEXT.search(prev_compact):
                header_parts.append(prev_sent)
            elif is_oi_cont:
                prior_all = re.sub(r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff\d])", "", " ".join(prev_sents[-2:]))
                dm = _DAILY_SESSION_CUE.search(_ASOF_CUTOFF_DATE.sub("", prior_all))
                if dm:
                    header_parts.append(dm.group(0))
            if row.get("comparison_kind") == "yoy" and not _COMPETING_YOY_CUE.search(comp_sentence):
                prior_block = " ".join(prev_sents)
                period_s = compact_text(row.get("period_text") or "")
                same_release_period = bool(period_s and normalize_binding_text(period_s) in normalize_binding_text(prior_block))
                if "同比" in prev_sent or ("同比" in prior_block and same_release_period):
                    header_parts.append("同比")
    return comp_sentence, " ".join(dict.fromkeys(header_parts))


def _normalize_basis_text(text: str) -> str:
    return normalize_binding_text(text).translate(_BASIS_PUNCT_NORM).rstrip("。！？；;!?")


def _basis_in_proof(basis: str, full_proof: str) -> bool:
    nb = _normalize_basis_text(basis)
    np = _normalize_basis_text(full_proof)
    if not nb:
        return True
    if nb in np:
        return True
    for prefix in ("周度", "月度", "日度"):
        if nb == f"{prefix}环比":
            p_idx = np.find(prefix)
            if p_idx != -1 and "环比" in np[p_idx:]:
                return True
    return False


_CHANGE_CUE_BEFORE_VALUE = re.compile(
    r"(?:[+−-]|上涨|下跌|上升|下降|增加|减少|增长|下滑|回落|回升|反弹|涨幅|跌幅|增幅|降幅|减幅|增速|扩大|缩小|收窄|走扩"
    r"|去库|累库|去化|增仓|减仓|涨|跌|增|减|升|降)"
    r"(?:了|约|逾|超|近|超过|达|为|至|[:：])?$"
)


def _change_cue_attached(prefix: str) -> bool:
    """A change verb, or a sign glued to a word (``库存-53.4``), directly before the number.

    A bare sign after another number (``3104-24`` in a flattened table row) is not a change cue:
    the column meaning is unknown and the cell may be a signed level (basis, spread).
    """
    m = _CHANGE_CUE_BEFORE_VALUE.search(prefix)
    if not m:
        return False
    if m.group(0)[:1] in "+−-":
        before = prefix[:m.start()]
        return bool(before) and not re.search(r"[0-9.%％]$", before)
    return True


_WEEK_SIGNED_PERIOD = re.compile(r"(?:上周|本周|当周|上一周)(?![一二三四五六日天末])")
_WEEK_FLOW_PERIOD = re.compile(r"(?:上周|上一周)(?![一二三四五六日天末])(?:去库|累库|去化|增仓|减仓)")
_CLAUSE_SPLIT = re.compile(r"[，,；;。！？!?\n]")
_CLAUSE_TIME_OR_BASIS = re.compile(
    r"今年|年内|年初|以来|累计|同比|去年|上年|上月|本月|月度|环比上月|较|相比|相较|同期|昨日|今日|当日|前一?日"
    r"|近[一二三两\d]+[周月年日天]|\d{1,2}月|\d{1,2}日|周[一二三四五六日天末]|月初|月末|年末|季度"
)
_CLAUSE_CHANGE_CONTINUATION = re.compile(r"^(?:涨幅|跌幅|增幅|降幅|减幅|幅度|变动|变化)")
_CONSECUTIVE_YEAR_BASIS = re.compile(r"(?:相比|相较|较|比|高于|低于)(?:于)?(20\d{2})年(?!\d{1,2}月)")
_CURRENT_YEAR_CUE = re.compile(r"(?<!较)(?<!比)(?<!于)(20\d{2})年(?!\d{1,2}月)")


def _signed_delta_attached(prefix: str) -> bool:
    """True only when an explicit ``+``/``−``/``-`` delta is glued to a non-numeric subject/metric."""
    return bool(prefix) and prefix[-1] in "+−-" and len(prefix) >= 2 and not re.search(r"[0-9.%％]$", prefix[:-1])


def _weekly_period_states_change(row: dict[str, Any], sentence: str) -> bool:
    """``上周X+640点，涨幅14.32%``: explicit signed delta (or 上周 flow verb) over that week.

    Unsigned general verbs like ``上周库存下降1.5%`` or ``本周下跌1.5%`` stay rejected so a
    weekly level compared YoY or an ambiguous week-to-date move is never mislabelled ``wow``.
    Any competing time/comparison cue (累计/同比/较…/dates/weekdays) disqualifies. Report-level
    daily/weekly headers are never used.
    """
    if row.get("measure_type") not in _CHANGE_TYPES:
        return False
    text = re.sub(r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff\d+−-])", "", sentence or "")
    raw = compact_text(row.get("raw_value_text") or "")
    num = _NUMBER.search(raw)
    if not num:
        return False
    token = num.group(0).lstrip("+−-")
    clauses = [compact_text(c) for c in _CLAUSE_SPLIT.split(text)]

    def _clause_has_signed_weekly_delta(cl: str) -> bool:
        if not _WEEK_SIGNED_PERIOD.search(cl) or _CLAUSE_TIME_OR_BASIS.search(_WEEK_SIGNED_PERIOD.sub("", cl)):
            return False
        for dm in re.finditer(r"[+−-]\d+(?:\.\d+)?", cl):
            if _WEEK_SIGNED_PERIOD.search(cl[:dm.start()]) and _signed_delta_attached(cl[:dm.start() + 1]):
                return True
        return False

    for idx, clause in enumerate(clauses):
        for m in re.finditer(rf"(?<![0-9.]){re.escape(token)}(?![0-9])", clause):
            before = clause[:m.start()]
            clean_clause = _WEEK_SIGNED_PERIOD.sub("", clause)
            if (
                _WEEK_SIGNED_PERIOD.search(before)
                and _signed_delta_attached(before)
                and not _CLAUSE_TIME_OR_BASIS.search(clean_clause)
            ):
                return True
            if (
                _WEEK_FLOW_PERIOD.search(clause[:m.end()])
                and _change_cue_attached(clause[max(0, m.start() - 8):m.start()])
                and not _CLAUSE_TIME_OR_BASIS.search(clean_clause)
            ):
                return True
            if (
                idx > 0
                and _CLAUSE_CHANGE_CONTINUATION.match(clause)
                and _change_cue_attached(clause[max(0, m.start() - 8):m.start()])
                and not _CLAUSE_TIME_OR_BASIS.search(clause)
                and _clause_has_signed_weekly_delta(clauses[idx - 1])
            ):
                return True
    return False


def _is_comparison_frequency_explicit(
    row: dict[str, Any],
    proof: str,
    *,
    comparison_proof: str = "",
    sentence_proof: str = "",
    header_proof: str = "",
) -> bool:
    comparison = row.get("comparison_kind")
    basis = row.get("comparison_basis_text")
    if comparison not in _COMPARISON_FREQUENCY:
        return True
    reference = f"{basis or ''} {comparison_proof} {header_proof} {sentence_proof or proof}".strip()
    reference = re.sub(r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff\d])", "", reference)
    basis_is_weekday = bool(basis and _WEEKDAY_BASIS.search(compact_text(basis)))
    direct = (not basis_is_weekday) and bool(re.search(_COMPARISON_FREQUENCY[comparison], reference, re.I | re.ASCII))
    table_frequency = any(
        label in comparison_proof and (not basis or compact_text(basis) == label)
        for label in _TABLE_COMPARISON_FREQUENCY.get(comparison, ())
    )
    ctx = re.sub(
        r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff\d])", "",
        f"{header_proof} {sentence_proof or proof} {row.get('period_text') or ''}",
    )
    consec_year = False
    if (not basis_is_weekday) and comparison == "yoy":
        y_prev = _CONSECUTIVE_YEAR_BASIS.search(compact_text(reference))
        if y_prev:
            prev_y = int(y_prev.group(1))
            consec_year = any(int(yc.group(1)) == prev_y + 1 for yc in _CURRENT_YEAR_CUE.finditer(compact_text(ctx)))
    consec_month = False
    if (not basis_is_weekday) and comparison == "mom":
        m_prev = _CONSECUTIVE_MONTH_BASIS.search(compact_text(reference))
        if m_prev:
            prev_m = int(m_prev.group(1))
            for m_cur in _CURRENT_MONTH_CUE.finditer(compact_text(ctx)):
                cur_m = int(m_cur.group(1))
                if (cur_m == prev_m + 1) or (cur_m == 1 and prev_m == 12):
                    consec_month = True
                    break
    monthly = (not basis_is_weekday) and comparison == "mom" and (
        consec_month
        or ("环比" in reference and bool(re.search(
            r"月度|\d{1,2}月|\bmonthly\b", ctx, re.I | re.ASCII,
        )))
    )
    weekly = (not basis_is_weekday) and comparison == "wow" and (
        (("环比" in reference or "上期" in reference) and bool(re.search(
            r"周度|当周|本周|上周(?![一二三四五六日天])|(?:第)?\d{1,2}周|最近一周|最新一周"
            r"|(?<![本上当每下前近昨今])周(?:产量|表需|消费|需求|库存|开工|出货|到港|发运)"
            r"|\b(?:weekly|week\s*\d{1,2})\b",
            ctx, re.I | re.ASCII,
        )))
        or bool(re.search(r"周度[^\n。；]{0,12}[+−-]\d", reference))
        or (bool(re.search(r"上周(?![一二三四五六日天])", reference)) and (
            (row.get("measure_type") == "qualitative_state" and bool(_WEEKLY_QUAL_STATE_CUE.search(reference)))
            or bool(_WEEKLY_INDEX_SECTOR_CUE.search(f"{row.get('subject') or ''} {reference}"))
        ))
        or (bool(re.search(r"本周", reference)) and (
            (row.get("measure_type") == "qualitative_state" and bool(_WEEKLY_QUAL_STATE_CUE.search(reference)))
            or bool(_WEEKLY_INDEX_SECTOR_CUE.search(f"{row.get('subject') or ''} {reference}"))
        ))
    )
    if (not weekly) and (not basis_is_weekday) and comparison == "wow":
        weekly = _weekly_period_states_change(row, sentence_proof or proof)
    daily = (not basis_is_weekday) and comparison == "dod" and "环比" in reference and bool(re.search(
        r"日度|当日|本日|昨日|前一日|上一交易日|\bdaily\b", ctx, re.I | re.ASCII,
    ))
    semi_sent = sentence_proof or ""
    first_semi = ""
    if semi_sent and ("；" in semi_sent or ";" in semi_sent):
        segs = re.split(r"[；;]", semi_sent)
        first_semi = segs[0]
        np_q = normalize_binding_text(proof)
        for seg in segs:
            if np_q and np_q in normalize_binding_text(seg):
                semi_sent = seg
                break
    up_to_val = _sentence_up_to_value_clause(semi_sent, row.get("raw_value_text"), proof) if semi_sent else ""
    lead_conflict = first_semi if (first_semi and first_semi != semi_sent and _NON_DAILY_PERIOD_CONFLICT.search(first_semi)) else ""
    compact_scope = compact_text(f"{lead_conflict} {proof} {up_to_val}")
    bare_hb = bool(re.search(r"(?<!日)(?<!日度)环比", compact_scope)) or compact_text(basis or "") == "环比"
    ref_for_daily = _ASOF_CUTOFF_DATE.sub("", reference)
    slash_dash_close = bool(re.search(
        r"(?<!\d)(?:0?[1-9]|1[0-2])[/-](?:0?[1-9]|[12]\d|3[01])(?!\d)[^\n。！？；]{0,28}(?:收(?:于|至|报)|报收)",
        ref_for_daily,
    ))
    daily_session = (
        (not basis_is_weekday)
        and (not bare_hb)
        and comparison == "dod"
        and not _NON_DAILY_PERIOD_CONFLICT.search(compact_scope)
        and (
            bool(_DAILY_CLOSE_CHANGE.search(ref_for_daily))
            or slash_dash_close
            or (
                bool(_DAILY_SESSION_CUE.search(ref_for_daily))
                and bool(_DAILY_MARKET_CONTEXT.search(f"{row.get('subject') or ''} {row.get('metric') or ''} {ref_for_daily}"))
            )
        )
    )
    return bool(direct or consec_year or table_frequency or monthly or weekly or daily or daily_session)


def _recover_truncated_quote_number(
    row: dict[str, Any],
    evidence: dict[str, Any] | None,
    page: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Extend a truncated quote to include an immediately adjacent verbatim number (same sentence only)."""
    if evidence is None:
        return row, evidence
    raw = row.get("raw_value_text")
    quote = row.get("quote") or ""
    matched_text = evidence.get("matched_text") or ""
    if not raw or not quote or not matched_text:
        return row, evidence
    if re.search(r"[。！？；;!?]\s*$", quote):
        return row, evidence
    raw_norm = normalize_binding_text(raw)
    if not raw_norm or not re.search(r"\d", raw_norm):
        return row, evidence
    if raw_norm in normalize_binding_text(quote):
        return row, evidence

    def _find_adjacent_end(tail: str) -> int | None:
        # Restrict search to before any sentence terminator and within 20 chars.
        stop = re.search(r"[。！？；;!?]", tail)
        window = tail[:stop.start()] if stop else tail
        window = window[:24]
        chars: list[str] = []
        idx_map: list[int] = []
        for pos, ch in enumerate(window):
            nc = normalize_binding_text(ch)
            for c in nc:
                chars.append(c)
                idx_map.append(pos)
        joined = "".join(chars)
        hit = joined.find(raw_norm)
        if hit == -1 or hit > 16:
            return None
        end_pos = idx_map[hit + len(raw_norm) - 1] + 1
        # Include immediately trailing unit characters (e.g. %, 万吨, 元/吨) when attached.
        unit_m = re.match(r"\s*(?:[%％]|(?:万|亿)?(?:吨|手|桶|元(?:/吨|/克|/公斤)?|美元(?:/吨|/桶)?|点|家|座|天|年))", window[end_pos:])
        if unit_m:
            end_pos += unit_m.end()
        return end_pos

    span = _locate_quote_span(quote, matched_text)
    if span is None:
        return row, evidence
    q_start, q_end = span

    # Case A: verbatim raw_value_text sits immediately after quote in the SAME bound block.
    tail_same = matched_text[q_end:]
    end_same = _find_adjacent_end(tail_same)
    if end_same is not None:
        updated_row = dict(row)
        updated_row["quote"] = matched_text[q_start:q_end + end_same]
        return updated_row, evidence

    # Case B: quote ends at the very end of the bound native block (line wrap into next block).
    if (
        raw_norm not in normalize_binding_text(matched_text)
        and evidence.get("source_kind") in {"native_block", "native_adjacent_blocks"}
        and len(compact_text(tail_same)) <= 2
        and not re.search(r"[。！？；;!?]\s*$", quote)
    ):
        blocks = [b for b in page.get("blocks", []) if (b.get("text") or "").strip()]
        block_ids = evidence.get("block_ids") or []
        if blocks and block_ids:
            last_id = block_ids[-1]
            for idx, blk in enumerate(blocks[:-1]):
                if blk.get("id") == last_id:
                    next_b = blocks[idx + 1]
                    next_txt = (next_b.get("text") or "").strip()
                    end_next = _find_adjacent_end(next_txt)
                    if end_next is not None:
                        updated_row = dict(row)
                        updated_row["quote"] = quote + next_txt[:end_next]
                        updated_ev = {
                            **evidence,
                            "source_kind": "native_adjacent_blocks",
                            "block_ids": [*block_ids, next_b["id"]],
                            "bboxes": [*(evidence.get("bboxes") or []), next_b["bbox"]],
                            "matched_text": matched_text + "\n" + next_txt,
                        }
                        return updated_row, updated_ev
                    break
    return row, evidence


def repair_fact_item(
    row: dict[str, Any],
    matched_text: str,
    *,
    comp_sentence: str = "",
    block_header: str = "",
) -> dict[str, Any]:
    """Repair a projection from bound proof, preserving the original extraction payload."""
    repaired = dict(row)
    asof = row.get("asof")
    if isinstance(asof, str) and not _valid_iso_date(asof):
        complete = complete_fact_date(asof)
        period, quote = _fact_date_proof(row, matched_text)
        if complete and resolve_fact_asof(period, quote, raw_value_text=row.get("raw_value_text")) == complete:
            repaired["asof"] = complete
        elif partial := _PARTIAL_DATE.fullmatch(compact_text(asof)):
            try:
                date(2000, int(partial[1]), int(partial[2] or partial[3]))
            except ValueError:
                pass
            else:
                repaired["asof"] = None
                if not row.get("period_text"):
                    repaired["period_text"] = asof

    for f_null in ("unit", "comparison_basis_text", "period_text", "source_name"):
        fv = repaired.get(f_null)
        if isinstance(fv, str) and fv.strip().lower() in _NULL_LITERALS:
            repaired[f_null] = None

    val_raw = row.get("value")
    if isinstance(val_raw, str) and val_raw.strip().lower() in {"null", "none", "n/a"}:
        repaired["value"] = None
    elif isinstance(val_raw, str) and _THOUSANDS_DECIMAL.fullmatch(val_raw.strip()):
        repaired["value"] = val_raw.strip().replace(",", "").replace("，", "").replace("−", "-")

    value = _finite_decimal(repaired.get("value"))
    raw = repaired.get("raw_value_text") or ""
    measure = repaired.get("measure_type")
    quote = repaired.get("quote") or matched_text
    unit_clean = compact_text(repaired.get("unit") or "")

    if measure == "absolute_change" and standard_unit(repaired.get("unit")) == "bp":
        repaired["measure_type"] = "rate_change"
        measure = "rate_change"
    elif (
        measure == "rate_change"
        and standard_unit(repaired.get("unit")) == "%"
        and re.search(r"月率|年率|季率", f"{repaired.get('subject') or ''} {repaired.get('metric') or ''} {quote}")
    ):
        if repaired.get("comparison_kind") in _COMPARISON_FREQUENCY:
            repaired["measure_type"] = "relative_change"
            measure = "relative_change"
        else:
            repaired["measure_type"] = "level"
            measure = "level"
            if repaired.get("comparison_kind") == "explicit_reference" and compact_text(repaired.get("comparison_basis_text") or "") == "前值":
                repaired["comparison_kind"] = "unknown"
                repaired["comparison_basis_text"] = None
    elif (
        measure == "absolute_change"
        and standard_unit(repaired.get("unit")) == "%"
        and raw.strip().endswith(("%", "％"))
        and repaired.get("metric_category") != "operating_rate"
        and not _RATE_METRIC_CUE.search(f"{repaired.get('subject') or ''} {repaired.get('metric') or ''} {quote}")
    ):
        repaired["measure_type"] = "relative_change"
        measure = "relative_change"

    # Single-point approximation repair: range with 1 numeric token + approx cue -> level.
    if measure == "range" and raw and not _range_bounds(raw) and not _SUPPORT_RESISTANCE.search(compact_text(raw)):
        nums = _NUMBER.findall(raw)
        if len(nums) == 1:
            token_d = _finite_decimal(nums[0].replace(",", "").replace("，", "").replace("−", "-"))
            if token_d is not None and normalize_binding_text(nums[0]) in normalize_binding_text(matched_text):
                if value is not None and value == token_d and _APPROX_CUE.search(f"{raw} {comp_sentence or quote}"):
                    repaired["measure_type"] = "level"
                    repaired["raw_value_text"] = nums[0]
                    measure = "level"
                    raw = nums[0]
                elif value is None and _APPROX_CUE.search(raw):
                    repaired["measure_type"] = "level"
                    repaired["raw_value_text"] = nums[0]
                    repaired["value"] = str(token_d)
                    measure = "level"
                    raw = nums[0]
                    value = token_d

    # Steady numeric level mislabelled as qualitative_state (e.g. "持平于-2350元/金属吨", "维持327吨", "均持平，分别为15.29元/卡·时").
    if measure == "qualitative_state" and value is not None and raw:
        unit_s = (repaired.get("unit") or "").strip()
        is_calendar_unit = bool(re.search(r"年|月|日|周|季|均线", unit_s))
        c_quote_steady = compact_text(quote)
        c_raw_steady = compact_text(raw)
        steady_direct = bool(re.search(rf"(?:{_STEADY_LEVEL_CUE.pattern})\s*{re.escape(c_raw_steady)}", c_quote_steady))
        steady_list = bool(
            unit_s
            and re.search(
                rf"均?持平[，,]分别为[^。！？；\n]*?(?<![0-9.]){re.escape(c_raw_steady)}{re.escape(compact_text(unit_s))}",
                c_quote_steady,
            )
        )
        if (
            not is_calendar_unit
            and (standard_unit(unit_s) is not None or bool(re.search(r"元/|美元/|吨|桶|手|%|％", unit_s)))
            and (steady_direct or steady_list)
        ):
            repaired["measure_type"] = "level"
            measure = "level"
            if steady_list:
                repaired["comparison_kind"] = "unknown"
                repaired["comparison_basis_text"] = None
            elif repaired.get("comparison_basis_text") and not _COMPARISON_PHRASE.search(repaired["comparison_basis_text"]):
                repaired["comparison_basis_text"] = None

    # Ratio unit cleanup (":1") and daily-average unit normalization ("日均...万吨" vs "万吨/天").
    if measure == "level" and (repaired.get("unit") or "").strip() in (":1", "：1") and raw:
        if re.fullmatch(r"\s*[+−-]?\d+(?:\.\d+)?\s*[:：]\s*1\s*", raw):
            repaired["unit"] = None
    if (repaired.get("unit") or "").strip() in ("万吨/天", "万吨/日") and matched_text:
        cm_u = compact_text(matched_text).replace("／", "/")
        if "万吨/天" not in cm_u and "万吨/日" not in cm_u and "日均" in cm_u and "万吨" in cm_u:
            repaired["unit"] = "万吨"

    # Negative accounting level where minus sign is bound directly before raw in quote & matched_text (e.g. "毛利-121.42元/吨").
    if (
        measure == "level"
        and value is not None and value < 0
        and raw and not raw.strip().startswith(("-", "−", "+"))
    ):
        nb_raw = normalize_binding_text(raw)
        if (
            nb_raw
            and re.search(rf"(?<![0-9A-Za-z.%％])[-−]{re.escape(nb_raw)}", normalize_binding_text(quote))
            and re.search(rf"(?<![0-9A-Za-z.%％])[-−]{re.escape(nb_raw)}", normalize_binding_text(matched_text))
        ):
            repaired["raw_value_text"] = f"-{raw.strip()}"
            raw = repaired["raw_value_text"]

    # Signed/parenthesized raw_value_text cleanup when verbatim number + verbal polarity are bound in quote.
    if raw and normalize_binding_text(raw) not in normalize_binding_text(matched_text):
        r_strip = raw.strip()
        compact_q = compact_text(quote)
        compact_m = compact_text(matched_text)
        if r_strip.endswith(("%", "％")):
            inner = r_strip[:-1].strip()
            if inner and (f"({inner})%" in compact_q or f"（{inner}）%" in compact_q or f"({inner})％" in compact_q or f"（{inner}）％" in compact_q):
                repaired["raw_value_text"] = inner
                raw = inner
        if measure in _CHANGE_TYPES | {"level"} and raw.strip().startswith(("-", "−", "+")):
            sign_ch = raw.strip()[0]
            abs_raw = raw.strip()[1:].strip()
            if abs_raw and normalize_binding_text(abs_raw) in normalize_binding_text(quote) and normalize_binding_text(abs_raw) in normalize_binding_text(matched_text):
                pos = compact_q.find(compact_text(abs_raw))
                prefix_q = compact_q[:pos] if pos != -1 else ""
                if sign_ch in ("-", "−") and (
                    _change_sign(abs_raw, quote, matched_text) == -1
                    or bool(_SIGNED_NEG_VERB.search(prefix_q))
                ):
                    repaired["raw_value_text"] = abs_raw
                    raw = abs_raw
                elif sign_ch == "+" and (
                    _change_sign(abs_raw, quote, matched_text) == 1
                    or bool(_SIGNED_POS_VERB.search(prefix_q))
                ):
                    repaired["raw_value_text"] = abs_raw
                    raw = abs_raw

    if value is not None and measure in _CHANGE_TYPES:
        if value > 0 and _change_sign(raw, quote, matched_text) == -1:
            corrected = str(value.copy_negate())
            if not _validate_decimal_binding(raw, corrected, matched_text, measure_type=measure, unit=repaired.get("unit")):
                repaired["value"] = corrected
    if measure == "range" and repaired.get("metric_category") == "price" and value is None:
        bounds = _range_bounds(raw)
        matches = list(_SUPPORT_RESISTANCE.finditer(quote)) if bounds else []
        if len(matches) == 1:
            match = matches[0]
            endpoints = tuple(_finite_decimal(n.replace(",", "").replace("−", "-")) for n in match.groups())
            if endpoints == bounds and compact_text(match[0]) in compact_text(matched_text):
                repaired["raw_value_text"] = match[0]
    if value is not None and measure == "range" and all(
        compact_text(raw) in compact_text(text) for text in (quote, matched_text)
    ):
        if value in (_range_bounds(raw) or ()):
            repaired["value"] = None
    if measure == "level" and repaired.get("comparison_kind") not in (None, "unknown"):
        c_quote = compact_text(quote)
        c_raw = compact_text(raw)
        raw_pos = c_quote.find(c_raw) if c_raw else -1
        is_change_metric = bool(re.search(r"(?:变化|变动|涨跌(?:幅|额)?|增减)$", (repaired.get("metric") or "").strip()))
        trailing_clause_only = (
            raw_pos >= 0
            and not _COMPARISON_PHRASE.search(c_quote[:raw_pos])
            and bool(_COMPARISON_PHRASE.search(c_quote[raw_pos + len(c_raw):]))
            and not is_change_metric
        )
        no_comp_in_quote = (
            raw_pos >= 0
            and not _COMPARISON_PHRASE.search(c_quote)
            and not is_change_metric
            and not _explicit_change_in_evidence(repaired, quote)
        )
        endpoint_after_to = (
            raw_pos >= 0
            and not is_change_metric
            and bool(re.search(rf"(?:同比|环比|[涨跌增减升降])[+−-]?\d+(?:\.\d+)?[%％]?至{re.escape(c_raw)}", c_quote))
        )
        if not _COMPARISON_PHRASE.search(repaired.get("comparison_basis_text") or ""):
            repaired["comparison_kind"] = "unknown"
        elif trailing_clause_only or no_comp_in_quote or endpoint_after_to or (
            raw
            and (
                (repaired.get("comparison_kind") == "explicit_reference"
                 and re.search(rf"较.{{1,18}}(?:的|高位|低位|均值)\s*{re.escape(c_raw)}", c_quote))
                or re.search(rf"(?:{_PRIOR_REF_LEVEL_CUE.pattern}){re.escape(c_raw)}", c_quote)
            )
        ):
            repaired["comparison_kind"] = "unknown"
            repaired["comparison_basis_text"] = None
    if measure == "level" and repaired.get("comparison_kind") in (None, "unknown"):
        basis = repaired.get("comparison_basis_text")
        if basis and not _COMPARISON_PHRASE.search(quote) and not _COMPARISON_PHRASE.search(basis):
            repaired["comparison_basis_text"] = None

    # Clear spurious bare calendar-date / period comparison_basis_text when frequency is already explicit.
    basis = repaired.get("comparison_basis_text")
    if basis and matched_text:
        full_ctx = f"{quote} {comp_sentence} {block_header}".strip()
        b_clean = compact_text(basis)
        if (
            not _basis_in_proof(basis, full_ctx)
            and _BARE_DATE_OR_PERIOD_BASIS.fullmatch(b_clean)
            and not _COMPARISON_PREFIX_CUE.search(b_clean)
        ):
            ck = repaired.get("comparison_kind")
            if ck in (None, "unknown"):
                repaired["comparison_basis_text"] = None
            elif ck in _COMPARISON_FREQUENCY:
                contradicts_ck = (
                    (ck == "dod" and bool(_WEEKLY_BARE_BASIS.search(b_clean) or _MONTHLY_BARE_BASIS.search(b_clean)))
                    or (ck == "wow" and bool(_DAILY_BARE_BASIS.search(b_clean) or _MONTHLY_BARE_BASIS.search(b_clean)))
                    or (ck == "mom" and bool(_DAILY_BARE_BASIS.search(b_clean) or _WEEKLY_BARE_BASIS.search(b_clean)))
                    or (ck == "yoy" and bool(_DAILY_BARE_BASIS.search(b_clean) or _WEEKLY_BARE_BASIS.search(b_clean) or _MONTHLY_BARE_BASIS.search(b_clean)))
                )
                if not contradicts_ck:
                    candidate = {**repaired, "comparison_basis_text": None}
                    if _is_comparison_frequency_explicit(
                        candidate, quote, sentence_proof=comp_sentence, header_proof=block_header,
                    ):
                        repaired["comparison_basis_text"] = None
    return repaired


_EXTRA_PRODUCT_SYMBOLS = {
    "铸造铝合金": "ad",
    "铝合金": "ad",
}


def _resolve_single_symbol(name: str | None) -> str | None:
    if not name:
        return None
    key = name.strip()
    if key in _EXTRA_PRODUCT_SYMBOLS:
        return _EXTRA_PRODUCT_SYMBOLS[key]
    canon = key if key in PRODUCT_CATALOG else PRODUCT_SYNONYMS.get(key) or PRODUCT_SYNONYMS.get(key.lower())
    if canon in _EXTRA_PRODUCT_SYMBOLS:
        return _EXTRA_PRODUCT_SYMBOLS[canon]
    if not canon or canon not in PRODUCT_CATALOG:
        return None
    sym = PRODUCT_CATALOG[canon].get("symbol", "")
    return sym.lower() if re.fullmatch(r"[A-Za-z]{1,3}", sym) else None


def _normalize_trade_text(text: str) -> str:
    s = text or ""
    s = re.sub(r"([+−-])\s*\n\s*(\d)", r"\1\2", s)
    s = re.sub(r"(\d)\s+[-−—–－]\s*(\d)", r"\1-\2", s)
    s = re.sub(r"(\d)\s*[-−—–－]\s+(\d)", r"\1-\2", s)
    s = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", s)
    return s.replace("−", "-").replace("．", ".")


def _extract_trade_tokens(text: str) -> set[str]:
    return set(_TRADE_NUMBER.findall(_normalize_trade_text(text)))


def _level_bound_in_evidence(level: str, quote: str, matched_text: str) -> bool:
    tokens = _extract_trade_tokens(level)
    if tokens:
        bound_tokens = _extract_trade_tokens(matched_text)
        quote_tokens = _extract_trade_tokens(quote)
        return tokens <= (bound_tokens & quote_tokens)
    norm_level = normalize_binding_text(level)
    if not norm_level:
        return False
    return norm_level in normalize_binding_text(quote) and norm_level in normalize_binding_text(matched_text)


_SPREAD_SHORT_PRODUCT_MAP: dict[str, str] = {
    "螺": "螺纹钢", "卷": "热轧卷板", "矿": "铁矿石", "煤": "焦煤", "焦": "焦炭",
    "棕": "棕榈油", "金": "黄金", "银": "白银", "铜": "铜", "铝": "铝", "锌": "锌",
    "镍": "镍", "锡": "锡", "铅": "铅", "胶": "天然橡胶", "糖": "白糖", "棉": "棉花",
    "猪": "生猪", "蛋": "鸡蛋", "碱": "纯碱", "玻": "玻璃", "醇": "甲醇",
}
_NAMED_CROSS_SPREAD_PAIRS: tuple[tuple[re.Pattern[str], tuple[str, str]], ...] = (
    (re.compile(r"卷螺(?:价)?差|卷螺比"), ("热轧卷板", "螺纹钢")),
    (re.compile(r"螺卷(?:价)?差|螺卷比"), ("螺纹钢", "热轧卷板")),
    (re.compile(r"螺矿(?:比|价差)"), ("螺纹钢", "铁矿石")),
    (re.compile(r"豆棕(?:价差|比价)?"), ("豆油", "棕榈油")),
    (re.compile(r"菜棕(?:价差|比价)?"), ("菜油", "棕榈油")),
    (re.compile(r"豆菜(?:油)?(?:价差|比价)?"), ("豆油", "菜油")),
    (re.compile(r"豆菜(?:粕)?(?:价差|比价)?"), ("豆粕", "菜粕")),
    (re.compile(r"油粕比"), ("豆油", "豆粕")),
    (re.compile(r"油粕比"), ("菜油", "菜粕")),
    (re.compile(r"金银比|金银价差"), ("黄金", "白银")),
    (re.compile(r"焦化利润|煤焦比"), ("焦炭", "焦煤")),
    (re.compile(r"淀粉[-−—–/]玉米(?:价差)?"), ("玉米淀粉", "玉米")),
)
_SPREAD_SHRINK_CUE = re.compile(r"收敛|做缩|走缩|逢高空|逢高做缩|压制|走弱|偏弱|回落")
_SPREAD_EXPAND_CUE = re.compile(r"扩张|走扩|做扩|走强|偏强|利多|逢低多|逢低做扩")


def _canonical_leg_key(leg_raw: str | None) -> str:
    if not leg_raw:
        return ""
    s = re.sub(r"(?:月合约|合约|月)$", "", normalize_binding_text(leg_raw)).strip().lower()
    m = re.fullmatch(r"([a-z]{1,3}|[\u4e00-\u9fff]{1,6})?(?:2[3-9]|[4-9])?0?([1-9]|1[0-2])", s)
    if m:
        return f"{m.group(1) or ''}:{int(m.group(2))}"
    return s


def _month_pair_role_ok(nq: str, match: re.Match[str], mm: int, field: str) -> bool:
    m1, m2 = int(match.group(1)), int(match.group(2))
    if m1 == m2 or mm not in (m1, m2):
        return False
    c_start = max((nq.rfind(sep, 0, match.start()) for sep in "。！？；;\n"), default=-1) + 1
    c_ends = [pos for sep in "。！？；;\n" if (pos := nq.find(sep, match.end())) != -1]
    clause = nq[c_start : min(c_ends) if c_ends else len(nq)]
    has_zheng = bool(re.search(r"正套|买[近进][抛卖]远|卖远买近|多近空远|空远多近", clause))
    has_fan = bool(re.search(r"反套|买远[抛卖]近|卖近买远|空近多远|多远空近", clause))
    if has_zheng and not has_fan:
        return (field == "long_leg" and mm == m1) or (field == "short_leg" and mm == m2)
    if has_fan and not has_zheng:
        return (field == "long_leg" and mm == m2) or (field == "short_leg" and mm == m1)
    return True


def _single_spread_leg_bound_in_evidence(
    leg_raw: str,
    row: dict[str, Any],
    quote: str,
    matched_text: str,
    report_products: list[str] | None = None,
    *,
    field: str = "long_leg",
    other_leg_override: str | None = None,
) -> bool:
    leg = normalize_binding_text(leg_raw)
    if not leg:
        return False
    nq = normalize_binding_text(quote or "")
    nm = normalize_binding_text(matched_text or "")
    nq_low, nm_low = nq.lower(), nm.lower()
    standalone_pat = (
        re.compile(rf"(?<![0-9*×xX]){re.escape(leg)}(?![0-9]|[-−—–/~～&＆](?:0?[1-9]|1[0-2])(?![0-9]))", re.I)
        if leg[-1].isdigit()
        else None
    )
    if standalone_pat is not None:
        if standalone_pat.search(nq) and standalone_pat.search(nm):
            return True
    elif re.search(rf"(?<![0-9*×xX]){re.escape(leg)}", nq) and re.search(rf"(?<![0-9*×xX]){re.escape(leg)}", nm):
        return True

    tgt = (row.get("target_product") or "").strip()
    _, tgt_surf = _expand_target_product_scope(tgt, include_upstream=False)
    sym_t = _resolve_single_symbol(tgt)
    allowed_prefs = {s for s in tgt_surf if s} | ({sym_t} if sym_t else set())
    tgt_grounded = any(tok and not tok.isascii() and tok in nm_low for tok in allowed_prefs) or (
        bool(report_products) and len({p for p in report_products if p}) == 1 and tgt in (report_products or [])
    )
    is_active_strategy = (
        row.get("stance_type") == "trading_strategy"
        or row.get("strategy_action") not in {None, "none"}
    )
    has_explicit_order_cue = bool(re.search(r"正套|反套|多|空|买|卖|做扩|做缩|做阔|套利建议|套利机会|套利策略", nq))

    # 1) Leg with optional product prefix + optional year digit(s) + month + optional 月/合约
    #    (supports UR01/UR05, 豆粕9月合约, 铜2603, TA605, 03, 9月, 2605).
    m_leg = re.fullmatch(
        r"([A-Za-z]{1,3}|[\u4e00-\u9fff]{1,8})?(?:(2[3-9]|[4-9])(0[1-9]|1[0-2])|(0?[1-9]|1[0-2]))(?:月合约|月|合约)?",
        leg,
    )
    if m_leg:
        pref = (m_leg.group(1) or "").lower()
        yy = m_leg.group(2) or ""
        mm_str = m_leg.group(3) or m_leg.group(4)
        mm = int(mm_str)
        yymm = f"{yy}{mm:02d}" if yy else None
        pref_ok = (not pref) or (pref in allowed_prefs) or (pref in nm_low and pref in nq_low)
        if pref_ok:
            # 1a) Explicit role-grounded `多/买` vs `空/卖` contract/month expression (`空9月多11月`, `多01空05`, `多TA605`).
            # When `pref` is set on the leg (e.g. `纯碱05`), require `pref` in the quote so unprinted prefixes still fail.
            role_verb = r"(?:多|买(?:入)?)" if field == "long_leg" else r"(?:空|卖(?:出)?|抛)"
            mm_toks = [rf"0?{mm}(?:月)?(?:合约)?"]
            if yymm:
                mm_toks.insert(0, rf"{re.escape(yymm)}(?:合约)?")
            mm_alt = "|".join(mm_toks)
            pref_req = re.escape(pref) if pref else r""
            role_pat = re.compile(rf"{role_verb}{pref_req}(?:{mm_alt})(?![0-9])", re.I)
            if role_pat.search(nq_low) and role_pat.search(nm_low):
                return True
            # 1b) Shorthand month-pair with shared prefix (`UR01-05`, `豆粕9-1`, `铜2602和2603`).
            # Non-dash separators (`&`, `＆`, `和`, `与`) require an active strategy/order cue so pure comparisons stay rejected.
            sep_pat = r"[-−—–/~～&＆和与]" if (is_active_strategy and has_explicit_order_cue) else r"[-−—–/~～]"
            if pref:
                pair_pat = re.compile(
                    rf"{re.escape(pref)}(?:2[3-9]|[4-9])?(0?[1-9]|1[0-2])(?:月|合约)?{sep_pat}(?:{re.escape(pref)})?(?:2[3-9]|[4-9])?(0?[1-9]|1[0-2])(?![0-9*×xX])",
                    re.I,
                )
                q_pairs = [m for m in pair_pat.finditer(nq_low) if _month_pair_role_ok(nq, m, mm, field)]
                if q_pairs and any(
                    (int(qm.group(1)), int(qm.group(2))) == (int(mm_m.group(1)), int(mm_m.group(2)))
                    for qm in q_pairs
                    for mm_m in pair_pat.finditer(nm_low)
                ):
                    return True
            # 1c) Bare `<m1>-<m2>` or fused `15正套`/`59反套` when bare leg or prefix matches grounded target.
            if (not pref) or (pref in allowed_prefs and (tgt_grounded or pref in nm_low)):
                bare_pair = re.compile(
                    rf"(?<![0-9.*×xX])(?:2[3-9]|[4-9])?(0?[1-9]|1[0-2])(?:月|合约)?{sep_pat}(?:2[3-9]|[4-9])?(0?[1-9]|1[0-2])(?:月|合约)?(?![0-9*×xX]|[-/.]\d)"
                )
                if not pref or re.search(r"正套|反套|套利|月差|价差|跨期|合约间", nq):
                    q_bare = [m for m in bare_pair.finditer(nq) if _month_pair_role_ok(nq, m, mm, field)]
                    if q_bare and any(
                        (int(qm.group(1)), int(qm.group(2))) == (int(mm_m.group(1)), int(mm_m.group(2)))
                        for qm in q_bare
                        for mm_m in bare_pair.finditer(nm)
                    ):
                        return True
                fused_pair = re.compile(r"(?<![0-9.])([1-9])([1-9])(?=.{0,6}(?:正套|反套|月差|价差|跨期))")
                q_fused = [
                    m for m in fused_pair.finditer(nq)
                    if m.group(1) != m.group(2) and _month_pair_role_ok(nq, m, mm, field)
                ]
                if q_fused and any(
                    (int(qm.group(1)), int(qm.group(2))) == (int(mm_m.group(1)), int(mm_m.group(2)))
                    for qm in q_fused
                    for mm_m in fused_pair.finditer(nm)
                ):
                    return True

    # 2) Near/far month legs (`近月`, `远月`, `近月铜`, `豆粕近月`, `烧碱近月合约`).
    m_nf = re.fullmatch(r"([\u4e00-\u9fffA-Za-z]*)(近月|远月)([\u4e00-\u9fffA-Za-z]*)", leg)
    if m_nf:
        which = m_nf.group(2)
        extra = (m_nf.group(1) + m_nf.group(3)).replace("合约", "").lower()
        if not extra or extra in allowed_prefs:
            buy_near = (
                bool(re.search(r"买[近进][抛卖]远|卖远买近|多近空远|空远多近|正套", nq))
                and bool(re.search(r"买[近进][抛卖]远|卖远买近|多近空远|空远多近|正套", nm))
            )
            buy_far = (
                bool(re.search(r"买远[抛卖]近|卖近买远|空近多远|多远空近|反套", nq))
                and bool(re.search(r"买远[抛卖]近|卖近买远|空近多远|多远空近|反套", nm))
            )
            if buy_near and not buy_far:
                return (field == "long_leg" and which == "近月") or (field == "short_leg" and which == "远月")
            if buy_far and not buy_near:
                return (field == "long_leg" and which == "远月") or (field == "short_leg" and which == "近月")

    # 3) Cash-and-carry spot/futures legs (`期现正套` -> long=现货, short=期货; `期现反套` -> long=期货, short=现货).
    if leg in {"现货", "期货"}:
        other_val = other_leg_override if other_leg_override is not None else row.get("short_leg" if field == "long_leg" else "long_leg")
        other_leg = normalize_binding_text(other_val or "")
        if {leg, other_leg} == {"现货", "期货"}:
            spot_long = bool(re.search(r"期现正套|买现抛期|买现卖期", nq)) and bool(re.search(r"期现正套|买现抛期|买现卖期", nm))
            spot_short = bool(re.search(r"期现反套|卖现买期|抛现买期", nq)) and bool(re.search(r"期现反套|卖现买期|抛现买期", nm))
            if spot_long and not spot_short:
                return (field == "long_leg" and leg == "现货") or (field == "short_leg" and leg == "期货")
            if spot_short and not spot_long:
                return (field == "long_leg" and leg == "期货") or (field == "short_leg" and leg == "现货")

    # 4) Venue-prefixed cross-market legs (`NYMEX钯金` / `GFEX钯金` on `多NYMEX，空GFEX`).
    m_ex = re.fullmatch(r"([A-Za-z]{2,8})([\u4e00-\u9fff]{1,6})", leg)
    if m_ex:
        ex, p_zh = m_ex.group(1).lower(), m_ex.group(2).lower()
        if p_zh in allowed_prefs:
            rv = r"(?:多|买(?:入)?)" if field == "long_leg" else r"(?:空|卖(?:出)?)"
            if re.search(rf"{rv}{re.escape(ex)}(?![a-z])", nq_low) and re.search(rf"{rv}{re.escape(ex)}(?![a-z])", nm_low):
                return True

    # 5) Cross-commodity legs (`多螺空矿`, `卷螺差`, `螺矿比`, `豆棕价差`, etc.) with strict role check.
    leg_c, leg_s = _expand_target_product_scope(leg_raw.strip(), include_upstream=False)
    if not leg_c and leg_raw.strip() in _SPREAD_SHORT_PRODUCT_MAP:
        leg_c, leg_s = _expand_target_product_scope(_SPREAD_SHORT_PRODUCT_MAP[leg_raw.strip()], include_upstream=False)
    if leg_c:
        role_verb = r"(?:多|买(?:入)?)" if field == "long_leg" else r"(?:空|卖(?:出)?|抛)"
        short_chars = [ch for ch, prod in _SPREAD_SHORT_PRODUCT_MAP.items() if prod in leg_c]
        cand_toks = sorted({t for t in leg_s if not t.isascii()} | set(short_chars), key=len, reverse=True)
        for tok in cand_toks:
            pat = re.compile(rf"{role_verb}{re.escape(tok)}")
            if pat.search(nq) and pat.search(nm):
                return True
        other_val = other_leg_override if other_leg_override is not None else row.get("short_leg" if field == "long_leg" else "long_leg")
        other_raw = (other_val or "").strip()
        other_c, _ = _expand_target_product_scope(other_raw, include_upstream=False)
        if not other_c and other_raw in _SPREAD_SHORT_PRODUCT_MAP:
            other_c, _ = _expand_target_product_scope(_SPREAD_SHORT_PRODUCT_MAP[other_raw], include_upstream=False)
        if other_c and not (leg_c & other_c):
            for sp_pat, (p1, p2) in _NAMED_CROSS_SPREAD_PAIRS:
                if sp_pat.search(nq) and sp_pat.search(nm):
                    shrink = bool(_SPREAD_SHRINK_CUE.search(nq))
                    expand = bool(_SPREAD_EXPAND_CUE.search(nq))
                    if field == "long_leg":
                        if p1 in leg_c and p2 in other_c:
                            return not (shrink and not expand)
                        if p2 in leg_c and p1 in other_c:
                            return not (expand and not shrink)
                    else:
                        if p2 in leg_c and p1 in other_c:
                            return not (shrink and not expand)
                        if p1 in leg_c and p2 in other_c:
                            return not (expand and not shrink)
    return False


def _spread_leg_bound_in_evidence(
    leg_raw: str,
    row: dict[str, Any],
    quote: str,
    matched_text: str,
    report_products: list[str] | None = None,
    *,
    field: str = "long_leg",
) -> bool:
    """True when spread leg is verbatim in evidence or role-accurately grounded by shorthand/cross-product spread cues."""
    long_k = _canonical_leg_key(row.get("long_leg"))
    short_k = _canonical_leg_key(row.get("short_leg"))
    if long_k and short_k and long_k == short_k:
        return False
    parts = [p.strip() for p in re.split(r"[、,，]", (leg_raw or "").strip()) if p.strip()]
    if not parts:
        return False
    if len(parts) > 1:
        # For multi-leg lists (`05、03` or `PX603、TA605`), each part MUST be jointly paired
        # with its partner leg inside the SAME clause so unrelated pairs (e.g. `3-5正套，5-9正套`
        # with `long=03, short=05、09`) cannot borrow a short leg from another pair.
        other_field = "short_leg" if field == "long_leg" else "long_leg"
        other_parts = [p.strip() for p in re.split(r"[、,，]", (row.get(other_field) or "").strip()) if p.strip()]
        if len(other_parts) == 1:
            pairs = [(p, other_parts[0]) for p in parts]
        elif len(other_parts) == len(parts):
            pairs = list(zip(parts, other_parts))
        else:
            return False
        clauses = [c.strip() for c in re.split(r"[，,；;。！？&＆\n]+", quote or "") if c.strip()]
        if not clauses:
            return False
        for part, partner in pairs:
            if _canonical_leg_key(part) == _canonical_leg_key(partner):
                return False
            paired_in_clause = any(
                _single_spread_leg_bound_in_evidence(
                    part, row, clause, matched_text, report_products, field=field, other_leg_override=partner,
                )
                and _single_spread_leg_bound_in_evidence(
                    partner, row, clause, matched_text, report_products, field=other_field, other_leg_override=part,
                )
                for clause in clauses
            )
            if not paired_in_clause:
                return False
        return True
    return _single_spread_leg_bound_in_evidence(leg_raw, row, quote, matched_text, report_products, field=field)


def repair_view_item(
    row: dict[str, Any],
    matched_text: str = "",
    report_products: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministically normalize null literals, contract codes, and factual condition noise on a view."""
    repaired = dict(row)
    for field in ("entry_zone", "stop_loss", "target_zone", "contract", "condition_text"):
        val = repaired.get(field)
        if isinstance(val, str) and val.strip().lower() in _NULL_LITERALS:
            repaired[field] = None

    c_raw = repaired.get("contract")
    if isinstance(c_raw, str):
        c = c_raw.strip()
        if not c:
            repaired["contract"] = None
        elif _CONTRACT.fullmatch(c):
            m_sym = re.fullmatch(r"([A-Za-z]{1,3})(\d{2,4})", c)
            sym_t = _resolve_single_symbol(repaired.get("target_product"))
            if (
                m_sym and sym_t and m_sym.group(1).lower() != sym_t
                and matched_text
                and c.lower() not in normalize_binding_text(matched_text).lower()
                and _contract_in_text(c, matched_text)
            ):
                repaired["contract"] = f"{sym_t}{m_sym.group(2)}"
            else:
                repaired["contract"] = c
        elif re.fullmatch(r"[A-Za-z]{1,3}", c) or re.fullmatch(r"\d{2}", c):
            repaired["contract"] = None
        elif re.fullmatch(r"\d{3,4}", c):
            sym = _resolve_single_symbol(repaired.get("target_product"))
            if not sym and report_products and len(report_products) == 1:
                sym = _resolve_single_symbol(report_products[0])
            repaired["contract"] = f"{sym}{c}" if sym else None
        elif m_zh := _CHINESE_CONTRACT.fullmatch(c):
            prefix, digits = m_zh.group(1), m_zh.group(2)
            cleaned_prefix = re.sub(r"^(?:上期所|大商所|郑商所|广期所|中金所|上期能源)", "", prefix).strip()
            cleaned_prefix = re.sub(r"(?:期货|主力)$", "", cleaned_prefix).strip()
            sym = _resolve_single_symbol(prefix) or _resolve_single_symbol(cleaned_prefix)
            if sym:
                repaired["contract"] = f"{sym}{digits}"

    cond = repaired.get("condition_text")
    if isinstance(cond, str):
        cond_s = cond.strip()
        if cond_s and not _CONDITIONAL_TRIGGER.search(cond_s) and _FACTUAL_BACKGROUND_PREFIX.search(cond_s):
            repaired["condition_text"] = None

    htxt = repaired.get("horizon_text")
    if isinstance(htxt, str):
        htxt_s = htxt.strip()
        if not htxt_s or htxt_s.lower() in _NULL_LITERALS:
            repaired["horizon_text"] = None
        elif re.match(r"^(?:若|如果|一旦|假如|倘若)", htxt_s) or (
            isinstance(repaired.get("condition_text"), str)
            and compact_text(htxt_s) == compact_text(repaired["condition_text"])
        ):
            if not repaired.get("condition_text") and re.match(r"^(?:若|如果|一旦|假如|倘若)", htxt_s):
                repaired["condition_text"] = htxt_s
            repaired["horizon_text"] = None
            if (
                repaired.get("horizon_start") is None
                and repaired.get("horizon_end") is None
                and not re.search(
                    r"日内|隔夜|短期|短线|中期|中线|长期|长线|本周|下周|本月|下月|\d{1,2}月|Q[1-4]|季度|上半年|下半年|年内|明年",
                    repaired.get("quote") or "",
                )
            ):
                repaired["horizon_bucket"] = "unspecified"

    # Risk-watch items ("上行风险：..." / "下行风险：...") belong to non-price topic slots via price_implication;
    # clear redundant aligned price_direction while keeping contradictory pairs and fundamental_driver rejected.
    if (
        repaired.get("stance_type") == "risk_watch"
        and repaired.get("topic_slot") != "price"
        and repaired.get("price_direction") not in (None, "unknown")
    ):
        pdir, pimp = repaired.get("price_direction"), repaired.get("price_implication")
        if (pdir, pimp) in {
            ("up", "bullish"), ("down", "bearish"),
            ("flat", "neutral"), ("range", "range"), ("range", "neutral"),
        }:
            repaired["price_direction"] = None

    return repaired


_UPSTREAM_FEEDSTOCK_SURFACES: dict[str, tuple[str, ...]] = {
    "豆粕": ("大豆", "豆一", "豆二", "美豆", "巴西豆"),
    "豆油": ("大豆", "豆一", "豆二", "美豆", "巴西豆"),
    "菜粕": ("菜籽", "油菜籽", "加菜籽"),
    "菜油": ("菜籽", "油菜籽", "加菜籽"),
    "玉米淀粉": ("玉米",),
    "铝": ("氧化铝", "铝土矿"),
    "氧化铝": ("铝土矿",),
    "纯苯": ("原油",),
    "苯乙烯": ("原油",),
    "沥青": ("原油",),
    "燃料油": ("原油",),
    "低硫燃料油": ("原油",),
    "PTA": ("原油", "PX", "对二甲苯"),
    "液化石油气": ("原油",),
    "合成橡胶": ("原油", "丁二烯"),
}

_TARGET_BLOCK_SURFACE_ALIASES: dict[str, tuple[str, ...]] = {
    "铸造铝合金": ("铸铝", "铝合金", "再生铝", "废铝"),
    "低硫燃料油": ("低硫", "低硫油", "lu"),
    "燃料油": ("高硫", "高硫油", "高硫燃料油", "船燃", "fu"),
    "纯碱": ("碱厂", "氨碱", "联碱", "轻碱", "重碱"),
    "多晶硅": ("晶硅",),
    "焦炭": ("焦企", "焦化厂", "焦化企业", "独立焦企", "煤焦", "双焦"),
    "焦煤": ("炼焦煤", "主焦煤", "蒙煤", "洗煤厂", "煤焦", "双焦"),
    "天然橡胶": ("天胶", "割胶", "胶农", "全乳胶", "标胶", "混合胶", "胶水"),
    "烧碱": ("液碱", "片碱", "氯碱"),
    "热轧卷板": ("热卷", "卷板", "卷板材"),
    "螺纹钢": ("螺纹", "建材"),
    "豆一": ("国产大豆", "国产豆", "东北豆", "非转基因大豆", "陈豆"),
    "大豆": ("巴豆", "美豆", "南美大豆", "巴西大豆", "进口大豆"),
    "菜粕": ("菜系",),
    "菜油": ("菜系",),
    "铝": ("电解铝", "原铝", "铝锭", "铝水"),
    "镍": ("前驱体", "三元前驱体", "镍铁", "镍生铁", "高冰镍", "硫酸镍", "纯镍", "电解镍"),
    "棉花": ("新花", "皮棉", "籽棉", "轧花厂"),
}

# Topic-scoped supply-chain relations: strictly asymmetric and scoped to cost_profit/risk_watch
# (upstream feedstock) or demand/risk_watch (downstream consumer) so cross-product inventory/price
# misattributions still fail validation.
_TOPIC_UPSTREAM_COST_RISK: dict[str, set[str]] = {
    "焦炭": {"焦煤"},
    "不锈钢": {"镍"},
    "铸造铝合金": {"铝"},
    "玻璃": {"纯碱"},
    "螺纹钢": {"铁矿石", "焦炭", "焦煤"},
    "热轧卷板": {"铁矿石", "焦炭", "焦煤"},
}
_TOPIC_DOWNSTREAM_DEMAND_RISK: dict[str, set[str]] = {
    "纯碱": {"玻璃"},
    "烧碱": {"氧化铝", "铝"},
    "工业硅": {"多晶硅"},
    "焦煤": {"焦炭", "钢材", "螺纹钢", "热轧卷板"},
    "焦炭": {"钢材", "螺纹钢", "热轧卷板"},
    "铁矿石": {"钢材", "螺纹钢", "热轧卷板"},
    "豆粕": {"生猪"},
    "玉米": {"生猪", "玉米淀粉"},
    "氧化铝": {"铝"},
    "镍": {"不锈钢", "碳酸锂"},
    "棉花": {"棉纱"},
    "纯苯": {"苯乙烯"},
}


def _expand_target_product_scope(
    target: str, *, include_upstream: bool = False,
) -> tuple[set[str], set[str]]:
    """Return (canonical_products, surface_tokens) for a view target_product, optionally including upstream chain."""
    key = (target or "").strip()
    if not key:
        return set(), set()
    canon_set: set[str] = set()
    surface: set[str] = {key.lower()}
    if key in _INTERMEDIATE_TO_PARENT:
        parent = _INTERMEDIATE_TO_PARENT[key]
        canon_set.add(parent)
        surface.add(parent.lower())
    mapped = PRODUCT_SYNONYMS.get(key) or PRODUCT_SYNONYMS.get(key.lower()) or key
    if mapped in COMPOUND_PRODUCT_SPLITS:
        canon_set.update(COMPOUND_PRODUCT_SPLITS[mapped])
    elif key in COMPOUND_PRODUCT_SPLITS:
        canon_set.update(COMPOUND_PRODUCT_SPLITS[key])
    elif mapped in PRODUCT_CATALOG:
        canon_set.add(mapped)
    elif "/" in mapped:
        for part in mapped.split("/"):
            p = part.strip()
            if p in PRODUCT_CATALOG:
                canon_set.add(p)
    if "钢材" in canon_set:
        canon_set.update({"螺纹钢", "热轧卷板"})
    if "股指期货" in canon_set:
        canon_set.update(_STOCK_INDEX_PRODUCTS)
    if not canon_set:
        return set(), set()
    if include_upstream:
        for prod in list(canon_set):
            for feed in _UPSTREAM_FEEDSTOCK_SURFACES.get(prod, ()):
                surface.add(feed.lower())
                feed_mapped = PRODUCT_SYNONYMS.get(feed) or PRODUCT_SYNONYMS.get(feed.lower()) or feed
                if feed in PRODUCT_CATALOG:
                    canon_set.add(feed)
                elif feed in COMPOUND_PRODUCT_SPLITS:
                    canon_set.update(COMPOUND_PRODUCT_SPLITS[feed])
                elif feed_mapped in PRODUCT_CATALOG:
                    canon_set.add(feed_mapped)
                elif feed_mapped in COMPOUND_PRODUCT_SPLITS:
                    canon_set.update(COMPOUND_PRODUCT_SPLITS[feed_mapped])
    for prod in list(canon_set):
        surface.add(prod.lower())
        sym = PRODUCT_CATALOG.get(prod, {}).get("symbol", "")
        if re.fullmatch(r"[A-Za-z]{2,3}", sym):
            surface.add(sym.lower())
    for syn, tgt in PRODUCT_SYNONYMS.items():
        tgt_parts = set(COMPOUND_PRODUCT_SPLITS.get(tgt, [tgt]))
        if tgt_parts & canon_set:
            surface.add(syn.lower())
    for node, parent in _INTERMEDIATE_TO_PARENT.items():
        if parent in canon_set:
            surface.add(node.lower())
    return canon_set, surface


def _target_product_conflicts_with_block(
    row: dict[str, Any], matched_text: str, report_products: list[str] | None,
) -> bool:
    if not matched_text or not report_products or len({p for p in report_products if p}) < 2:
        return False
    target = (row.get("target_product") or "").strip()
    canon_set, surface = _expand_target_product_scope(target, include_upstream=True)
    if not canon_set:
        return False
    # Spread legs can name the legs explicitly rather than the combined product.
    for leg_field in ("long_leg", "short_leg"):
        leg = row.get(leg_field)
        if leg:
            leg_c, leg_s = _expand_target_product_scope(leg, include_upstream=True)
            canon_set |= leg_c
            surface |= leg_s
    report_canon: set[str] = set()
    for rp in report_products:
        if rp:
            rc, _ = _expand_target_product_scope(rp, include_upstream=False)
            report_canon.update(rc or {rp})
    for prod in list(canon_set):
        for alias in _TARGET_BLOCK_SURFACE_ALIASES.get(prod, ()):
            surface.add(alias.lower())
        if prod == "焦煤" and "动力煤" not in report_canon:
            surface.add("煤矿")
    if canon_set & report_canon:
        topic = row.get("topic_slot")
        if topic == "cost_profit":
            for prod in list(canon_set):
                canon_set |= _TOPIC_UPSTREAM_COST_RISK.get(prod, set())
        if topic == "demand":
            for prod in list(canon_set):
                canon_set |= _TOPIC_DOWNSTREAM_DEMAND_RISK.get(prod, set())
        if canon_set & {"黄金", "白银"} and "贵金属" in (row.get("quote") or ""):
            surface.add("贵金属")
    block_products = set()
    for bp in detect_page_products({"text": matched_text}):
        bp_c, _ = _expand_target_product_scope(bp, include_upstream=False)
        block_products.update(bp_c or {bp})
    if not block_products:
        return False
    if block_products & canon_set:
        return False
    quote_products: set[str] = set()
    for qp in detect_page_products({"text": row.get("quote") or ""}):
        qp_c, _ = _expand_target_product_scope(qp, include_upstream=False)
        quote_products.update(qp_c or {qp})
    if canon_set & report_canon:
        competing = block_products & report_canon
        quote_ok = not quote_products or quote_products <= canon_set or (
            row.get("stance_type") == "risk_watch"
            and not (quote_products & report_canon)
            and quote_products <= (canon_set | {"原油"})
        )
        if not competing and quote_ok:
            return False
    norm_block = normalize_binding_text(matched_text).lower()
    competing_longer = {
        cp for cp in ((block_products & report_canon) - canon_set)
        if not cp.isascii() and any(tok and not tok.isascii() and tok != cp.lower() and tok in cp.lower() for tok in surface)
    }
    masked_block = norm_block
    for cp in sorted(competing_longer, key=len, reverse=True):
        masked_block = masked_block.replace(normalize_binding_text(cp).lower(), " ")
    for tok in surface:
        if not tok:
            continue
        if tok.isascii():
            if len(tok) >= 2 and re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?:\d{{2,4}})?(?![a-z0-9])", masked_block):
                return False
        elif tok in masked_block:
            return False
    # Trailing-sentence bleed: when target is in report_products and competing products appear
    # strictly AFTER the quote's own sentence (never in or before it), do not flag as conflict.
    if canon_set & report_canon:
        nm = compact_text(matched_text)
        nq = compact_text(row.get("quote") or "")
        idx = nm.find(nq) if nq else -1
        if idx >= 0 and nm.find(nq, idx + 1) < 0:
            if nq[-1] in "。！？；\n":
                sent_end = idx + len(nq)
            else:
                after = nm[idx + len(nq) :]
                right_dots = [after.find(ch) for ch in "。！？；\n" if after.find(ch) >= 0]
                sent_end = idx + len(nq) + (min(right_dots) + 1 if right_dots else len(after))
            upto_prods: set[str] = set()
            for bp in detect_page_products({"text": nm[:sent_end]}):
                bp_c, _ = _expand_target_product_scope(bp, include_upstream=False)
                upto_prods.update(bp_c or {bp})
            if not ((upto_prods & report_canon) - canon_set) and not (quote_products - canon_set):
                return False
    return True


def _mentions_unit(text: str, unit: str, *, header: bool = False) -> bool:
    u_norm = compact_text(unit).replace("／", "/")
    t_norm = compact_text(text).replace("／", "/")
    exact = r"(?<![万千亿美A-Za-z/])" + re.escape(u_norm) + r"(?![A-Za-z/])"
    pattern = _UNIT_HEADER + exact if header else exact
    return bool(re.search(pattern, t_norm, re.I))


def _has_adjacent_parenthetical_unit(text: str, start: int, end: int, unit: str) -> bool:
    """True when `unit` appears before `(`, after `)`, across a `、` list, or after a parallel `N<unit>(±d)` item."""
    u_norm = compact_text(unit).replace("／", "/")
    t_norm = compact_text(text).replace("／", "/")
    exact = r"(?<![万千亿美A-Za-z/])" + re.escape(u_norm) + r"(?![A-Za-z/])"
    prefix = t_norm[:start]
    suffix = t_norm[end:]
    if re.search(exact + r"$", prefix, re.I) or re.match(exact, suffix, re.I):
        return True
    # E.g. "收报963元/吨，下跌0.72%（-7）" or "收盘价报8260元/吨，涨跌-0.12%（-10）".
    pct_bridge = exact + r"[，,、](?:上涨|下跌|涨跌幅?|涨幅|跌幅|升|降|增|减)[+−-]?\d+(?:\.\d+)?[%％]$"
    if re.search(pct_bridge, prefix, re.I):
        return True
    # Shared trailing unit on a `、` list of `N(±delta)` items, e.g. "山东4835（-35）、华东5810（±0）、华南5600（-30）元/吨".
    if re.search(r"\d$", prefix) and re.match(
        r"^(?:、[\u4e00-\u9fffA-Za-z0-9.#]+?\d+(?:\.\d+)?[(（][+−±-]?\d+(?:\.\d+)?[)）]){1,5}" + exact,
        suffix,
        re.I,
    ):
        return True
    # Parallel `<num><unit>(±delta)，<subject><num>(±delta)` in the same sentence (requires `<num>` right before `(`!).
    if re.search(r"\d$", prefix) and re.search(
        r"\d+(?:\.\d+)?" + exact + r"[(（][+−±-]?\d+(?:\.\d+)?[)）][，,、][^。！？；\n]*\d$",
        prefix,
        re.I,
    ):
        return True
    return False


def _validate_fact_measure(
    row: dict[str, Any], proof: str, *, delta_unit_proof: bool = False,
    comparison_proof: str = "", sentence_proof: str = "", header_proof: str = "",
    reviewed_previous_month: bool = False, reviewed_interval: dict[str, Any] | None = None,
    reviewed_frequency: dict[str, str] | None = None,
) -> list[str]:
    errs = []
    metric = (row.get("metric") or "").strip()
    measure = row.get("measure_type")
    comparison = row.get("comparison_kind")
    basis = row.get("comparison_basis_text")
    unit = row.get("unit")
    unit_kind = standard_unit(unit)
    if unit_kind is None and unit and _PCT_POINT_UNIT.fullmatch(compact_text(unit)):
        unit_kind = "pct_pt"
    value = _finite_decimal(row.get("value"))
    full_proof = f"{proof} {comparison_proof} {header_proof} {sentence_proof}".strip()
    if metric in _BARE_COMPARISONS:
        subject_s = (row.get("subject") or "").strip()
        has_concrete_metric = bool(_CONCRETE_UNDERLYING_METRIC.search(
            f"{subject_s} {proof} {sentence_proof}"
        ))
        has_concrete_unit = bool(
            unit and _PHYSICAL_ENTITY_UNIT.fullmatch(compact_text(unit)) and len(subject_s) >= 2
        )
        if metric in _QUALIFIABLE_CHANGE_METRICS and (has_concrete_metric or has_concrete_unit):
            pass
        else:
            errs.append("invalid_bare_comparison_metric")
    if measure not in MEASURE_TYPES:
        errs.append("invalid_measure_type")
    if comparison is not None and comparison not in COMPARISON_KINDS:
        errs.append("invalid_comparison_kind")
    if measure == "rate_change" and unit and unit_kind not in {"pct_pt", "bp"}:
        if unit_kind != "%" or not _POINTS_MARKER.search(full_proof):
            errs.append("rate_change_requires_percentage_points_or_bp")
    if measure == "relative_change" and unit and unit_kind != "%":
        errs.append("relative_change_requires_percent_unit")
    if measure == "absolute_change" and unit_kind in {"%", "pct_pt", "bp"}:
        errs.append("absolute_change_requires_level_unit")
    if measure == "level" and comparison not in (None, "unknown"):
        errs.append("level_cannot_have_comparison_kind")
    if (
        measure == "level"
        and value is not None
        and unit
        and _DURATION_EXTREMUM_UNIT.fullmatch(compact_text(unit))
        and not _TRUE_DURATION_METRIC.search(metric)
    ):
        c_raw_num = compact_text(row.get("raw_value_text") or "").lstrip("+−-")
        c_proof = compact_text(proof)
        if c_raw_num and re.search(
            rf"(?:创|近|逾|时隔|过去|达|刷新|接近|逼近)[^0-9。；]{{0,6}}{re.escape(c_raw_num)}"
            rf"(?:个?月|年|周|天|日|个交易日)?(?:以?来|来)?(?:新高|新低|高位|低位|最高|最低|极值)",
            c_proof,
        ):
            errs.append("duration_extremum_not_metric_level")
    if measure == "qualitative_state" and row.get("value") is not None:
        errs.append("qualitative_state_cannot_have_scalar_value")
    if measure == "range" and row.get("value") is not None:
        errs.append("range_cannot_have_scalar_value")
    if measure == "range" and row.get("value") is None and proof:
        raw = row.get("raw_value_text") or ""
        bounds = _range_bounds(raw)
        if not bounds and reviewed_interval and reviewed_interval.get("unit") == unit and unit:
            lower = _finite_decimal(reviewed_interval.get("lower"))
            upper = _finite_decimal(reviewed_interval.get("upper"))
            if (lower is not None and upper is not None and lower < upper
                    and all(k in reviewed_interval and type(reviewed_interval[k]) in (bool, type(None))
                            for k in ("lower_inclusive", "upper_inclusive"))):
                bounds = (lower, upper)
        if not bounds and not _SUPPORT_RESISTANCE.search(compact_text(raw)):
            errs.append("range_requires_bound_endpoints")
    if basis and proof and not _basis_in_proof(basis, full_proof):
        errs.append("comparison_basis_text_not_in_bound_evidence")
    if measure in _CHANGE_TYPES | {"qualitative_state"} and comparison in _COMPARISON_FREQUENCY and proof:
        prior_month = (reviewed_previous_month and comparison == "mom" and basis == "较前月" and "较前月" in proof)
        proved_frequency = (reviewed_frequency and reviewed_frequency.get("kind") == comparison
                            and reviewed_frequency.get("reference") == basis and basis
                            and compact_text(basis) in compact_text(proof))
        if not prior_month and not proved_frequency and not _is_comparison_frequency_explicit(
            row, proof, comparison_proof=comparison_proof,
            sentence_proof=sentence_proof, header_proof=header_proof,
        ):
            errs.append("comparison_frequency_not_explicit")
    if measure in _CHANGE_TYPES and value is not None:
        if not delta_unit_proof and unit and unit_kind not in {"%", "pct_pt", "bp"}:
            compact_proof = compact_text(proof)
            compact_sentence = compact_text(sentence_proof) if sentence_proof else ""
            for match in _PARENTHETICAL_DELTA.finditer(compact_proof):
                if abs(Decimal(match[1].replace("−", "-"))) == value.copy_abs():
                    if _mentions_unit(compact_proof[:match.start()], unit, header=True):
                        continue
                    if _has_adjacent_parenthetical_unit(compact_proof, match.start(), match.end(), unit):
                        continue
                    if compact_sentence:
                        sent_ok = any(
                            _has_adjacent_parenthetical_unit(compact_sentence, sm.start(), sm.end(), unit)
                            or _mentions_unit(compact_sentence[:sm.start()], unit, header=True)
                            for sm in _PARENTHETICAL_DELTA.finditer(compact_sentence)
                            if sm[0] == match[0]
                        )
                        if sent_ok:
                            continue
                    errs.append("parenthetical_delta_missing_explicit_unit")
                    break
        sign = _change_sign(row.get("raw_value_text") or "", proof, proof)
        if (sign == -1 and value > 0) or (sign == 1 and value < 0):
            errs.append("signed_change_contradicts_bound_evidence")
        elif (
            value is not None and value < 0 and row.get("metric_category") == "price"
            and row.get("raw_value_text")
            and re.search(
                rf"(?:全合约|持仓|增仓)增\s*{re.escape(compact_text(row['raw_value_text']))}(?:下跌|上涨|上行|下行|微跌|微涨)",
                compact_text(proof),
            )
        ):
            errs.append("signed_change_contradicts_bound_evidence")
    return errs


_HORIZON_ZH = {
    "daily": "日内",
    "short_term": "短期",
    "medium_term": "中期",
    "long_term": "长期",
    "unspecified": "",
}
_STANCE_ZH = {
    "price_outlook": "价格判断",
    "trading_strategy": "操作策略",
    "fundamental_driver": "基本面驱动",
    "risk_watch": "风险关注",
}
_IMP_ZH = {
    "bullish": "偏多",
    "bearish": "偏空",
    "neutral": "中性",
    "range": "震荡",
    "two_sided": "多空交织",
    "unknown": "待定",
}
_ACTION_ZH = {
    "long": "做多",
    "short": "做空",
    "reduce": "减仓",
    "hold": "持有",
    "wait_and_see": "观望",
    "range_trade": "区间操作",
    "spread": "套利/月差",
    "none": "",
}


def build_template_statement(row: dict[str, Any]) -> str:
    """Deterministically format a canonical templated summary line from structured view slots."""
    parts = [p for p in (_HORIZON_ZH.get(row.get("horizon_bucket", "")), _STANCE_ZH.get(row.get("stance_type", ""))) if p]
    if row.get("stance_type") == "trading_strategy" and row.get("strategy_action") not in (None, "none"):
        parts.append(_ACTION_ZH.get(row["strategy_action"], row["strategy_action"]))
    else:
        parts.append(_IMP_ZH.get(row.get("price_implication", "unknown"), "待定"))
    header = " · ".join(parts)
    product = row.get("target_product") or row.get("subject") or "市场"
    stmt = (row.get("statement") or "").strip()
    cond = (row.get("condition_text") or "").strip()
    suffix = f"（前提：{cond}）" if cond else ""
    return f"【{header}】{product}：{stmt}{suffix}"


def _contract_in_text(contract: str, text: str) -> bool:
    """Full code (rb2701 / ur01) or Chinese-anchored month digits (螺纹2701 / 01合约 / 合约01)."""
    compact = normalize_binding_text(text or "").lower()
    if not compact:
        return False
    if contract.lower() in compact:
        return True
    digits = re.search(r"\d{2,4}$", contract)
    if not digits:
        return False
    d = re.escape(digits.group(0))
    if len(digits.group(0)) >= 3:
        return bool(re.search(rf"(?<!\d){d}(?!\d)", compact))
    return bool(re.search(rf"(?<!\d){d}合约|合约{d}(?!\d)", compact))


def _bound_month_contract(contract: str, text: str) -> str | None:
    """When ``C2701`` lacks ``2701`` in evidence, check if its 2-digit month (``01合约``/``合约01``) is bound."""
    m = re.fullmatch(r"([A-Za-z]{1,3})\d{2}(\d{2})", contract)
    if not m:
        return None
    sym, mm = m.group(1), m.group(2)
    return f"{sym}{mm}" if _contract_in_text(f"{sym}{mm}", text) else None


def _statement_mentions_contract(contract: str, text: str) -> bool:
    """True when statement/subject explicitly names the contract or its 2-digit month."""
    if _contract_in_text(contract, text):
        return True
    return _bound_month_contract(contract, text) is not None


def _apply_bound_quote(row: dict[str, Any], evidence: dict[str, Any], repairs: list[dict[str, Any]]) -> dict[str, Any]:
    """Adopt the binder's verbatim quote when it only dropped an unsupported trailing mark."""
    bound = evidence.get("bound_quote")
    if bound and bound != row.get("quote"):
        repairs.append({"field": "quote", "code": evidence.get("quote_normalization") or "quote_normalized",
                        "from": row.get("quote")})
        row = {**row, "quote": bound}
    return row


def _explicit_change_in_evidence(row: dict[str, Any], proof: str) -> bool:
    """True when the bound quote itself states a change attached to the fact's number."""
    raw = compact_text(row.get("raw_value_text") or "")
    quote = compact_text(proof or "")
    if row.get("measure_type") == "qualitative_state":
        return True
    if not raw or not quote:
        return False
    num = _NUMBER.search(raw)
    token = num.group(0).lstrip("+−-") if num else raw
    for m in re.finditer(rf"(?<![0-9.]){re.escape(token)}(?![0-9])", quote):
        prefix = quote[max(0, m.start() - 8):m.start()]
        if _change_cue_attached(prefix) or _PARENTHETICAL_DELTA.search(quote[max(0, m.start() - 2):m.end() + 4]):
            return True
    return False


_SUBJECT_NOISE_STRIP = re.compile(
    r"[+−-]?\d+(?:[,，]\d{3})*(?:\.\d+)?[%％]?"
    r"|(?:上涨|下跌|上升|下降|增加|减少|增长|下滑|回落|回升|反弹|涨幅|跌幅|增幅|降幅|减幅|增速|扩大|缩小|收窄|走扩"
    r"|去库|累库|去化|增仓|减仓|变动|变化|涨|跌|增|减|升|降)(?:了|约|逾|超|近|超过|达|为|至)?"
    r"|(?:pct|bp|个百分点|百分点|(?:万|亿)?(?:吨|元|美元|点|手|桶|重箱|公顷|家|座)(?:/[吨克千克桶日时])?)"
    r"|[^A-Za-z\u4e00-\u9fff]+",
    re.I,
)
_REL_CHANGE_PERIOD_ANCHOR = re.compile(
    r"20\d{2}\s*[年/.-]|\d{1,2}\s*(?:[-—–~至]\s*\d{1,2}\s*)?月|第?[一二三四1-4]\s*季度|\bQ[1-4]\b"
    r"|上半年|下半年|前\d{1,2}个?月|上周|本周|当周|昨日|今日|当日|夜盘|日盘",
    re.I,
)
_REL_CHANGE_LEVEL_ANCHOR = re.compile(
    r"(?:由|从)\s*[+−-]?\d"
    r"|(?:收于|收报|收至|报收|报|升至|降至|涨至|跌至|增至|减至|回升至|回落至)\s*[+−-]?\d"
    r"|\d+(?:\.\d+)?\s*(?:万|亿)?(?:吨|元|美元|点|手|桶|重箱|公顷)[^。！？；\n]{0,16}[（(][+−-]?\d",
)
_EXPLICIT_COMPARATIVE_BASIS = re.compile(r"^(?:相比|相较|较|比|高于|低于|与)(?:于)?(.+?)(?:相比)?$")


_ATTACHED_NEG_CHANGE_CUE = re.compile(
    r"(?:下跌|下降|减少|下滑|回落|缩窄|收窄|缩小|减幅|降幅|跌幅|下调|调降|降低"
    r"|去库|去化|减仓|减产|负增长|[−-]|跌|降|减|缩)(?:了|约|逾|超|近|超过|达|为|至)?[:：]?$"
)
_CLAUSE_DELIMITER = re.compile(r"[，,；;。！？\n]")


def _has_subject_context(text: str) -> bool:
    """At least 2 substantive subject/metric chars remain after stripping numbers/units/change verbs."""
    return len(_SUBJECT_NOISE_STRIP.sub("", text or "")) >= 2


def _has_attached_neg_change_in_proof(row: dict[str, Any], proof: str) -> bool:
    raw = compact_text(row.get("raw_value_text") or "")
    quote = compact_text(proof or "")
    if not raw or not quote:
        return False
    if raw.startswith(("-", "−")):
        return True
    num = _NUMBER.search(raw)
    token = num.group(0).lstrip("+−-") if num else raw
    for m in re.finditer(rf"(?<![0-9.]){re.escape(token)}(?![0-9])", quote):
        prefix = quote[max(0, m.start() - 8):m.start()]
        if _ATTACHED_NEG_CHANGE_CUE.search(prefix):
            return True
        par = _PARENTHETICAL_DELTA.search(quote[max(0, m.start() - 2):m.end() + 4])
        if par and par.group(1).startswith(("-", "−")):
            return True
    return False


def _sentence_up_to_value_clause(sent_ctx: str, raw_value_text: str | None, proof: str) -> str:
    """Slice ``sent_ctx`` through the end of the clause containing the bound value/quote.

    Prevents trailing commentary clauses (e.g. ``9.2%，外需走弱…，11月大概率…``) from supplying
    fake subject or period anchors to a headless truncated quote.
    """
    if not sent_ctx:
        return ""
    anchor_end = None
    span = _locate_quote_span(proof, sent_ctx) if proof else None
    if span is not None and raw_value_text:
        sub = sent_ctx[span[0]:span[1]]
        r_span = _locate_quote_span(raw_value_text.lstrip("+−-"), sub)
        anchor_end = (span[0] + r_span[1]) if r_span is not None else span[1]
    elif raw_value_text:
        r_span = _locate_quote_span(raw_value_text.lstrip("+−-"), sent_ctx)
        if r_span is not None:
            anchor_end = r_span[1]
    elif span is not None:
        anchor_end = span[1]
    if anchor_end is None:
        return sent_ctx
    m = _CLAUSE_DELIMITER.search(sent_ctx, anchor_end)
    return sent_ctx[:m.start()] if m else sent_ctx


_BASIS_KIND_CONFLICT = {
    "dod": re.compile(r"本周|上周|当周|周度|周内|全周|单周|本月|上月|月度|同比|去年|上年"),
    "wow": re.compile(r"昨日|今日|当日|本日|日度|日内|单日|本月|上月|月度|同比|去年|上年"),
    "mom": re.compile(r"昨日|今日|当日|本日|日度|日内|单日|本周|上周|当周|周度|同比|去年|上年"),
    "yoy": re.compile(r"环比|昨日|今日|当日|本周|上周|当周|周度|本月|上月|月度"),
}


def _basis_asserts_unverified_target(basis: str, full_proof: str) -> bool:
    """True when ``basis`` is ``较<X>``/``与<X>相比`` and ``<X>`` itself is absent from ``full_proof``."""
    m = _EXPLICIT_COMPARATIVE_BASIS.match(compact_text(basis))
    if not m:
        return False
    target = _normalize_basis_text(m.group(1))
    return bool(target) and target not in _normalize_basis_text(full_proof)


def _repair_unsupported_comparison_basis(
    row: dict[str, Any], *, proof: str, comparison_proof: str, sentence_proof: str, header_proof: str,
    repairs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Bounded repair for a comparison basis the bound evidence does not contain (v8).

    Rules (documented per M16):
    1. Never repair a direct comparison-word contradiction (e.g. ``yoy``/``同比`` on a quote
       that explicitly states ``环比``, or vice versa).
    2. Clear ``comparison_basis_text`` to ``None`` (never invent a replacement).
    3. Keep ``comparison_kind`` ONLY when ``comparison_kind in _COMPARISON_FREQUENCY`` is
       independently proven by ``full_proof`` AND ``basis`` did not invent an unverified
       ``较<target>`` (e.g. ``较前收盘价`` on ``收涨``).
    4. Whenever target ``comparison_kind`` is ``unknown`` (whether downgraded from a frequency or
       originally ``unknown``/``None`` alongside an unsupported basis), admit ONLY when the
       remaining claim is self-contained in the bound clause up to the value:
       - ``absolute_change`` / ``rate_change``: bound quote has an explicit change cue (and matching
         decrease cue when ``value < 0``) attached to the number AND the bound sentence up through
         the value's clause names a concrete subject/metric;
       - ``relative_change``: in addition, that bound lead/value clause must carry an explicit
         period or level-endpoint anchor (``2026年10月…增长2.6%`` or ``由1.78升至1.93，上涨8.43%``),
         so headless or unanchored percentages (``9.2%，外需走弱…``, ``上涨3.40%``) stay rejected.
    """
    basis = row.get("comparison_basis_text")
    if not basis or not proof:
        return row
    full_proof = f"{proof} {comparison_proof} {header_proof} {sentence_proof}".strip()
    if _basis_in_proof(basis, full_proof):
        return row
    comparison = row.get("comparison_kind")
    measure = row.get("measure_type")
    if comparison == "yoy" and "环比" in proof and "同比" not in proof:
        return row
    if comparison in {"mom", "wow", "dod"} and "同比" in proof and "环比" not in proof:
        return row
    candidate = {**row, "comparison_basis_text": None}
    conflict_re = _BASIS_KIND_CONFLICT.get(comparison or "")
    basis_conflicts_kind = bool(conflict_re and conflict_re.search(compact_text(basis)))
    keep_kind = (
        not basis_conflicts_kind
        and not _basis_asserts_unverified_target(basis, full_proof)
        and comparison in _COMPARISON_FREQUENCY
        and measure in _CHANGE_TYPES | {"qualitative_state"}
        and _is_comparison_frequency_explicit(
            candidate, proof, comparison_proof=comparison_proof,
            sentence_proof=sentence_proof, header_proof=header_proof,
        )
    )
    sent_ctx = sentence_proof or proof
    lead_ctx = _sentence_up_to_value_clause(sent_ctx, row.get("raw_value_text"), proof)
    if not keep_kind:
        if measure in _CHANGE_TYPES and not _explicit_change_in_evidence(row, proof):
            return row
        val_d = _finite_decimal(row.get("value"))
        if measure in _CHANGE_TYPES and val_d is not None and val_d < 0 and not _has_attached_neg_change_in_proof(row, proof):
            return row
        if not _has_subject_context(lead_ctx):
            return row
        if measure == "relative_change" and not (
            _REL_CHANGE_PERIOD_ANCHOR.search(lead_ctx) or _REL_CHANGE_LEVEL_ANCHOR.search(lead_ctx)
        ):
            return row
        candidate["comparison_kind"] = "unknown"
    repairs.append({"field": "comparison_basis_text", "code": "unsupported_basis_cleared", "from": basis})
    if candidate.get("comparison_kind") != comparison:
        repairs.append({"field": "comparison_kind", "code": "unsupported_comparison_downgraded",
                        "from": comparison, "to": candidate["comparison_kind"]})
    return candidate


def _repair_calendar_date_value(
    row: dict[str, Any], matched_text: str, repairs: list[dict[str, Any]],
) -> dict[str, Any]:
    """A calendar date is not a Decimal: keep it as the bound raw text of a qualitative state."""
    value = row.get("value")
    raw = row.get("raw_value_text")
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value.strip()) or not raw:
        return row
    iso_val = value.strip()
    bound_raw = raw
    norm_matched = normalize_binding_text(matched_text)
    if complete_fact_date(raw) != iso_val:
        if not raw.endswith("日") and complete_fact_date(f"{raw}日") == iso_val and normalize_binding_text(f"{raw}日") in norm_matched:
            bound_raw = f"{raw}日"
        else:
            return row
    elif normalize_binding_text(raw) not in norm_matched:
        return row
    if row.get("measure_type") not in {"level", "qualitative_state"}:
        return row  # a dated change/range is malformed; _validate_decimal_binding rejects it
    repairs.append({"field": "value", "code": "calendar_date_value_moved_to_raw_text",
                    "from": value, "measure_type_from": row.get("measure_type")})
    cleared_asof = row.get("asof")
    if cleared_asof == iso_val:
        # The date is the policy/event target date itself (e.g. "延长至2027年3月31日"), not the observation asof.
        repairs.append({"field": "asof", "code": "target_calendar_date_cleared_from_asof", "from": cleared_asof})
        cleared_asof = None
    return {**row, "raw_value_text": bound_raw, "value": None, "unit": None, "asof": cleared_asof,
            "measure_type": "qualitative_state", "comparison_kind": row.get("comparison_kind") or "unknown"}


_DRIVER_TOPIC_CUES = {
    "supply": re.compile(r"供给|供应|供需|产量|减产|增产|复产|扩产|开工|到港|发运|进口量"),
    "demand": re.compile(r"需求|消费|订单|采购|用钢|储能增长"),
    "inventory": re.compile(r"库存|库容|累库|去库|补库|港库|厂库|仓单"),
    "cost_profit": re.compile(r"成本|利润|亏损|盈利|加工费|冶炼费"),
    "policy": re.compile(r"政策|关税|配额|补贴|监管|限产令"),
}
_PRICE_DIRECTION_ENDINGS = {
    "up": r"(?:上行|上涨|走高|走强|偏强运行)",
    "down": r"(?:下行|下跌|回落|走低|走弱|偏弱运行|偏空运行)",
}
_REPAIR_PRICE_NONAUTHOR = re.compile(
    r"(?:据|援引|引用|转述).{1,18}(?:称|表示|预期|预计|认为|判断|消息|报道|观点|披露)"
    r"|(?:市场|业内|机构|分析师|交易员|贸易商|消息人士|行业人士|受访者|传闻).{0,6}(?:称|预期|预计|认为|判断|看空|看多)"
    r"|(?:他|她|该公司|该机构|其|有观点|有消息)(?:曾|亦|还)?(?:称|表示|认为|预计|判断)"
    r"|(?:曾|此前|昨日|上周|上月|过去).{0,6}(?:称|表示|认为|判断|预计)"
    r"|(?:称|表示|透露)[，,]"
    r"|(?:称|表示|指出|透露|认为|判断|预计|预期)[：:“「『]"
    r"|(?:预计|认为|判断|表示|价格|矿价)[^。？！；]{0,24}[”」』]"
)
_REPAIR_PRICE_AMBIGUOUS = re.compile(
    r"不(?:会|能|宜|再|太|应|一定|及|足|构成|意味着|排除|支持|助推|利于|涨|跌)"
    r"|未(?:必|能|见|助推|推动|出现|支持|有)|无(?:法|明显|实质|支撑|动力|上涨|下跌)"
    r"|难(?:以|有|再|现)|否认|证伪|仅为|反之|但|然而|不过|虽然|尽管|而非|而不"
    r"|先.{0,8}后.{0,10}(?:涨|跌|强|弱|升|降|抑|扬|回落)|涨跌互现|涨跌不一|多空交织|双向"
    r"|仅在|前提是|除非|如果|一旦|假如|倘若|若|一方面|另一方面|传闻|假设|阻止|抑制"
)


def _repair_price_cue(text: str, price_subject: str, ending: str) -> re.Match[str] | None:
    """Find an affirmative price conclusion with an attached price subject."""
    predicate = rf"(?:继续|进一步|持续|震荡)?{ending}(?:为主)?"
    end = r"(?=$|[。！？；，、,.!?;])"
    return re.search(
        rf"(?:^|[。！？；，、,.!?;])(?:短期|中期|后续|后市)?"
        rf"(?P<lead>预计|判断|认为)?(?:{price_subject})"
        rf"(?P<modal>仍将|仍会|将|会|有望|或将|预计)?{predicate}{end}"
        rf"|(?P<causal>(?:进一步)?(?:助推|推动|带动))(?:{price_subject}){predicate}{end}",
        text,
    )


def non_price_direction_repair(
    row: dict[str, Any], evidence: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Identify a redundant price direction on a bound author fundamental-driver view."""
    direction = row.get("price_direction")
    topic_cue = _DRIVER_TOPIC_CUES.get(row.get("topic_slot"))
    if (
        direction not in _PRICE_DIRECTION_ENDINGS
        or row.get("price_implication") != {"up": "bullish", "down": "bearish"}[direction]
        or row.get("stance_type") != "fundamental_driver"
        or row.get("assertion_role") != "forecast_or_view"
        or row.get("attribution_kind") != "author"
        or row.get("condition_text")
        or row.get("strategy_action") not in {None, "none"}
        or not topic_cue
        or not evidence
        or evidence.get("source_kind") not in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
        or not evidence.get("block_ids")
        or not evidence.get("bboxes")
        or (row.get("page_number") is not None and row["page_number"] != evidence.get("page_number"))
    ):
        return None

    quote = compact_text(row.get("quote") or "")
    statement = compact_text(row.get("statement") or "")
    matched = compact_text(evidence.get("matched_text") or "")
    if not quote or not statement or matched.count(quote) != 1:
        return None
    # Match the source clauses around the quote as well, so a shortened quote cannot
    # hide a nearby negation, qualification or attribution in the same sentence.
    prefix, _, suffix = matched.partition(quote)
    before = re.split(r"[。！？；!?;]", prefix)[-1]
    after = "" if re.search(r"[。！？；!?;]$", quote) else re.split(r"[。！？；!?;]", suffix)[0]
    context = f"{before}{quote}{after}"
    if any(
        _REPAIR_PRICE_NONAUTHOR.search(text)
        or _REPAIR_PRICE_AMBIGUOUS.search(text)
        or _NEGATED_UP_CUE.search(text)
        or _NEGATED_DOWN_CUE.search(text)
        for text in (context, statement)
    ) or not all(topic_cue.search(text) for text in (quote, statement)):
        return None

    target = (row.get("target_product") or "").strip()
    canonical = PRODUCT_SYNONYMS.get(target, target)
    if canonical not in PRODUCT_CATALOG:
        return None
    aliases = {canonical, *(alias for alias, value in PRODUCT_SYNONYMS.items() if value == canonical)}
    aliases = {alias for alias in aliases if re.fullmatch(r"[\u4e00-\u9fff]{1,12}", alias)}
    if not aliases:
        return None
    names = "|".join(re.escape(alias) for alias in sorted(aliases, key=lambda alias: (-len(alias), alias)))
    explicit_price = rf"(?:{names})(?:期货价格|现货价格|期价|价格|价)"
    if canonical == "铁矿石":
        # The shortened subject 矿价 requires an iron-ore anchor within the same text.
        explicit_price = rf"(?:{explicit_price}|矿价)"
    ending = _PRICE_DIRECTION_ENDINGS[direction]
    opposite = _PRICE_DIRECTION_ENDINGS["down" if direction == "up" else "up"]
    if any(re.search(rf"(?:价格|价|盘面)(?:仍|将|会|有望|预计|继续|持续|进一步|震荡){{0,4}}{opposite}", text)
           for text in (context, statement)):
        return None
    if not _repair_price_cue(statement, explicit_price, ending):
        return None
    if canonical == "铁矿石" and ("矿价" in quote or "矿价" in statement):
        if not re.search(r"铁矿(?:石)?", quote) or any(
            product != canonical for product in detect_page_products({"text": context})
        ):
            return None
    explicit_cue = _repair_price_cue(quote, explicit_price, ending)
    if explicit_cue:
        if not any(explicit_cue.group(name) for name in ("lead", "modal", "causal")):
            return None
    else:
        # A bare causal “推动价格…” is resolvable only with a sole named product in the
        # bound source and an explicit conclusion for that product in the statement.
        bare_cue = _repair_price_cue(quote, r"价格", ending)
        if (
            set(detect_page_products({"text": context})) != {canonical}
            or not bare_cue
            or not bare_cue.group("causal")
            or not re.search(rf"(?:{names})", quote[:bare_cue.start()])
        ):
            return None
    return {
        "field": "price_direction",
        "code": "redundant_non_price_direction_cleared",
        "from": direction,
        "to": None,
        "rule_version": NON_PRICE_DIRECTION_REPAIR_VERSION,
    }


_DISCLAIMER_QUOTE = re.compile(
    r"免责声明|版权声明|本报告仅供参考|不构成.{0,8}投资建议|风险提示[：:]本报告"
)
_PROSE_OR_HEADING_AFTER_CAPTION = re.compile(
    r"^\s*(?:"
    r"\d+(?:\.\d+)*\s*[、.．\s]"
    r"|[一二三四五六七八九十]+[、.．]"
    r"|[（(][一二三四五六七八九十\d]+[）)]"
    r"|[u•➢▪■◆●\*]\s*"
    r"|(?:行情回顾|期现市场|基本逻辑|产业逻辑|供需分析|策略推荐|策略建议|操作建议|后市展望|核心观点|市场回顾|观点总结|交易策略|风险提示)"
    r")"
)
_SOURCE_CAPTION_PROSE_CUE = re.compile(
    r"[。！？；]|(?:预计|预期|认为|显示|表明|导致|推动|压制|支撑|走势|价格|库存|需求|供应|产量|开工|消费|出口|进口)"
)


def _bound_footnote(quote: str, evidence: dict[str, Any]) -> bool:
    """Resolve the closest section marker before a unique quote span."""
    if _TABLE_OR_CHART_FOOTNOTE.search(quote) or _DISCLAIMER_QUOTE.search(quote):
        return True
    matched = evidence.get("matched_text") or ""
    lines = matched.splitlines()
    if not any(_TABLE_OR_CHART_FOOTNOTE.search(line) for line in lines):
        return False
    proof = normalize_binding_text(quote)
    source = normalize_binding_text(matched)
    start = source.find(proof) if proof else -1
    if start < 0 or source.find(proof, start + 1) >= 0:
        return True
    offset = 0
    inside_footnote = False
    source_caption = False
    for line in lines:
        if offset > start:
            break
        stripped = line.strip()
        if _TABLE_OR_CHART_FOOTNOTE.search(line):
            inside_footnote = True
            source_caption = bool(_SOURCE_CAPTION.search(line))
        elif _ANALYST_SECTION.search(line) or (source_caption and _ANALYST_PARAGRAPH.search(line)):
            inside_footnote = False
            source_caption = False
        elif source_caption and (
            not stripped
            or _PROSE_OR_HEADING_AFTER_CAPTION.search(line)
            or _SOURCE_CAPTION_PROSE_CUE.search(stripped)
            or len(compact_text(stripped)) > 30
        ):
            inside_footnote = False
            source_caption = False
        offset += len(normalize_binding_text(line))
    return inside_footnote


def _view_guard_diagnostics(
    row: dict[str, Any], evidence: dict[str, Any] | None, *, version: str | None,
    page: dict[str, Any] | None = None,
) -> list[str]:
    quote = row.get("quote") or ""
    matched = (evidence or {}).get("matched_text") or ""
    scoped = version in VIEW_GUARD_VERSIONS and evidence is not None
    compact = compact_text(quote)
    diagnostics = []
    if scoped and evidence is not None:
        footnote = _bound_footnote(quote, evidence)
    else:
        footnote = _TABLE_OR_CHART_FOOTNOTE.search(quote) or (
            matched and _TABLE_OR_CHART_FOOTNOTE.search(matched)
            and not _FOOTNOTE_SUBJECTIVE_CUE.search(quote)
        )
    if footnote and page and page.get("pending_claim_review") == page_field_evidence.V3_VERSION:
        from .view_claim_recovery import caption_claim_supported
        footnote = not caption_claim_supported(row, evidence, page)
    if footnote:
        diagnostics.append("footnote_not_analyst_view")
    if (
        row.get("stance_type") in {"risk_watch", "price_outlook", "fundamental_driver"}
        and _TECH_LEVEL_PAIR.search(compact)
        and not _FORWARD_STRATEGY_ACTION_CUE.search(compact)
        and "。" not in compact.rstrip("。")
    ):
        independent_judgment = scoped and (
            _DIRECTION_TOWARD_PRICE_LEVEL.search(compact)
            or any(
                _INDEPENDENT_VIEW_CLAUSE.search(clause)
                and not _TECH_LEVEL_CLAUSE.search(clause)
                for clause in _PRICE_LEVEL_CLAUSES.split(compact)
            )
        )
        if not independent_judgment:
            diagnostics.append("technical_levels_only_not_view")
    if row.get("stance_type") in {"fundamental_driver", "price_outlook"} and row.get("topic_slot") == "price":
        if (
            _PURE_HIST_PRICE_RECAP.search(compact)
            and not _FORWARD_VIEW_CUE.search(quote)
            and not (scoped and _EXPLICIT_PRICE_OUTLOOK.search(compact))
        ):
            diagnostics.append("historical_price_recap_not_view")
        elif (scoped and _BARE_PRICE_LABEL.fullmatch(compact)
              and evidence.get("source_kind") != "native_outlook_table"
              and not (page and page.get("pending_claim_review") == page_field_evidence.V3_VERSION
                       and evidence.get("source_kind") == "ocr_outlook_table")):
            diagnostics.append("price_label_without_view_context")
    if version in (VIEW_GUARD_V5, VIEW_GUARD_V6, *INVENTORY_GUARD_VERSIONS) and scoped and row.get("attribution_kind") == "author":
        if (row.get("topic_slot") == "price" and row.get("stance_type") in {"price_outlook", "fundamental_driver"}
                and row.get("assertion_role") == "forecast_or_view" and _SPOT_RECAP_PRICE.search(compact)
                and (sentence := _bound_sentence(quote, matched)) is not None
                and not _SPOT_RECAP_FUTURE.search(sentence)):
            diagnostics.append("spot_price_recap_not_futures_outlook")
        if _misattributed_named_forecast(compact, row.get("statement") or ""):
            diagnostics.append("cited_forecast_misattributed_to_author")
    if (version in (VIEW_GUARD_V6, VIEW_GUARD_V7) and scoped and row.get("attribution_kind") == "author"
            and row.get("topic_slot") == "price" and row.get("stance_type") in {"price_outlook", "fundamental_driver"}
            and row.get("assertion_role") == "forecast_or_view"
            and _short_spot_recap_in_review(row, evidence, page)):
        diagnostics.append("short_spot_price_recap_not_outlook")
    if scoped and row.get("topic_slot") == "price":
        direction = row.get("price_direction")
        if direction in {None, "unknown"}:
            direction = {"bullish": "up", "bearish": "down"}.get(row.get("price_implication"))
        if (direction in {"up", "down"} and re.search(r"观望|继续持有|持仓持有", compact)
                and not _AUTHOR_PRICE_WORDS[direction].search(compact)):
            diagnostics.append("position_advice_without_price_call")
        if (row.get("target_product") in {"螺纹钢", "热轧卷板", "线材"}
                and "钢价" in compact and not re.search(r"螺纹|热卷|热轧|线材|(?<![a-z])(?:rb|hc|wr)\d{3,4}", compact, re.I)):
            diagnostics.append("steel_sector_call_without_contract_product")
    if version in (VIEW_GUARD_V9, VIEW_GUARD_V10):
        from .cost_profit_price_guard import profit_outlook_without_target_price
        if profit_outlook_without_target_price(row):
            diagnostics.append("profit_outlook_not_target_price")
        if evidence is not None and page is not None:
            from .dated_research_reference import dated_research_reference_binding
            if dated_research_reference_binding({**row, "evidence": evidence}, page):
                diagnostics.append("dated_research_title_not_current_view")
    if version == VIEW_GUARD_V10 and page is not None and evidence is not None:
        diagnostics.extend(_reference_view_diagnostics(row, evidence, page))
    return diagnostics


def _reference_view_diagnostics(row, evidence, page):
    from .delayed_fundamental_price_guard import delayed_fundamental_price_binding
    from .inventory_contents_reference import inventory_contents_reference_binding

    bound = {"page_number": page["page_number"], **row, "evidence": evidence}
    if inventory_contents_reference_binding(bound, page):
        return ["inventory_contents_entry_requires_body"]
    if delayed_fundamental_price_binding(bound, page):
        return ["fundamental_delay_without_price_claim"]
    return []


def _view_claim_key(record: dict[str, Any]) -> tuple[Any, ...]:
    return (
        record.get("target_product"), record.get("contract"), record.get("stance_type"),
        record.get("topic_slot"), record.get("assertion_role"), record.get("attribution_kind"),
        record.get("attribution_name"), record.get("horizon_start"), record.get("horizon_end"),
        normalize_binding_text(record.get("statement") or "").rstrip("。.;；"),
    )


def project_page_extraction(
    raw_response: dict[str, Any],
    page: dict[str, Any],
    pdf_sha256: str,
    *,
    report_products: list[str] | None = None,
    view_repair_version: str | None = NON_PRICE_DIRECTION_REPAIR_VERSION,
    view_guard_version: str | None = None,
    apply_evidence_repairs: bool = True,
    verified_dated_ocr_cell: Any = None,
    verified_inventory_endpoints: Any = None,
) -> dict[str, Any]:
    """Deterministically bind quotes to page coordinates and collect all validation errors."""
    if view_repair_version not in {None, NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2}:
        raise ValueError(f"Unsupported view repair version: {view_repair_version!r}")
    if view_guard_version not in (None, *VIEW_GUARD_VERSIONS):
        raise ValueError(f"Unsupported view guard version: {view_guard_version!r}")
    pno = page["page_number"]
    facts_out, views_out, repair_needed = [], [], []
    seen_ids: set[str] = set()

    for raw in raw_response.get("facts", []):
        row = deepcopy(raw)
        item_id = stable_item_id("v2-fact", pdf_sha256, pno, row)
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        errs = []
        sentence_proof = ""
        comp_sentence = ""
        block_header = ""
        table_header = ""
        repairs: list[dict[str, Any]] = []
        evidence = bind_quote_to_page(row.get("quote", ""), page)
        if verified_dated_ocr_cell is not None:
            from .historical_dated_ocr_cells import verified_projection_evidence

            evidence = verified_projection_evidence(verified_dated_ocr_cell, raw, pno, pdf_sha256)
        extended_review = page.get("extended_claim_version") == page_field_evidence.V4_VERSION
        source_kind = (page.get("reviewed_cell_evidence") or {}).get("source_kind")
        reviewed_table = (page.get("pending_claim_review") == page_field_evidence.V3_VERSION
                          and page.get("reviewed_cell_kind") == "facts" and page.get("reviewed_cell_fields") == raw
                          and (source_kind == "ruled_ocr_comparison_table" or extended_review
                               and source_kind in {"native_continued_fact", "native_reconciled_inventory_group"}
                               or page.get("extended_claim_version") == page_field_evidence.V5_VERSION
                               and source_kind == "native_section_technical_level"))
        if reviewed_table:
            evidence = page["reviewed_cell_evidence"]
        if evidence is None:
            errs.append("quote_not_found_on_page")
        else:
            row = _apply_bound_quote(row, evidence, repairs)
            row, evidence = _recover_truncated_quote_number(row, evidence, page)
            matched_text = evidence["matched_text"]
            expanded_text, table_header = _expand_unwrapped_block_text(evidence, page)
            if reviewed_table and evidence.get("source_kind") == "ruled_ocr_comparison_table":
                table_header = evidence["comparison_table"]["components"]["comparison_header"]["text"]
            comp_sentence, block_header = _fact_comparison_context(
                row, expanded_text, fallback_text=matched_text,
            )
            combined_header = f"{table_header} {block_header}".strip()
            row = repair_fact_item(
                row, matched_text, comp_sentence=comp_sentence, block_header=combined_header,
            )
            period, sentence_proof = _fact_date_proof(row, matched_text)
            if row.get("asof") is None:
                row["asof"] = resolve_fact_asof(period, sentence_proof, raw_value_text=row.get("raw_value_text"))
            row = _repair_calendar_date_value(row, matched_text, repairs)
            row = _repair_unsupported_comparison_basis(
                row,
                proof=row.get("quote") or "",
                comparison_proof=table_header,
                sentence_proof=comp_sentence or sentence_proof,
                header_proof=block_header,
                repairs=repairs,
            )
            if page.get("page_field_version") in page_field_evidence.VERSIONS:
                fields = page_field_evidence.single_technical_level(row, evidence)
                rule = "quoted_technical_level"
                if not fields:
                    fields = page_field_evidence.reported_rate_level(row, evidence)
                    rule = "reported_rate_level"
                if fields:
                    repairs.append({"code": rule, "rule_version": page_field_evidence.VERSION,
                                    "from": {key: row.get(key) for key in fields}, "to": fields})
                    row.update(fields)
            if page.get("page_field_version") in page_field_evidence.VERSIONS[1:]:
                from .fact_page_reconciliation import price_return
                fields = price_return(row, evidence)
                if fields:
                    repairs.append({"code": "quoted_price_return", "rule_version": page_field_evidence.V2_VERSION,
                                    "from": {"measure_type": row["measure_type"]}, "to": fields})
                    row.update(fields)
            if page.get("quarterly_fact_comparison_version") == "quarterly-fact-comparison-v1":
                from .quarterly_fact_comparison import VERSION as QUARTERLY_VERSION, fresh_comparison_fields
                adjustment = fresh_comparison_fields({**row, "page_number": pno}, evidence)
                if adjustment:
                    fields, source = adjustment
                    repairs.append({"code": "bound_quarterly_comparison_frequency", "rule_version": QUARTERLY_VERSION,
                                    "from": {key: row.get(key) for key in fields}, "to": fields, "proof": source})
                    row.update(fields)
                    if source["conflicting_fields"]:
                        errs.append("quarterly_comparison_scope_conflict")
                    if not evidence.get("bboxes"):
                        errs.append("quarterly_comparison_geometry_required")
            if verified_inventory_endpoints is not None:
                from .printed_endpoint_decimal import supports_calculated_value

                if not supports_calculated_value(row, evidence, verified_inventory_endpoints, pdf_sha256, pno):
                    errs.append("printed_inventory_change_endpoints_not_proved")
            else:
                errs.extend(_validate_decimal_binding(
                    row.get("raw_value_text"),
                    row.get("value"),
                    matched_text,
                    measure_type=row.get("measure_type"),
                    unit=row.get("unit"),
                ))
        errs.extend(
            _validate_fact_measure(
                row,
                row.get("quote") if evidence is not None else "",
                comparison_proof=table_header if evidence is not None else "",
                sentence_proof=(comp_sentence or sentence_proof) if evidence is not None else "",
                header_proof=block_header if evidence is not None else "",
                reviewed_previous_month=extended_review,
                reviewed_frequency=page.get("reviewed_frequency") if (
                    page.get("extended_claim_version") in (page_field_evidence.V6_VERSION, page_field_evidence.V7_VERSION, page_field_evidence.V10_VERSION)
                    and page.get("reviewed_frequency_fields") == raw and evidence is not None
                ) else None,
                reviewed_interval=page.get("reviewed_interval") if (
                    page.get("extended_claim_version") in (page_field_evidence.V5_VERSION, page_field_evidence.V6_VERSION)
                    and page.get("reviewed_interval_fields") == raw and evidence is not None
                ) else None,
            )
        )
        if not _valid_iso_date(row.get("asof")):
            errs.append("invalid_asof_iso_date")
        if row.get("source_role") == "data_producer" and not row.get("source_name"):
            errs.append("data_producer_missing_source_name")
        if repairs and evidence is not None:
            evidence = {**evidence, "code_repairs": repairs}
        record = {
            "item_id": item_id,
            "item_type": "fact",
            "page_number": pno,
            "evidence": evidence,
            "diagnostics": errs,
            **({"code_repairs": repairs} if repairs else {}),
            "review_status": "needs_code_repair" if errs else "ready_for_review",
            **row,
            **enrich_fact_normalization(row, report_products),
        }
        facts_out.append(record)
        if errs:
            repair_needed.append(record)

    for raw in raw_response.get("views", []):
        row = deepcopy(raw)
        item_id = stable_item_id("v2-view", pdf_sha256, pno, row)
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        errs = []
        repairs = []
        evidence = bind_quote_to_page(row.get("quote", ""), page, allow_elision=True)
        if view_guard_version in DRIVER_GUARD_VERSIONS:
            from .view_driver_cells import driver_cell, unsupported_position_evidence
            cell = driver_cell(row, page, require_position_rating=view_guard_version != VIEW_GUARD_V2,
                               combined=view_guard_version in POSITION_ROW_GUARD_VERSIONS)
            if cell is not None:
                product_proof, fields, diagnostic = cell
                if diagnostic in {"position_signal_conflicts_with_product_row", "position_row_product_not_bound",
                                  "position_price_call_without_rating"}:
                    evidence = unsupported_position_evidence(pno, product_proof)
                elif product_proof:
                    evidence = product_proof
                if diagnostic:
                    errs.append(diagnostic)
                elif apply_evidence_repairs:
                    for field, value in fields.items():
                        repairs.append({"field": field, "code": "source_product_driver_cell",
                                        "rule_version": view_guard_version, "from": row.get(field), "to": value})
                        row[field] = value
                elif fields:
                    errs.append("driver_cell_fields_outside_patch")
        if apply_evidence_repairs and page.get("page_field_version") in page_field_evidence.VERSIONS:
            outlook = page_field_evidence.outlook_cell(row, page)
            if outlook:
                fields, evidence = outlook
                repairs.append({"code": "bound_outlook_row_and_column", "rule_version": page_field_evidence.VERSION,
                                "from": {key: row.get(key) for key in fields}, "to": fields})
                row.update(fields)
        if page.get("pending_claim_review") == page_field_evidence.V3_VERSION:
            # Set only by the host after binding this product, period and rating in the original PDF.
            if (page.get("reviewed_cell_kind") == "views" and page.get("reviewed_cell_fields") == raw
                    and (page.get("reviewed_cell_evidence") or {}).get("source_kind") in {"native_outlook_table", "ocr_outlook_table"}):
                evidence = page["reviewed_cell_evidence"]
        if evidence is None and view_guard_version in VIEW_GUARD_VERSIONS:
            from .bound_view_recovery import strict_view_evidence
            evidence = strict_view_evidence(row, page)
            if evidence:
                repairs.append({"code": "unique_quote_on_source_page", "rule_version": view_guard_version,
                                "block_ids": evidence["block_ids"]})
        if evidence is None:
            errs.append("quote_not_found_on_page")
        else:
            row = _apply_bound_quote(row, evidence, repairs)
        matched_text = (evidence or {}).get("matched_text", "")
        row = repair_view_item(row, matched_text, report_products)
        supply_diagnostic = None
        check_supply = (view_guard_version in SUPPLY_GUARD_VERSIONS and row.get("topic_slot") == "supply"
                        and row.get("stance_type") == "fundamental_driver")
        if evidence and (check_supply or view_guard_version in INVENTORY_GUARD_VERSIONS and apply_evidence_repairs):
            from .bound_view_recovery import fundamental_driver_patch
            fields, source_repairs, supply_diagnostic = fundamental_driver_patch(row, page, report_products, view_guard_version)
            if fields and not apply_evidence_repairs:
                supply_diagnostic = "supply_balance_fields_outside_patch"
            if supply_diagnostic:
                errs.append(supply_diagnostic)
            elif apply_evidence_repairs:
                row.update(fields)
                repairs.extend(source_repairs)
        direction_repair = non_price_direction_repair(row, evidence) if view_repair_version and not supply_diagnostic else None
        if direction_repair is not None:
            repairs.append(direction_repair)
            row["price_direction"] = direction_repair["to"]
        if (view_repair_version == NON_PRICE_DIRECTION_REPAIR_V2 and apply_evidence_repairs
                and evidence and row.get("topic_slot") != "price"
                and row.get("price_direction") not in {None, "unknown"}):
            from .non_price_backlog_triage import DIAGNOSTIC, pending_price_field_correction
            proposal = pending_price_field_correction(
                {**row, "diagnostics": [DIAGNOSTIC]}, page, report_products or (),
            )
            if proposal:
                for field, value in proposal["changes"].items():
                    if row.get(field) != value:
                        repairs.append({"field": field, "code": "source_bound_non_price_pending_correction",
                                        "from": row.get(field), "to": value,
                                        "rule_version": NON_PRICE_DIRECTION_REPAIR_V2,
                                        "block_ids": proposal["binding"]["block_ids"]})
                        row[field] = value
                errs.append("non_price_direction_cleared_pending_semantic_review")
        if (view_guard_version in VIEW_GUARD_VERSIONS and apply_evidence_repairs and evidence and not supply_diagnostic
                and row.get("price_implication") in {"unknown", "range"}
                and re.search(r"多空分歧|多空交织|涨跌两难", row.get("quote") or "")):
            from .bound_view_recovery import balanced_price_assessment
            if balanced_price_assessment(row, evidence, report_products):
                repairs.append({"field": "price_implication", "code": "explicit_two_sided_assessment",
                                "from": row["price_implication"], "to": "two_sided", "rule_version": view_guard_version})
                row["price_implication"] = "two_sided"
                direction_fields = ("price_direction", "direction", "metric_direction") if row.get("topic_slot") == "price" else ("price_direction",)
                for field in direction_fields:
                    if row.get(field) == "range":
                        repairs.append({"field": field, "code": "no_range_call_in_balanced_assessment",
                                        "from": "range", "to": "unknown", "rule_version": view_guard_version})
                        row[field] = "unknown"
        if (view_guard_version in VIEW_GUARD_VERSIONS and apply_evidence_repairs and evidence and not supply_diagnostic
                and row.get("stance_type") == "fundamental_driver"
                and row.get("price_direction") in {None, "unknown"}
                and row.get("price_implication") in {"bullish", "bearish", "neutral", "range"}):
            from .historical_view_recovery import propose_metric_recovery
            proposal = propose_metric_recovery(row, page, report_products)
            if proposal and proposal.get("price_implication") == "unknown":
                repairs.append({"field": "price_implication", "code": "metric_without_stated_price_effect",
                                "from": row["price_implication"], "to": "unknown", "rule_version": view_guard_version})
                row["price_implication"] = "unknown"
        levels = [row[field] for field in TRADE_LEVEL_FIELDS if row.get(field) is not None]
        if levels:
            for level in levels:
                if not _level_bound_in_evidence(level, row.get("quote") or "", matched_text):
                    errs.append("trade_level_not_in_bound_evidence")
                    break
        for field in ("long_leg", "short_leg"):
            if row.get(field) is not None:
                if not _spread_leg_bound_in_evidence(
                    row[field], row, row.get("quote") or "", matched_text, report_products, field=field,
                ):
                    if page.get("pending_claim_review") == page_field_evidence.V3_VERSION:
                        from .spread_claim_recovery import supported_strategy
                        if supported_strategy(row, evidence, page):
                            continue
                    errs.append("spread_leg_not_in_bound_evidence")
                    break
        if row.get("topic_slot") != "price" and row.get("price_direction") not in {None, "unknown"}:
            errs.append("non_price_topic_cannot_assert_price_direction")
        if row.get("contract") is not None:
            c = row["contract"].strip()
            m_con = _CONTRACT.fullmatch(c)
            if not m_con:
                errs.append("invalid_contract_format")
            elif evidence is not None and not _contract_in_text(c, matched_text):
                bound_mm = _bound_month_contract(c, matched_text)
                if bound_mm:
                    repairs.append({"field": "contract", "code": "contract_year_stripped_to_bound_month",
                                    "from": row["contract"], "to": bound_mm})
                    row["contract"] = bound_mm
                elif _statement_mentions_contract(c, f"{row.get('statement') or ''} {row.get('subject') or ''}"):
                    # The model's own statement asserts the unsupported contract: not field-local.
                    errs.append("contract_not_in_bound_evidence")
                else:
                    # Optional field the bound evidence does not support: drop it, keep the view.
                    repairs.append({"field": "contract", "code": "contract_not_in_bound_evidence_cleared",
                                    "from": row["contract"]})
                    row["contract"] = None
        if not _valid_iso_date(row.get("horizon_start")) or not _valid_iso_date(row.get("horizon_end")):
            errs.append("invalid_horizon_iso_date")
        elif row.get("horizon_start") and row.get("horizon_end") and row["horizon_start"] > row["horizon_end"]:
            errs.append("horizon_start_after_horizon_end")
        if row.get("condition_text") is not None and row.get("assertion_role") == "forecast_or_view":
            # Condition preserved explicitly; never reject just for having condition_text.
            pass
        if _META_ABSENCE_VIEW_STMT.search(row.get("statement") or ""):
            errs.append("placeholder_meta_statement_not_view")
        if row.get("stance_type") == "trading_strategy" and row.get("strategy_action") == "none":
            errs.append("trading_strategy_missing_action")
        if row.get("price_implication") == "bullish" and row.get("price_direction") == "down":
            errs.append("price_implication_contradicts_price_direction")
        if row.get("price_implication") == "bearish" and row.get("price_direction") == "up":
            errs.append("price_implication_contradicts_price_direction")
        if row.get("price_implication") == "two_sided" and row.get("price_direction") in {"up", "down"}:
            errs.append("price_implication_contradicts_price_direction")
        quote_s = row.get("quote") or ""
        if row.get("topic_slot") in {"supply", "inventory"} and not _REVERSAL_CUE.search(quote_s):
            if (
                (row.get("metric_direction") == "loose_or_build" and row.get("price_implication") == "bullish")
                or (row.get("metric_direction") == "tight_or_draw" and row.get("price_implication") == "bearish")
            ):
                errs.append("supply_inventory_polarity_contradiction")
        polarity_text = (
            f"{quote_s}\n{matched_text}"
            if evidence and evidence.get("source_kind") == "elided_quote_segments"
            else quote_s
        )
        if _NEGATED_UP_CUE.search(polarity_text) and (
            row.get("metric_direction") == "up"
            or row.get("price_direction") == "up"
            or row.get("price_implication") == "bullish"
        ):
            errs.append("negated_direction_contradicts_quote")
        elif _NEGATED_DOWN_CUE.search(polarity_text) and (
            row.get("metric_direction") == "down"
            or row.get("price_direction") == "down"
            or row.get("price_implication") == "bearish"
        ):
            errs.append("negated_direction_contradicts_quote")
        if (
            row.get("stance_type") in {"price_outlook", "trading_strategy"}
            and (row.get("target_product") or "").strip() not in _STOCK_INDEX_PRODUCTS
            and _EQUITY_STOCK_VIEW.search(f"{quote_s} {row.get('subject') or ''}")
        ):
            errs.append("equity_stock_not_futures_view")
        errs.extend(_view_guard_diagnostics(row, evidence, version=view_guard_version, page=page))
        if evidence is not None and _target_product_conflicts_with_block(row, matched_text, report_products):
            from .historical_risk_watch import projector_risk_ownership

            if not projector_risk_ownership(row, evidence, page, version=page.get("extended_claim_version")):
                errs.append("target_product_conflicts_with_bound_block")
        template_stmt = build_template_statement(row)
        if repairs and evidence is not None:
            evidence = {**evidence, "code_repairs": repairs}
        record = {
            "item_id": item_id,
            "item_type": "view",
            "page_number": pno,
            "evidence": evidence,
            "diagnostics": errs,
            **({"code_repairs": repairs} if repairs else {}),
            "review_status": "needs_code_repair" if errs else "ready_for_review",
            "template_statement": template_stmt,
            **dict.fromkeys(TRADE_VIEW_FIELDS),
            **row,
        }
        views_out.append(record)

    if view_guard_version in VIEW_GUARD_VERSIONS and apply_evidence_repairs and any(v["diagnostics"] for v in views_out):
        from .bound_view_recovery import recover_view

        occupied_claims = {_view_claim_key(view) for view in views_out if not view["diagnostics"]}
        for index, view in enumerate(views_out):
            if not view["diagnostics"]:
                continue
            repaired = recover_view(view, page, pdf_sha256, report_products, view_guard_version=view_guard_version,
                                    view_repair_version=view_repair_version)
            if repaired is None or repaired.get("diagnostics") or repaired.get("evidence") is None:
                continue
            key = _view_claim_key(repaired)
            if key in occupied_claims:
                continue
            occupied_claims.add(key)
            views_out[index] = {**repaired, "item_id": view["item_id"]}
    repair_needed.extend(view for view in views_out if view["diagnostics"])

    return {
        "page_number": pno,
        "page_role": raw_response.get("page_role"),
        "facts": facts_out,
        "views": views_out,
        "visual_gaps": raw_response.get("visual_gaps", []),
        "repair_needed": repair_needed,
    }


def materialize_table_facts(
    table: dict[str, Any],
    mapping: dict[str, Any],
    page: dict[str, Any],
    pdf_sha256: str,
    *,
    report_products: list[str] | None = None,
) -> dict[str, Any]:
    """Expand a Luna-annotated table header mapping into deterministic cell-bound facts."""
    pno = page["page_number"]
    if mapping.get("skip_reason") or mapping.get("kind") == "mixed_unusable":
        return {"table_id": table["id"], "page_number": pno, "facts": [], "skipped": True,
                "skip_reason": mapping.get("skip_reason") or "mixed_unusable"}

    rows = table.get("rows", [])
    hdr_n = mapping.get("header_row_count", 1)
    if hdr_n >= len(rows):
        return {"table_id": table["id"], "page_number": pno, "facts": [], "skipped": True,
                "skip_reason": "header_exceeds_rows"}

    cols_by_idx = {c["col_index"]: c for c in mapping.get("columns", [])}
    subj_cols = [idx for idx, c in cols_by_idx.items() if c["role"] == "dimension_subject"]
    period_cols = [idx for idx, c in cols_by_idx.items() if c["role"] == "dimension_period"]
    metric_cols = sorted(idx for idx, c in cols_by_idx.items() if c["role"] == "metric_value")
    previous_column = dict(zip(metric_cols[1:], metric_cols))
    headers = {
        idx: " ".join(
            (row[idx].get("text") or "") for row in rows[:hdr_n]
            if idx < len(row) and isinstance(row[idx], dict)
        )
        for idx in cols_by_idx
    }
    shared_unit_headers = []
    for header_row in rows[:hdr_n]:
        texts = [
            cell["text"].strip() for cell in header_row
            if isinstance(cell, dict) and (cell.get("text") or "").strip()
        ]
        if len(texts) == 1 and re.match(r"^[（(]?" + _UNIT_HEADER, texts[0], re.I):
            shared_unit_headers.append(texts[0])

    facts = []
    for r_idx in range(hdr_n, len(rows)):
        row = rows[r_idx]
        subj_parts = [
            (row[idx].get("text") or "").strip()
            for idx in sorted(subj_cols)
            if idx < len(row) and isinstance(row[idx], dict) and (row[idx].get("text") or "").strip()
        ]
        row_subj = " / ".join(dict.fromkeys(subj_parts)).strip() or mapping.get("default_subject")
        row_period = " ".join(
            (row[idx].get("text") or "").strip()
            for idx in sorted(period_cols)
            if idx < len(row) and isinstance(row[idx], dict) and (row[idx].get("text") or "").strip()
        ).strip() or mapping.get("default_period_text")

        for c_idx in metric_cols:
            if c_idx >= len(row) or not isinstance(row[c_idx], dict):
                continue
            cell = row[c_idx]
            raw_txt = (cell.get("text") or "").strip()
            if not raw_txt or raw_txt in {"-", "--", "—", "/", "N/A", "NA"}:
                continue
            # Never emit header/label text as a metric_value fact when no digits appear.
            if not re.search(r"\d", raw_txt):
                continue
            spec = cols_by_idx[c_idx]
            # Reject wrapped/spaced PDF cell decimal/sign artifacts (e.g. "45481\n.", "10\n-", "-90 .5") rather than guessing.
            wrapped_artifact = bool(re.search(r"\n\s*[.\-+]|[.\-+]\s*\n|\d\s+\.\s*\d|\d\s+\.\s*$", raw_txt))
            nums = _NUMBER.findall(raw_txt)
            val_str = None
            cell_diags = []
            if wrapped_artifact:
                cell_diags.append("suspicious_wrapped_table_cell")
            elif len(nums) == 1:
                try:
                    d = Decimal(nums[0].replace(",", "").replace("，", "").replace("−", "-"))
                    if d.is_finite():
                        val_str = str(d)
                except (InvalidOperation, ValueError):
                    val_str = None
            subj = spec.get("subject") or row_subj
            metric = spec.get("metric")
            if not subj or not metric:
                continue
            period = spec.get("period_text") or row_period
            unit = spec.get("unit") or mapping.get("default_unit")
            prefix = f"[{period}] " if period else ""
            fact_payload = {
                "kind": mapping["kind"],
                "subject": subj,
                "metric": metric,
                "metric_category": spec.get("metric_category", "unknown"),
                "raw_value_text": raw_txt,
                "value": val_str,
                "unit": unit,
                "measure_type": spec.get("measure_type", "unknown"),
                "comparison_kind": spec.get("comparison_kind", "unknown"),
                "comparison_basis_text": None,
                "period_text": period,
                "asof": None,
                "source_name": mapping.get("source_name"),
                "source_role": mapping.get("source_role", "unknown"),
                "statement": f"{prefix}{subj} {metric}: {raw_txt}" + (f" ({unit})" if unit else ""),
                "quote": raw_txt,
            }
            item_id = stable_item_id(
                "v2-tfact", pdf_sha256, pno, {"table": table["id"], "r": r_idx, "c": c_idx, **fact_payload},
            )
            measure = fact_payload["measure_type"]
            previous = cols_by_idx.get(previous_column.get(c_idx), {})
            previous_metric = (previous.get("metric") or "").strip()
            if (
                measure in _CHANGE_TYPES and metric.strip() in _BARE_COMPARISONS
                and previous_metric and previous_metric not in _BARE_COMPARISONS
                and previous.get("measure_type") not in _CHANGE_TYPES
                and (previous.get("subject") or row_subj) == subj
            ):
                fact_payload["metric"] = f"{previous_metric}({metric.strip()})"
                fact_payload["statement"] = f"{prefix}{subj} {fact_payload['metric']}: {raw_txt}" + (f" ({unit})" if unit else "")
            fact_payload = repair_fact_item(fact_payload, raw_txt)
            fact_payload["asof"] = resolve_fact_asof(period, f"{headers[c_idx]} {raw_txt}", raw_value_text=raw_txt)
            delta_unit_proof = bool(unit and (
                _mentions_unit(headers[c_idx], unit)
                or any(_mentions_unit(header, unit, header=True) for header in shared_unit_headers)
            ))
            if (page.get("quarterly_fact_comparison_version") == "quarterly-fact-comparison-v1"
                    and fact_payload["comparison_kind"] in {"mom", "wow", "dod"}
                    and measure in _CHANGE_TYPES):
                from .quarterly_fact_comparison import printed_quarterly_header
                if label := printed_quarterly_header(headers[c_idx]):
                    fact_payload.update(comparison_kind="unknown", comparison_basis_text=label)
            cell_diags.extend(_validate_fact_measure(
                fact_payload, raw_txt, delta_unit_proof=delta_unit_proof,
                comparison_proof=headers[c_idx],
            ))
            facts.append({
                "item_id": item_id,
                "item_type": "fact",
                "page_number": pno,
                "evidence": {
                    "source_kind": "table_cell",
                    "page_number": pno,
                    "block_ids": [table["id"]],
                    "bboxes": [cell["bbox"]] if cell.get("bbox") else [],
                    "row": r_idx,
                    "column": c_idx,
                    "matched_text": raw_txt,
                },
                "diagnostics": cell_diags,
                "review_status": "needs_code_repair" if cell_diags else "ready_for_review",
                **fact_payload,
                **enrich_fact_normalization(fact_payload, report_products),
            })

    return {"table_id": table["id"], "page_number": pno, "facts": facts, "skipped": False, "skip_reason": None}


def project_visual_table_facts(
    raw_response: dict[str, Any],
    table: dict[str, Any],
    page: dict[str, Any],
    pdf_sha256: str,
    *,
    report_products: list[str] | None = None,
) -> dict[str, Any]:
    """Validate and bind visually-read table facts to the physical table bbox."""
    pno = page["page_number"]
    facts: list[dict[str, Any]] = []
    seen: set[str] = set()
    t_bbox = table.get("bbox")
    default_unit = raw_response.get("default_unit")
    default_period = raw_response.get("default_period_text")

    for row in raw_response.get("facts", []):
        raw_txt = (row.get("raw_value_text") or "").strip()
        val = row.get("value")
        diags = []
        if val is not None:
            try:
                d = Decimal(str(val))
                if not d.is_finite():
                    diags.append("nonfinite_decimal_value")
                else:
                    val = str(d)
            except (InvalidOperation, ValueError):
                diags.append("invalid_decimal_value")
        unit = row.get("unit") or default_unit
        period = row.get("period_text") or default_period
        prefix = f"[{period}] " if period else ""
        payload = {
            "kind": raw_response["kind"],
            "subject": row["subject"].strip(),
            "metric": row["metric"].strip(),
            "metric_category": row["metric_category"],
            "raw_value_text": raw_txt,
            "value": val,
            "unit": unit,
            "measure_type": row["measure_type"],
            "comparison_kind": row["comparison_kind"],
            "comparison_basis_text": None,
            "period_text": period,
            "asof": None,
            "source_name": raw_response.get("source_name"),
            "source_role": raw_response.get("source_role", "unknown"),
            "statement": f"{prefix}{row['subject'].strip()} {row['metric'].strip()}: {raw_txt}" + (f" ({unit})" if unit else ""),
            "quote": f"{row['subject'].strip()} | {row['metric'].strip()} | {raw_txt}",
        }
        item_id = stable_item_id("v2-vtfact", pdf_sha256, pno, {"table": table["id"], **payload})
        if item_id in seen:
            continue
        seen.add(item_id)
        payload.update(
            subject=row["subject"], metric=row["metric"],
            raw_value_text=row["raw_value_text"], value=row.get("value"),
        )
        payload = repair_fact_item(payload, payload["quote"])
        payload["asof"] = resolve_fact_asof(period, payload["quote"], raw_value_text=raw_txt)
        for diagnostic in _validate_decimal_binding(
            raw_txt, payload["value"], payload["quote"],
            measure_type=payload["measure_type"], unit=unit,
        ):
            if diagnostic not in diags:
                diags.append(diagnostic)
        diags.extend(_validate_fact_measure(payload, payload["quote"]))
        facts.append({
            "item_id": item_id,
            "item_type": "fact",
            "page_number": pno,
            "evidence": {
                "source_kind": "visual_table_image",
                "page_number": pno,
                "block_ids": [table["id"]],
                "bboxes": [t_bbox] if t_bbox else [],
                "matched_text": payload["quote"],
            },
            "diagnostics": diags,
            "review_status": "needs_code_repair" if diags else "ready_for_review",
            **payload,
            **enrich_fact_normalization(payload, report_products),
        })

    return {"table_id": table["id"], "page_number": pno, "facts": facts, "skipped": False, "mode": "visual_table"}
