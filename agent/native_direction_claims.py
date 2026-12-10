"""Replay a complete, named price forecast from native historical prose."""

from functools import lru_cache
import re

from .bound_interval_claim import _literal_span
from .native_driver_eligibility import eligible_state
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import (
    _CONTRACT, _DRIVER_TOPIC, _IMPLICATION, _NATIVE, _proven_quote, _table_contaminated,
)
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .non_price_backlog_triage import DIAGNOSTIC

VERSION = "native-direction-claims-v2"
_STOP = "。！？!?"
_PERIODS = {
    "短期内": "short_term", "短期": "short_term", "下周": "short_term", "中期": "medium_term",
    "长期": "long_term", "中长期": "long_term",
}
_FORWARD_PERIOD = r"短期内|短期|中长期|中期|长期|下周|后市|后期|后续|未来"
_CALENDAR = r"本周|近期|[上下]半[年月]|[一二三四]季度|20\d{2}年|(?:1[0-2]|[1-9])月份?"
_PERIOD = rf"(?:{_FORWARD_PERIOD}|{_CALENDAR})"
_MODAL = r"预计|我们预计|我们判断|预判|料将|或将|有望|可能|仍将|将会|仍会|大概率|或|将"
_SUFFIX = r"(?:运行|整理|走势|态势|格局|为主){0,2}"
_PREDICATES = {
    "up": r"震荡(?:偏强|走强|上行|上涨)|偏强(?:震荡)?|走强|上行|上涨|走高|企稳回升|反弹|回升",
    "down": r"震荡(?:偏弱|走弱|下行|下跌)|偏弱(?:震荡)?|承压(?:下行|下跌|走弱|回落)|走弱|下行|下跌|走低|回落|下探|下挫",
    "range": r"(?:区间|高位|低位|宽幅|窄幅)?震荡|区间波动|横盘整理",
    "flat": r"持平|持稳|趋稳|保持稳定|维持稳定|平稳运行",
}
_MARKET = r"期货(?:盘面|价格|价)?|现货(?:价格|价)|市场价格|盘面(?:价格)?|期价|价格|走势|价"
_CONDITION = r"若|如果|假如|倘若|只要|一旦"
_CONDITION_CUE = re.compile(rf"{_CONDITION}|一旦|除非|否则|取决于|(?:前提|条件)下|在[^，,]{{1,40}}情况下")
_ATTRIBUTION = re.compile(
    r"援引|报道称|报道显示|数据表明|市场认为|市场预期|市场预计|投资者预期|业内预期|"
    r"预计值|[“”「」]|认为|表示|指出|预期[^，,]{1,12}称|外电|调研反馈|传闻|传言|消息称"
)
_ALT = re.compile(r"不过|然而|反之|相反|但若|但预计|但不排除|不排除|但中长期|但短期|另一方面")
_FOLLOWING = re.compile(r"但|不过|然而|相反|反之|除非|若|如果|仍有|也不排除|上述|这一判断")
_OTHER_PRICE = re.compile(
    r"价|盘面|期货|估值|反弹|下跌|上涨|做多|做空|买入|卖出|套保|空配|多配|"
    r"建仓|平仓|止盈|止损|逢低|逢高|观望|利空|利多|逢回调"
)
_PAST = re.compile(r"昨日|昨夜|上周|上月|截至|盘中|夜盘|日内|收盘|已经|此前|曾经")
_DRIVERS = re.compile(r"供给|供应|产量|产能|减产|增产|检修|投产|开工|需求|消费|订单|采购|库存|累库|去库|仓单|利润|成本|加工费|关税|走货")
_LABEL = re.compile(r"^(?:观点|展望|后市展望|行情研判|价格展望|核心观点|主要逻辑|综上所述|总体来看|整体来看)[:：]")
_DISCOURSE = re.compile(r"^(?:综合来看|整体来看|总体来看|总体来说|综上所述|后市展望|后市|因此|预计|从数据来看|在此背景下)")
_CAUSE = r"因此|因而|故|预计|从而|使得|带动|推动|驱动|支撑|令|促使|则"
_SPECULATIVE_CAUSE = re.compile(r"预计|有望|将会|预期|未来|后市|下周")
_OBSERVATION_LINK = re.compile(r"^(?:导致|造成|使得)|(?:已经|此前|昨日|现状)")
_HEADING = re.compile(r"(?:行情研判|价格展望|分析与展望|后市展望|观点展望|[0-9]{1,3})")
_PRICE_ALIAS = {"原油": "油价", "生猪": "猪价"}
_LIMIT = re.compile(r"幅度|空间|趋势受到|难以|有限|不能|未必|不改|不足以|无法|未能|不一定|不再|难有")
_PLAIN_PRODUCT_PREDICATE = re.compile(r"震荡(?:偏强|偏弱|走强|走弱|上行|下行|上涨|下跌)?|(?:区间|高位|低位|宽幅|窄幅)震荡|区间波动|横盘整理|涨跌|反弹|上涨|下跌|承压下行")
_LEADING_TIME = re.compile(rf"(?:从)?(?P<period>{_FORWARD_PERIOD})(?:来看|看|展望)")


