"""Deterministic, additive normalization of evidence-bound objective facts."""
from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import cache
import json
import re
from typing import Any, Iterable

from classify_reports import STOCK_INDEX_CONTRACT, STOCK_INDEX_SIGNAL, STOCK_INDEX_SYMBOLS

from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS, _PRODUCT_KEYWORDS
from .paths import ROOT

NORM_VERSION = "fact-norm-v6"
NORM_FIELDS = (
    "entity_domain", "canonical_product", "canonical_metric", "scope_kind", "region",
    "price_basis", "value_std", "unit_std", "norm_rule_version", "series_candidate_key",
)

_EQUITY = re.compile(
    r"股价|A\s*股|港股|H\s*股|美股|上市公司|(?:元|港元|港币|美元)\s*[/／]\s*股|\bequit(?:y|ies)\b|股票|个股|市值|净利润|营业(?:总)?收入|营收|回购"
    r"|万股|亿股|万港元|亿港元|港元|港币"
    r"|(?<!\d)(?:00|30|60|68)\d{4}\.(?:SH|SZ|BJ)\b|\b\d{4,5}\.HK\b",
    re.I | re.ASCII,
)
_EQUITY_HOLDING_INCREASE = re.compile(r"增持")
_CENTRAL_BANK_RESERVE = re.compile(r"央行|外汇储备|黄金储备|官方储备")
_CORPORATE_CONTRACT = re.compile(
    r"合同(?:总)?(?:价格|金额|价款|总价)|(?:预计|预期)合同价(?:格)?|中标(?:金额|价(?:格)?)"
    r"|项目总投资|总投资额?|EPC(?:总承包)?|工程总承包|总交易金额"
    r"|归母?净利润|扣非净利润|每股收益|分红|派息|定增|配股|可转债|股权激励",
    re.I | re.ASCII,
)
_LISTED_COMPANY = re.compile(
    r"金力永磁|紫金矿业|赤峰黄金|山东黄金|中金黄金|湖南黄金|西部黄金|恒邦股份|招金矿业"
    r"|中国铝业|江西铜业|云南铜业|铜陵有色|洛阳钼业|赣锋锂业|天齐锂业|华友钴业|盛新锂能"
    r"|中矿资源|力勤资源|北方稀土|厦门钨业|云铝股份|神火股份|南山铝业|天山铝业"
    r"|中国神华|中国石油|中国石化|中国海油"
    r"|股份有限公司|有限责任公司|有限公司"
    r"|[\u4e00-\u9fff]{2,6}(?:矿业|锂业|铜业|铝业|钼业|锗业|钨业|钴业|锡业|镍业|锌业|永磁|股份)"
)
_SINGLE_STOCK = re.compile(
    r"股价|上市公司|(?:元|港元|港币|美元)\s*[/／]\s*股|个股|市值|净利润|营业(?:总)?收入|营收|回购|增持"
    r"|万股|亿股|万港元|亿港元"
)
_MACRO = re.compile(
    r"美元指数|美债收益率|(?:美国|美债)[^，。；]{0,16}国债收益率|联邦基金(?:目标)?利率"
    r"|(?:美元|欧元|英镑|日元|澳元|加元|瑞郎|港元|离岸人民币|在岸人民币)兑[\u4e00-\u9fff]{2,6}|兑(?:人民币|美元)|人民币汇率"
    r"|汇率|非农|失业率|通胀|社融|\b(?:DXY|CPI|PPI|PMI|PCE|GDP|FX|M2)\b"
    r"|\b(?:USD|EUR|GBP|JPY)/?(?:CNY|CNH|USD)\b|\bdollar index\b",
    re.I | re.ASCII,
)
_NON_CATALOG_SUBJECT = re.compile(
    r"氢氧化锂|硫酸镍|金属钴|硫酸钴|电解钴|钴价|四氧化三钴|(?<![一-龥])钴(?![一-龥])|钴(?:矿|盐|粉|产品)"
    r"|稀土|氧化镨钕|镨钕|钨精矿|黑钨|白钨|仲钨酸铵|钨(?:矿|粉|价)|钼精矿|钼铁|钼(?:矿|价)"
    r"|金属锗|二氧化锗|锗(?:价|矿)|金属镓|镓价|金属锑|锑(?:价|矿)|海绵钛|锂辉石|锂精矿|锂云母|锂矿"
    r"|无烟煤|(?<!炼焦)烟煤|兰炭(?!法|制)|电石(?!法|制)|复合肥|三聚氰胺|车用尿素|氯化铵|磷酸一铵|磷酸二铵|硫酸铵"
    r"|集成电路|芯片|晶圆|半导体|光伏(?:新增)?装机|风电(?:新增)?装机|新能源汽车|乘用车|商用车|汽车产销|商品房(?:销售)?"
    r"|预焙阳极|铝土矿|国债期货|国债|股份|矿业|锂业|铜业|铝业|钼业|锗业|永磁|有限公司"
    r"|金力永磁|紫金矿业|赤峰黄金|山东黄金|中金黄金|湖南黄金|EPC|总承包合同"
    r"|英伟达|NVIDIA|微软|谷歌|苹果公司|亚马逊|台积电"
    r"|\b(?:A800|H800|A100|H100|H200|B200|V100|RTX\s*\d{3,4}|GPU)\b|算力(?:租赁)?|显卡"
    r"|纳斯达克|纳指(?:100)?|标普\s*500|S&P\s*500|道琼斯|道指|罗素\s*2000|费城半导体(?:指数)?"
    r"|恒生(?:科技)?指数|恒指|日经\s*225|日经指数|台湾加权|欧洲斯托克|恐慌指数|\b(?:NASDAQ|NDX|SPX|DJIA|SOX|HSI|NIKKEI|VIX)\b"
    r"|美元指数|美债收益率|(?:10|2|5|30)\s*年期(?:美债|美国国债)?(?:实际)?(?:收益率|利率)|实际利率|隐含通胀预期|通胀盈亏平衡利率|联邦基金(?:目标)?利率"
    r"|\b(?:DXY|SOFR|LIBOR|SHIBOR|DR007|LPR)\b|(?:核心)?(?:CPI|PPI|PCE)(?:物价指数)?|非农(?:就业)?|失业率|社融|社会融资规模"
    r"|(?:固定资产|房地产(?:开发)?)投资|社会消费品零售|社零(?:总额)?|规模以上工业增加值|工业增加值"
    r"|(?:波罗的海|原油|成品油|干散货|油轮|VLCC|海运煤炭|中国沿海煤炭|秦皇岛.{0,6}煤炭).{0,8}运价(?:指数)?|\b(?:BDTI|BCTI|BDI|VLCC|OCFI|CBCFI|CDFI)\b",
    re.I,
)
_NON_CONTAINER_FREIGHT = re.compile(
    r"(?:波罗的海|原油|成品油|干散货|油轮|VLCC|海运煤炭|中国沿海煤炭|秦皇岛.{0,6}煤炭).{0,8}运价(?:指数)?|\b(?:BDTI|BCTI|BDI|VLCC|OCFI|CBCFI|CDFI)\b",
    re.I,
)
_TREASURY_FUTURES = re.compile(
    r"国债期货|利率债|(?<![A-Za-z0-9])(?:TS|TF|TL)(?:\d{2,4})?(?![A-Za-z0-9])|(?<![A-Za-z0-9])T\d{3,4}(?![A-Za-z0-9])",
    re.ASCII,
)
_DAILY_RATE_CUE = re.compile(r"日均|日产|日耗|247家钢厂.{0,8}铁水")

