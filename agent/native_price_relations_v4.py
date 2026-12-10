"""Prove native price bounds, changes in support, and cost-following relationships."""

from functools import lru_cache
import re

from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import _NATIVE, _proven_quote, _table_contaminated
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import _native_column_flows, bind_quote_to_page, detect_page_products
from .native_claim_bylines import _visible
from .native_market_prose_v2 import (
    _ALTERNATE_CALL, _AMBIGUOUS_MARKET, _ATTRIBUTION, _CLAUSE, _CONDITION_CUE, _CONTRACT, _END, _FORECAST,
    _PAST, _PERIODS, _PREMISE, _TIME, _TIME_FRAME, _TRADE, _UNIT, _eligible, _period, _physical_window,
    _target, _window,
)
from .native_source_scope_v3 import product_scope
from .native_watermarked_text import native_literal_lines
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-price-relations-v4"
_PRICE = r"绝对价格|绝对值|期现货价格|期现价格|现货价格|期货价格|单边价格|市场价格|盘面价格|现货价|期价|盘面|价格|行情|报价|价"
_GENERIC = r"绝对价格|绝对值|期现货价格|期现价格|现货价格|期货价格|单边价格|市场价格|盘面价格|现货价|期价|盘面|价格|行情"
_ALIAS = {"原油": "油价", "白糖": "糖价", "生猪": "猪价", "鸡蛋": "蛋价",
          "集运指数（欧线）": "欧线运价|欧洲航线运价|运价"}
_TIME_PHRASE = rf"(?:{_TIME}|中短期|中周期|中周期维度|短线|年内|当下|当前|节前|节后|近期内)"
_FWD = re.compile(r"短期内|短期|中长期|中期|长期|近端|远期|后续|后期|后市|未来|下周|年内|中短期")
_OPEN = re.compile(r"(?:如果|一旦|倘若|只要|即使|除非|若|待)[^，,。；;]{3,60}")
_CONDITION_GATE = re.compile(r"^(?P<condition>(?:如果|若|倘若|一旦|只要)[^，,。；;]{3,55}?)(?:则|那么)(?P<answer>.+)$")
_TIMING = r"逐步|进一步|继续|仍然|依然|仍|持续|明显|小幅|大幅|有所|阶段性|重新|整体|相对|预计|可能|有望"
_STRENGTH = r"强劲|坚实|较强|明显|一定|较大|较明显|相对明显|比较明显|一定程度|结构性的|强|一定的|较强的|一定程度的"
_CEIL = r"上涨|上行|上方|反弹|走强|提涨"
_FLOOR = r"下跌|下行|下方|回落|走弱|下挫"
_PRESSURE = r"阻力|压力|压制"
_SUPPORT = r"托底|支撑"
_CAPACITY = r"空间|弹性|动力|力度|幅度|预期|斜率|高度|节奏"
_HINDRANCE = r"限制|约束|压低|压制|制约|抑制|挤压|减缓|拖缓|拖累"
_MECHANISM = r"提供|构成|形成|带来|产生|存在|有|具有|具备|获得|得到|受到"
_BENCHMARK = (r"原油(?:价格)?|油价|成本(?:端|线|中枢)?|原料(?:价格|端|成本)?|一体化成本线|"
              r"焦煤(?:价格)?|焦炭(?:价格)?|乙二醇(?:价格)?|PTA(?:价格)?|PX(?:价格)?|"
              r"纯苯(?:价格)?|苯乙烯(?:价格)?|铝价|铜价|镍价|动力煤(?:价格)?")
