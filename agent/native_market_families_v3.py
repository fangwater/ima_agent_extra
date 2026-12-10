"""Recover closed native product headlines and qualified causal price judgments."""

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
    _AMBIGUOUS_MARKET, _ATTRIBUTION, _CLAUSE, _CONDITION_CUE, _CONTRACT, _END, _FORECAST,
    _NEGATED, _OTHER_PRICE, _PAST, _PERIODS, _PREMISE, _TIME, _TIME_FRAME, _TRADE, _TURNS, _UNIT,
    _eligible, _headline_table_overlap, _period, _physical_window, _target, _window,
)
from .native_scope_binding import product_scope
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-market-families-v3"
_PRICE = r"绝对价格|现货价格|市场价格|现货价|期货价格|价格重心|期价|盘面价格|盘面|价格|价"
_GENERIC = r"现货价格|期货价格|市场价格|价格重心|期价|盘面价格|盘面|价格"
_PRICE_ALIAS = {"生猪": "猪价", "鸡蛋": "蛋价", "原油": "油价", "白糖": "糖价",
                "集运指数（欧线）": "欧线运价|欧洲航线运价"}
_UP = r"止跌(?:回升|反弹|上涨)|企稳(?:回升|反弹)|震荡(?:偏强|上行|回升|上涨)|偏强(?:运行|震荡)?|回升|反弹|走高|走强|上涨|上行|上移"
_DOWN = r"转弱|震荡(?:偏弱|下行|回落|下跌)|偏弱(?:运行|震荡)?|承压(?:走弱|下行|回落|下跌)|回调|下探|走弱|下跌|下行|回落|下移"
_RANGE = r"(?:高位|低位)?(?:窄幅|宽幅|区间)?震荡(?:磨底|盘整|偏弱|偏强)?|区间(?:运行|波动)|窄幅波动|低位磨底|高位盘整"
_FLAT = r"企稳|持平|持稳|稳定|平稳(?:运行)?"
_SIGNALS = {"up": _UP, "down": _DOWN, "range": _RANGE, "flat": _FLAT}
_SIDES = {"up": "bullish", "down": "bearish", "range": "range", "flat": "neutral"}
_FWD = re.compile(r"短期内|短期|中长期|中期|长期|后续|后期|后市|未来|下周|近端|远期")
_TEMPORAL = rf"(?:{_TIME}|明年|今年|年末|年底|节前|节后|短线|短时|中短期|阶段性|当前|当下|(?:[1-9]|1[0-2])月(?:上半月|下半月|上旬|中旬|下旬))"
_INLINE_GATE = re.compile(r"^(?P<condition>(?:若|如果|倘若|假如|一旦|只要)[^，,。；;]{3,70}?)(?:则|那么)(?P<answer>.+)$")
_COND = re.compile(r"^(?:若|如果|倘若|假如|一旦|只要|在)[^，,。；;]{3,85}$")
_FORCE = re.compile(r"(?P<modality>或将|预计|将|或|有望|可能|料将)?(?:进一步|继续|共同|一定程度上|直接)?"
                    r"(?P<link>支撑|推升|推动|抬升|提振|助推|带动|施压|打压|拖累|压制|使得|使|令|驱动|因此|所以)")
_NEAR = r"跟随(?:成本(?:端)?|原料(?:端)?|供需转松|外围市场|外盘)|受[^，,。；;]{2,24}(?:影响|提振|驱动|拖累)|因[^，,。；;]{2,22}而|在震荡中|震荡中"
_CHANGE = r"快速|迅速|短暂|重新|反复|可能|阶段性|再次|继续|持续|随之|仍然|依然|仍|进一步|小幅|缓慢|逐步|大幅|整体|延续|保持|维持|进入|开始|转为|转向|倾向于|表现为|呈现|回归|回到|重回|开启|以"
_ENDING = r"运行|震荡整理|整理|走势|阶段|态势|格局|趋势|阶段性|水平|为主|思路|看待|概率较大|的可能性较大"
_HEAD = re.compile(r"^[◆●■▪•\uf06c]*(?:(?:[（(][一二三四五六七八九十0-9]+[）)]|[一二三四五六七八九十0-9]+[.、])(?:[◆●■▪•])*)?"
                   r"(?:【(?:行情展望|市场展望|逻辑分析|核心观点|观点|短期判断)】|(?:行情展望|后市观点|市场展望|逻辑分析|核心观点|展望后市|展望|观点|看法|研判)[:：])?")
