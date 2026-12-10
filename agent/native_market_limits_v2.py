"""Preserve explicit price-amplitude limits and held price probabilities."""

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
    _ALTERNATE_CALL, _AMBIGUOUS_MARKET, _ATTRIBUTION, _CLAUSE, _CONDITION, _CONDITION_CUE, _CONTRACT,
    _END, _FORECAST, _OTHER_PRICE, _PAST, _PERIODS, _PREMISE, _TIME, _TIME_FRAME, _TRADE, _TURNS, _UNIT,
    _eligible, _period, _physical_window, _target, _window,
)
from .native_scope_binding import product_scope

VERSION = "native-market-limits-v2"
_ALIAS = {"鸡蛋": "蛋价", "生猪": "猪价", "白糖": "糖价", "铜": "铜价", "锡": "锡价",
          "原油": "油价", "集运指数（欧线）": "欧线运价|欧洲航线运价"}
_NAMED_MKT = r"绝对价格|现货价格|期货价格|期价|盘面价格|市场价格|价格|价|期货|盘面"
_GENERIC_MKT = r"绝对价格|现货价格|期货价格|期价|盘面价格|市场价格|价格|盘面|现货|期货"
_UP = r"上涨|走强|上行|反弹|向上"
_DOWN = r"下跌|走弱|下行|回落|向下"
_MAG = r"继续|再度|进一步|大幅|趋势性|持续|显著|明显|大级别|单边|深度"
_CAP = r"不大|有限|受限|不足|受约束|受到抑制|受到限制|受到压制|不会太大"
_POTENTIAL = r"概率较大|概率更大|概率较高|可能性较大|可能性更大|可能性较高"
_NO_DRIVE = r"缺乏|暂时缺乏|较为缺乏|仍然缺乏|依然缺乏|不具备|暂无|没有|缺少"
_MISSING = r"动力|动能|驱动|力量"
_GUARDS = re.compile(
    r"基差|价差|升贴水|远月|近月|套利|单边策略|空头|多头|盘中|上周|昨日|此前|收盘|收报|"
    r"出现分歧|分别|不同品种|不同合约|同比|环比|成本价|仔猪价|矿价|原料价"
)
_CUE = re.compile(rf"(?:{_UP}|{_DOWN})(?:的)?(?:空间|幅度|高度|力度|{_POTENTIAL}|{_MISSING})|"
                  rf"(?:难有|难以|难再)(?:{_MAG})+(?:{_UP}|{_DOWN})")
_SPECIAL_TIME = r"(?:今年|明年)?(?:[1-9]|1[0-2])月(?:下旬|中旬|上旬|上半月|下半月)|年底|年末|节前|节后|近期内"
_FRAME = rf"(?:{_TIME}|{_SPECIAL_TIME})"
_OTHER_DIRECTION = re.compile(rf"(?:{_UP}|{_DOWN})[^，,。]{{0,5}}(?:概率|可能性|空间)|"
                              r"(?:仍将|有望|可能|预计)[^，,。]{0,12}(?:震荡|反弹|下跌|上行|下行)")


@lru_cache(maxsize=512)
def _grammar(target):
    named = rf"(?:{_owner_pattern(target)})(?:{_NAMED_MKT})"
    alias = _ALIAS.get(target)
    if alias:
        named = rf"(?:{named}|{alias})"
    owner = rf"(?P<priced>{named}|{_GENERIC_MKT})"
    time = rf"(?P<period>{_FRAME})?"
    tail_time = rf"(?P<after_period>{_FRAME})?"
    modal = rf"(?P<modal>{_FORECAST})?"
    modifier = r"(?:暂时|暂|仍然|仍|或|恐怕|可能|预计)?"
    prefix = rf"{time}{modal}{owner}{tail_time}{modifier}"
    patterns = []
    for outcome, term in (("up", _UP), ("down", _DOWN)):
        signal = rf"(?P<signal>{term})"
        patterns.extend((
            ("amplitude_limit", outcome, rf"{prefix}(?:(?:{_MAG})){{0,2}}{signal}(?:的)?(?:空间|幅度|高度|力度)(?P<degree>{_CAP})"),
            ("qualified_negation", outcome, rf"{prefix}(?P<degree>难以|难有|难再出现)(?:{_MAG}){{1,2}}{signal}"),
            ("driver_absence", outcome, rf"{prefix}(?P<degree>{_NO_DRIVE})(?:(?:{_MAG})){{0,2}}{signal}(?:的)?(?:{_MISSING})"),
            ("high_probability", outcome, rf"{prefix}(?:(?:{_MAG})){{0,2}}{signal}(?:的)?(?P<degree>{_POTENTIAL})"),
        ))
    return tuple((kind, outcome, re.compile(form, re.I)) for kind, outcome, form in patterns), re.compile(named, re.I)