_PRICE_BASES = (
    ("import_profit_or_parity", r"进口(?:利润|盈亏|平价)|内外价差"),
    ("calendar_spread", r"月差|跨期价差|期限价差|calendar spread"),
    ("basis", r"基差|升贴水|升水|贴水|\bbasis\b"),
    ("futures_settle", r"结算价|\bsettlement price\b"),
    ("futures_close", r"收盘(?:报价|价)?|收报(?:价)?|报收|\bclos(?:e|ing) price\b"),
    ("spot", r"现货(?:价(?:格)?|均价|报价)?|(?<!期货)(?<!合约)(?<!盘面)成交(?:均)?价|市场(?:均)?价|出厂(?:均)?价|到厂(?:均)?价|收购(?:均)?价|批发(?:均)?价|挂牌价|均价|(?<!收)报价|\bspot(?: price)?\b"),
)
_EXPLICIT_PRICE_TERM = re.compile(
    r"成交(?:均)?价|结算价|收盘(?:报价|价)?|收报(?:价)?|报收|出厂(?:均)?价|到厂(?:均)?价|市场(?:均)?价|收购(?:均)?价|批发(?:均)?价|挂牌价|均价|报价",
    re.I,
)
_PRICE_METRICS = {
    "basis": "basis_spread", "spot": "spot_price",
    "futures_close": "futures_close", "futures_settle": "futures_settle",
    "calendar_spread": "calendar_spread", "import_profit_or_parity": "import_profit_or_parity",
}
_METRIC_RULES = (
    ("warrant_cancellation_rate", r"注销仓单(?:比率|占比)"),
    ("inventory", r"库存|港存|社库|厂库|仓单|\binventor(?:y|ies)\b"),
    ("operating_rate", r"开工率|开炉率|产能利用率|operating rate|utili[sz]ation rate"),
    ("operating_capacity", r"运行产能|在产产能|operating capacity"),
    ("production_cost", r"生产成本|完全成本|现金成本|冶炼成本|production cost"),
    ("apparent_demand", r"表观(?:消费|需求)(?:量)?|表需|apparent (?:demand|consumption)"),
    ("imports", r"进口量|进口(?=$|[（(])|\bimports?\b"),
    ("exports", r"出口量|出口(?=$|[（(])|\bexports?\b"),
    ("profit_margin", r"(?:生产|吨|盘面|冶炼|毛|净|压榨|养殖|加工|即期|现货|行业|综合)?利润(?:率)?|profit margin"),
    ("open_interest", r"持仓(?:量|变化|增减)?|净持仓|\bopen interest\b"),
    ("trading_volume", r"成交(?!价|均价)(?:量|额|变化|增减)?|\btrading volume\b"),
    ("production", r"产量|\b(?:production|output)\b"),
    ("consumption", r"消费量|消耗量|实际消费|\bconsumption\b"),
    ("supply", r"供给(?:总量)?|供应量|\bsupply\b"),
    ("outflow", r"出库量"),
    ("processing_fee", r"加工费|\bTC\b"),
)
_FALLBACK_METRIC_RULES = (
    ("price_spread", r"价差|比价|比值|\bspread\b"),
    ("price_change", r"(?:价格|期价|盘面|合约)?(?:涨跌幅|涨幅|跌幅|涨跌额?|价格变化|价格变动)"),
    ("price", r"最高价|最低价|开盘价|成交(?:均)?价|期价|盘面价(?:格)?|合约价(?:格)?|价格水平|价格|\bprice\b"),
)
_SCOPE_RULES = (
    ("exchange_warrant", r"仓单|\bwarrants?\b"),
    ("bonded_inventory", r"保税(?:区|库).{0,10}库存|bonded.{0,18}inventory"),
    ("social_inventory", r"社会库存|社库|social inventory"),
    ("exchange_inventory", r"交易所.{0,10}库存|(?:SHFE|LME|COMEX|上期所|广期所).{0,12}库存|exchange inventory"),
    ("port_inventory", r"港口.{0,10}库存|港存|port inventory"),
    ("factory_inventory", r"厂库|厂内库存|(?:样本企业|钢厂|工厂|厂家|冶炼厂).{0,10}库存|factory inventory"),
    ("import_export", r"进口|出口|\b(?:imports?|exports?)\b"),
    ("futures_market", r"期货|主力|主连|加权持仓|\bfutures\b"),
    ("mine_or_upstream", r"矿山|原料端|(?:铜精?|铅锌|锡精?|锂|铝土)矿|铁矿(?!石)|\bmine\b"),
    ("smelter_or_mill", r"冶炼厂|钢厂|下游企业|\bsmelter\b"),
    ("spot_market", r"现货|\bspot\b"),
)
_REGION = re.compile(
    r"全国|全球|海外|保税区|内蒙古?|新疆|云南|四川|山东|山西|华东|华南|华北|华中"
    r"|东北|西北|西南|北方|南方|中国|国内|上海|天津|广东|广西|河南|河北|福建"
    r"|江苏|浙江|甘肃|青海|贵州|重庆|宁夏|辽宁|吉林|黑龙江|美国|欧洲|日本|澳大利亚"
)
_REGION_ALIASES = {"内蒙古": "内蒙", "国内": "中国"}