_FLUCTUATION = r"价格波动|变动而(?:移动|变化)|变化而(?:移动|变化)|波动|运行|震荡(?:整理|偏强|偏弱)?|变化|变动|走强|走弱|反弹|回落|上涨|下跌"
_PAIR_CONNECTOR = re.compile(r"[。；;]|[，,](?=(?:但|而|不过|同时|另一方面|上方|下方|反弹|回落|需求|成本))")
_COUNTER = re.compile(r"反之|相反|否则|另一情形|上下两种|另一个条件")
_BANNED = re.compile(r"基差|月差|升贴水|跨期|跨品种|期现价差|远月|近月|执行价|目标位|均线|双卖|双买|止损|止盈|套利|套保")
_NEG = re.compile(r"不足以|并未|未能|无力|没有|不具备|未必|无法|不再|不会|不能|不一定|暂未|尚无|缺乏")
_COMPETING_OUTLOOK = re.compile(
    rf"(?:{_PRICE}|[猪油铜铝铅锌锡镍糖蛋]价)[^。；;，,]{{0,18}}(?:上涨|下跌|收涨|收跌|走弱|走强|"
    r"上行|下行|反弹|回落|区间震荡|偏强|偏弱|承压|下探)|"
    r"(?:短期|中期|后市|预计|有望|可能)[^。；;，,]{0,13}(?:震荡|价格反弹|下行|偏强运行|偏弱运行|偏强格局|偏弱格局)|"
    r"(?:估值|价格|盘面)[^。；;，,]{0,12}(?:向下空间|向上空间|支撑回归|压制回归)|"
    r"关注[^。；;，,]{0,32}元/(?:吨|千克|克)(?:附近的?)?(?:支撑|压力|阻力)位"
)
_PHYSICAL_LINK = re.compile(r"成本|原料|供应|供给|需求|消费|库存|产能|利润|投产|开工|减产|到港|进口|出口|关税|市场情绪|政策|下游订单")
_STRICT_PREAMBLE = re.compile(r"^(?:[◆●■•▪\uf06c]|[（(][一二三四五六七八九十0-9]{1,3}[）)])*"
                              r"(?:【(?:逻辑分析|行情展望|市场逻辑|核心观点|后市展望)】|"
                              r"(?:市场逻辑|逻辑分析|行情展望|后市展望|核心观点|市场观点|展望|结论|逻辑)[:：])?")
_PAINTED_FRAME = re.compile(r"^(?:[◆●■•▪])?(?:【(?:逻辑分析|市场逻辑|核心观点|行情展望)】|"
                            r"(?:逻辑分析|市场逻辑|核心观点|行情展望|后市展望|主要逻辑)[：:]?)$")
_CUE = re.compile(r"支撑|压制|上方|下方|上行动力|下行压力|反弹空间|回落空间|推升|跟随|跟涨|跟跌|随成本|随原料|中枢|重心|制约")