def _scope(value, target):
    if _GUARDS.search(value) or _TRADE.search(value) or _CONTRACT.search(value) or _ATTRIBUTION.search(value):
        return None
    clauses = [c for unit in _UNIT.split(value.rstrip(_END)) for c in _CLAUSE.split(unit)]
    patterns, named = _grammar(target)
    readings = []
    for i, clause in enumerate(clauses):
        clean = re.sub(r"^(?:因此|因而|故|因此预计|总体来看|综上|则|那么)", "", clause)
        for kind, outcome, regex in patterns:
            if match := regex.fullmatch(clean):
                readings.append((i, kind, outcome, match))
                break
    if len(readings) != 1:
        return None
    (index, kind, outcome, match), = readings
    left, right = clauses[:index], clauses[index + 1:]
    if any(_TURNS.match(part) or _OTHER_DIRECTION.search(part) or _OTHER_PRICE.search(part)
           or _ALTERNATE_CALL.search(part) or _CONDITION_CUE.search(part) for part in right):
        return None
    conditions = [part for part in left if _CONDITION_CUE.search(part)]
    if len(conditions) > 1 or conditions and (not _CONDITION.fullmatch(conditions[0]) or not _PREMISE.search(conditions[0])):
        return None
    condition = conditions[0] if conditions else None
    if any(
        _OTHER_PRICE.search(part) or _OTHER_DIRECTION.search(part) or _PAST.search(part)
        or re.search(r"偏空|偏多|利空|利多", part)
        for part in left if part != condition
    ):
        return None
    d = match.groupdict()
    priced = d["priced"]
    if _AMBIGUOUS_MARKET.search(priced) or set(detect_page_products({"text": priced})) - {target}:
        return None
    named_market = bool(named.fullmatch(priced))
    owner = _owner_pattern(target)
    if re.search(rf"(?<![0-9])(?:0[1-9]|1[0-2])(?:合约|月合约)?(?:{owner})", value, re.I):
        return None
    if not named_market and re.search(r"外盘|海外|马来棕榈油|马棕|美豆|欧线以外", value):
        return None
    times = [d["period"], d["after_period"]]
    if left and (frame := _TIME_FRAME.fullmatch(left[0])):
        times.append(frame["period"])
    if len(set(filter(None, times))) > 1:
        return None
    return {"kind": kind, "outcome_if_realized": outcome, "literal": match[0], "priced": priced,
            "modifier": d["degree"], "period": _period(times), "condition": condition, "needs_scope": not named_market,
            "lead": left, "right": right}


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
    if not 6 <= len(quote) <= 500 or not _CUE.search(quote):
        return "no_fixed_limit_surface", None
    expanded = _window(quote, _text(evidence.get("matched_text")))
    for candidate in dict.fromkeys((expanded, quote)):
        result = _scope(candidate, target) if candidate else None
        if not result or result["literal"] not in quote:
            continue
        if row.get("condition_text") and _text(row["condition_text"]) != result["condition"]:
            continue
        if row.get("horizon_text") and not result["period"] and not re.fullmatch(_FORECAST, _text(row["horizon_text"])):
            continue
        return "surface_candidate", result
    return "unproved_fixed_limit_scope", None


def analyze(row, page, physical, products=None):
    reason, first = surface(row, products)
    if not first:
        return reason, None
    archived = _proven_quote(row, page, physical)
    if not archived or _table_contaminated(archived, page):
        return "limit_original_pdf_bound_unproved", None
    full = _physical_window(physical, _text(row["quote"]).rstrip(_END))
    final = _scope(full, _target(row)) if full else None
    if not final or any(first[field] != final[field] for field in ("literal", "kind", "priced", "outcome_if_realized")):
        return "entire_limit_prose_unproved", None
    for field in ("condition", "period"):
        if first[field] and first[field] != final[field]:
            return "limit_scope_changed", None
    quote, source = row["quote"], archived
    if _text(quote) != full:
        literal = _literal_span(full, page)
        rebound = _proof({**row, "quote": literal}, page) if literal else None
        if not rebound or not set(rebound["block_ids"]) & set(archived["block_ids"]):
            return "longer_limit_quote_unproved", None
        source = _proven_quote({**row, "quote": literal, "evidence": rebound}, page, physical)
        if not source or _table_contaminated(source, page):
            return "longer_limit_physical_scope_unproved", None
        quote = literal
    scope = None
    if final["needs_scope"]:
        target = _target(row)
        lead = "，".join(final["lead"])
        if set(detect_page_products({"text": lead})) == {target} and _PREMISE.search(lead):
            scope = product_scope({**row, "quote": quote, "evidence": source}, page, physical, products)
        if not scope:
            scope = product_scope({**row, "quote": final["literal"], "evidence": source}, page, physical, products)
        if not scope:
            return "limit_market_owner_unproved", None
    if _target(row) == "原油" and final["priced"] == "油价":
        context = _text(page.get("text"))
        if "原油" not in context or set(detect_page_products({"text": context})) & {"豆油", "菜油", "棕榈油", "燃料油"}:
            return "limit_oil_owner_unproved", None
    if _target(row) == "铸造铝合金" and "铝合金" in final["priced"] and "铸造" not in final["priced"]:
        return "limit_alloy_grade_unproved", None
    outcome = final["outcome_if_realized"]
    precise = final["kind"] == "high_probability"
    directional = outcome if precise else None
    side = ("bullish" if outcome == "up" else "bearish") if precise else (
        "unknown" if final["kind"] == "driver_absence" else "bearish" if outcome == "up" else "bullish"
    )
    is_price_view = precise or final["kind"] == "driver_absence"
    fields = {
        "stance_type": "price_outlook" if is_price_view else "fundamental_driver",
        "topic_slot": "price" if is_price_view else "other", "subject": final["priced"],
        "quote": quote, "statement": _text(quote), "direction": directional or "unknown",
        "metric_direction": directional or "unknown", "price_direction": directional,
        "price_implication": side, "price_level": "unknown", "condition_text": final["condition"],
        "horizon_text": final["period"], "horizon_bucket": _PERIODS.get(final["period"], "unspecified"),
        **retained_driver_fields(row, quote, assessment=final["literal"]),
    }
    return "source_bound_candidate", {"rule_version": VERSION, "fields": fields, "admission": False,
            "semantics": {**final, "whole_quote": full, "product_scope": scope},
            "source_evidence": source, "archived_evidence": archived}
