"""Recover named external physical forecasts with a source-printed speaker."""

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
from .native_driver_eligibility import eligible_state
from .native_market_prose_v2 import _CONTRACT, _END, _PERIODS, _TRADE, _physical_window, _target, _window
from .native_watermarked_text import native_literal_lines

VERSION = "native-cited-families-v3"
_PHYSICAL = {"supply", "demand", "inventory"}
_GENERIC_SPEAKER = re.compile(
    r"(?:^市场$|人士$|分析师$|交易员$|投资者$|交易商$|贸易商$|生产商$|经纪商$|团队$|机构$|"
    r"多头|空头|期货(?:早报|晨报|日报|周报|月报)|数据来源|^(?:分析|据悉|某|一位)|多个|多家)"
)
_OUTRIGHT = re.compile(r"上涨空间|下行压力|价格|期价|油价|铜价|银价|盘面|糖价|铝价|基差|月差|价差|多头|空头|利多|利空|做多|做空")
_OTHER_VOICE = re.compile(
    r'我们(?:预计|认为)|本报告|本机构|分析师|交易员|受访者|消息人士|则(?:表示|认为)|[“”「」"]|'
    r'(?:路透调查|另一机构|高盛|花旗|摩根大通|摩根士丹利|[A-Z]{3,9})(?:最新|报告)?(?:预计|预测|表示|认为)|'
    r'(?:另一[^，,。]{1,10}|[^，,。]{2,12}最新发布的报告)(?:指出|预计|预测)'
)
_CONDITION = re.compile(r"^(?:若|假如|一旦|如果|即使|尽管|考虑到)[^，,。；;]{3,35}$")
_CONDITION_CUE = re.compile(r"若|假如|倘若|一旦|如果|即使|否则|前提")
_REPORT = r"(?P<verb>最新预测显示|(?:发布的)?(?:月度展望|供需|月度)?报告(?:指出|预计|显示)|预测|预计|估计|将|展望)"
_HORIZON = (
    r"(?:20\d{2}/\d{2,4}|20\d{2}|\d{2}/\d{2})(?:年(?:度|第[一二三四]季度|上半年|下半年|和20\d{2}年(?:第[一二三四]季度)?)?|榨季)"
    r"|今年(?:下半年|上半年|第[一二三四]季度)?|明年|本月|下月|未来[一二三四五六七八九十\d]+(?:个?月|年)|近期|短期|中期|长期"
)
_ALIAS = {"白糖": r"食糖|糖市|糖(?=产量|市场|供应|消费)", "原油": r"原油|石油",
          "铂": r"铂金|铂", "白银": r"白银|工业用银", "铜": r"精炼铜|铜"}
_SUPPLY = r"(?:总供应量|供应量|供应|供给|产量|产能|出口能力|生产能力)"
_DEMAND = r"(?:总需求量|需求量|需求|消费量|消费)"
_INVENTORY = r"(?:期末库存|库存增加量|库存|累库|去库)"
_SURPLUS = r"供应过剩|供给过剩|供需过剩|供需宽松|供应盈余|供给盈余|供应剩余|供应冗余"
_DEFICIT = r"供应短缺|供给短缺|供应缺口|供需缺口|供给不足|供应紧张|供应趋紧|供应偏紧"
_TREND_UP = r"增长|回升|增加|扩大|提升|上升|攀升|高于"
_TREND_DOWN = r"下降|减小|缩小|下滑|减少|回落|低于"
_PRINTED_LEAD = re.compile(r"^(?:(?:[Ø➢◆●■•])|(?:(?:[1-9]|1[0-5])[.．、](?:基本面|机构预期|供应预测|需求预测)[:：]))")
_NEXT_ATTRIBUTION = re.compile(r"[；;](?=[A-Za-z][A-Za-z0-9]{1,24}(?:更为乐观[，,])?(?:预计|预测)|[➢◆●■•])")
_FACT_CONTINUATION = re.compile(r"^主要|^得益于|^比上|^从此前|^前一年度|^增长主要|^相较|^较上|^此前|^之前|^从(?:20\d{2}|\d{2}/\d{2})[^，,。；;]{1,24}(?:缺口|短缺|过剩|盈余)")


@lru_cache(maxsize=256)
def _speaker_pattern(name):
    if not name or not 2 <= len(name) <= 32 or _GENERIC_SPEAKER.search(name):
        return None
    speaker = re.escape(name)
    if name.isascii():
        speaker = rf"(?:[\u3400-\u9fff]{{2,14}}[（(]{speaker}[）)]|{speaker})(?![A-Za-z0-9])"
    return re.compile(
        rf"^(?:(?:\d{{1,2}}月(?:\d{{1,2}}日)?|本周|本月)[，,]?)?"
        rf"(?:(?:据|根据)(?:咨询机构|经纪商|机构)?|咨询机构|经纪商)?"
        rf"(?P<speaker_span>{speaker})(?:在(?:其)?(?:最新|\d{{1,2}}月)?报告中)?"
        rf"(?:[:：](?:其)?)?{_REPORT}[，,：:]?",
        re.I,
    )