@lru_cache(maxsize=512)
def _grammar(target):
    own = _owner_pattern(target)
    named = rf"(?:{own})(?:{_PRICE})"
    if alias := _ALIAS.get(target):
        named = rf"(?:{named}|{alias})"
    m = rf"(?P<priced>{named}|{_GENERIC})"
    time = rf"(?P<period>{_TIME_PHRASE})?"
    second_time = rf"(?P<tail_period>{_TIME_PHRASE})?"
    mode = rf"(?P<modal>{_FORECAST})?"
    mod = rf"(?:(?:{_TIMING})){{0,3}}"
    strength = rf"(?:{_STRENGTH})?"
    forms = [
        ("follows_cost", None, rf"{time}{mode}{m}{second_time}{mod}"
         rf"(?P<follow>主要跟随|跟随|随|主要由|主要受)(?P<benchmark>{_BENCHMARK})(?:的)?"
         rf"(?:{mod})(?P<outcome>{_FLUCTUATION}|影响|主导|驱动)?(?:为主|看待)?"),
        ("market_center", None, rf"{time}{mode}{m}(?:运行|成交|波动|估值)?(?:的)?(?P<center>中枢|重心)"
         rf"{second_time}{mod}(?:{_FORECAST})?(?P<outcome>抬升|抬高|走高|走低|上移|下移|上行|下行|回落|回升)(?:为主|趋势|趋势不改)?"),
        ("support_stance", "bullish", rf"{time}{mode}{m}{second_time}(?:下方|底部)?(?:的)?(?:{_SUPPORT})"
         rf"{mod}(?P<strength>较强|增强|加强|显著|依然存在|存在|坚实|抬升|上移|偏强)"),
        ("pressure_stance", "bearish", rf"{time}{mode}{m}{second_time}(?:上方|下行|上行)?(?:的)?(?:{_PRESSURE})"
         rf"{mod}(?P<strength>较大|较强|增大|增强|加大|显著|偏大|存在|偏强)"),
        ("pressure_stance", "bearish", rf"{time}{mode}{m}{second_time}{mod}(?:{_MECHANISM})"
         rf"{strength}(?P<strength>下行压力|上行阻力|反弹阻力|上方阻力|上方压力)"),
        ("support_stance", "bullish", rf"{time}{mode}{m}{second_time}{mod}(?:{_MECHANISM})"
         rf"{strength}(?P<strength>下方支撑|底部支撑|成本支撑|上行动力|上行动能)"),
        ("weaker_support", "unknown", rf"{time}{mode}{m}{second_time}(?:下方|底部)?(?:的)?(?:{_SUPPORT})"
         rf"{mod}(?:{_FORECAST})?(?P<strength>弱化|减弱|趋弱|下移|走弱|力度变弱|力度减弱|有所削弱|力度有限)"),
        ("weaker_pressure", "unknown", rf"{time}{mode}{m}{second_time}(?:上方|下行|上行)?(?:的)?(?:{_PRESSURE})"
         rf"{mod}(?:{_FORECAST})?(?P<strength>下降|收窄|减弱|减轻|缓解|弱化|逐步消退|边际减弱)"),
        ("support_relation", "bullish", rf"{time}{mode}{mod}(?:对于|对|为|给){second_time}{m}(?:的)?(?:下方|底部)?"
         rf"{mod}(?:{_FORECAST})?(?:{_MECHANISM}){strength}(?P<strength>{_SUPPORT})(?:作用|影响)?"),
        ("pressure_relation", "bearish", rf"{time}{mode}{mod}(?:对于|对|为|给){second_time}{m}(?:的)?(?:上方)?"
         rf"{mod}(?:{_FORECAST})?(?:{_MECHANISM}){strength}(?P<strength>下行压力|上行阻力|上方压力|结构性压制|反弹阻力|压制)"),
        ("support_relation", "bullish", rf"{time}{mode}{mod}(?:支撑|托住){m}{second_time}"
         rf"(?:的)?(?P<strength>底部|下方)"),
        ("support_relation", "bullish", rf"{time}{mode}{m}{second_time}(?:的)?{mod}"
         rf"(?:受到|得到|获得)(?:{_BENCHMARK})(?:的)?(?P<strength>支撑|托底)"),
        ("upside_bound", "bearish", rf"{time}{mode}{m}{second_time}(?:的)?(?:{_CEIL})(?:{_CAPACITY})"
         rf"{mod}(?:{_FORECAST})?(?P<strength>受限|受压制|受到压制|受约束|有限|不大|难打开|不足|收窄|受制于(?:{_BENCHMARK}))"),
        ("downside_bound", "bullish", rf"{time}{mode}{m}{second_time}(?:的)?(?:{_FLOOR})(?:{_CAPACITY})"
         rf"{mod}(?:{_FORECAST})?(?P<strength>受限|受压制|受到限制|受约束|有限|不大|难打开|收窄)"),
        ("upside_bound", "bearish", rf"{time}{mode}{mod}(?:{_HINDRANCE}){m}{second_time}(?:的)?"
         rf"(?:{_CEIL})(?:{_CAPACITY})"),
        ("downside_bound", "bullish", rf"{time}{mode}{mod}(?:限制|约束|制约|抑制|减缓|拖缓){m}{second_time}(?:的)?"
         rf"(?:{_FLOOR})(?:{_CAPACITY})"),
    ]
    headline = re.compile(rf"^(?:[【\[])?(?P<product>{own})(?:绝对价格|市场|期货|行情|观点)?[】\]]?[:：]", re.I)
    return tuple((kind, polarity, re.compile(pattern, re.I)) for kind, polarity, pattern in forms), re.compile(named, re.I), headline