@lru_cache(maxsize=512)
def _forecast(product):
    predicates = "|".join(f"(?P<{direction}>{words})" for direction, words in _PREDICATES.items())
    alias = _PRICE_ALIAS.get(product)
    market = rf"(?P<owner>{_owner_pattern(product)})(?P<market>{_MARKET})?"
    if alias:
        market = rf"(?:{market}|(?P<price_alias>{re.escape(alias)}))"
    return re.compile(
        rf"(?:(?P<first_period>{_PERIOD})(?P<first_modal>{_MODAL})?"
        rf"|(?P<front_modal>{_MODAL})(?P<front_period>{_PERIOD})?)?"
        rf"{market}"
        rf"(?:在)?(?P<after_period>{_PERIOD})?(?P<after_modal>{_MODAL})?"
        r"(?:受(?:供给|供应|需求|消费|库存|成本)[^，,。；;]{1,10}影响|跟随成本端)?"
        rf"(?:(?:继续|延续|仍然|仍|维持|保持|呈现|小幅|大幅|整体|有所|相对|逐步|以)){{0,3}}"
        rf"(?:{predicates}){_SUFFIX}", re.IGNORECASE
    )


def _target(row):
    target = row.get("target_product")
    return PRODUCT_SYNONYMS.get(target, target)


def _eligible(row):
    return (
        eligible_state(row)
        and row.get("topic_slot") in _DRIVER_TOPIC
        and row.get("stance_type") in {"fundamental_driver", "price_outlook"}
        and row.get("assertion_role") == "forecast_or_view" and row.get("attribution_kind") == "author"
        and row.get("strategy_action") in {None, "none"}
        and not any(row.get(key) for key in (
            "contract", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg",
            "horizon_start", "horizon_end",
        ))
        and row.get("price_direction") in {*_IMPLICATION, "unknown", None}
    )


def _price_clause(clause, target):
    pattern = _forecast(target)
    match = pattern.fullmatch(clause)
    if match:
        return match, None, None
    # A causal prefix is consumed only when the whole remainder is a named
    # price proposition. A bare claim of price support therefore cannot match.
    for marker in re.finditer(_CAUSE, clause):
        if candidate := pattern.fullmatch(clause[marker.end():]):
            premise = clause[:marker.start()]
            if not premise or (
                not _LIMIT.search(premise)
                and (_DRIVERS.search(premise) or re.fullmatch(rf"(?:{_CONDITION}).{{3,45}}", premise))
            ):
                if premise and re.search(r"不|否|难|弱化|抑制|压制|限制", premise):
                    continue
                return candidate, marker[0], premise
    return None, None, None


def _unresolved_context(clause, target):
    if _CONDITION_CUE.search(clause) or _LIMIT.search(clause):
        return True
    if not _OTHER_PRICE.search(clause):
        return False
    products = set(detect_page_products({"text": clause}))
    return (
        not products or target in products or not _OBSERVATION_LINK.search(clause)
        or bool(_SPECULATIVE_CAUSE.search(clause))
    )