_COMP = re.compile(r"基差|升贴水|期限价差|月差|跨期|跨品种|价差|远月|近月|单边策略|主力0[1-9]|远端合约|近端合约")
_OTHER_OUTCOME = re.compile(rf"(?:{_PRICE}|[猪油铝锡锌铜镍糖蛋]价)[^，,。；;]{{0,15}}(?:{_UP}|{_DOWN}|{_RANGE}|承压|限制|支撑|涨跌)|"
                           r"^(?:但|而|后续|短期|中期|长期|远期|预计)?(?:{_FORECAST})[^，,。；;]{0,10}(?:涨|跌|震荡|反弹|走强|走弱)")
_INDEPENDENT = re.compile(r"市场预计|市场预期|市场看法|据传|传闻|可能性不大|预计值|报告指出|投机多头|短期因素制约除外")
_ALTERNATIVE = re.compile(r"相反|否则|反之|另一情景|另一个情况|两种情形|前提是")
_COMMODITY = re.compile(r"价格|期价|盘面|走势|[猪油铝锡锌铜镍糖蛋]价|[上涨走下回反]+空间")
_TERMINAL_PAST = re.compile(r"近期已|近日来|已经|刚刚|周初已经|本周以来|昨日|昨夜|盘中|上周|截至|收盘")
_EXPLICIT_CONTRACT_PREFIX = re.compile(r"(?:[（(]|^|[，,])(?:0[1-9]|1[0-2])月?合约")
_POLAR_TAIL = re.compile(r"利多|利空|偏多|偏空")
_TECH = re.compile(r"阻力位|支撑位|均线|缺口|跳空|MACD|止损|止盈|风险提示", re.I)
_HORIZON_MARK = re.compile(r"(?:[；;]|^)(?:【市场逻辑】|【后市观点】|市场逻辑[:：])?(?P<period>短期|中期|中长期|长期)(?:来看|而言|来看待)[，,]")
_DECISIVE = re.compile(r"上行|回落|下行|走弱|走强|上涨|下跌|反弹|回升|震荡|转弱|持平|持稳|企稳")


@lru_cache(maxsize=512)
def _patterns(target):
    owner = _owner_pattern(target)
    priced = rf"(?:{owner})(?:{_PRICE})"
    market = rf"(?:{priced}|{_PRICE_ALIAS[target]}|{_GENERIC})" if target in _PRICE_ALIAS else rf"(?:{priced}|{_GENERIC})"
    p = rf"(?P<period>{_TEMPORAL})"
    mod = rf"(?P<modal>{_FORECAST})"
    states = "|".join(f"(?P<{key}>{pattern})" for key, pattern in _SIGNALS.items())
    prefix = rf"(?:(?:{p}?{mod}?)|(?P<fore>{_FORECAST})(?P<front_period>{_TEMPORAL})?)"
    subject = rf"(?P<priced>{market})"
    suffix = rf"(?P<tail_period>{_TEMPORAL})?(?P<tail_modal>{_FORECAST})?"
    before = rf"(?:(?:{_NEAR}))?(?:(?:{_CHANGE})){{0,4}}"
    return (
        re.compile(rf"{prefix}{subject}{suffix}{before}(?:{states})(?:(?:{_ENDING})){{0,3}}", re.I),
        re.compile(
            rf"{prefix}(?P<limit>限制|抑制|压制|约束|制约|减缓|拖缓|遏制){subject}(?:的)?"
            r"(?:进一步|继续|大幅|明显|持续)?(?P<polarity>上涨|反弹|上行|走强|下跌|回落|下行|走弱)"
            r"(?:的)?(?:涨幅|跌幅|幅度|空间|节奏|速度|斜率|高度)?", re.I,
        ),
        re.compile(
            rf"^(?:[【（(])?(?P<owner>{owner})[】）)]?(?:(?:期货|盘面)(?:观点|展望)?|(?:行情|走势|市场)(?:观点|展望))?[:：]",
            re.I,
        ),
    )