def _cut(clause, target):
    text = _STRICT_PREAMBLE.sub("", clause)
    text = re.sub(r"^(?:因此|所以|从而|进而|也|亦|但是|但|不过|而|则|那么|总体来看|综上|综合来看)", "", text)
    forms, named, heading = _grammar(target)
    label = heading.match(text)
    if label:
        text = text[label.end():]
    choices = []
    for kind, side, pattern in forms:
        for match in pattern.finditer(text):
            if match.end() != len(text):
                continue
            prefix = text[:match.start()]
            if prefix and (not _PHYSICAL_LINK.search(prefix) or _NEG.search(prefix) or _COMPETING_OUTLOOK.search(prefix)):
                continue
            d = match.groupdict()
            period = _period([d["period"], d["tail_period"]])
            if d["period"] and d["tail_period"] and not period:
                continue
            if d.get("follow") in {"主要由", "主要受"} and d.get("outcome") not in {"影响", "主导", "驱动"}:
                continue
            priced = d["priced"]
            if set(detect_page_products({"text": priced})) - {target} or _AMBIGUOUS_MARKET.search(priced):
                continue
            choices.append((match.start(), {
                "kind": kind, "implication": side or "unknown", "literal": match[0], "priced": priced,
                "period": period, "modal": d["modal"], "prefix": prefix,
                "owner": label["product"] if label else None,
                "needs_scope": not named.fullmatch(priced) and not label,
                "benchmark": d.get("benchmark"), "pulse": d.get("outcome") or d.get("strength"), "direction": None,
            }))
    if not choices:
        return None
    first = min(start for start, _ in choices)
    options = [reading for start, reading in choices if start == first]
    if len({(item["kind"], item["priced"], item["implication"]) for item in options}) != 1:
        return None
    return options[0]


def _distinct_market_history(clause, target):
    products = set(detect_page_products({"text": clause}))
    return bool(products and target not in products and _PAST.search(clause)
                and re.search(r"较|收涨|收跌|小幅|环比|同比|报收", clause))


def _single(whole, target):
    sections = _UNIT.split(whole.rstrip(_END))
    hits = []
    for section_index, sentence in enumerate(sections):
        clauses = []
        for clause in _CLAUSE.split(sentence):
            if gate := _CONDITION_GATE.fullmatch(clause):
                clauses.extend((gate["condition"], gate["answer"]))
            else:
                clauses.append(clause)
        for i, clause in enumerate(clauses):
            if result := _cut(clause, target):
                hits.append((section_index, i, clauses, result))
    if len(hits) != 1:
        return None
    (section_index, i, clauses, result), = hits
    prefix = result.pop("prefix")
    local = clauses[:i] + ([prefix] if prefix else [])
    boundaries = sections[:section_index]
    following = clauses[i + 1:] + sections[section_index + 1:]
    conditions = [part for part in local if _CONDITION_CUE.search(part)]
    if len(conditions) > 1 or conditions and not _OPEN.fullmatch(conditions[0]):
        return None
    if any(_CONDITION_CUE.search(part) for part in boundaries + following):
        return None
    if any(_COMPETING_OUTLOOK.search(part) and not _distinct_market_history(part, target)
           for part in boundaries + local if part not in conditions):
        return None
    if any((_COMPETING_OUTLOOK.search(part)
           or re.search(r"利多|利空|偏空|偏多|另行|上方空间|下方空间|向[上下](?:驱动|空间)|盘面底部", part)) for part in following):
        return None
    # A cap in futures and support in the domestic spot market are separate
    # pricing assertions even when they occur in one printed sentence.
    opposing = {
        "bearish": r"(?:价格|期价|盘面|现货|[糖铅铝铜镍]价).{0,10}(?:受|获|有|存).{0,7}(?:支撑|托底)",
        "bullish": r"(?:价格|期价|盘面|现货|[糖铅铝铜镍]价).{0,10}(?:受|有|存).{0,7}(?:压制|压力|阻力)",
    }.get(result["implication"])
    if opposing and any(re.search(opposing, part) for part in (*boundaries, *local, *following)):
        return None
    if result["needs_scope"] and any(
        (set(detect_page_products({"text": part})) - {target}) and _COMPETING_OUTLOOK.search(part)
        for part in local
    ):
        return None
    period = result["period"]
    if local and (frame := _TIME_FRAME.fullmatch(local[0])):
        if period and period != frame["period"]:
            return None
        period = frame["period"]
    relative = result["kind"] == "follows_cost"
    center = result["kind"] == "market_center"
    if result["needs_scope"] and not (local or boundaries or relative or center):
        return None
    forward = result["modal"] or conditions or period and _FWD.fullmatch(period)
    if center and not (forward or re.search(r"将|有望|可能", result["literal"])):
        return None
    if center:
        word = result["pulse"]
        if word in {"走强", "上涨", "反弹", "上移", "上行", "抬升", "抬高", "走高", "回升", "震荡偏强"}:
            result["direction"], result["implication"] = "up", "bullish"
        elif word in {"走弱", "下跌", "回落", "下移", "下行", "走低", "震荡偏弱"}:
            result["direction"], result["implication"] = "down", "bearish"
        elif word in {"震荡", "震荡整理"}:
            result["direction"], result["implication"] = "range", "range"
    return {**result, "period": period, "condition": conditions[0] if conditions else None,
            "lead": local + boundaries, "sentence": sections[section_index], "following": following}