def _sentence(text, target):
    """Accept one named price clause with source-bound qualifiers."""
    prose = _LABEL.sub("", text)
    if _ATTRIBUTION.search(prose) or _ALT.search(prose) or _CONTRACT.search(prose):
        return None
    clauses = re.split(r"[，,]", prose)
    if any(not clause for clause in clauses):
        return None
    hits = [(i, match, link, premise) for i, clause in enumerate(clauses)
            for match, link, premise in [_price_clause(clause, target)] if match]
    if len(hits) != 1:
        return None
    (index, match, link, premise), = hits
    literal = clauses[index]
    owner = match["owner"] or match.groupdict().get("price_alias")
    market = match["market"] or ""
    explicit_market = bool(market or match.groupdict().get("price_alias"))
    if set(detect_page_products({"text": owner + market})) - {target}:
        return None
    period_front = match["first_period"] or match["front_period"]
    modal_front = match["first_modal"] or match["front_modal"]
    if period_front and match["after_period"]:
        return None
    if modal_front and match["after_modal"] and not (
        modal_front in {"预计", "我们预计"} and match["after_modal"] in {"预计", "或", "或将", "可能", "将", "仍将", "将会"}
    ):
        return None
    period = period_front or match["after_period"]
    modal = "".join(filter(None, (modal_front, match["after_modal"]))) or ("预计" if link == "预计" else None)
    lead = clauses[:index] + ([premise] if premise else [])
    tail = clauses[index + 1:]
    time_lead = _LEADING_TIME.fullmatch(lead[0]) if lead else None
    if time_lead:
        if period:
            return None
        period = time_lead["period"]
        lead = lead[1:]
    condition = None
    if lead and re.fullmatch(rf"(?:{_CONDITION})[^，,。；;]{{3,45}}", lead[-1]):
        *lead, condition = lead
        if len(_CONDITION_CUE.findall(condition)) != 1 or _OTHER_PRICE.search(condition):
            return None
    if any(_unresolved_context(clause, target) for clause in lead + tail):
        return None
    if tail and (not re.search(rf"{_DRIVERS.pattern}|生产", "".join(tail))
                 or any(_FOLLOWING.match(clause) for clause in tail)):
        return None
    if lead and not (_DRIVERS.search("".join(lead)) or all(_DISCOURSE.match(clause) for clause in lead)):
        return None
    if not modal and not condition and (
        (not period or not re.fullmatch(_FORWARD_PERIOD, period))
        and not (link and _DRIVERS.search("".join(lead)) and _SPECULATIVE_CAUSE.search("".join(lead)))
    ):
        return None
    if _PAST.search(literal) or _LIMIT.search(literal):
        return None
    direction = next(key for key in _PREDICATES if match[key])
    price_level = {"高位震荡": "high", "低位震荡": "low"}.get(match[direction], "unknown")
    if not explicit_market and (not modal or not _PLAIN_PRODUCT_PREDICATE.fullmatch(match[direction])):
        return None
    return {
        "price_literal": literal, "direction": direction, "owner": owner,
        "market": market, "period": period, "modal": modal, "condition": condition, "price_level": price_level,
        "focal_sentence": text,
    }


def _quoted_scope(quote, target):
    sentences = re.split(r"[。！？!?；;]", quote)
    hits = [(i, match) for i, sentence in enumerate(sentences) if (match := _sentence(sentence, target))]
    if len(hits) != 1:
        return None
    (index, parsed), = hits
    surrounding = sentences[:index] + sentences[index + 1:]
    if any(
        _ATTRIBUTION.search(sentence) or _unresolved_context(sentence, target)
        or _FOLLOWING.match(sentence) for sentence in surrounding
    ):
        return None
    return parsed


def _enclosing_prose(quote, whole):
    if whole.count(quote) != 1:
        return None
    before, _, after = whole.partition(quote)
    left = re.split(r"[。！？!?]", before)[-1]
    ending = re.match(r"[^。！？!?]*[。！？!?]", after)
    if ending is None:
        return None
    full = left + quote + ending[0]
    return full if _complete_prose(full, whole) else None


def surface(row, products=None):
    """Screen native archived text before opening its source PDF."""
    if not _eligible(row):
        return "unsupported_row", None
    archived = row.get("evidence") or {}
    if archived.get("source_kind") not in _NATIVE or not archived.get("bboxes"):
        return "not_native", None
    target = _target(row)
    if target not in PRODUCT_CATALOG:
        return "unresolved_product", None
    quote = _text(row.get("quote")).rstrip(_STOP)
    if not 6 <= len(quote) <= 500:
        return "unsupported_quote_length", None
    whole = _text(archived.get("matched_text"))
    full = _enclosing_prose(quote, whole)
    if not full:
        return "complete_prose_or_context_unproved", None
    parsed = _quoted_scope(full.rstrip(_STOP), target)
    if not parsed or parsed["price_literal"] not in quote:
        return "no_unique_explicit_price_forecast", None
    prior_period = _text(row.get("horizon_text"))
    if prior_period and not parsed["period"] and not re.fullmatch(_MODAL, prior_period):
        return "archived_horizon_conflicts", None
    prior_condition = _text(row.get("condition_text"))
    if prior_condition and prior_condition != parsed["condition"]:
        return "archived_condition_conflicts", None
    return "surface_candidate", {**parsed, "whole_quote": full}


