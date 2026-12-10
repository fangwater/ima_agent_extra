"""Project relative-price prose without treating basis or curve shape as outright direction."""

from functools import lru_cache
import re

from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import _NATIVE, _proven_quote, _table_contaminated
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import detect_page_products
from .native_market_prose_v2 import (
    _ALTERNATE_CALL, _AMBIGUOUS_MARKET, _ATTRIBUTION, _CLAUSE, _CONDITION, _CONDITION_CUE, _CONTRACT, _END, _FORECAST,
    _NEGATED, _OTHER_PRICE, _PAST, _PERIODS, _PREMISE, _TIME, _TIME_FRAME, _TRADE, _TURNS, _UNIT,
    _eligible, _headline_label, _headline_table_overlap, _period, _physical_window, _same_price_clause,
    _target, _window,
)
from .native_scope_binding import product_scope
from .native_claim_bylines import _visible
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-additional-market-v2"
_MEASURE = r"现货基差|主力基差|基差(?:和月差|、月差|与月差)?|月间价差|跨期价差|月差|期限结构|远近月价差|近远月价差|内外价差"
_CURVE = r"近(?:端|月)?强远(?:端|月)?弱|近(?:端|月)?弱远(?:端|月)?强"
_DETAIL = r"趋势|继续|持续|进一步|维持|延续|仍然|依然|仍|保持|逐步|小幅|大幅|边际|整体|有所|重回|呈现|呈|趋于|将|会|以|出现"
_LINK = r"受[^，,。；;]{2,21}影响|随[^，,。；;]{2,21}而|受到[^，,。；;]{2,21}影响"
_LEVELS = r"处于高位|处于低位|维持高位|维持低位|保持高位|保持低位|处于平水|维持平水|仍然偏高|仍然偏低"
_STATES = {
    "up": r"走强|偏强(?:运行)?|回升|上行|上涨|抬升|走高|上移|反弹|走强概率较大",
    "down": r"走弱|偏弱(?:运行)?|回落|下行|下跌|下移|走低|承压下行",
    "range": r"(?:高位|低位|区间|窄幅|宽幅)?震荡(?:整理|运行)?|区间波动",
    "flat": r"企稳|持稳|持平|保持平稳|维持稳定|持平运行",
    "magnitude_widens": r"走扩|扩大|扩张|走阔|拉大|扩宽",
    "magnitude_narrows": r"走缩|收窄|缩窄|缩小|趋窄|收敛|缩减",
    "level": _LEVELS,
}
_CUE = re.compile(rf"{_MEASURE}|{_CURVE}")
_HISTORICAL_RESPONSE = re.compile(r"较昨日|较前日|昨收|交易时段|回顾|(?:环比|同比)(?:上|下|收|走|增|减)")
_EXTERNAL = re.compile(r"听闻|市场消息|传闻|调研对象|交易员|发布的报告|分析师称|市场认为|市场预期|市场预计")
_CROSS = re.compile(r"跨品种|(?:COMEX|LME|CBOT|ICE|BMD)|[A-Za-z]{1,3}[-—][A-Za-z]{1,3}", re.I)
_OUTRIGHT = re.compile(r"期价|盘面|绝对价格|现货价格|期货价格|市场价格|价格(?:高估|低估|企稳|走强|走弱|上行|下行|震荡)|"
                       r"价格(?:下方|上方)|(?:反弹|下跌|上涨)空间|[铜铝铅锌镍锡油糖猪蛋镁钢]价")