@lru_cache(maxsize=256)
def _owner(target):
    known = _ALIAS.get(target)
    return re.compile(rf"(?:{_owner_pattern(target)}{'|' + known if known else ''})", re.I)


def _forecast_body(body, target):
    owner = _owner(target)
    if not owner.search(body) or set(detect_page_products({"text": body})) - {target}:
        return None
    if _OUTRIGHT.search(body) or _OTHER_VOICE.search(body) or _CONTRACT.search(body) or _TRADE.search(body):
        return None
    clauses = re.split(r"[，,；;。]", body)
    conditions = [c for c in clauses if _CONDITION_CUE.search(c)]
    if len(conditions) > 1 or conditions and (conditions[0] != clauses[0] or not _CONDITION.fullmatch(conditions[0])):
        return None
    condition = conditions[0] if conditions else None
    retained = clauses[1:] if condition else clauses
    if not retained:
        return None
    substantive = [clause for clause in retained if clause and not _FACT_CONTINUATION.match(clause)]
    if not substantive or any(re.search(r"但|不过|然而|另据|(?<!和)另一|明年(?:则|反而)", c) for c in substantive):
        return None
    main = "，".join(substantive)

    def direction_for(pattern, positive, negative):
        meanings = set()
        for clause in substantive:
            found = re.search(
                rf"(?P<quantity>{pattern})(?:(?:预计|可能|有望|仍|将|继续|同比|环比|进一步|略微|"
                rf"小幅|明显|显著|逐步|保持|甚至|依然|整体|从{_HORIZON}(?:开始)?)){{0,6}}"
                rf"(?P<move>{positive}|{negative})", clause,
            )
            if found:
                meanings.add((found["quantity"], found["move"]))
        return next(iter(meanings)) if len(meanings) == 1 else None

    balance_amount = (re.search(r"供应(?:日均|量日均)", main) and re.search(r"需求(?:日均|量日均)", main)
                      and re.search(r"(?:日均)?过剩量达", main))
    if balance_amount or re.search(rf"{_SURPLUS}|供应(?:仍)?(?:将)?(?:比需求高出|超过需求)|(?:糖市|市场)(?:将)?过剩\d", main):
        if re.search(_DEFICIT, main):
            return None
        topic, subject, direction = "supply", "供需平衡", "loose_or_build"
    elif re.search(rf"{_DEFICIT}|市场(?:将)?(?:出现)?短缺\d", main):
        topic, subject, direction = "supply", "供需平衡", "tight_or_draw"
    elif result := direction_for(_INVENTORY, _TREND_UP + "|累库", _TREND_DOWN + "|去库|去化"):
        subject, signal = result
        topic = "inventory"
        direction = "loose_or_build" if re.fullmatch(_TREND_UP + "|累库", signal) else "tight_or_draw"
    elif result := direction_for(_SUPPLY, _TREND_UP, _TREND_DOWN):
        subject, signal = result
        topic = "supply"
        direction = "up" if re.fullmatch(_TREND_UP, signal) else "down"
    elif result := direction_for(_DEMAND, _TREND_UP, _TREND_DOWN):
        subject, signal = result
        topic = "demand"
        direction = "up" if re.fullmatch(_TREND_UP, signal) else "down"
    else:
        return None
    times = list(dict.fromkeys(re.findall(_HORIZON, main)))
    if len(times) > 1:
        return None
    return {"kind": "named_cited_physical_prediction", "topic": topic, "subject": subject,
            "metric_direction": direction, "condition": condition, "period": times[0] if times else None, "body": body}


def _read(quote, target, name):
    pattern = _speaker_pattern(name)
    if not pattern or not quote:
        return None
    sentence = _PRINTED_LEAD.sub("", quote.rstrip(_END))
    if re.search(r"[。！？!?]", sentence):
        return None
    lead = pattern.match(sentence)
    if not lead or lead["verb"] == "将":
        return None
    body = sentence[lead.end():]
    parsed = _forecast_body(body, target)
    if not parsed:
        return None
    return {**parsed, "speaker": name, "speaker_span": lead["speaker_span"], "reporting_verb": lead["verb"],
            "reporting_span": lead[0].rstrip("，,：:")}