def _unowned(priced):
    return bool(re.fullmatch(_GENERIC, priced))


def _read_clause(clause, target):
    price, limit, _ = _patterns(target)
    normalized = re.sub(r"^(?:因此|所以|综上所述|截至目前|总体来看|综合来看|从而|则|那么)[：:]?", "", _HEAD.sub("", clause))
    tracks = [(normalized, "", None)]
    for cause in _FORCE.finditer(normalized):
        prefix = normalized[:cause.start()]
        if not prefix or _PREMISE.search(prefix) or _COND.fullmatch(prefix):
            if not (_NEGATED.search(prefix) or _OTHER_PRICE.search(prefix) or _TERMINAL_PAST.search(prefix)):
                tracks.append((normalized[cause.end():], prefix, cause))
    successful = []
    for text, prefix, cause in tracks:
        m = price.fullmatch(text)
        kind = "price_judgment"
        if not m:
            m = limit.fullmatch(text)
            kind = "direction_limited"
        if not m:
            continue
        d = m.groupdict()
        modal = (cause["modality"] if cause else None) or d["modal"] or d["fore"] or d.get("tail_modal")
        times = [d["period"], d["front_period"], d.get("tail_period")]
        if len(set(filter(None, times))) > 1:
            continue
        if _AMBIGUOUS_MARKET.search(d["priced"]) or set(detect_page_products({"text": d["priced"]})) - {target}:
            continue
        move = direction = implication = None
        if kind == "price_judgment":
            direction = next(key for key in _SIGNALS if d[key])
            move = d[direction]
            if direction == "range" and move.endswith(("偏强", "偏弱")):
                direction = "up" if move.endswith("偏强") else "down"
            implication = _SIDES[direction]
        else:
            move = d["polarity"]
            implication = "bearish" if move in {"上涨", "反弹", "上行", "走强"} else "bullish"
        successful.append({
            "kind": kind, "literal": normalized, "match_text": m[0], "pulse": move, "priced": d["priced"],
            "direction": direction, "implication": implication, "period": _period(times), "modal": modal,
            "prefix": prefix, "cause_word": cause["link"] if cause else None, "needs_scope": _unowned(d["priced"]),
        })
    if len({(item["kind"], item["priced"], item["direction"], item["implication"]) for item in successful}) != 1:
        return None
    return successful[0]


def _reading(sentence, target, *, headline=False):
    if _TRADE.search(sentence) or _CONTRACT.search(sentence) or _COMP.search(sentence) or _INDEPENDENT.search(sentence):
        return None
    if _ATTRIBUTION.search(sentence) or _ALTERNATIVE.search(sentence) or _EXPLICIT_CONTRACT_PREFIX.search(sentence):
        return None
    clauses = []
    for clause in _CLAUSE.split(sentence):
        gated = _INLINE_GATE.fullmatch(clause)
        if gated:
            clauses.extend((gated["condition"], gated["answer"]))
        else:
            clauses.append(clause)
    hits = [(i, item) for i, clause in enumerate(clauses) if (item := _read_clause(clause, target))]
    if len(hits) != 1:
        return None
    (index, result), = hits
    prefix = result.pop("prefix")
    left, right = clauses[:index] + ([prefix] if prefix else []), clauses[index + 1:]
    qualifying = [c for c in left if _CONDITION_CUE.search(c)]
    condition = None
    if qualifying:
        if len(qualifying) != 1 or qualifying[0] != left[-1] or not _COND.fullmatch(qualifying[0]):
            return None
        condition = qualifying[0]
    if any(_TURNS.match(c) or _OTHER_OUTCOME.search(c) or _CONDITION_CUE.search(c)
           or _TECH.search(c) or _POLAR_TAIL.search(c) for c in right):
        return None
    if any(_OTHER_OUTCOME.search(c) for c in left if c != condition):
        return None
    if condition and _OTHER_OUTCOME.search(condition):
        return None
    times = [result["period"]]
    leading_frame = _TIME_FRAME.fullmatch(left[0]) if left else None
    if leading_frame:
        times.append(leading_frame["period"])
    if len(set(filter(None, times))) > 1:
        return None
    period = _period(times)
    if result["kind"] == "price_judgment":
        if any(_PAST.search(c) for c in left) and not result["modal"]:
            return None
        forecast = result["modal"] or condition or (period and _FWD.fullmatch(period))
        if not forecast and not headline:
            return None
        if result["cause_word"] in {"支撑", "提振", "施压", "推动", "打压", "拖累"} and (
            (result["cause_word"] in {"支撑", "提振"} and result["direction"] == "down")
            or (result["cause_word"] in {"施压", "打压", "拖累"} and result["direction"] == "up")
        ):
            return None
    elif not any(_PREMISE.search(c) for c in left) and not condition:
        return None
    return {**result, "condition": condition, "period": period, "lead": left, "sentence": sentence}