_NO_LEFT = re.compile(r"^[（(]?[一二三四五六七八九十\d]{1,3}[）)、.．]")
_RELATED_TITLE = re.compile(r"^(?:【)?(?:期现结构|期货期限结构|月差结构|基差分析|期现分析)(?:】|[：:])")
_PRICE_LANGUAGE = re.compile(r"期价|期货价格|现货价格|盘面|价格|[铜锌铝铅镍锡钢油糖猪蛋麦]价")
_GENERIC_BOUNDS = re.compile(r"下方|底部|上方|上行空间|反弹空间|上涨空间|上行高度|反弹高度")
_POSITIVE_BOUND = re.compile(
    r"(?:下方|底部)(?:仍然|仍|预计|或|可能|也|则|继续|依然)?(?:得到|受到|受|有|存在|形成|具备)"
    r"[^，,。；;]{0,24}(?:支撑|托底)(?:作用|较强|偏强|仍在)?$|"
    r"(?:对|为)?(?:下方|底部)(?:价格|盘面)?(?:形成|提供|构筑|带来)(?:一定|较强|有力)?支撑$|"
    r"(?:支撑|托住|夯实)(?:期价|价格|盘面)?(?:的)?(?:下方|底部)$|"
    r"(?:期价|价格|盘面)?(?:下方|底部)(?:成本|库存)(?:仍|继续)?(?:有|构成|给予)?支撑(?:较强)?$|"
    r"(?:价格|期价|盘面)(?:下方)?支撑(?:较强|依然存在|明显|仍在)$"
)
_NEGATIVE_BOUND = re.compile(
    r"(?:上方|上行|上涨|反弹)(?:空间|高度|涨幅)?(?:仍然|仍|预计|或|可能|也|继续|依然)?"
    r"(?:受到|受|存在|有|面临)[^，,。；;]{0,24}(?:压制|压力|限制|约束)(?:较大|仍在)?$|"
    r"(?:限制|压制|抑制|约束|制约)(?:期价|价格|盘面)?(?:的)?(?:上方|上行|上涨|反弹)(?:空间|高度|幅度|涨幅)$|"
    r"(?:上方|上行|上涨|反弹)(?:空间|高度|幅度|涨幅)(?:预计|或|仍然|仍|较)?(?:受限|有限|受到限制)$|"
    r"(?:上方|上行|上涨|反弹)(?:压力|压制)(?:仍然|仍|依旧|继续)?(?:较强|显著|较大|存在)$"
)
_CONTRAST = re.compile(r"[，,；;。](?:但|而|不过|然而|另一边|另一方面|与此同时|同时)|[，,；;](?=(?:上方|下方|成本给予))")
_OPPOSING_VETO = re.compile(r"不足|有限的支撑|支撑有限|支撑减弱|支撑偏弱|支撑不足|压力缓解|有限压力|压制减弱|弱化|撤销|不再|已无|前景不明")
_DISTINCT_MARKET = re.compile(r"远月|近月|不同合约|近端|远端|内盘|外盘|海外期货|现货和期货")
_SPREAD_TRADE = re.compile(r"(?:跨期|跨品种)?套利[:：]|正套|反套|做扩|做缩|低吸|高抛")
_DIRECT_MARKET = re.compile(r"(?:期货|现货|单边价(?:格)?|盘面)[^，,。；;]{0,25}(?:上涨|下跌|上行|下行|走强|走弱|偏强|偏弱|企稳|反弹|震荡)")
_BARE_PRICE_HEAD = re.compile(r"^(?:短期)?(?:高位|低位|宽幅|窄幅|区间)?(?:震荡|偏强|偏弱|走强|走弱|下跌|上涨)(?:运行|为主)?$")
_OUTRIGHT_EFFECT = re.compile(r"(?:支撑|压制|拖累|提振)[^，,。；;]{0,12}(?:价格|期价|盘面)")
_LEVEL_OR_CURVE = {"level", "curve"}
_MAGNITUDE = {"magnitude_widens", "magnitude_narrows"}


@lru_cache(maxsize=512)
def _grammar(target):
    owner = rf"(?P<owner>{_owner_pattern(target)})"
    measures = rf"(?P<measure>{_MEASURE})"
    period = rf"(?P<period>{_TIME})?"
    mode = rf"(?P<modal>{_FORECAST})?"
    tail_time = rf"(?P<after_period>{_TIME})?"
    tail_mode = rf"(?P<after_modal>{_FORECAST})?"
    carry = rf"(?:(?:{_DETAIL})){{0,4}}"
    predicate = "|".join(f"(?P<{key}>{words})" for key, words in _STATES.items())
    return (
        re.compile(
            rf"(?:{period}{mode}|(?P<front_modal>{_FORECAST})(?P<front_period>{_TIME})?)"
            rf"(?:国内|华南|华东|华北|港口)?{owner}?(?:的)?{measures}{tail_time}{tail_mode}"
            rf"(?:(?:{_LINK}))?{carry}(?:{predicate})"
            r"(?:幅度较大|概率大增|的可能性较大|走势|格局|为主){0,2}", re.I,
        ),
        re.compile(
            rf"{period}{mode}{owner}?(?:盘面|期限结构|月差结构)?{tail_time}{tail_mode}{carry}"
            rf"(?P<curve>{_CURVE})(?:格局|结构|格局不变|仍将延续|不变|为主|格局延续)?", re.I,
        ),
    )