def _paired_bounds(whole, target):
    if _CONDITION_CUE.search(whole) or len(whole) > 450:
        return None
    candidates = {}
    normalized = whole.rstrip(_END)
    for split in _PAIR_CONNECTOR.finditer(normalized):
        first, second = normalized[:split.start()], normalized[split.end():]
        left, right = _single(first, target), _single(second, target)
        if not left or not right or left["direction"] or right["direction"]:
            continue
        if {left["implication"], right["implication"]} != {"bullish", "bearish"}:
            continue
        if left["priced"] != right["priced"] or left["needs_scope"] != right["needs_scope"]:
            continue
        if left["period"] != right["period"]:
            continue
        if left["needs_scope"] and set(detect_page_products({"text": whole})) - {target}:
            continue
        key = left["literal"], right["literal"]
        candidates[key] = {**left, "kind": "paired_price_bounds", "implication": "two_sided",
                           "period": left["period"] or right["period"], "direction": None,
                           "components": [left, right], "sentence": normalized}
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def _scope(whole, target):
    if not whole or _TRADE.search(whole) or _CONTRACT.search(whole) or _BANNED.search(whole):
        return None
    if _COUNTER.search(whole) or _ATTRIBUTION.search(whole):
        return None
    if re.search(r"(?:市场|交易员|投资者)(?:预计|认为)|(?:数据|资料)来源[:：]", whole):
        return None
    return _paired_bounds(whole, target) or _single(whole, target)


def surface(row, products=None):
    if not _eligible(row):
        return "unsupported_row", None
    archive = row.get("evidence") or {}
    if archive.get("source_kind") not in _NATIVE or not archive.get("bboxes"):
        return "not_native", None
    target = _target(row)
    if target not in PRODUCT_CATALOG:
        return "unresolved_product", None
    quote = _text(row.get("quote")).rstrip(_END)
    if not 6 <= len(quote) <= 520 or not _CUE.search(quote):
        return "no_typed_price_relation", None
    extended = _window(quote, _text(archive.get("matched_text")))
    for context in dict.fromkeys((extended, quote)):
        item = _scope(context, target)
        if not item or item["literal"] not in quote or any(x["literal"] not in quote for x in item.get("components", ())):
            continue
        if row.get("condition_text") and _text(row["condition_text"]) != item["condition"]:
            continue
        old = _text(row.get("horizon_text"))
        if old and not item["period"] and not re.fullmatch(_FORECAST, old):
            continue
        return "surface_candidate", item
    return "unproved_price_relation", None


def _same_relation(first, second):
    return all(first.get(key) == second.get(key) for key in (
        "kind", "priced", "literal", "condition", "period", "benchmark", "pulse",
        "direction", "implication", "components",
    ))


def _fresh_original(row, page, physical):
    original = _proven_quote(row, page, physical)
    if original:
        return original
    old = row["evidence"]
    bound = bind_quote_to_page(row["quote"], page)
    fields = ("source_kind", "page_number", "block_ids", "bboxes", "matched_text")
    if not bound or bound.get("bound_quote") or any(bound.get(key) != old.get(key) for key in fields):
        return None
    normalized = _text(row["quote"])
    if _text(physical.get_text()).count(normalized) != 1:
        return None
    lines = native_literal_lines(physical, bound, row["quote"])
    return bound if lines and _visible(physical, lines) else None