_UNIT_GROUPS = (
    ("t", 8, ("亿吨",)),
    ("t", 4, ("万吨",)), ("t", 3, ("千吨",)),
    ("t", 0, ("吨", "tonnes", "tonne", "mt", "t")),
    ("t/d", 4, ("万吨/日", "万吨/天")),
    ("t/d", 0, ("吨/日", "吨/天", "t/d", "mt/d")),
    ("CNY/t", 4, ("万元/吨",)),
    ("CNY/t", 3, ("元/公斤", "元/千克", "rmb/kg", "cny/kg", "元/kg")),
    ("CNY/t", 0, ("元/吨", "rmb/t", "cny/t")),
    ("CNY/g", 0, ("元/克", "rmb/g", "cny/g", "元/g")),
    ("CNY/m3", 0, ("元/立方米", "元/方", "rmb/m3", "cny/m3", "元/m3")),
    ("CNY/wmt", 0, ("元/湿吨", "rmb/wmt", "cny/wmt")),
    ("USD/t", 0, ("美元/吨", "美金/吨", "usd/t", "$/t")),
    ("USD/dmt", 0, ("美元/干吨", "美金/干吨", "usd/dmt", "$/dmt")),
    ("USD/bbl", 0, ("美元/桶", "美金/桶", "usd/bbl", "$/bbl")),
    ("USD/oz", 0, ("美元/盎司", "美金/盎司", "usd/oz", "$/oz")),
    ("USc/lb", 0, ("美分/磅", "usc/lb", "cents/lb", "c/lb")),
    ("bbl/d", 4, ("万桶/日", "万桶/天")),
    ("bbl/d", 0, ("桶/日", "桶/天", "bbl/d", "bpd")),
    ("weight_box", 4, ("万重箱",)),
    ("weight_box", 0, ("重箱",)),
    ("sheets", 4, ("万张",)),
    ("sheets", 0, ("张",)),
    ("%", 0, ("%", "percent", "percentage")),
    ("pct_pt", 0, ("个百分点", "百分点", "percentagepoint", "percentagepoints", "pct_pt", "pp", "pct")),
    ("bp", 0, ("bp", "bps", "个bp", "个基点", "基点", "basispoint", "basispoints")),
    ("pts", 0, ("点", "pts", "points")),
    ("lots", 4, ("万手",)), ("lots", 0, ("手", "lots")),
)
_UNITS = {alias: (unit, power) for unit, power, aliases in _UNIT_GROUPS for alias in aliases}