def _headline(whole, target):
    text = _HEAD.sub("", whole.rstrip(_END))
    label = _patterns(target)[2].match(text)
    if not label or len(text) > 150 or _UNIT.search(text):
        return None
    body = text[label.end():]
    item = _reading(body, target, headline=True)
    if not item or set(detect_page_products({"text": text})) - {target}:
        return None
    if item["needs_scope"]:
        item = {**item, "priced": label["owner"] + item["priced"], "needs_scope": False}
    return {**item, "headline_owner": label["owner"], "family": "printed_product_price_heading"}


def _paired_view(whole, target):
    text = whole.rstrip(_END)
    if len(text) > 360:
        return None
    portions = re.split(r"[；;。]|[，,](?=(?:而|但|不过|反之)(?:短期|中期|长期|后市|若|如果))", text)
    if len(portions) != 2:
        return None
    a, b = portions
    b = re.sub(r"^(?:而|但|不过|反之)[，,]?", "", b)
    readings = [_reading(a, target), _reading(b, target)]
    if not all(readings):
        return None
    first, second = readings
    if any(r["kind"] != "price_judgment" for r in readings):
        return None
    if first["priced"] != second["priced"] or first["needs_scope"] != second["needs_scope"]:
        return None
    opposite = {first["direction"], second["direction"]} == {"up", "down"}
    distinct_periods = first["period"] and second["period"] and first["period"] != second["period"]
    distinct_conditions = (first["condition"] and second["condition"]
                           and first["condition"] != second["condition"])
    if not opposite or not (distinct_periods or distinct_conditions):
        return None
    return {**first, "family": "opposed_price_horizons_or_conditions", "kind": "paired_price_judgment",
            "direction": None, "implication": "two_sided", "period": None, "condition": None,
            "focals": readings, "sentence": whole}


def _source_read(whole, target):
    if coupled := _paired_view(whole, target):
        return coupled
    if item := _headline(whole, target):
        return item
    units = _UNIT.split(whole.rstrip(_END))
    if len(units) > 10:
        return None
    matches = [(i, value) for i, unit in enumerate(units) if (value := _reading(unit, target))]
    if len(matches) != 1:
        return None
    (index, result), = matches
    before, after = units[:index], units[index + 1:]
    if any(
        _TRADE.search(text) or _CONTRACT.search(text) or _COMP.search(text) or _CONDITION_CUE.search(text)
        or _OTHER_OUTCOME.search(text) or _ALTERNATIVE.search(text) or _TURNS.match(text)
        for text in before + after
    ):
        return None
    if any(_ATTRIBUTION.search(text) for text in before + after if _OTHER_PRICE.search(text)):
        return None
    if any(_POLAR_TAIL.search(text) for text in after):
        return None
    if result["kind"] == "direction_limited":
        family = "explicit_price_movement_constraint"
    elif result["condition"]:
        family = "conditioned_price_judgment"
    elif result["cause_word"] or result["lead"]:
        family = "qualified_causal_price_judgment"
    else:
        family = "named_price_formulation"
    return {**result, "family": family}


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
    if not 6 <= len(quote) <= 530 or not _COMMODITY.search(quote) or not _DECISIVE.search(quote):
        return "no_market_family_surface", None
    extended = _window(quote, _text(evidence.get("matched_text")))
    for full in dict.fromkeys((extended, quote)):
        reading = _source_read(full, target) if full else None
        focuses = reading.get("focals", ()) if reading else ()
        if not reading or reading["literal"] not in quote or any(item["literal"] not in quote for item in focuses):
            continue
        original_condition = _text(row.get("condition_text"))
        if original_condition and original_condition not in {reading["condition"], *(f["condition"] for f in focuses)}:
            continue
        old = _text(row.get("horizon_text"))
        if old and not reading["period"] and not re.fullmatch(_FORECAST, old) and not any(
            focus["period"] == old for focus in focuses
        ):
            continue
        return "surface_candidate", reading
    return "market_family_scope_unproved", None