def _complete_prose(quote, bound):
    sentence = _text(quote).rstrip(_STOP)
    whole = _text(bound)
    if whole.count(sentence) != 1:
        return False
    lead, _, tail = whole.partition(sentence)
    if (lead and lead[-1] not in _STOP) or (not tail or tail[0] not in _STOP):
        return False
    previous = re.split(r"[。！？!?]", lead[:-1])[-1] if lead else ""
    following = tail.lstrip(_STOP)
    return not (_ATTRIBUTION.search(previous) or _CONDITION_CUE.search(previous) or _FOLLOWING.match(following))


def _continues_previous_page(physical):
    number = getattr(physical, "number", None)
    document = getattr(physical, "parent", None)
    if not isinstance(number, int) or number < 1 or document is None:
        return False
    previous = document[number - 1].get_text().rstrip()
    return bool(previous and re.search(r"[\u3400-\u9fff][，,、：:]?$", previous))


def _physical_prose(physical, parsed):
    raw = physical.get_text()
    expected = parsed["whole_quote"]
    # The cached binding can begin halfway through a printed sentence. Check
    # the preceding physical line and only treat recognized headings as breaks.
    literal = r"\s*".join(map(re.escape, expected))
    matches = list(re.finditer(literal, raw))
    if len(matches) != 1:
        return None
    match, = matches
    prefix = raw[:match.start()].rstrip()
    if not prefix:
        return None if _continues_previous_page(physical) else expected
    if prefix[-1] in _STOP:
        return expected
    last_line = prefix.splitlines()[-1].strip()
    if (
        raw[:match.start()].endswith(("\n", "\r")) and _HEADING.fullmatch(last_line)
        and (last_line.isalpha() or expected.startswith(("◆", "●", "■")))
    ):
        return expected
    complete = _enclosing_prose(expected.rstrip(_STOP), _text(raw))
    return complete if complete and len(complete) <= 500 else None


def _physical_bound_scope(row, page, physical, parsed, parse):
    proof = _proven_quote(row, page, physical)
    if not proof:
        return "physical_source_binding_unproved", None
    if _table_contaminated(proof, page):
        return "table_rating_scope", None
    archived_proof = proof
    full = _physical_prose(physical, parsed)
    if not full:
        return "printed_prose_boundary_unproved", None
    semantic = parse(full.rstrip(_STOP), _target(row))
    if not semantic or any(semantic[key] != parsed[key] for key in semantic if key not in {"focal_sentence", "sentence"}):
        return "printed_prose_changes_price_scope", None
    parsed = {**semantic, "whole_quote": full}
    quote = row["quote"]
    if _text(quote).rstrip(_STOP) != full.rstrip(_STOP):
        exact = _literal_span(full, page)
        bound = _proof({**row, "quote": exact}, page) if exact else None
        if not bound or not set(bound["block_ids"]) & set(proof["block_ids"]):
            return "expanded_sentence_not_uniquely_bound", None
        proof = _proven_quote({**row, "quote": exact, "evidence": bound}, page, physical)
        if not proof:
            return "expanded_sentence_physical_binding_unproved", None
        if _table_contaminated(proof, page):
            return "table_rating_scope", None
        quote = exact
    return "source_bound_candidate", (quote, proof, archived_proof, parsed)


def analyze(row, page, physical, products=None, *, pages=None):
    reason, parsed = surface(row, products)
    if not parsed:
        return reason, None
    reason, bound = _physical_bound_scope(row, page, physical, parsed, _quoted_scope)
    if not bound:
        return reason, None
    quote, proof, archived_proof, parsed = bound
    direction = parsed["direction"]
    fields = {
        "stance_type": "price_outlook", "topic_slot": "price", "direction": direction,
        "metric_direction": direction, "price_direction": direction, "price_implication": _IMPLICATION[direction],
        "subject": parsed["owner"] + parsed["market"], "statement": _text(quote), "quote": quote,
        "price_level": parsed["price_level"], "horizon_text": parsed["period"],
        "horizon_bucket": _PERIODS.get(parsed["period"], "unspecified"),
        "condition_text": row.get("condition_text") or parsed["condition"],
        **retained_driver_fields(row, quote, assessment=parsed["price_literal"]),
    }
    return "source_bound_candidate", {
        "rule_version": VERSION, "admission": False, "fields": fields, "source_evidence": proof,
        "semantics": parsed, "archived_evidence": archived_proof,
    }