_FULL_DATE_TEXT = r"(?:20[0-9]{2}(?P<sep>[-/.])[0-9]{1,2}(?P=sep)[0-9]{1,2}|20[0-9]{2}年[0-9]{1,2}月[0-9]{1,2}日?)"
_FULL_DATE = re.compile(rf"(?<![0-9]){_FULL_DATE_TEXT}(?![0-9])")
_DATE_LINK = r"\s*(?:至|到|[~～—–－−-])\s*"
_DATE_CONNECTOR = re.compile(_DATE_LINK)
_PARTIAL_ENDPOINT = r"(?:\d{1,2}月\d{1,2}日?|\d{1,2}[-/.]\d{1,2}(?![\d./])|\d{1,2}日)"
_RANGE_AFTER = re.compile(_DATE_LINK + _PARTIAL_ENDPOINT)
_RANGE_BEFORE = re.compile(_PARTIAL_ENDPOINT + _DATE_LINK + r"$")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_UNIT_TRANSLATION = str.maketrans("％／", "%/")


def _match_rule(text: str, rules: tuple[tuple[str, str], ...]) -> str | None:
    return next((label for label, pattern in rules if re.search(pattern, text, re.I | re.ASCII)), None)


@cache
def _product_matcher() -> tuple[re.Pattern[str], dict[str, set[str]], dict[str, str]]:
    aliases = {name.lower(): {name} for name in PRODUCT_CATALOG}
    aliases.update({
        key.lower(): set(value.split("/"))
        for key, value in PRODUCT_SYNONYMS.items()
        if len(key) >= 2 or key in PRODUCT_CATALOG
    })
    for product, keywords in _PRODUCT_KEYWORDS:
        for keyword in keywords:
            aliases.setdefault(keyword.lower(), set()).add(product)
    aliases.setdefault("br9000", set()).add("合成橡胶")
    aliases["石油苯"] = {"纯苯"}
    aliases["加氢苯"] = {"纯苯"}
    symbols = {
        meta["symbol"].lower(): name
        for name, meta in PRODUCT_CATALOG.items()
        if re.fullmatch(r"[A-Z]+", meta["symbol"])
    }

    def pattern(alias: str) -> str:
        word = re.escape(alias)
        return rf"(?<![a-z0-9]){word}(?![a-z0-9])" if alias.isascii() else word

    # Longest matching surface form wins only when aliases overlap, e.g. 氧化铝 vs 铝.
    terms = [pattern(alias) for alias in sorted(aliases, key=lambda alias: (-len(alias), alias))]
    codes = "|".join(sorted(symbols, key=lambda symbol: (-len(symbol), symbol)))
    terms.insert(0, rf"(?<![a-z0-9])(?:{codes})[0-9]{{1,2}}(?:0[1-9]|1[0-2])(?![a-z0-9]|-[0-9]*[a-z])")
    return re.compile("|".join(terms), re.I | re.ASCII), aliases, symbols


