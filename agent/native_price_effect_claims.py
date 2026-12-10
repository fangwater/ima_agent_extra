"""Recover printed support, pressure and limits without asserting a price move."""

from functools import lru_cache
import re

from .historical_driver_fields import retained_driver_fields
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import detect_page_products
from .native_direction_claims import (
    _ATTRIBUTION, _CONDITION, _CONDITION_CUE, _CONTRACT, _LABEL, _MARKET,
    _MODAL, _NATIVE, _OTHER_PRICE, _PERIOD, _PERIODS, _PRICE_ALIAS, _STOP, _eligible,
    _enclosing_prose, _physical_bound_scope, _target, _unresolved_context,
)

VERSION = "native-price-effect-claims-v2"
_UP = r"上涨|上行|走强|反弹|上方"
_DOWN = r"下跌|下行|走弱|回落|下探|下方"
_LIMIT = r"限制|抑制|制约|压缩|封住"
_STRENGTH = r"一定程度的|一定的|一定|较强的|较强|较弱的|明显的|明显|阶段性的|阶段性|边际|短暂的|暂时的"
_EXTRA = r"依然|仍然|仍|继续|进一步|持续|一定程度上|短暂|暂时|明显|有所"
_ACTION = r"提供|形成|带来|构成|给予|产生"
_EFFECT_PERIOD = rf"(?:{_PERIOD}|远期|年内|春节假期|[一二三四五六七八九十]月份?|\d{{1,2}}(?:—|-|至)\d{{1,2}}月)(?:以来|以后|之前|后)?"
_EFFECT_BUCKETS = {**_PERIODS, "近期": "short_term", "远期": "long_term", "年内": "long_term"}
_LOC = r"(?:区内|国内|海外|内盘|外盘|华北|华南|华东|西南|西北)?"
_PERIOD_FRAME = re.compile(
    rf"^(?:基于|由于|但由于|预计|预计在|进入到|进入|随着|展望)?(?P<period>{_EFFECT_PERIOD})(?:的到来|以后|之后)?"
)
_PERIOD_FRAME_COMMA = re.compile(rf"^(?:从|基于|随着|进入到|进入|展望)?(?P<period>{_EFFECT_PERIOD})(?:而言|来看|看|展望|的到来|以后|之后)?$")
_REGION_CONTEXT = re.compile(r"^(?:国内|国外|海外|内地|需求|供应|供给|库存|成本)(?:方面)?$")
_CONDITIONAL = re.compile(rf"^(?P<condition>(?:{_CONDITION})[^，,。；;]{{3,70}})$")
_IMPACT = re.compile(r"支撑|压制|施压|提振|压缩|限制|抑制|制约|利多|利空|空间有限|下方|上方")
_AMBIGUOUS = re.compile(
    r"不一定|未必|尚难|不足以|并未|并无|不会|难以|难有|无法|未经|未能|几无|没有|"
    r"是否|有待|能否|尚待|策略|建议|做多|做空|卖出|买入|前提是|再考虑"
)
_TURN = re.compile(r"^(?:但|但是|不过|然而|反之|相反|否则|与此同时|另一方面)")
_ROLES = {
    "supply": re.compile(r"供给|供应|产量|产能|减产|增产|检修|投产|开工|到港|进口|复产"),
    "demand": re.compile(r"需求|消费|订单|采购|备货|补库|汽车销量|下游提货|成交"),
    "inventory": re.compile(r"库存|累库|去库|仓单"),
    "cost_profit": re.compile(r"利润|成本"),
    "policy": re.compile(r"政策|关税|配额|税率|制裁|限产令|反倾销|法案"),
}
_PAST = re.compile(r"昨日|昨夜|过去|此前|已经|回顾|当时|上周|上月|仅在|历史")
_PAST_EFFECT = re.compile(r"^已|已对|一度|曾经|此前")
_NEGATED_EFFECT = re.compile(r"(?:尚未|仍未|并未|未曾|不再|未必|并不|不能|无力|不足以|难以)(?:实际|有效|明显|持续|继续|进一步|直接)?$")
_CONTEXT_PREFIX = re.compile(r"^(?:总体来说|综上所述|总体来看|整体来看|因此|因而|故|则)")


