"""Replay explicit factor ratings and causal market effects from native PDFs."""

from functools import lru_cache
import re

from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import _NATIVE, _proven_quote, _table_contaminated
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import detect_page_products
from .native_claim_bylines import _visible
from .native_market_prose_v2 import (
    _ALTERNATE_CALL, _AMBIGUOUS_MARKET, _ATTRIBUTION, _CLAUSE, _CONDITION, _CONDITION_CUE, _CONTRACT, _END,
    _FORECAST, _NEGATED, _OTHER_PRICE, _PAST, _PERIODS, _PREMISE, _TIME, _TIME_FRAME, _TRADE, _TURNS, _UNIT,
    _eligible, _headline_label, _period, _physical_window, _target, _window,
)
from .native_scope_binding import product_scope
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-driver-verdict-v2"
_FACTOR = r"基本面|供需(?:格局)?|供应(?:面|端)?|供给(?:面|端)?|需求(?:面|端)?|消费(?:面|端)?|库存(?:面|端)?|成本(?:面|端)?|政策(?:面|端)?|宏观(?:面|端)?"
_TOPICS = {
    "supply": re.compile(r"^供给|^供应"), "demand": re.compile(r"^需求|^消费"),
    "inventory": re.compile(r"^库存"), "cost_profit": re.compile(r"^成本"),
    "policy": re.compile(r"^政策"),
}
_GRADE = r"中性略偏多|中性略偏空|中性或偏多|中性或偏空|明显偏多|明显偏空|偏利多|偏利空|偏多|偏空|偏中性|利多|利空|中性"
_GRADES = {
    "利多": "bullish", "偏利多": "bullish", "偏多": "bullish", "明显偏多": "bullish",
    "中性略偏多": "bullish", "利空": "bearish", "偏利空": "bearish", "偏空": "bearish",
    "明显偏空": "bearish", "中性略偏空": "bearish", "中性": "neutral", "偏中性": "neutral",
    "中性或偏多": "unknown", "中性或偏空": "unknown",
}
_PRICE = r"绝对价格|现货价格|期货价格|市场价格|盘面价格|期价|盘面|价格|价|行情|走势|单边"
_SECTION = re.compile(r"^[◆■●•▪\uf06c]*(?:逻辑|市场逻辑|核心观点|供需逻辑|综合来看|整体来看|评|后市观点)[:：]")
_ENUM = re.compile(
    rf"(?:[◆■●•▪\uf06c])?(?P<number>[1-9]|1[0-5])[.．、](?P<label>{_FACTOR}|基差|盘面|主力持仓|持仓|结论|策略|技术面|风险提示)[:：]"
)
_GRADE_STOP = re.compile(rf"(?:[，,；;。]|评级[:：]|评估[:：]|总体|整体|因此|综合(?:判断)?[:：]?)"
                         rf"(?P<rating>{_GRADE})(?:。)?$")
_NO_GRADE = re.compile(r"利多缺乏|利多有限|利多不足|利空有限|利空不足|利多出尽|利空出尽|利好兑现|"
                       r"不改[^，,。]{0,8}(?:利多|利空|偏多|偏空)|无明显(?:利空|利多)|不构成|不再(?:利多|利空)")
_COMPETING = re.compile(r"基差|月差|期限价差|跨品种|近月|远月|升贴水|价差|套利|正套|反套|单边与")
_QUOTE_VETO = re.compile(r"研究人士|受访者|交易员|报道|媒体称|交易所称|援引|情景假设|假设情景|历史回顾|投资策略[:：]")
_CANDIDATE_CUE = re.compile(rf"{_GRADE}|上行动能|上行动力|下行动能|下行压力|上行阻力|下行阻力|压制力量|拉涨动力")
_AFFIX = r"明显|整体|总体|边际|继续|持续|阶段性|明显地|一定程度上|依然|仍然|仍|继续|较强|较弱"
_MECHANISM = r"形成|构成|带来|增加|加大|提供|产生|施加|强化|给予|打开|增强"


def _topic(factor):
    return next((name for name, regex in _TOPICS.items() if regex.search(factor)), "other")