def _frame_or_closed_paragraph(row, page, physical, original, selected, norm):
    target = _target(row)
    blocks = [b for b in page.get("blocks", ()) if b.get("bbox") and b.get("text") and not b.get("is_axis_tick")]
    ids = set(original["block_ids"])
    physical_text = _text(physical.get_text())
    candidates = {}
    for flow in _native_column_flows(blocks):
        for index, block in enumerate(flow):
            if block["id"] not in ids:
                continue
            body = _text(block["text"])
            if body.count(norm) != 1 or physical_text.count(body) != 1:
                continue
            full = _window(norm, body)
            if not full or not full.endswith(tuple(_END)):
                continue
            anchors = None
            if body.startswith(full) and index:
                preceding = flow[index - 1]
                maybe_header = _text(preceding["text"])
                gap = block["bbox"][1] - preceding["bbox"][3]
                if maybe_header and maybe_header[-1] not in _END and gap < .04:
                    if not _PAINTED_FRAME.fullmatch(maybe_header):
                        continue
                    matches = [line for line in _paper_lines(physical) if line["text"] == maybe_header]
                    anchors = _visible(physical, matches) if len(matches) == 1 else None
                    if not anchors:
                        continue
            if item := _scope(full, target):
                if _same_relation(item, selected):
                    candidates[full] = {**item, "frame_lines": anchors}
    return next(iter(candidates.items())) if len(candidates) == 1 else None


def analyze(row, page, physical, products=None):
    reason, selected = surface(row, products)
    if not selected:
        return reason, None
    original = _fresh_original(row, page, physical)
    if not original or _table_contaminated(original, page):
        return "original_native_relation_unproved", None
    norm = _text(row["quote"]).rstrip(_END)
    full = _physical_window(physical, norm)
    final = _scope(full, _target(row))
    if not final or not _same_relation(final, selected):
        alternative = _frame_or_closed_paragraph(row, page, physical, original, selected, norm)
        if not alternative:
            return "complete_relation_context_unproved", None
        full, final = alternative
    quote, evidence = row["quote"], original
    if _text(quote) != full:
        exact = _literal_span(full, page)
        rebound = _proof({**row, "quote": exact}, page) if exact else None
        if not rebound or not set(rebound["block_ids"]) & set(original["block_ids"]):
            return "expanded_relation_not_uniquely_bound", None
        evidence = _proven_quote({**row, "quote": exact, "evidence": rebound}, page, physical)
        if not evidence or _table_contaminated(evidence, page):
            return "expanded_relation_geometry_unproved", None
        quote = exact
    target = _target(row)
    if target == "原油" and final["priced"] == "油价":
        context = _text(page.get("text"))
        if "原油" not in context or set(detect_page_products({"text": context})) & {"豆油", "菜油", "棕榈油", "燃料油"}:
            return "generic_oil_relation_owner_unproved", None
    if target == "铸造铝合金" and "铝合金" in final["priced"] and "铸造" not in final["priced"]:
        return "alloy_grade_not_printed", None
    scoped = None
    if final["needs_scope"] or (target == "集运指数（欧线）" and final["priced"] == "运价"):
        lead = "，".join(final["lead"])
        if set(detect_page_products({"text": lead})) == {target} and _PREMISE.search(lead):
            scoped = product_scope({**row, "quote": quote, "evidence": evidence}, page, physical, products)
        if not scoped:
            scoped = product_scope({**row, "quote": final["literal"], "evidence": evidence}, page, physical, products)
        if not scoped:
            return "unproved_scoped_relation_market", None
    price_view = final["kind"] in {"follows_cost", "market_center"}
    direction = final["direction"]
    fields = {
        "stance_type": "price_outlook" if price_view else "fundamental_driver",
        "topic_slot": "price" if price_view else "other", "subject": final["priced"],
        "direction": direction or "unknown", "metric_direction": direction or "unknown",
        "price_direction": direction, "price_implication": final["implication"], "price_level": "unknown",
        "quote": quote, "statement": _text(quote), "condition_text": final["condition"],
        "horizon_text": final["period"], "horizon_bucket": _PERIODS.get(final["period"], "unspecified"),
        **retained_driver_fields(row, quote, assessment=final["literal"]),
    }
    return "source_bound_candidate", {"rule_version": VERSION, "admission": False, "fields": fields,
            "semantics": {**final, "whole_quote": full, "product_scope": scoped},
            "source_evidence": evidence, "archived_evidence": original}