@lru_cache(maxsize=512)
def _patterns(target, section_product=False):
    owner = rf"(?:{_owner_pattern(target)})(?:{_MARKET})"
    alias = _PRICE_ALIAS.get(target)
    if alias:
        owner = rf"(?:{owner}|{re.escape(alias)})"
    if section_product:
        owner = r"(?:期货价格|现货价格|盘面价格|期价|价格)"
    priced = rf"(?P<priced>{_LOC}{owner})"
    period = rf"(?P<period>{_EFFECT_PERIOD})?"
    mode = rf"(?P<modal>{_MODAL})?"
    lead = rf"(?:(?:{_EXTRA})){{0,3}}"
    strength = rf"(?:{_STRENGTH})?"
    templates = (
        ("support", "bullish", rf"{period}{mode}{lead}(?:支撑|提振|利好){priced}"),
        ("pressure", "bearish", rf"{period}{mode}{lead}(?:压制|施压于|拖累|打压|利空){priced}"),
        ("support", "bullish", rf"{period}{mode}{lead}(?:对|为){priced}(?:{_EFFECT_PERIOD})?{lead}(?:{_ACTION}){strength}(?:支撑|提振)"),
        ("pressure", "bearish", rf"{period}{mode}{lead}(?:对|给){priced}(?:{_EFFECT_PERIOD})?{lead}(?:{_ACTION}){strength}(?:压制|下行压力|压力)"),
        ("support", "bullish", rf"{period}{mode}{priced}{lead}(?:将|仍将|可能|有望)?(?:获得|得到|受到|仍有|存在|有){strength}(?:支撑|提振)"),
        ("pressure", "bearish", rf"{period}{mode}{priced}{lead}(?:将|仍将|可能)?(?:受到|面临|存在|有){strength}(?:压制|下行压力)"),
        ("support", "bullish", rf"{period}{mode}{priced}下方{lead}(?:仍有|存在|有){strength}支撑"),
        ("pressure", "bearish", rf"{period}{mode}{priced}{lead}(?:可能|仍将|将)?承压(?:运行)?"),
        ("support", "bullish", rf"{period}{mode}{lead}(?:对|为){priced}{lead}(?:{_ACTION}){strength}利多"),
        ("pressure", "bearish", rf"{period}{mode}{lead}(?:对|为){priced}{lead}(?:{_ACTION}){strength}利空"),
        ("floor", "bullish", rf"{period}{mode}{lead}(?:{_LIMIT}){priced}(?:的)?(?:{_DOWN})(?:弹性|空间|幅度)"),
        ("ceiling", "bearish", rf"{period}{mode}{lead}(?:{_LIMIT}){priced}(?:的)?(?:{_UP})(?:弹性|空间|幅度)"),
        ("floor", "bullish", rf"{period}{mode}{priced}(?:的)?(?:{_DOWN})(?:弹性|空间|幅度)(?:有限|受限|受到限制)"),
        ("ceiling", "bearish", rf"{period}{mode}{priced}(?:的)?(?:{_UP})(?:弹性|空间|幅度)(?:有限|受限|受到限制)"),
    )
    return tuple((kind, side, re.compile(template, re.IGNORECASE)) for kind, side, template in templates)


def _effect_clause(clause, target, section_product=False):
    simplified = _CONTEXT_PREFIX.sub("", clause)
    for kind, side, pattern in _patterns(target, section_product):
        for match in pattern.finditer(simplified):
            if match.end() != len(simplified):
                continue
            prefix = simplified[:match.start()]
            if prefix and (len(prefix) < 3 or _AMBIGUOUS.search(prefix) or _PAST_EFFECT.search(prefix)
                           or _NEGATED_EFFECT.search(prefix) or _unresolved_context(prefix, target)):
                continue
            # An unqualified price noun cannot be taken away from its printed owner.
            if section_product and prefix and match.start("priced") == match.start():
                continue
            priced = match["priced"]
            if set(detect_page_products({"text": priced})) - {target}:
                continue
            times = list(re.finditer(_EFFECT_PERIOD, match[0]))
            if len(times) > 1:
                continue
            return {
                "effect_type": kind, "implication": side, "effect_literal": match[0], "priced": priced,
                "period": times[0][0] if times else None, "prefix": prefix, "modal": match["modal"],
            }
    return None