@lru_cache(maxsize=512)
def _grammar(target):
    owner = rf"(?:{_owner_pattern(target)})"
    product = rf"(?P<priced>(?:国内|海外|内盘)?{owner}(?:{_PRICE})?)"
    explicit = rf"(?P<priced>(?:国内|海外|内盘)?{owner}(?:{_PRICE}))"
    period = rf"(?P<period>{_TIME})?"
    after = rf"(?P<after_period>{_TIME})?"
    mode = rf"(?P<modal>{_FORECAST})?"
    modifiers = rf"(?:(?:{_AFFIX})){{0,3}}"
    strength = r"(?:一定的|一定|明显的|进一步的|持续的|较强的|显著的|强|较强|潜在的)?"
    grade = rf"(?P<rating>{_GRADE})"
    grade_patterns = (
        rf"{period}{mode}{modifiers}(?:对|对于|给|为){product}{after}{mode.replace('modal','modality')}{modifiers}"
        rf"(?:{_MECHANISM}|有|存在|呈现)?{strength}{grade}(?:影响|作用|因素)?",
        rf"{period}{mode}{modifiers}(?:边际|阶段性)?(?:利空|利多|利好){product}",
    )
    driver = re.compile(
        rf"(?:(?P<lead_period>{_TIME}))?(?:(?P<owner>{owner}))?(?:自身|整体|总体|综合)?"
        rf"(?P<factor>{_FACTOR})(?:端|面)?(?:对价格|对盘面|对行情)?(?:的)?(?:逻辑|驱动|影响)"
        rf"(?:(?P<period>{_TIME}))?{mode}{modifiers}{grade}(?:影响|作用)?", re.I,
    )
    impetus = {
        "bullish": r"上行动能|上行动力|上行驱动|拉涨动力|上涨动力|反弹动力|下行阻力",
        "bearish": r"下行压力|下行动能|下行驱动|上行阻力|上涨阻力|反弹阻力|压制力量",
    }
    drivers = []
    for side, terms in impetus.items():
        drivers.extend((
            (side, rf"{period}{mode}{modifiers}(?:对|对于|给|为){explicit}{after}{modifiers}(?:{_MECHANISM}){strength}(?P<mechanism>{terms})"),
            (side, rf"{period}{mode}{modifiers}(?:{_MECHANISM})[了]?(?:{strength}){explicit}{after}(?:的)?(?P<mechanism>{terms})"),
        ))
    return driver, tuple(re.compile(pattern, re.I) for pattern in grade_patterns), tuple(
        (side, re.compile(pattern, re.I)) for side, pattern in drivers
    )


def _result(kind, literal, priced, factor, grade, side, period, modal, prefix):
    return {"kind": kind, "literal": literal, "priced": priced, "factor": factor, "grade": grade,
            "implication": side, "period": period, "modal": modal, "prefix": prefix}


def _focal(clause, target):
    stripped = _SECTION.sub("", clause)
    driver, gradings, effects = _grammar(target)
    if _QUOTE_VETO.search(stripped) or _ATTRIBUTION.search(stripped) or _NO_GRADE.search(stripped):
        return None
    results = []
    for match in driver.finditer(stripped):
        if match.end() != len(stripped):
            continue
        d = match.groupdict()
        prefix = stripped[:match.start()]
        if prefix and (not _PREMISE.search(prefix) or _NEGATED.search(prefix)):
            continue
        times = [d["period"], d["lead_period"]]
        if len(set(filter(None, times))) > 1:
            continue
        results.append((match.start(), _result(
            "factor_impact", match[0], d["owner"] or "", d["factor"], d["rating"], _GRADES[d["rating"]],
            _period(times), d["modal"], prefix,
        )))
    for grade in gradings:
        for match in grade.finditer(stripped):
            if match.end() != len(stripped):
                continue
            d = match.groupdict()
            prefix = stripped[:match.start()]
            if prefix and (not _PREMISE.search(prefix) or _NEGATED.search(prefix) or _OTHER_PRICE.search(prefix)):
                continue
            literal = d.get("rating")
            if not literal:
                literal = next((word for word in ("利多", "利空", "利好") if word in match[0]), "")
            if literal and literal in (*_GRADES, "利好") and len(set(filter(None, (d["period"], d.get("after_period"))))) <= 1:
                results.append((match.start(), _result(
                    "market_effect", match[0], d["priced"], "", literal, _GRADES.get(literal, "bullish"),
                    _period((d["period"], d.get("after_period"))), d["modal"] or d.get("modality"), prefix,
                )))
    for side, pattern in effects:
        for match in pattern.finditer(stripped):
            if match.end() != len(stripped):
                continue
            d = match.groupdict()
            prefix = stripped[:match.start()]
            if prefix and (not _PREMISE.search(prefix) or _NEGATED.search(prefix) or _OTHER_PRICE.search(prefix)):
                continue
            if len(set(filter(None, (d["period"], d["after_period"])))) > 1:
                continue
            results.append((match.start(), _result(
                "causal_impetus", match[0], d["priced"], "", d["mechanism"], side,
                _period((d["period"], d["after_period"])), d["modal"], prefix,
            )))
    if not results:
        return None
    return min(results, key=lambda candidate: candidate[0])[1]


