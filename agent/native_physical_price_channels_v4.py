"""Recover explicit physical channels that support or pressure an outright market."""

from functools import lru_cache
import re

from . import native_metric_relations_v4 as metrics
from . import native_price_relations_v4 as relations
from .historical_driver_fields import retained_driver_fields
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, _GENERIC_OR_PARENT_TP
from .luna_digest_v2_router import detect_page_products
from .native_market_prose_v2 import (
    _ATTRIBUTION, _CONDITION_CUE, _CONTRACT, _END, _FORECAST, _NATIVE, _PERIODS,
    _TIME, _TRADE, _eligible, _target,
)

VERSION = "native-physical-price-channels-v4"
_CUE = re.compile(r"支撑|托底|压制|承压|施压|提振|拖累|打压|下行压力|底部支撑")
_SUPPORT = r"支撑|托底|提振"
_PRESSURE = r"压制|施压|拖累|打压|下行压力"
_QUAL = r"难以有效|难以|不足以|不易|未能|无法|无力"
_MOD = r"(?:预计|仍将|仍然|大概率|有望|一定程度上|或将|可能|或|仍|持续|继续|将|进一步|明显|有效|有力|边际){0,4}"
_GRADE = r"(?:一定的?|较强的?|较大的?|坚实的?|明显的?|较明显的?|有力的?|重要的?|有效的?|较为明显的?|较为坚实的?)?"
_TIME_PHRASE = rf"(?:短中期|中短期|{_TIME}|节前|节后|年内|旺季|淡季)"
_PRICE = r"单边价格|绝对价格|期现货价格|现货价格|期货价格|市场价格|盘面价格|现货价|期价|盘面|价格|价"
_GENERIC = r"单边价格|绝对价格|期现货价格|现货价格|期货价格|市场价格|盘面价格|现货价|期价|盘面|价格"
_ALIASES = {"纸浆": "浆价", "生猪": "猪价", "鸡蛋": "蛋价", "白糖": "糖价", "原油": "油价",
            "天然橡胶": "胶价", "铁矿石": "铁矿价格", "红枣": "枣价", "苹果": "果价",
            "碳酸锂": "锂价"}
_REGION = r"国内|中国|国际|海外|全球|进口|北美|美国"
_BANNED = re.compile(
    r"期限结构|价差|基差|升贴水|贴水|升水|加工费|加工利润|盘面利润|跨期|跨品种|"
    r"期权|裂解|运价|现货及期货|现货和期货|逢低|逢高|观望|择机|偏多配置|单边方向|"
    r"易涨难跌|易跌难涨|压力位|支撑位|目标位|相对价值|回调空间|上方空间|下方空间|"
    r"反弹空间|上行空间|下行空间|反弹高度|违规|博弈|买多|卖空|策略偏|交易策略|"
    r"同时关注[^，。]{0,12}机会"
)
_COLLECTIVE = re.compile(r"豆系|豆类|黑色系|能化板块|油脂板块|贵金属|有色板块|煤焦钢|板块整体|全品种|系列产品")
_OUTLOOK = re.compile(
    r"(?:价格|价|盘面|期货|期价|市场|行情|报价)[^，,。；;]{0,8}"
    r"(?:上涨|下跌|回升|回落|反弹|下挫|上行|下行(?!压力)|偏强|偏弱|震荡|企稳|持稳|涨跌)|"
    r"预计[^，,。；;]{0,9}(?:价格|期货|盘面|偏强|偏弱|震荡)|"
    r"偏多|偏空|利多|利空|跟随|看涨|看跌|看多|看空|制约|反向|受到.{1,8}(?:打压|支撑)"
)
_NEG = re.compile(r"并非|并未|不再|未必|不能|没有|不具备|尚未形成|暂未形成|不构成|非因|或不|"
                  r"并不|尚无|未提供|尚待|不确定能否|难言|不宜|不应|不会|不可能|不见得|尚难|无望|几无|谈不上")