def _sentence(sentence, target, section_product=False):
    prose = _LABEL.sub("", sentence)
    if _ATTRIBUTION.search(prose) or _AMBIGUOUS.search(prose) or _CONTRACT.search(prose):
        return None
    clauses = re.split(r"[，,]", prose)
    found = [(i, effect) for i, clause in enumerate(clauses) if (effect := _effect_clause(clause, target, section_product))]
    if len(found) != 1:
        return None
    (index, effect), = found
    prefix = effect.pop("prefix")
    lead = clauses[:index] + ([prefix] if prefix else [])
    tail = clauses[index + 1:]
    if lead and _REGION_CONTEXT.fullmatch(lead[0]):
        lead = lead[1:]
    period = _PERIOD_FRAME_COMMA.fullmatch(lead[0]) if lead else None
    if period:
        if effect["period"] and effect["period"] != period["period"]:
            return None
        effect["period"] = period["period"]
        lead = lead[1:]
    elif lead and not effect["period"] and not any(part.startswith(("但", "而", "不过")) for part in lead[1:]):
        first = _PERIOD_FRAME.match(lead[0])
        if first and not _PAST.search(first[0]):
            effect["period"] = first["period"]
    condition = None
    if lead and (conditional := _CONDITIONAL.fullmatch(lead[-1])):
        condition = conditional["condition"]
        if len(_CONDITION_CUE.findall(condition)) != 1 or _OTHER_PRICE.search(condition):
            return None
        lead = lead[:-1]
    if any(
        _PAST.search(clause) or _unresolved_context(clause, target) or _IMPACT.search(clause)
        for clause in lead + tail
    ) or any(_TURN.match(clause) for clause in tail):
        return None
    if not lead and not condition:
        return None
    premise = "，".join(lead)
    roles = {topic for topic, pattern in _ROLES.items() if pattern.search(premise + (condition or ""))}
    if not roles:
        return None
    return {**effect, "condition": condition, "source_roles": sorted(roles), "sentence": sentence}


def _scope(quote, target, section_product=False):
    sentences = re.split(r"[。！？!?；;]", quote)
    matches = [(i, effect) for i, sentence in enumerate(sentences) if (effect := _sentence(sentence, target, section_product))]
    if len(matches) != 1:
        return None
    (index, effect), = matches
    if any(
        _ATTRIBUTION.search(sentence) or _unresolved_context(sentence, target) or _IMPACT.search(sentence)
        or _TURN.match(sentence)
        for sentence in sentences[:index] + sentences[index + 1:]
    ):
        return None
    return effect


def surface(row, products=None, *, section_product=False):
    if not _eligible(row):
        return "unsupported_row", None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "not_native", None
    target = _target(row)
    if target not in PRODUCT_CATALOG:
        return "unresolved_product", None
    quote = _text(row.get("quote")).rstrip(_STOP)
    if not 6 <= len(quote) <= 500:
        return "unsupported_quote_length", None
    full = _enclosing_prose(quote, _text(evidence.get("matched_text")))
    if not full:
        return "complete_prose_or_context_unproved", None
    effect = _scope(full.rstrip(_STOP), target, section_product)
    if not effect or effect["effect_literal"] not in quote:
        return "no_unique_explicit_price_effect", None
    old_condition = _text(row.get("condition_text"))
    if old_condition and old_condition != effect["condition"]:
        return "archived_condition_conflicts", None
    old_period = _text(row.get("horizon_text"))
    if old_period and not effect["period"] and not re.fullmatch(_MODAL, old_period):
        return "archived_horizon_conflicts", None
    return "surface_candidate", {**effect, "whole_quote": full}


def analyze(row, page, physical, products=None, *, pages=None, section_product=False):
    reason, effect = surface(row, products, section_product=section_product)
    if not effect:
        return reason, None
    def parse(full, target):
        return _scope(full, target, section_product)
    reason, bound = _physical_bound_scope(row, page, physical, effect, parse)
    if not bound:
        return reason, None
    quote, proof, archived_proof, effect = bound
    topic = row["topic_slot"] if row["topic_slot"] in effect["source_roles"] else "other"
    fields = {
        "stance_type": "fundamental_driver", "topic_slot": topic, "subject": effect["priced"],
        "direction": "unknown", "metric_direction": "unknown", "price_direction": None,
        "price_implication": effect["implication"], "price_level": "unknown", "statement": _text(quote), "quote": quote,
        "horizon_text": effect["period"], "horizon_bucket": _EFFECT_BUCKETS.get(effect["period"], "unspecified"),
        "condition_text": effect["condition"],
        **retained_driver_fields(row, quote, assessment=effect["effect_literal"]),
    }
    return "source_bound_candidate", {
        "rule_version": VERSION, "admission": False, "fields": fields, "source_evidence": proof,
        "semantics": effect, "archived_evidence": archived_proof,
    }