def _owned_prose(text, target):
    if _TRADE.search(text) or _CONTRACT.search(text) or _COMPETING.search(text) or _QUOTE_VETO.search(text):
        return None
    units = _UNIT.split(text.rstrip(_END))
    candidates = []
    for i, body in enumerate(units):
        clauses = _CLAUSE.split(body)
        hits = [(j, price) for j, clause in enumerate(clauses) if (price := _focal(clause, target))]
        if len(hits) != 1:
            continue
        (j, price), = hits
        prefix = price.pop("prefix")
        left, right = clauses[:j] + ([prefix] if prefix else []), clauses[j + 1:]
        prior, trailing = units[:i], units[i + 1:]
        if _AMBIGUOUS_MARKET.search(price["priced"]) or set(detect_page_products({"text": price["priced"]})) - {target}:
            continue
        if any(_TURNS.match(value) or _CANDIDATE_CUE.search(value) or _CONDITION_CUE.search(value)
               or _ALTERNATE_CALL.search(value) for value in right + trailing):
            continue
        issued = [part for part in (left + prior) if _CONDITION_CUE.search(part)]
        condition = None
        if issued:
            if len(issued) != 1 or not left or issued[0] not in left or not _CONDITION.fullmatch(issued[0]):
                continue
            condition = issued[0]
        premises = [part for part in left + prior if part and part != condition]
        if any(_ATTRIBUTION.search(p) or _QUOTE_VETO.search(p) or _CANDIDATE_CUE.search(p) for p in premises):
            continue
        has_driver = any(_PREMISE.search(part) for part in premises + ([condition] if condition else []))
        cost_quote = price["factor"].startswith("成本") and any(
            re.fullmatch(r"(?:煤价|油价|原料价格|电价|运费)(?:持续|小幅|大幅)?(?:上涨|上行|下跌|回落|下行)", part)
            for part in premises
        )
        if not has_driver and not cost_quote:
            continue
        frame = _TIME_FRAME.fullmatch(left[0]) if left else None
        if frame and price["period"] and frame["period"] != price["period"]:
            continue
        period = price["period"] or (frame["period"] if frame else None)
        if _PAST.search(body) and not price["modal"] and not period:
            continue
        if price["kind"] == "market_effect" and _OTHER_PRICE.search("，".join(right + trailing)):
            continue
        factors = [topic for topic, pattern in _TOPICS.items() if pattern.search(price["factor"])]
        candidates.append({**price, "condition": condition, "period": period, "sentence": body,
                           "topic": factors[0] if len(factors) == 1 else "other"})
    return candidates[0] if len(candidates) == 1 else None


def _numbered(quote, source):
    if source.count(quote) != 1 or not _CANDIDATE_CUE.search(quote) or re.fullmatch(_GRADE, quote.rstrip(_END)):
        return None
    located = source.index(quote)
    markers = list(_ENUM.finditer(source))
    matches = []
    for first, following in zip(markers, markers[1:]):
        if not first.start() <= located < following.start() or int(first["number"]) + 1 != int(following["number"]):
            continue
        if not re.fullmatch(_FACTOR, first["label"]):
            continue
        section = source[first.start():following.start()].rstrip("；; ")
        body = source[first.end():following.start()].rstrip("；; ")
        match = _GRADE_STOP.search(body)
        if not match or quote not in section or not 15 <= len(section) <= 620:
            continue
        if _text(match["rating"]) not in quote or _COMPETING.search(body) or _CONTRACT.search(body) or _TRADE.search(body):
            continue
        if _CONDITION_CUE.search(body) or _QUOTE_VETO.search(body) or _NO_GRADE.search(body):
            continue
        prefix = body[:match.start()]
        if not _PREMISE.search(prefix) or not prefix or _CANDIDATE_CUE.search(prefix):
            continue
        if (match[0].startswith(("整体", "总体")) and match["rating"] == "偏多"
                and re.search(r"(?:库存|到货|进口|供应量|仓单|产量|订单)$", prefix)):
            continue
        matches.append({"kind": "numbered_factor_verdict", "literal": quote, "number": int(first["number"]),
                        "next_number": int(following["number"]), "next_heading": following[0], "heading": first[0],
                        "factor": first["label"], "grade": match["rating"], "priced": "", "condition": None,
                        "whole_quote": section, "implication": _GRADES[match["rating"]], "topic": _topic(first["label"]),
                        "period": None, "modal": None})
    return matches[0] if len(matches) == 1 else None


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
    if not 6 <= len(quote) <= 520 or not _CANDIDATE_CUE.search(quote):
        return "no_explicit_market_verdict", None
    bound = _text(evidence.get("matched_text"))
    candidates = [quote]
    if expanded := _window(quote, bound):
        candidates.insert(0, expanded)
    for text in dict.fromkeys(candidates):
        parsed = _owned_prose(text, target)
        if not parsed or parsed["literal"] not in quote:
            continue
        old_condition = _text(row.get("condition_text"))
        if old_condition and old_condition != parsed["condition"]:
            continue
        old_period = _text(row.get("horizon_text"))
        if old_period and not parsed["period"] and not re.fullmatch(_FORECAST, old_period):
            continue
        return "surface_candidate", parsed
    numbered = _numbered(quote, bound)
    if numbered and not row.get("condition_text") and not row.get("horizon_text"):
        return "surface_candidate", numbered
    return "explicit_verdict_scope_unproved", None