def _products(text: str) -> set[str]:
    matcher, aliases, symbols = _product_matcher()
    results = set()
    for match in matcher.finditer(text.lower()):
        word = match[0]
        if word in aliases:
            results.update(aliases[word])
        else:
            results.add(symbols[word.rstrip("0123456789")])
    return results


def _resolve_product(subject: str, statement: str, report_products: Iterable[str]) -> str | None:
    if _NON_CATALOG_SUBJECT.search(subject):
        return None
    products = _products(subject)
    if not products:
        products = _products(statement)
    if not products:
        if _NON_CATALOG_SUBJECT.search(statement):
            return None
        _, aliases, symbols = _product_matcher()
        for name in report_products:
            key = name.strip().lower()
            if not key:
                continue
            if key in aliases:
                products.update(aliases[key])
            elif key in symbols:
                products.add(symbols[key])
            else:
                return None
    if products.intersection(STOCK_INDEX_SYMBOLS.values()):
        products.discard("股指期货")
    return next(iter(products)) if len(products) == 1 else None


def _match_metric_core(text: str) -> tuple[str | None, str | None]:
    basis = _match_rule(text, _PRICE_BASES)
    canonical = _match_rule(text, _METRIC_RULES)
    if basis == "import_profit_or_parity":
        return _PRICE_METRICS[basis], basis
    if basis and _EXPLICIT_PRICE_TERM.search(text) and canonical in {None, "trading_volume"}:
        return _PRICE_METRICS.get(basis), basis
    if canonical:
        return canonical, None
    if basis:
        return _PRICE_METRICS.get(basis), basis
    return None, None