def surface(row, products=None):
    if (not eligible_state(row) or row.get("attribution_kind") != "cited_source"
            or row.get("assertion_role") != "forecast_or_view"
            or row.get("topic_slot") not in _PHYSICAL or row.get("strategy_action") not in {None, "none"}
            or any(row.get(key) for key in ("contract", "entry_zone", "target_zone", "stop_loss",
                                           "long_leg", "short_leg", "horizon_start", "horizon_end"))):
        return "unsupported_cited_row", None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "not_native_citation", None
    target = _target(row)
    if target not in PRODUCT_CATALOG:
        return "unresolved_product", None
    quote = _text(row.get("quote")).rstrip(_END)
    if not 10 <= len(quote) <= 265:
        return "unbounded_cited_clause", None
    name = _text(row.get("attribution_name"))
    if not name or name.lower() not in quote.lower():
        return "speaker_absent_from_initial_quote", None
    bound = _window(quote, _text(evidence.get("matched_text")))
    for text in dict.fromkeys((bound, quote)):
        parsed = _read(text, target, name)
        if not parsed or parsed["reporting_span"] not in quote or parsed["topic"] != row["topic_slot"]:
            continue
        original_condition = _text(row.get("condition_text"))
        if original_condition and parsed["condition"] != original_condition:
            continue
        old = _text(row.get("horizon_text"))
        if old and old != parsed["period"]:
            continue
        return "surface_candidate", parsed
    return "complete_named_physical_prediction_unproved", None


def prove_speaker(row, physical, evidence, parsed):
    """Return painted reporting words for the cited speaker on the claim page."""
    number = physical.number + 1
    if (row.get("attribution_kind") != "cited_source" or row.get("page_number") != number
            or parsed["speaker"] != _text(row.get("attribution_name"))):
        return None
    lines = native_literal_lines(physical, evidence, parsed["reporting_span"])
    painted = _visible(physical, lines) if lines else None
    if not painted:
        return None
    return {"version": VERSION, "role": "cited_source", "name": parsed["speaker"],
            "reporting_verb": parsed["reporting_verb"], "literal": parsed["reporting_span"],
            "support_pages": [number], "lines": painted}


def _local_printed_citation(physical, archive, norm):
    whole = _text(archive["matched_text"])
    if not _PRINTED_LEAD.match(whole) or whole.count(norm) != 1:
        return None
    before, _, suffix = whole.partition(norm)
    if _PRINTED_LEAD.sub("", before):
        return None
    punctuation = re.search(r"[。！？!?]", suffix)
    next_speaker = _NEXT_ATTRIBUTION.search(suffix)
    stops = [match.start() + (match is punctuation)
             for match in (punctuation, next_speaker) if match is not None]
    if not stops:
        return None
    full = before + norm + suffix[:min(stops)]
    if _text(physical.get_text()).count(full) != 1:
        return None
    prefix = _PRINTED_LEAD.match(full)[0]
    lines = native_literal_lines(physical, archive, prefix)
    painted = _visible(physical, lines) if lines else None
    return (full, painted) if painted else None


def analyze(row, page, physical, products=None):
    reason, selected = surface(row, products)
    if not selected:
        return reason, None
    archive = _proven_quote(row, page, physical)
    if not archive or _table_contaminated(archive, page):
        return "citation_original_native_binding_unproved", None
    norm = _text(row["quote"]).rstrip(_END)
    full = _physical_window(physical, norm)
    parsed = _read(full, _target(row), selected["speaker"])
    anchors = None
    if not parsed and hasattr(physical, "rect"):
        local = _local_printed_citation(physical, archive, norm)
        if local:
            full, anchors = local
            parsed = _read(full, _target(row), selected["speaker"])
    if not parsed or any(parsed[key] != selected[key] for key in (
        "reporting_span", "topic", "subject", "metric_direction", "period", "condition",
    )):
        return "complete_citation_scope_differs", None
    quote, source = row["quote"], archive
    source_spoken = _PRINTED_LEAD.sub("", full) if anchors else full
    if _text(quote) != source_spoken:
        literal = _literal_span(full, page)
        bound = _proof({**row, "quote": literal}, page) if literal else None
        if not bound or not set(bound["block_ids"]) & set(archive["block_ids"]):
            return "expanded_citation_source_unproved", None
        source = _proven_quote({**row, "quote": literal, "evidence": bound}, page, physical)
        if not source or _table_contaminated(source, page):
            return "expanded_citation_native_geometry_unproved", None
        quote = literal
    speaker = prove_speaker(row, physical, source, parsed)
    if not speaker:
        return "cited_speaker_glyphs_unproved", None
    fields = {
        "stance_type": "fundamental_driver", "topic_slot": parsed["topic"], "subject": parsed["subject"],
        "quote": quote, "statement": _text(quote), "direction": "unknown",
        "metric_direction": parsed["metric_direction"], "price_direction": None, "price_implication": "unknown",
        "price_level": "unknown", "horizon_text": parsed["period"], "horizon_bucket": _PERIODS.get(parsed["period"], "unspecified"),
        "condition_text": parsed["condition"],
        **retained_driver_fields(row, quote, assessment=parsed["body"]),
    }
    return "source_bound_candidate", {"rule_version": VERSION, "admission": False, "fields": fields,
             "semantics": {**parsed, "whole_quote": full, "printed_boundary": anchors}, "speaker_proof": speaker,
             "source_evidence": source, "archived_evidence": archive}
