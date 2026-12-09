"""Prove two range endpoints without replacing source wording by a scalar."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import re

from .luna_digest_v2_router import _native_column_flows, bind_quote_to_page, normalize_binding_text

VERSION = "bound-interval-claim-v1"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_BRACKET = rf"\[(?P<lo>{_NUMBER})[,，](?P<hi>{_NUMBER})\]"
_COUNT = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_COUNT_PHRASE = re.compile(
    r"(?P<source>主流利率期货)预计到(?P<period>20\d{2}年(?:年中|年底)前)"
    r"累计还有(?P<lo>[一两二三四五六七八九十])到(?P<hi>[一两二三四五六七八九十])次加息"
)
_INDEX = {"IF": "沪深300股指", "IH": "上证50股指", "IC": "中证500股指", "IM": "中证1000股指"}
_INDEX_INTERVAL = re.compile(
    rf"(?:预计(?P<lead>[A-Z]{{2}})主力合约)?(?P<symbol>[A-Z]{{2}})(?P<code>\d{{4}})"
    rf"核心运行区间(?P<lo>{_NUMBER})和(?P<hi>{_NUMBER})点"
)
_INDEX_ITEM = r"(?:IF|IH|IC|IM)主力合约(?:IF|IH|IC|IM)\d{4}核心运行区间\d+和\d+点"
_PIG_BRACKETS = re.compile(rf"(?P<season>[旺淡]季)理论价格波动区间={_BRACKET}元/公斤")
_PIG_FORMULA = re.compile(
    rf"(?P<season>[旺淡]季)区间=\[(?P<formula>成本下取整(?:-2)?[,，]成本上取整(?:\+1\.5)?)\]"
    rf"={_BRACKET}元/公斤\((?P<ton_lo>\d+)~(?P<ton_hi>\d+)元/吨\)"
)
_PIG_COST = re.compile(
    rf"基于\d+-\d+头规模肥猪出栏成本(?P<cost>{_NUMBER})元/公斤"
    r"\(向下取整(?P<floor>\d+)[、,，]向上取整(?P<ceil>\d+)\)[，,]按供给过剩\+生产系数平稳情景测算[:：]"
)
_BUYBACK = re.compile(
    rf"公司拟以不低于(?P<lo>{_NUMBER})亿元且不超过(?P<hi>{_NUMBER})亿元自有或自筹资金回购A股"
)
_RHYTHM = re.compile(rf"短期仍处在以(?P<lo>{_NUMBER})元/吨及(?P<hi>{_NUMBER})元/吨为上下沿的宽幅震荡区间内")
_COTTON = re.compile(rf"处于(?P<lo>{_NUMBER})%≤库销比<(?P<hi>{_NUMBER})%区间")
_EGG = re.compile(rf"现货理论区间为{_BRACKET}元/500kg")
_CLIMATE_FORECAST = re.compile(rf"海温指数将达到(?P<lo>{_NUMBER})℃[-—–](?P<hi>{_NUMBER})℃")


@dataclass(frozen=True)
class Proof:
    span: str
    groups: re.Match
    unit: str
    rule: str
    fields: dict
    lower_inclusive: bool | None = None
    upper_inclusive: bool | None = None
    translated: tuple[Decimal, Decimal] | None = None
    scope_key: str | None = None
    scope_source: str | None = None


def _text(value):
    return normalize_binding_text(value or "").translate(str.maketrans("％（）", "%()"))


def _decimal(value):
    return Decimal(value.replace(",", ""))


def _window(row, evidence, page):
    quote = _text(row.get("quote")).rstrip("。！？")
    if (
        not quote or not evidence or evidence.get("source_kind") not in _NATIVE
        or not evidence.get("bboxes") or evidence.get("page_number") != page.get("page_number")
    ):
        return None
    bound = bind_quote_to_page(row["quote"], page)
    if not bound or any(bound.get(key) != evidence.get(key) for key in ("block_ids", "bboxes")):
        return None
    blocks = [block for block in page.get("blocks", ()) if block.get("bbox") and block.get("text")]
    if _text("".join(block["text"] for block in blocks)).count(quote) != 1:
        return None
    matched = _text(evidence.get("matched_text"))
    if matched.count(quote) != 1:
        return None
    ids = list(evidence["block_ids"])
    windows = []
    for chain in _native_column_flows(blocks):
        keys = [block["id"] for block in chain]
        if ids[0] not in keys:
            continue
        index = keys.index(ids[0])
        if keys[index:index + len(ids)] != ids:
            continue
        windows.append(_text("".join(block["text"] for block in chain[max(0, index - 5):index + len(ids) + 2])))
    unique = {window for window in windows if window.count(quote) == 1}
    context = unique.pop() if len(unique) == 1 else matched
    prefix, _, suffix = context.partition(quote)
    return quote, prefix[-480:], suffix[:180]


def _metadata(row, *, period=None, source=None, role="unknown"):
    return (
        row.get("period_text") == period and row.get("source_name") == source
        and row.get("source_role") in ({role, None} if role == "unknown" else {role})
        and row.get("comparison_kind") in {None, "unknown"}
        and not row.get("comparison_basis_text") and not row.get("asof")
    )


def _statement(row):
    return _text(row.get("statement")).rstrip("。！？")


def _shown_pair(text, match, unit, prefix):
    first, last = map(re.escape, match.group("lo", "hi"))
    unit = re.escape(unit)
    return bool(re.fullmatch(rf"(?:{prefix}){first}(?:{unit})?(?:至|和|及|[-—–~]){last}{unit}", text))


def _count(row, quote, prefix, _suffix, _page):
    match = _COUNT_PHRASE.fullmatch(quote)
    if (
        not match or row.get("subject") != "美联储政策利率"
        or row.get("kind") != "estimate" or row.get("metric_category") != "policy"
        or _statement(row) != quote or row.get("metric") != match["period"] + "预计累计加息次数"
        or not _metadata(row, period=match["period"], source=match["source"], role="data_product")
    ):
        return None
    scope = re.search(r"市场对美联储\d{1,2}月\d{1,2}-\d{1,2}日议息会议加息\d+基点的定价概率已超\d+%[，,]$", prefix)
    if not scope:
        return None
    low, high = (Decimal(_COUNT[match[key]]) for key in ("lo", "hi"))
    return Proof(scope[0] + quote, match, "次", "market_implied_action_count", {}, True, True, (low, high))


def _index(row, quote, prefix, _suffix, _page):
    match = _INDEX_INTERVAL.fullmatch(quote)
    if not match or not _metadata(row) or row.get("kind") not in {"observed", "estimate"}:
        return None
    symbol = match["symbol"]
    contract = symbol + match["code"]
    if (
        row.get("subject") != _INDEX.get(symbol)
        or _text(row.get("metric")) != symbol + "主力合约核心运行区间"
        or row.get("metric_category") != "price"
        or (match["lead"] and match["lead"] != symbol)
        or not 1 <= int(match["code"][-2:]) <= 12
        or not _shown_pair(
            _statement(row), match, "点", symbol + "主力合约" + contract + "预计核心运行区间为",
        )
    ):
        return None
    scope = re.search(
        rf"趋势策略。区间思路。(?:预计{_INDEX_ITEM}(?:[；;]{_INDEX_ITEM})*[；;]{symbol}主力合约)?$", prefix
    )
    if not scope:
        return None
    return Proof(scope[0] + quote, match, "点", "forecast_contract_interval", {"kind": "estimate"})


def _hog_scope(season, printed_cost):
    cost = format(_decimal(printed_cost).normalize(), "f")
    return f"生猪|{season}|供给过剩|生产系数平稳|理论价格区间|出栏成本{cost}元/公斤"


def _pig(row, quote, prefix, suffix, page):
    printed = _PIG_BRACKETS.fullmatch(quote)
    calculated = _PIG_FORMULA.fullmatch(quote)
    match = printed or calculated
    if (
        not match or row.get("subject") not in {"生猪", "生猪现货价格"}
        or row.get("metric_category") != "price"
    ):
        return None
    season = match["season"]
    metric = _text(row.get("metric"))
    if printed:
        if (
            not _metadata(row) or row.get("kind") not in {"observed", "estimate"}
            or metric not in {season + "理论价格区间", season + "理论价格波动区间"}
            or not _shown_pair(
                _statement(row), match, "元/公斤",
                r"(?:在长周期供给过剩、中期生产系数平稳假设下，)?" + season + "理论价格波动区间为",
            )
        ):
            return None
        context = re.search(
            rf"理论价格区间[:：]当前出栏成本为(?P<cost>{_NUMBER})元/公斤[，,]依据长周期供给过剩[、，,]中期生产系数平稳[，,]"
            rf"(?:旺季理论价格波动区间=\[{_NUMBER}[,，]{_NUMBER}\]元/公斤、)?$", prefix
        )
        # The source explicitly relates these figures to the current spot or named hog futures.
        scope = re.match(
            rf"(?:、淡季理论价格波动区间=\[{_NUMBER}[,，]{_NUMBER}\]元/公斤)?。"
            rf"当前现货处旺季[，,]对应区间=?\[{_NUMBER}[,，]{_NUMBER}\]元/公斤[；;]"
            rf"主力合约LH\d{{4}}处淡季[，,]对应区间=?\[{_NUMBER}[,，]{_NUMBER}\]元/公斤", suffix
        )
        if not context or not scope:
            return None
        statement = row["statement"]
        if not statement.startswith("在长周期供给过剩、中期生产系数平稳假设下，"):
            statement = "在长周期供给过剩、中期生产系数平稳假设下，" + statement
        return Proof(
            context[0] + quote + scope[0], match, "元/公斤", "printed_seasonal_scenario_interval",
            {"kind": "estimate", "subject": "生猪", "statement": statement}, True, True,
            scope_key=_hog_scope(season, context["cost"]), scope_source="summary",
        )

    if not _metadata(row, period=row.get("period_text")) or row.get("period_text") not in {None, season}:
        return None
    if (
        row.get("kind") not in {"estimate", "derived"}
        or not metric.startswith("供给过剩、生产") or season + "情景价格区间" not in metric
        or not _shown_pair(
            _statement(row), match, "元/公斤", rf"供给过剩、生产(?:系数)?平稳的{season}情景(?:价格)?区间为",
        )
    ):
        return None
    anchor = _PIG_COST.search(prefix)
    if not anchor:
        return None
    between = prefix[anchor.end():]
    if between and not (season == "淡季" and _PIG_FORMULA.fullmatch(between.rstrip("；;"))):
        return None
    amount = _decimal(anchor["cost"])
    floor, ceiling = map(Decimal, anchor.group("floor", "ceil"))
    if (floor != amount.to_integral_value(rounding=ROUND_FLOOR)
            or ceiling != amount.to_integral_value(rounding=ROUND_CEILING)):
        return None
    formula = calculated["formula"].replace("，", ",")
    if season == "旺季" and formula == "成本下取整,成本上取整+1.5":
        expected = (floor, ceiling + Decimal("1.5"))
    elif season == "淡季" and formula == "成本下取整-2,成本上取整":
        expected = (floor - 2, ceiling)
    else:
        return None
    endpoints = tuple(_decimal(calculated[key]) for key in ("lo", "hi"))
    printed_tons = tuple(_decimal(calculated[key]) for key in ("ton_lo", "ton_hi"))
    if expected != endpoints or tuple(number * 1000 for number in endpoints) != printed_tons:
        return None
    return Proof(
        anchor[0] + between + quote, match, "元/公斤", "seasonal_scenario_formula_interval", {}, True, True,
        scope_key=_hog_scope(season, anchor["cost"]), scope_source="formula",
    )


def _buyback(row, quote, prefix, _suffix, _page):
    match = _BUYBACK.fullmatch(quote)
    company = _text(row.get("source_name"))
    if (
        not match or not re.fullmatch(r"[\u3400-\u9fff]{2,12}", company)
        or row.get("subject") != company + "回购" or row.get("metric") != company + "回购资金规模"
        or row.get("kind") not in {"observed", "estimate"} or row.get("metric_category") != "other"
        or not _metadata(row, source=company, role="cited_source")
        or not prefix.endswith(company + "：")
    ):
        return None
    lo, hi = map(re.escape, match.group("lo", "hi"))
    if not re.fullmatch(rf"{company}拟以{lo}亿至{hi}亿元资金回购A股", _statement(row)):
        return None
    return Proof(company + "：" + quote, match, "亿元", "announced_buyback_plan_interval",
                 {"kind": "estimate"}, True, True)


def _manganese(row, quote, prefix, _suffix, _page):
    match = _RHYTHM.fullmatch(quote)
    if (
        not match or not _metadata(row, period="短期")
        or row.get("subject") not in {"锰硅", "锰硅盘面"} or row.get("metric") != "锰硅盘面短期震荡区间"
        or row.get("kind") != "observed" or row.get("metric_category") != "price"
        or not prefix.endswith("技术形态角度，锰硅盘面价格")
        or not _shown_pair(_statement(row), match, "元/吨", r"锰硅盘面短期(?:震荡)?区间上下沿为")
    ):
        return None
    return Proof("技术形态角度，锰硅盘面价格" + quote, match, "元/吨", "named_market_band", {})


def _cotton(row, quote, prefix, _suffix, _page):
    match = _COTTON.fullmatch(quote)
    period = row.get("period_text") or ""
    observed = re.search(
        rf"(?P<period>20\d{{2}}/\d{{2}}年度)国内棉花库存消费比为(?P<value>{_NUMBER})%\(年度口径\)[，,]$", prefix
    )
    if (
        not match or not observed or observed["period"] != period
        or not _metadata(row, period=period) or row.get("kind") != "observed"
        or row.get("subject") != "棉花" or row.get("metric") != "库存消费比对应区间"
        or row.get("metric_category") != "inventory"
        or _statement(row) != f"库存消费比处于{match['lo']}%至{match['hi']}%区间"
    ):
        return None
    low, current, high = map(_decimal, (match["lo"], observed["value"], match["hi"]))
    if not low <= current < high:
        return None
    return Proof(observed[0] + quote, match, "%", "explicit_ratio_band", {}, True, False)


def _egg(row, quote, prefix, _suffix, _page):
    match = _EGG.fullmatch(quote)
    scope = re.search(rf"合约价格位置判断[:：][jJ][dD]\d{{4}}主力合约最新约{_NUMBER}元/500kg[，,]$", prefix)
    if (
        not match or not scope or not _metadata(row) or row.get("kind") != "derived"
        or row.get("subject") != "鸡蛋" or row.get("metric") != "现货理论区间"
        or row.get("metric_category") != "price"
        or not _shown_pair(_statement(row), match, "元/500kg", "现货理论区间为")
    ):
        return None
    return Proof(scope[0] + quote, match, "元/500kg", "printed_spot_interval", {}, True, True)


def _climate(row, quote, prefix, _suffix, _page):
    if row.get("subject") != "厄尔尼诺" or row.get("kind") != "estimate" or row.get("metric_category") != "other":
        return None
    forecast = _CLIMATE_FORECAST.fullmatch(quote)
    if forecast:
        scope = re.search(
            r"(?P<institution>国家气候中心)宣布[:：][^。；]{1,85}最强的超强厄尔尼诺事件"
            r"[，,]预计峰值出现在(?P<period>\d{1,2}月前后)[，,]$", prefix
        )
        if (
            not scope or row.get("metric") != "海温指数峰值"
            or not (_metadata(row, period=scope["period"])
                    or _metadata(row, period=scope["period"], source=scope["institution"], role="cited_source"))
            or _statement(row) != "预计" + quote
        ):
            return None
        return Proof(scope[0] + quote, forecast, "℃", "attributed_sea_temperature_forecast",
                     {"source_name": scope["institution"], "source_role": "cited_source"})

    return None


def _literal_span(normalized, page):
    """Recover source characters of a proven normalized span, including parentheses."""
    blocks = [block for block in page.get("blocks", ()) if block.get("bbox") and block.get("text")]
    chains = _native_column_flows(blocks)
    texts = ["\n".join(block["text"] for block in chain) for chain in chains]
    texts.extend(block["text"] for block in blocks)
    spans = set()
    for raw in texts:
        if normalized not in _text(raw):
            continue
        positions = [(i, _text(char)) for i, char in enumerate(raw) if _text(char)]
        compact = "".join(char for _, char in positions)
        if compact.count(normalized) != 1:
            continue
        start = compact.index(normalized)
        spans.add(raw[positions[start][0]:positions[start + len(normalized) - 1][0] + 1])
    return spans.pop() if len(spans) == 1 else None


def decision(row, evidence, page, pages):
    """Return a verified range proof for a versioned endpoint validation path.

    The extraction stays a range with no scalar. Consumers may accept only the
    otherwise isolated endpoint diagnostic and should retain the original raw
    field, range unit, endpoint inclusivity and independently bound span.
    """
    del pages  # This version requires metadata in the physical source span itself.
    diagnostics = set(row.get("diagnostics") or ())
    if (
        row.get("measure_type") != "range" or row.get("value") is not None
        or not row.get("raw_value_text") or (diagnostics and diagnostics != {"range_requires_bound_endpoints"})
    ):
        return None
    source = _window(row, evidence, page)
    if not source:
        return None
    quote, prefix, suffix = source
    if _text(row["raw_value_text"]) not in quote:
        return None
    for rule in (_count, _index, _pig, _buyback, _manganese, _cotton, _egg, _climate):
        proof = rule(row, quote, prefix, suffix, page)
        if proof is None or row.get("unit") != proof.unit:
            continue
        low, high = proof.translated or tuple(_decimal(proof.groups[key]) for key in ("lo", "hi"))
        if low >= high:
            continue
        span = _literal_span(proof.span, page)
        bound = bind_quote_to_page(span, page) if span else None
        if not bound or not bound.get("bboxes") or bound.get("source_kind") not in _NATIVE:
            continue
        if _text(bound.get("matched_text")).count(proof.span) != 1:
            continue
        return {
            "fields": {key: value for key, value in proof.fields.items() if row.get(key) != value},
            "source_span": span, "evidence": bound,
            "rule": proof.rule, "rule_version": VERSION,
            **({"scope_key": proof.scope_key, "scope_source": proof.scope_source} if proof.scope_key else {}),
            "interval": {
                "lower": format(low, "f"), "upper": format(high, "f"), "unit": proof.unit,
                "lower_inclusive": proof.lower_inclusive, "upper_inclusive": proof.upper_inclusive,
            },
            "raw_bounds": {"lower": proof.groups["lo"], "upper": proof.groups["hi"],
                           "raw_value_text": row["raw_value_text"]},
        }
    return None