def _metric_and_basis(metric: str, subject: str = "") -> tuple[str | None, str | None]:
    if _NON_CONTAINER_FREIGHT.search(f"{subject} {metric}"):
        return None, None
    canonical, basis = _match_metric_core(metric)
    if canonical or basis:
        if (
            basis == "futures_close"
            and re.search(r"现货|\bspot\b", subject, re.I)
            and not re.search(r"期货|主力|主连|合约|\bfutures\b", f"{subject} {metric}", re.I)
        ):
            return "spot_price", "spot"
        return canonical, basis
    if subject:
        canonical, basis = _match_metric_core(f"{subject} {metric}")
        if canonical or basis:
            return canonical, basis
    fallback = _match_rule(metric, _FALLBACK_METRIC_RULES)
    if not fallback and subject:
        fallback = _match_rule(f"{subject} {metric}", _FALLBACK_METRIC_RULES)
    return fallback, None


def _scope_kind(text: str, price_basis: str | None = None) -> str:
    scope = _match_rule(text, _SCOPE_RULES)
    if scope:
        return scope
    if price_basis in {"futures_close", "futures_settle", "calendar_spread"}:
        return "futures_market"
    if price_basis == "spot":
        return "spot_market"
    return "unspecified"


def standard_unit(unit: str | None) -> str | None:
    """Classify a supported unit without converting a value."""
    return _UNITS.get(_unit_key(unit), (None, 0))[0]


def _unit_key(unit: str | None) -> str:
    return re.sub(r"\s+", "", unit or "").lower().translate(_UNIT_TRANSLATION)


def _standardize_value(value: Any, unit: str | None, measure_type: str | None) -> tuple[str | None, str | None]:
    key = _unit_key(unit)
    if measure_type == "range" or value is None or key not in _UNITS:
        return None, None
    target, power = _UNITS[key]
    try:
        number = Decimal(str(value))
        if number.is_finite():
            sign, digits, exponent = number.as_tuple()
            # Every supported scale is a power of ten. Shifting the exponent avoids context rounding.
            scaled = Decimal((sign, digits, exponent + power))
            return (format(scaled, "f") if 0 < exponent + power and scaled.adjusted() < 1000 else str(scaled)), target
    except (InvalidOperation, ValueError):
        pass
    return None, None


def _calendar_date(text: str) -> str | None:
    try:
        return date(*map(int, re.findall(r"[0-9]+", text))).isoformat()
    except ValueError:
        return None


def complete_fact_date(text: str) -> str | None:
    """Normalize a literal calendar date occupying the entire field."""
    text = re.sub(r"\s+", "", text)
    return _calendar_date(text) if _FULL_DATE.fullmatch(text) else None


def resolve_fact_asof(
    period_text: str | None, quote: str | None, asof: str | date | None = None, *,
    raw_value_text: str | None = None,
) -> str | None:
    """Return one explicitly stated calendar date, preserving an existing valid ISO date."""
    existing = str(asof) if asof is not None else ""
    if _ISO_DATE.fullmatch(existing) and _calendar_date(existing):
        return existing
    date_value = complete_fact_date(raw_value_text) if raw_value_text else None
    dates = set()
    for raw in (period_text, quote):
        if not raw:
            continue
        text = re.sub(r"(?<=[0-9年月])\s+(?=[0-9年月日./-])|(?<=[./-])\s+(?=[0-9])", "", raw)
        previous_end = None
        for match in _FULL_DATE.finditer(text):
            if previous_end is not None and _DATE_CONNECTOR.fullmatch(text[previous_end:match.start()]):
                return None
            previous_end = match.end()
            if _RANGE_AFTER.match(text, match.end()) or _RANGE_BEFORE.search(text[:match.start()]):
                return None
            parsed = _calendar_date(match[0])
            if not parsed:
                return None
            # A calendar-valued fact (e.g. a contract delivery date) does not
            # itself establish the observation date.
            if parsed != date_value:
                dates.add(parsed)
    return next(iter(dates)) if len(dates) == 1 else None