def _same_semantics(original, candidate):
    return original.get("focals") == candidate.get("focals") and all(
        original.get(field) == candidate.get(field) for field in (
        "literal", "kind", "priced", "pulse", "direction", "implication", "condition", "period",
    ))


def _heading_source(row, page, physical, original, norm):
    evidence = row["evidence"]
    lines = _paper_lines(physical)
    candidates = [(line, reading) for line in lines
                  if line["text"].count(norm) == 1 and (reading := _headline(line["text"], _target(row)))
                  and _same_semantics(original, reading)]
    if len(candidates) != 1:
        return None
    (line, reading), = candidates
    if line["bbox"][1] > .55 or _headline_table_overlap(line, page):
        return None
    a = line["bbox"]
    if not any(b[0] <= a[0] + .002 and b[1] <= a[1] + .002 and b[2] >= a[2] - .002 and b[3] >= a[3] - .002
               for b in evidence["bboxes"]):
        return None
    anchors = _visible(physical, [line])
    if not anchors:
        return None
    return line["text"], {**reading, "heading_lines": anchors}


def _exact_original_heading(row, page, full):
    """A unique painted title can re-use its independently reproduced exact archived binding."""
    old = row["evidence"]
    bound = bind_quote_to_page(row["quote"], page)
    if not bound or bound.get("source_kind") != "native_block" or bound.get("bound_quote"):
        return None
    if any(bound.get(key) != old.get(key) for key in ("source_kind", "page_number", "block_ids", "bboxes")):
        return None
    if _text(old["matched_text"]) != full or _text(bound.get("matched_text")) != full:
        return None
    return bound


def _closed_native_paragraph(row, page, physical, norm, original, archived):
    focused = set(archived["block_ids"])
    native = [b for b in page.get("blocks", ()) if b.get("bbox") and b.get("text") and not b.get("is_axis_tick")]
    possible = {}
    source = _text(physical.get_text())
    for flow in _native_column_flows(native):
        for i, block in enumerate(flow):
            if block["id"] not in focused or norm not in _text(block["text"]):
                continue
            text = _text(block["text"])
            if text.count(norm) != 1 or source.count(text) != 1:
                continue
            whole = _window(norm, text)
            if not whole or not whole.endswith(tuple(_END)):
                continue
            if text.startswith(whole) and i:
                prior = _text(flow[i - 1]["text"])
                gap = block["bbox"][1] - flow[i - 1]["bbox"][3]
                # An incomplete sentence at the end of the neighboring print
                # block cannot be silently discarded as a report heading.
                if 0 <= gap <= .03 and prior and prior[-1] not in "。！？!?" and len(prior) > 20:
                    continue
            candidate = _source_read(whole, _target(row))
            if candidate and _same_semantics(original, candidate):
                possible[whole] = candidate
    if len(possible) == 1:
        return next(iter(possible.items()))
    return None


def _period_partition(whole, norm, target, selected):
    if not whole or not whole.endswith(tuple(_END)) or len(whole) > 520:
        return None
    if (_TRADE.search(whole) or _COMP.search(whole) or _CONTRACT.search(whole)
            or _AMBIGUOUS_MARKET.search(whole) or _ATTRIBUTION.search(whole)):
        return None
    markers = list(_HORIZON_MARK.finditer(whole))
    if len(markers) not in {2, 3} or markers[0].start() != 0:
        return None
    periods = [m["period"] for m in markers]
    if len(set(periods)) != len(periods) or selected["period"] not in periods:
        return None
    indexed = [(m["period"], whole[m.start():markers[i+1].start() if i+1 < len(markers) else len(whole)].lstrip("；;"))
               for i, m in enumerate(markers)]
    focused = [literal for period, literal in indexed
               if period == selected["period"] and norm.rstrip("；;") in literal]
    if len(focused) != 1:
        return None
    reading = _source_read(focused[0], target)
    if not reading or not _same_semantics(selected, reading):
        return None
    return whole, {**reading, "family": "separately_marked_price_horizon",
                   "horizon_context": [{"period": period, "source": literal} for period, literal in indexed]}