_QUOTED = re.compile(r"市场认为|投资者认为|市场预计|据悉|消息称|行情回顾|盘后简评")
_FRAME = re.compile(
    r"^(?:[◆●■•▪])?(?:【(?:市场逻辑|逻辑分析|行情展望|核心观点|后市展望)】|"
    r"(?:行情研判|市场逻辑|核心观点|展望|需求端|供应端|逻辑分析)[:：])"
)
_WATCH = re.compile(r"^(?:关注|留意|警惕|需关注|重点关注|后续关注|跟踪)[^，,。；;]{2,31}$")
_LOCALITY = re.compile(r"国内|中国|海外|国外|全球|国际|美国|北美|南美|进口|出口")
_DRIVER_NEGATIVE = re.compile(r"不及|尚未|不再|并未|未有|没能|未能|未见|未改|有限|不足|难以|难有|难获")
_GUARDED_SUFFIX = re.compile(rf"(?:{_QUAL})(?:较为|有力|有效|明显|继续|充分|直接|持续)*$")
_PAST = re.compile(r"(?:昨日|昨夜|盘中|收盘后|上一交易日|本周以来).{0,15}(?:承压|受压|支撑)")
_INPUT = re.compile(
    r"(?P<balance>供需|供强需弱|供弱需强|供不应求|供大于求|过剩)|"
    r"(?P<inventory>库存|去库|累库|社库|港库|厂库|仓单|补库)|"
    r"(?P<cost>成本|种植成本|成本线)|"
    r"(?P<supply>供应|供给|货源|产量|产能|开工|增产|减产|投产|复产|检修|到港|发运|出栏|丰产|丰收|短缺)|"
    r"(?P<demand>需求|消费|订单|备货|补货|采购|成交|日耗)"
)
_STATES = {
    "tight": r"短缺|供应偏紧|供给偏紧|供应紧张|供给紧张|供应收紧|供给收紧|紧缺|不足|偏紧|紧张",
    "loose": r"供大于求|过剩|宽松|充足|偏松",
    "weak": r"疲软|走弱|偏弱|疲弱|低迷|不足|清淡|转淡|平淡|乏力|不佳|转弱|低于预期",
    "strong": r"韧性|强劲|偏强|旺盛|高景气",
    "eased": r"改善|缓解|缓和",
    "low": r"低位|偏低|较低|历史低位",
    "high": r"高位|偏高|较高|高企",
    "lower": r"收缩|下降|下滑|减少|回落|去化|去库|降库|下调|减产",
    "higher": r"增量|增多|增加|增长|回升|提升|走高|累库|增产|丰产|丰收|扩大|高于预期",
    "double_weak": r"双弱|两弱", "double_strong": r"双强|两强",
}
_STATE = {key: re.compile(terms) for key, terms in _STATES.items()}
_EXCLUSIONS_BY_PRICE = re.compile(
    r"矿价|油轮|运费|原料价格|终端价格|加工|成本|利润|报价指数|装置|板块|行业|"
    r"电池价格|废料价格|纸品价格"
)


def _names(text):
    return set(detect_page_products({"text": text}))


@lru_cache(maxsize=512)
def _grammar(target):
    named = rf"(?:{_owner_pattern(target)})(?:{_PRICE})"
    alias = _ALIASES.get(target)
    if alias:
        named = rf"(?:{named}|{re.escape(alias)})"
    market = rf"(?P<priced>(?:(?:{_REGION}))?(?:{named}|{_GENERIC}))"
    time = rf"(?P<period>{_TIME_PHRASE})?"
    time_tail = rf"(?P<tail_period>{_TIME_PHRASE})?"
    force = rf"(?P<force>{_SUPPORT}|{_PRESSURE})"
    qualified = rf"(?P<qualifier>{_QUAL})?"
    strength = r"(?P<strength>有限|不足|难显现|不明显|偏弱|减弱|走弱|弱化|弱于此前)?"
    forms = (
        rf"{time}{qualified}{_MOD}(?:(?:是|成为|仍是)(?:影响)?)?{force}{market}{time_tail}"
        rf"(?:的)?(?:底部|下方|上方)?(?:的)?(?:核心因素|主要因素|重要因素|关键因素|首要因素|重要力量|核心逻辑)?",
        rf"{time}{qualified}{_MOD}(?:对于|对|给|为){market}{time_tail}(?:的)?(?:下方|下沿|底部|上方)?"
        rf"(?:的)?(?P<inner_qualifier>{_QUAL})?{_MOD}(?:(?:形成|提供|产生|带来|构成|造成|存在|具有|给予|起到|有)(?:了)?)?"
        rf"{_GRADE}{force}(?:的)?(?:作用|力道|力度|效果)?(?:仍|相对|较为|或|较|已经|明显|有所)?{strength}",
        rf"{time}{qualified}{_MOD}(?:使得|使|令|导致|致使|造成|拖累)?{market}{time_tail}{_MOD}"
        rf"(?:{_GRADE})(?P<stated>承压|面临下行压力|受到压制)(?:运行)?",
        rf"{time}{qualified}{_MOD}(?:(?:是|成为)?)"
        rf"{market}{time_tail}(?:的)?(?:下方|底部)?{_GRADE}(?P<legend>{_SUPPORT})(?:来源)?",
    )
    return tuple(re.compile(form, re.I) for form in forms), re.compile(named, re.I)