def _direct(clause, target):
    clean = _NO_LEFT.sub("", _RELATED_TITLE.sub("", clause))
    clean = re.sub(r"^(?:因此|综上|整体来看|整体上|综合来看|总体来看|但)[：:]?", "", clean)
    if _ATTRIBUTION.search(clean) or _NEGATED.search(clean) or _TRADE.search(clean) or _CONTRACT.search(clean):
        return None
    for grammar in _grammar(target):
        m = grammar.fullmatch(clean)
        if not m:
            continue
        d = m.groupdict()
        if d["owner"] and _AMBIGUOUS_MARKET.search(d["owner"]):
            continue
        times = [d.get("period"), d.get("after_period"), d.get("front_period")]
        if len(set(filter(None, times))) > 1:
            return None
        state = "curve" if d.get("curve") else next(kind for kind in _STATES if d[kind])
        if not d["owner"] and not d.get("measure") and "期限结构" not in clean and "盘面" not in clean:
            continue
        modal = "".join(filter(None, (d.get("front_modal"), d["modal"], d["after_modal"]))) or None
        return {"kind": state, "owner": d["owner"], "priced": d["owner"] or "",
                "measure": d.get("measure") or "期限结构", "period": _period(times), "modal": modal,
                "literal": clean, "predicate": d[state], "needs_scope": d["owner"] is None}
    return None


def _condition_and_period(leading, result):
    condition = None
    times = [result["period"]]
    for i, clause in enumerate(leading):
        if i <= 1 and (frame := _TIME_FRAME.fullmatch(clause)):
            times.append(frame["period"])
        if _CONDITION_CUE.search(clause):
            if condition or not _CONDITION.fullmatch(clause) or len(_CONDITION_CUE.findall(clause)) != 1:
                return None
            if _OUTRIGHT.search(clause) or not _PREMISE.search(clause):
                return None
            condition = clause
    if len(set(filter(None, times))) > 1:
        return None
    if not any(times) and leading and not condition:
        start = re.match(rf"(?:预计)?(?P<period>{_TIME})", leading[0])
        if start and result["modal"] and _PREMISE.search(leading[0]) and not any(_TURNS.match(c) for c in leading[1:]):
            times.append(start["period"])
    return condition, _period(times)


def _unrelated_context(text):
    return bool(
        _OUTRIGHT.search(text) or _OUTRIGHT_EFFECT.search(text) or _DIRECT_MARKET.search(text)
        or _BARE_PRICE_HEAD.match(text) or _ATTRIBUTION.search(text) or _EXTERNAL.search(text) or _TRADE.search(text)
        or _CONTRACT.search(text) or _CROSS.search(text) or _CUE.search(text) or _ALTERNATE_CALL.search(text)
    )


def _scope(quote, target):
    if _SPREAD_TRADE.search(quote):
        return None
    units = _UNIT.split(quote.rstrip(_END))
    candidates = []
    for no, unit in enumerate(units):
        clauses = _CLAUSE.split(unit)
        hits = [(i, value) for i, clause in enumerate(clauses) if (value := _direct(clause, target))]
        if len(hits) != 1:
            continue
        (index, result), = hits
        before, after = clauses[:index], clauses[index + 1:]
        outer = (units[:no] + units[no + 1:])
        if any(_unrelated_context(text) or _TURNS.match(text) for text in outer + after):
            continue
        if any(_unrelated_context(_headline_label(target).sub("", text)) for text in before):
            continue
        if any(_CONDITION_CUE.search(text) for text in outer + after):
            continue
        metadata = _condition_and_period(before, result)
        if metadata is None:
            continue
        condition, period = metadata
        if _PAST.search(unit) or _HISTORICAL_RESPONSE.search(unit):
            continue
        account = {**result, "condition": condition, "period": period, "sentence": unit,
                   "market_direction": "unknown" if result["kind"] in _LEVEL_OR_CURVE | _MAGNITUDE else result["kind"]}
        candidates.append(account)
    return candidates[0] if len(candidates) == 1 else None