@cache
def _industry_index() -> tuple[dict[str, set[str]], dict[tuple[str, str, str], list[str]]]:
    directory = ROOT / "fundamentals"
    model = json.loads((directory / "industry_model.json").read_text(encoding="utf-8"))
    blocks = {product: set(chain["blocks"]) for product, chain in model["chains"].items()}
    series: dict[tuple[str, str, str], list[str]] = {}
    with (directory / "industry_series.tsv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            product, label, block = row["product"], row["label"], row["block"]
            metric, basis = _metric_and_basis(label)
            if product not in blocks or not metric or block == "expectation":
                continue
            scope = _scope_kind(label, basis)
            series.setdefault((product, metric, scope), []).append(row["code"])
    return blocks, series


_SERIES_SCOPES = {
    "social_inventory": "social", "exchange_warrant": "exchange_warrant",
    "exchange_inventory": "exchange", "port_inventory": "port",
    "factory_inventory": "factory", "bonded_inventory": "bonded",
}


def _series_candidate(product: str | None, metric: str | None, scope: str) -> str | None:
    if not product or not metric:
        return None
    code = PRODUCT_CATALOG[product]["symbol"].lower()
    blocks, series = _industry_index()
    if metric == "inventory" and scope == "exchange_warrant" and "warehouse" in blocks.get(code, ()):
        return f"{code}.inventory.exchange_warrant"
    matches = series.get((code, metric, scope), [])
    if len(matches) == 1:
        return matches[0]
    if matches:
        suffix = _SERIES_SCOPES.get(scope)
        return ".".join(part for part in (code, metric, suffix) if part)
    return None


def enrich_fact_normalization(
    record: dict[str, Any], report_products: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Compute the additive fields. Decimal strings keep projected bundle JSON exact."""
    subject = record.get("subject") or ""
    metric = record.get("metric") or ""
    statement = record.get("statement") or ""
    entity_text = f"{subject} {metric} {record.get('unit') or ''}"
    index_futures = STOCK_INDEX_CONTRACT.search(entity_text) or STOCK_INDEX_SIGNAL.search(entity_text)
    treasury_only = bool(
        _TREASURY_FUTURES.search(f"{subject} {metric}")
        and not STOCK_INDEX_CONTRACT.search(f"{subject} {metric}")
        and not STOCK_INDEX_SIGNAL.search(f"{subject} {metric}")
    )
    is_equity_hit = bool(
        _EQUITY.search(entity_text)
        or _CORPORATE_CONTRACT.search(entity_text)
        or _LISTED_COMPANY.search(subject)
        or (_EQUITY_HOLDING_INCREASE.search(entity_text) and not _CENTRAL_BANK_RESERVE.search(f"{subject} {metric} {statement}"))
    )
    if is_equity_hit and (
        not index_futures
        or _SINGLE_STOCK.search(entity_text)
        or _CORPORATE_CONTRACT.search(entity_text)
        or _LISTED_COMPANY.search(subject)
    ):
        domain = "equity"
    elif treasury_only:
        domain = "macro"
    else:
        domain = "macro" if not index_futures and _MACRO.search(entity_text) else "commodity"
    product = None
    canonical_metric = None
    basis = None
    scope = "unspecified"
    region = None
    identity_text = f"{subject} {metric}"
    for dimension_text in (identity_text, statement):
        regions = {_REGION_ALIASES.get(tag, tag) for tag in _REGION.findall(dimension_text)}
        if regions:
            if len(regions) > 1:
                regions.discard("保税区")
            region = next(iter(regions)) if len(regions) == 1 else None
            break
    if domain == "commodity":
        product = _resolve_product(identity_text if index_futures else subject, statement,
                                   report_products or record.get("products") or ())
        canonical_metric, basis = _metric_and_basis(metric, subject)
        scope = _scope_kind(identity_text, basis)
        if scope == "unspecified":
            scope = _scope_kind(statement)
    value, unit = _standardize_value(record.get("value"), record.get("unit"), record.get("measure_type"))
    if unit == "t" and _DAILY_RATE_CUE.search(identity_text):
        unit = "t/d"
    return {
        "entity_domain": domain, "canonical_product": product, "canonical_metric": canonical_metric,
        "scope_kind": scope, "region": region, "price_basis": basis, "value_std": value,
        "unit_std": unit, "norm_rule_version": NORM_VERSION,
        "series_candidate_key": _series_candidate(product, canonical_metric, scope),
    }