def _fingerprints(driver):
    found = set()
    all_types = set()
    for clause in re.split(r"[，,；;。！？!?、]|叠加|以及|加之|同时|且", driver):
        types = {m.lastgroup for m in _INPUT.finditer(clause)}
        all_types.update(types)
        if len(types) != 1:
            # A dual-weak balance is one explicit object; never assign a
            # shared modifier to two physical metrics.
            continue
        kind, = types
        for state, pattern in _STATE.items():
            if pattern.search(clause):
                found.add((kind, state))
    return all_types, found


def _lead(text):
    return re.sub(r"(?:导致|使得|因此|从而|进而|则|进一步|仍然|继续|仍|将|或|正是|成为|是)[，,]?$", "",
                  text.rstrip("，,；;。")).rstrip("，,；;。")


def _read(text, target):
    text = _FRAME.sub("", text).rstrip("。！？!?；;")
    if (not 6 <= len(text) <= 380 or not _CUE.search(text)
            or any(pattern.search(text) for pattern in (
                _BANNED, _QUOTED, _ATTRIBUTION, _CONDITION_CUE, _CONTRACT, _TRADE,
                _NEG, _PAST, relations._AMBIGUOUS_MARKET,
            ))):
        return None
    parts = re.split(r"[，,；;。！？!?]", text)
    if (len(parts) > 1 and _WATCH.fullmatch(parts[-1])
            and not (_CUE.search(parts[-1]) or _OUTLOOK.search(parts[-1]))):
        text = text[:-len(parts[-1]) - 1]
    patterns, named = _grammar(target)
    matches = []
    for pattern in patterns:
        # Requiring a full assessed suffix makes partial matches before an
        # independent outcome impossible.
        for index in range(max(1, len(text) - 90), len(text)):
            if not (m := pattern.fullmatch(text, index)):
                continue
            d = m.groupdict()
            driver = _lead(text[:index])
            if (
                len(driver) < 3 or len(driver) > 260 or not _INPUT.search(driver)
                or _CUE.search(driver) or _OUTLOOK.search(driver)
                or _GUARDED_SUFFIX.search(text[:index]) or re.search(r"(?:但|而|反之|否则)$", driver)
            ):
                continue
            priced = d["priced"]
            if (_COLLECTIVE.search(priced) or _EXCLUSIONS_BY_PRICE.search(priced)
                    or _names(priced) - {target}):
                continue
            core = re.sub(rf"^(?:{_REGION})", "", priced)
            explicit = bool(named.fullmatch(core))
            if not explicit and (not _names(driver) <= {target} or _COLLECTIVE.search(driver)):
                continue
            if not explicit and re.search(r"(?:矿|副产|终端|原料|下游品|废料)$", driver):
                continue
            if d.get("stated") and not (text[index-1] in "，,；;" or
                    re.search(r"使得|使|令|导致|致使|造成", m[0]) or
                    re.search(r"下|驱动|影响|背景|受制于", driver[-12:])):
                continue
            if d.get("legend") and not re.search(r"是|成为", m[0]):
                continue
            time = {x for x in (d["period"], d["tail_period"]) if x}
            leading = re.match(rf"(?P<time>{_TIME_PHRASE})(?:来看|而言)[，,]", driver)
            if leading:
                time.add(leading["time"])
            if len(time) > 1:
                continue
            verb = d.get("force") or d.get("legend") or d.get("stated")
            qualifiers = [d[key] for key in ("qualifier", "inner_qualifier", "strength") if d.get(key)]
            if len(qualifiers) > 1:
                continue
            qualification = qualifiers[0] if qualifiers else None
            mechanism = ("support" if re.fullmatch(_SUPPORT, verb) else "pressure")
            state = ("weakened" if qualification in {"减弱", "走弱", "弱化", "弱于此前"}
                     else "not_realized" if qualification == "未能"
                     else "limited" if qualification else "stated")
            matches.append((index, {
                "priced": priced, "explicit": explicit, "period": next(iter(time), None), "kind": mechanism,
                "strength": state, "qualification": qualification, "driver": driver, "literal": m[0],
                "region": (scope[0] if (scope := re.match(rf"^(?:{_REGION})", priced)) else None),
                "market": _market(priced), "bottom": bool(re.search("底部|下方|下沿", m[0])),
            }))
    if not matches:
        return None
    return min(matches, key=lambda item: item[0])[1]


def _market(priced):
    if "期货" in priced or "期价" in priced or "盘面" in priced:
        return "futures"
    if "期现货" in priced:
        return "cash_and_futures"
    if "现货" in priced:
        return "cash"
    return None