def _same_baseline(lines, prefix):
    groups = []
    for i, a in enumerate(lines):
        if not a["text"] or a["text"][0] != prefix[0]:
            continue
        group = [a]
        value = a["text"]
        for b in lines[i + 1:]:
            if abs(b["bbox"][1] - a["bbox"][1]) > .006:
                break
            if b["bbox"][0] < group[-1]["bbox"][2] - .004:
                continue
            if value.startswith(prefix) or not prefix.startswith(value):
                break
            value += b["text"]
            group.append(b)
        if value.startswith(prefix):
            groups.append(group)
    return groups


@lru_cache(maxsize=512)
def _product_chapter(target):
    owner = _owner_pattern(target)
    return re.compile(
        rf"^[◆■●•▪]*(?:[（(][0-9一二三四五六七八九十]{{1,3}}[）)])?[【]?(?:{owner})"
        r"[】]?(?:概述|观点|行情研判|市场分析)?[:：]?$", re.I,
    )


def _numbered_heading(row, physical, result):
    target = _target(row)
    lines = _paper_lines(physical)
    heads = _same_baseline(lines, result["heading"])
    tails = _same_baseline(lines, result["next_heading"])
    if len(heads) != 1 or len(tails) != 1:
        return None
    a, b = heads[0][0], tails[0][0]
    if not a["bbox"][1] < b["bbox"][1]:
        return None
    if abs(a["bbox"][0] - b["bbox"][0]) > .05:
        return None
    headings = [line for line in lines if line["bbox"][3] <= a["bbox"][1]
                and a["bbox"][1] - line["bbox"][3] <= .26 and (
                    _headline_label(target).match(line["text"]) or _product_chapter(target).fullmatch(line["text"]))
                and abs(a["bbox"][0] - line["bbox"][0]) <= .10]
    potentially_conflicting = [
        line for line in lines if line not in headings and line["bbox"][3] <= a["bbox"][1]
        and a["bbox"][1] - line["bbox"][3] <= .26 and len(line["text"]) <= 15
        and set(detect_page_products({"text": line["text"]})) - {target}
    ]
    if len(headings) != 1 or potentially_conflicting:
        return None
    return _visible(physical, [headings[0], *heads[0], *tails[0]])


def _bounded_logic(row, physical, archived, target):
    whole = _text(archived["matched_text"])
    old = _text(row["quote"]).rstrip(_END)
    if not _SECTION.match(whole) or whole.count(old) != 1 or not whole.endswith(tuple(_END)):
        return None
    lines = _paper_lines(physical)
    top = min(box[1] for box in archived["bboxes"])
    bottom = max(box[3] for box in archived["bboxes"])
    leads = [line for line in lines if 0 <= top - line["bbox"][3] <= .09
             and _product_chapter(target).fullmatch(line["text"])
             and abs(line["bbox"][0] - archived["bboxes"][0][0]) <= .07]
    next_head = [line for line in lines if 0 <= line["bbox"][1] - bottom <= .075
                 and re.match(r"日度技术面(?:分析|追踪)|技术分析|策略[:：]", line["text"])]
    if len(leads) != 1 or len(next_head) != 1:
        return None
    anchors = _visible(physical, [leads[0], next_head[0]])
    return (whole, anchors) if anchors else None