def _boundary_part(text, target):
    text = text.strip(_END)
    clauses = _CLAUSE.split(text)
    positives, negatives = [], []
    for clause in clauses:
        price = _same_price_clause(clause, target)
        if price and price["kind"] == "direction":
            return None
        if price and price["kind"] in {"support", "floor", "pressure", "ceiling"}:
            side = positives if price["implication"] == "bullish" else negatives
            side.append({"literal": price["literal"], "priced": price["priced"],
                         "named": not price["needs_scope"], "period": price["period"]})
            continue
        for pattern, side in ((_POSITIVE_BOUND, positives), (_NEGATIVE_BOUND, negatives)):
            if match := pattern.search(clause):
                side.append({"literal": match[0], "priced": "",
                             "named": False, "period": None})
    if len(positives) + len(negatives) != 1:
        return None
    return ("up", positives[0]) if positives else ("down", negatives[0])


def _two_boundaries(quote, target):
    clean = quote.rstrip(_END)
    if (
        not 10 <= len(clean) <= 430 or not _PRICE_LANGUAGE.search(clean) or not _GENERIC_BOUNDS.search(clean)
        or _ATTRIBUTION.search(clean) or _EXTERNAL.search(clean) or _TRADE.search(clean) or _CONTRACT.search(clean)
        or _CROSS.search(clean) or _DISTINCT_MARKET.search(clean) or _OPPOSING_VETO.search(clean)
        or _CONDITION_CUE.search(clean)
    ):
        return None
    candidates = {}
    for m in _CONTRAST.finditer(clean):
        left, right = clean[:m.start()], clean[m.end():]
        # Two compact assertions must carry the opposite boundary. A separate
        # directional forecast is neither a ceiling nor a floor.
        if _UNIT.search(left) or _UNIT.search(right):
            continue
        a, b = _boundary_part(left, target), _boundary_part(right, target)
        if not a or not b or a[0] == b[0]:
            continue
        if any(_ALTERNATE_CALL.search(clause) for text in (left, right) for clause in _CLAUSE.split(text)):
            continue
        scope = [item for _, item in (a, b)]
        names = {item["priced"] for item in scope if item["named"]}
        products = set(detect_page_products({"text": clean}))
        if len(names) > 1 or products - {target}:
            continue
        if len({p for item in scope if (p := item["period"])}) > 1:
            continue
        period = next((item["period"] for item in scope if item["period"]), None)
        first = _CLAUSE.split(left)[0]
        short = re.match(rf"^(?:从)?(?P<period>{_TIME})(?:来看|而言)?", first)
        if short and (period is None or period == short["period"]):
            period = short["period"]
        if "现货价格" in clean and ("盘面" in clean or "期货价格" in clean or "期价" in clean):
            continue
        if not any(_PREMISE.search(text) for text in (left, right)) and not all(item["named"] for item in scope):
            continue
        key = tuple(item["literal"] for item in scope)
        candidates[key] = {"kind": "paired_boundaries", "literal": scope[0]["literal"], "priced": next(iter(names), ""),
                           "measure": "价格约束", "market_direction": "unknown", "condition": None, "period": period,
                           "sentence": clean, "owner": None, "needs_scope": not names, "focals": scope}
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def _parse(quote, target):
    return _scope(quote, target) or _two_boundaries(quote, target)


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
    if (not 6 <= len(quote) <= 510 or _CROSS.search(quote)
            or not (_CUE.search(quote) or (_PRICE_LANGUAGE.search(quote) and _GENERIC_BOUNDS.search(quote)))):
        return "no_typed_relative_market", None
    candidates = [quote]
    if full := _window(quote, _text(evidence.get("matched_text"))):
        candidates.insert(0, full)
    for candidate in dict.fromkeys(candidates):
        parsed = _parse(candidate, target)
        if not parsed or parsed["literal"] not in quote or any(
            focal["literal"] not in quote for focal in parsed.get("focals", ())
        ):
            continue
        condition = _text(row.get("condition_text"))
        if condition and condition != parsed["condition"]:
            continue
        period = _text(row.get("horizon_text"))
        if period and not parsed["period"] and not re.fullmatch(_FORECAST, period):
            continue
        return "surface_candidate", parsed
    return "relative_scope_unproved", None