def _same_driver(source, summary, target):
    left, right = source["driver"], summary["driver"]
    if (_names(right) - {target} != _names(left) - {target}
            or set(_LOCALITY.findall(right)) - set(_LOCALITY.findall(left))
            or bool(_DRIVER_NEGATIVE.search(left)) != bool(_DRIVER_NEGATIVE.search(right))):
        return False
    source_types, source_states = _fingerprints(left)
    summary_types, summary_states = _fingerprints(right)
    if not source_types or source_types != summary_types:
        return False
    normalize = re.compile(r"^(?:短期(?:来看)?[，,]?|综合来看[，,]?|目前[，,]?|当前[，,]?|总体来看[，,]?|随着|由于|考虑到|在)")
    plain = [normalize.sub("", driver).strip("，,") for driver in (left, right)]
    if plain[0] == plain[1]:
        return True
    # A typed directional/level atom supports paraphrase only when each
    # participating driver has a stated, matching state.
    return bool(source_states and source_states == summary_states
                and {kind for kind, _ in source_states} == source_types)


def _aligned(source, summary, target):
    if not source or not summary:
        return False
    if any(source[key] != summary[key] for key in ("kind", "strength")):
        return False
    if summary["period"] and summary["period"] != source["period"]:
        return False
    if summary["market"] and summary["market"] != source["market"]:
        return False
    if summary["region"] and summary["region"] != source["region"]:
        return False
    if summary["bottom"] and not source["bottom"]:
        return False
    return _same_driver(source, summary, target)


def surface(row, products=None):
    evidence = row.get("evidence") or {}
    target = _target(row)
    if (not _eligible(row) or row.get("condition_text") or target not in PRODUCT_CATALOG
            or target in _GENERIC_OR_PARENT_TP or target == "铂钯"
            or PRODUCT_CATALOG[target]["sector"] in {"股指", "金融"}
            or evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes")):
        return "not_physical_market_channel_row", None
    quote, statement = (_text(row.get(key)) for key in ("quote", "statement"))
    if not (_CUE.search(quote) and _CUE.search(statement)) or relations.surface(row, products)[1]:
        return "outside_incremental_physical_price_channel", None
    reading, summary = _read(quote, target), _read(statement, target)
    if not _aligned(reading, summary, target):
        return "physical_causal_role_or_scope_unproved", None
    old = _text(row.get("horizon_text"))
    if old and old != reading["period"] and not re.fullmatch(_FORECAST, old):
        return "physical_causal_period_unproved", None
    return "surface_candidate", {"focus": reading, "summary": summary}


def analyze(row, page, physical, products=None):
    reason, selected = surface(row, products)
    if not selected:
        return reason, None
    target = _target(row)
    resolved = metrics.evidence_window(row, page, physical, target)
    if not resolved:
        return "physical_price_channel_context_unproved", None
    quote, source, archival, layout = resolved
    final = _read(_text(quote), target)
    initial = selected["focus"]
    if (not _aligned(final, selected["summary"], target)
            or not _aligned(final, initial, target)
            or any(final[k] != initial[k] for k in ("priced", "explicit", "region", "market", "bottom", "period"))):
        return "physical_price_channel_changes_in_context", None
    scope = None
    if not final["explicit"]:
        scope = metrics.owner_scope(row, page, physical, products, target, quote, source, layout)
        if not scope:
            return "physical_price_channel_owner_unproved", None
    if target == "原油" and final["priced"] == "油价" and (
        "原油" not in _text(page.get("text")) or _names(_text(page.get("text"))) & {"棕榈油", "豆油", "菜油", "燃料油"}
    ):
        return "physical_price_channel_oil_owner_unproved", None
    if target == "铸造铝合金" and "铸造" not in final["priced"] and final["explicit"]:
        return "physical_price_channel_grade_unproved", None
    implication = {"support": "bullish", "pressure": "bearish"}[final["kind"]] if final["strength"] == "stated" else "unknown"
    fields = {
        "quote": quote, "statement": row["statement"], "subject": final["priced"], "topic_slot": "other",
        "stance_type": "fundamental_driver", "price_direction": None, "price_implication": implication,
        "price_level": "unknown", "metric_direction": "unknown", "direction": "unknown", "condition_text": None,
        "horizon_text": final["period"], "horizon_bucket": _PERIODS.get(final["period"], "unspecified"),
        **retained_driver_fields(row, quote, assessment=final["literal"]),
    }
    proof = {"rule_version": VERSION, "admission": False, "fields": fields, "source_evidence": source,
             "archived_evidence": archival, "layout": layout, "product_scope": scope,
             "semantics": {**final, "needs_scope": not final["explicit"], "summary": selected["summary"]}}
    return "source_bound_candidate", proof