def analyze(row, page, physical, products=None):
    reason, selected = surface(row, products)
    if not selected:
        return reason, None
    original = _proven_quote(row, page, physical)
    norm = _text(row["quote"]).rstrip(_END)
    if selected.get("headline_owner"):
        found = _heading_source(row, page, physical, selected, norm)
        if not found:
            return "physical_product_headline_unproved", None
        full, parsed = found
        original = original or _proof(row, page, row["evidence"]) or _exact_original_heading(row, page, full)
        if not original:
            return "original_headline_binding_unproved", None
    else:
        if not original or _table_contaminated(original, page):
            return "original_native_prose_unproved", None
        full = _physical_window(physical, norm)
        parsed = _source_read(full, _target(row)) if full else None
        if not parsed or not _same_semantics(selected, parsed):
            alternative = _closed_native_paragraph(row, page, physical, norm, selected, original)
            if not alternative and selected["kind"] == "direction_limited" and not selected["needs_scope"]:
                native_text = _text(physical.get_text())
                archived_text = _text(original["matched_text"])
                for context in dict.fromkeys((full, _window(norm, archived_text))):
                    if context and native_text.count(context) == 1:
                        alternative = _period_partition(context, norm, _target(row), selected)
                    if alternative:
                        break
            if not alternative:
                return "closed_native_price_scope_unproved", None
            full, parsed = alternative
    quote, bound = row["quote"], original
    if _text(quote) != full:
        exact = _literal_span(full, page)
        bound = _proof({**row, "quote": exact}, page) if exact else None
        if not bound or not set(bound["block_ids"]) & set(original["block_ids"]):
            return "native_market_family_expansion_unproved", None
        if not parsed.get("headline_owner"):
            bound = _proven_quote({**row, "quote": exact, "evidence": bound}, page, physical)
            if not bound or _table_contaminated(bound, page):
                return "expanded_price_family_geometry_unproved", None
        quote = exact
    target = _target(row)
    if target == "原油" and parsed["priced"] == "油价":
        context = _text(page.get("text"))
        if "原油" not in context or set(detect_page_products({"text": context})) & {"豆油", "菜油", "棕榈油", "燃料油"}:
            return "generic_oil_price_owner_unproved", None
    if target == "铸造铝合金" and "铝合金" in parsed["priced"] and "铸造" not in parsed["priced"]:
        return "alloy_grade_not_named", None
    product = None
    if parsed["needs_scope"]:
        lead = "，".join(parsed["lead"])
        if set(detect_page_products({"text": lead})) == {target} and _PREMISE.search(lead):
            product = product_scope({**row, "quote": quote, "evidence": bound}, page, physical, products)
        if not product:
            product = product_scope({**row, "quote": parsed["match_text"], "evidence": bound}, page, physical, products)
        if not product:
            return "market_product_scope_unproved", None
    direct = parsed["kind"] in {"price_judgment", "paired_price_judgment"}
    side = parsed["direction"]
    level = "high" if parsed["pulse"].startswith("高位") else "low" if parsed["pulse"].startswith("低位") else "unknown"
    if parsed["kind"] == "paired_price_judgment":
        level = "unknown"
    fields = {
        "stance_type": "price_outlook" if direct else "fundamental_driver",
        "topic_slot": "price" if direct else "other", "subject": parsed["priced"],
        "quote": quote, "statement": _text(quote), "direction": side or "unknown",
        "metric_direction": side or "unknown", "price_direction": side, "price_implication": parsed["implication"],
        "price_level": level, "condition_text": parsed["condition"], "horizon_text": parsed["period"],
        "horizon_bucket": _PERIODS.get(parsed["period"], "unspecified"),
        **retained_driver_fields(row, quote, assessment=parsed["literal"]),
    }
    return "source_bound_candidate", {"rule_version": VERSION, "admission": False, "fields": fields,
            "semantics": {**parsed, "whole_quote": full, "product_scope": product},
            "source_evidence": bound, "archived_evidence": original}