def _typed_headline(row, page, physical, selected):
    target = _target(row)
    quoted = _text(row["quote"]).rstrip(_END)
    evidence = row["evidence"]
    matches = []
    for line in _paper_lines(physical):
        text = line["text"]
        if len(text) > 120 or line["bbox"][1] >= .36 or text.count(quoted) != 1:
            continue
        marker = _headline_label(target).match(text)
        if not marker or set(detect_page_products({"text": text})) - {target}:
            continue
        parsed = _scope(text[marker.end():], target)
        if parsed and parsed["kind"] == selected["kind"] and parsed["literal"] == selected["literal"]:
            matches.append((line, marker["name"], parsed))
    if len(matches) != 1:
        return None
    (line, owner, parsed), = matches
    if _headline_table_overlap(line, page):
        return None
    a = line["bbox"]
    if not any(b[0] <= a[0] + .002 and b[1] <= a[1] + .002 and b[2] >= a[2] - .002 and b[3] >= a[3] - .002
               for b in evidence["bboxes"]):
        return None
    anchors = _visible(physical, [line])
    literal = _literal_span(line["text"], page) if anchors else None
    bound = _proof({**row, "quote": literal}, page) if literal else None
    original = _proof(row, page, evidence)
    if not bound or not original or not set(bound["block_ids"]) & set(original["block_ids"]):
        return None
    return literal, bound, original, {**parsed, "owner": owner, "priced": owner, "needs_scope": False,
                                      "headline_anchors": anchors, "whole_quote": line["text"]}


def analyze(row, page, physical, products=None):
    reason, selected = surface(row, products)
    if not selected:
        return reason, None
    archived = _proven_quote(row, page, physical)
    full = _physical_window(physical, _text(row["quote"]).rstrip(_END))
    headed = None
    if not full or not archived:
        if hasattr(physical, "rect") and selected["kind"] != "paired_boundaries":
            headed = _typed_headline(row, page, physical, selected)
    if headed:
        _, _, archived, parsed = headed
        full = parsed["whole_quote"]
    else:
        if not archived or _table_contaminated(archived, page):
            return "unproved_original_relative_prose", None
        if not full:
            return "complete_relative_prose_unproved", None
        parsed = _parse(full, _target(row))
        if (not parsed or any(selected[key] != parsed[key] for key in ("literal", "measure", "kind", "market_direction"))
                or selected.get("focals") != parsed.get("focals")):
            return "relative_prose_changes_printed_scope", None
    for key in ("condition", "period"):
        if selected[key] and selected[key] != parsed[key]:
            return "relative_prose_changes_scope_metadata", None
    quote, evidence = (headed[0], headed[1]) if headed else (row["quote"], archived)
    if not headed and _text(quote) != full:
        literal = _literal_span(full, page)
        bound = _proof({**row, "quote": literal}, page) if literal else None
        if not bound or not set(bound["block_ids"]) & set(archived["block_ids"]):
            return "expanded_relative_binding_unproved", None
        evidence = _proven_quote({**row, "quote": literal, "evidence": bound}, page, physical)
        if not evidence or _table_contaminated(evidence, page):
            return "expanded_relative_print_unproved", None
        quote = literal
    product = None
    if parsed["needs_scope"]:
        owner = _target(row)
        lead = parsed["sentence"].partition(parsed["literal"])[0]
        if (set(detect_page_products({"text": lead})) == {owner} and _PREMISE.search(lead)) or (
            parsed["kind"] == "paired_boundaries" and set(detect_page_products({"text": full})) == {owner}
        ):
            product = product_scope({**row, "quote": quote, "evidence": evidence}, page, physical, products)
        if not product:
            product = product_scope({**row, "quote": parsed["literal"], "evidence": evidence}, page, physical, products)
        if not product:
            return "relative_product_owner_unproved", None
    paired = parsed["kind"] == "paired_boundaries"
    subject = (parsed["owner"] or "") + parsed["measure"]
    if paired and parsed["priced"]:
        subject = parsed["priced"]
    fields = {
        "stance_type": "fundamental_driver", "topic_slot": "other" if paired else "basis_spread",
        "subject": subject,
        "quote": quote, "statement": _text(quote), "price_direction": None,
        "price_implication": "two_sided" if paired else "unknown",
        "price_level": "unknown", "direction": parsed["market_direction"], "metric_direction": parsed["market_direction"],
        "horizon_text": parsed["period"], "horizon_bucket": _PERIODS.get(parsed["period"], "unspecified"),
        "condition_text": parsed["condition"],
        **retained_driver_fields(row, quote, assessment=parsed["literal"]),
    }
    return "source_bound_candidate", {"admission": False, "rule_version": VERSION, "fields": fields,
                                      "semantics": {**parsed, "whole_quote": full, "product_scope": product},
                                      "source_evidence": evidence, "archived_evidence": archived}