def analyze(row, page, physical, products=None):
    reason, selected = surface(row, products)
    if not selected:
        return reason, None
    archived = _proven_quote(row, page, physical)
    if not archived or _table_contaminated(archived, page):
        return "original_verdict_binding_unproved", None
    norm = _text(row["quote"]).rstrip(_END)
    scope = None
    if selected["kind"] == "numbered_factor_verdict":
        parsed = _numbered(norm, _text(physical.get_text()))
        if not parsed or any(parsed[key] != selected[key] for key in ("grade", "factor", "heading", "next_heading")):
            return "numbered_verdict_printed_boundary_unproved", None
        anchors = _numbered_heading(row, physical, parsed)
        if not anchors:
            return "numbered_verdict_product_heading_unproved", None
        parsed["visible_headings"] = anchors
        full = parsed["whole_quote"]
    else:
        full = _physical_window(physical, norm)
        if not full:
            return "complete_verdict_prose_unproved", None
        parsed = _owned_prose(full, _target(row))
        fields = ("literal", "kind", "grade", "implication", "priced")
        if not parsed or any(selected[key] != parsed[key] for key in fields):
            parsed = None
        if hasattr(physical, "rect") and (not parsed or (full and not _literal_span(full, page))):
            local = _bounded_logic(row, physical, archived, _target(row))
            if local:
                scoped = _owned_prose(local[0], _target(row))
                if scoped and all(selected[key] == scoped[key] for key in fields):
                    full, anchors = local
                    parsed = {**scoped, "visible_headings": anchors}
        if not parsed:
            return "printed_verdict_scope_differs", None
        for key in ("condition", "period"):
            if selected[key] and selected[key] != parsed[key]:
                return "verdict_time_or_condition_changed", None
    quote, evidence = row["quote"], archived
    # For a printed factor rating the archived rectangle is already the
    # whole numbered block in some layouts. Keep the original literal when
    # the complete factor context is inside that proven source rectangle.
    in_original_numbered_block = (
        parsed["kind"] == "numbered_factor_verdict" and _text(archived["matched_text"]).count(full) == 1
    )
    if _text(quote) != full and not in_original_numbered_block:
        literal = _literal_span(full, page)
        bound = _proof({**row, "quote": literal}, page) if literal else None
        if not bound or not set(bound["block_ids"]) & set(archived["block_ids"]):
            return "expanded_verdict_quote_binding_unproved", None
        evidence = _proven_quote({**row, "quote": literal, "evidence": bound}, page, physical)
        if not evidence or _table_contaminated(evidence, page):
            return "expanded_verdict_printed_quote_unproved", None
        quote = literal
    if not parsed["priced"] and not parsed.get("visible_headings") and parsed["kind"] != "numbered_factor_verdict":
        scope = product_scope({**row, "quote": quote, "evidence": evidence}, page, physical, products)
        if not scope or (
            scope["scope"] == "named_in_bound_quote"
            and set(detect_page_products({"text": full.partition(parsed["literal"])[0]})) != {_target(row)}
        ):
            return "unowned_factor_verdict", None
    if _target(row) == "原油" and parsed["priced"] == "油价":
        context = _text(page.get("text"))
        if "原油" not in context or set(detect_page_products({"text": context})) & {"豆油", "菜油", "棕榈油", "燃料油"}:
            return "ambiguous_oil_market", None
    if _target(row) == "铸造铝合金" and "铝合金" in parsed["priced"] and "铸造" not in parsed["priced"]:
        return "unspecified_alloy_grade", None
    direction = parsed["implication"]
    fields = {
        "stance_type": "fundamental_driver", "topic_slot": parsed["topic"],
        "subject": parsed["factor"] or parsed["priced"],
        "direction": "unknown", "metric_direction": "unknown", "price_direction": None,
        "price_level": "unknown", "price_implication": direction, "quote": quote, "statement": _text(quote),
        "horizon_text": parsed["period"], "horizon_bucket": _PERIODS.get(parsed["period"], "unspecified"),
        "condition_text": parsed["condition"],
        **retained_driver_fields(row, quote, assessment=parsed["literal"]),
    }
    return "source_bound_candidate", {"rule_version": VERSION, "admission": False, "fields": fields,
             "semantics": {**parsed, "whole_quote": full, "product_scope": scope},
             "source_evidence": evidence, "archived_evidence": archived}
