"""Match an author's terminal market assessment after independently typed premises."""

from functools import lru_cache
import re

from .historical_driver_fields import retained_driver_fields
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import detect_page_products
from .native_market_prose_v2 import (
    _AMBIGUOUS_MARKET,
    _ATTRIBUTION,
    _CONDITION_CUE,
    _CONTRACT,
    _FORECAST,
    _NATIVE,
    _PAST,
    _TIME_FRAME,
    _eligible,
    _target,
)
from . import native_physical_families_v3 as physical
from . import native_metric_relations_v4 as metrics

VERSION = "native-terminal-market-outlook-v4"
_STATE = {
    "up": r"震荡(?:略)?偏强|震荡(?:上行|走强)|偏强震荡|偏强运行|强势(?:震荡|运行)|高位偏强|偏多(?:看待|对待)|看多|以上行为主|震荡上涨",
    "down": r"震荡(?:略)?偏弱|震荡(?:下行|走弱)|偏弱震荡|偏弱运行|弱势(?:震荡|运行)|低位偏弱|偏空(?:看待|对待)|看空|以下行为主|震荡下跌",
    "range": r"(?:高位|低位|区间|宽幅|窄幅|横盘|反复)?震荡(?:整理|运行|盘整|波动)?|区间(?:波动|运行为主)|横盘整理",
    "flat": r"维持平稳|保持平稳|持稳运行|企稳运行",
}
_DELIM = re.compile(r"[，,。；;！？!?]+")
_PRICE = r"现货价格重心|期货价格|期货盘面|现货价格|盘面价格|市场价格|绝对价格|期价|盘面|价格|走势|行情|价"
_ALIAS = {"鸡蛋": "蛋价", "生猪": "猪价", "白糖": "糖价", "天然橡胶": "胶价"}
_TIME = r"短期内?|短线|中长期|长期|中期|后市|后期|后续|未来|近期|本周|下周"
_PRE = rf"(?:因而|从而|因此|综合来看|综合判断|对于|对|我们认为|{_TIME}|{_FORECAST})"
_PREMISE = re.compile(
    r"供给|供应|供需|需求|消费|基本面|库[存容]|累库|去库|现货货源|产能|增产|产量|检修|减产|投产|复产|订单|出栏|季节性|进口|成本|运力|天气|停产|负荷|开工|采[购买]|发运|到港|排产|过剩|补库|交割|资金|降息|通胀|收储|品位"
)
_MKT = re.compile(
    r"价|盘面|多空|偏多|偏空|看多|看空|上涨|下跌|反弹|震荡|回调|反转|托底|估值|承压|强势|弱势|上行空间|下行空间|上方|下方|下挫|提振|行情|见顶|见底|利多|利空|走势|反套|正套|支撑|压制|跟随"
)
_SIDE = re.compile("|".join(f"(?P<{k}>{p})" for k, p in _STATE.items()))
_FORBIDDEN = re.compile(
    r"相比|弱于|强于|相对价值|套利|基差|贴水|升水|价差|月差|加工费|利润|估值|期权|切换|国外|外盘|预期差|之一|有待|建议|交易策略|提示|止损|止盈|分歧|历史回顾|届时若"
)
_SPEECH = re.compile(
    r"传闻|据悉|调查显示|市场担心|市场普遍|外界|厂家称|预计值|市场交易|多头认为|有人认为|风险提示"
)
_TITLE = re.compile(r"^(?:行情研判|观点|后市展望|核心观点|整体来看|综合来看|展望)[:：]")
_QUAL = re.compile(
    r"(?:虽|即使|即便|反之|如果|除非|一方面|另一方面|但若|当.{1,25}时|不排除|有待|能否|一旦|难以)"
)
_END = r"(?:为主|为主导|可能性较大|的可能性较大|的格局|格局|趋势|的走势|走势|态势|对待|看待)?"
_TARGET_BLOCK = re.compile(
    r"原料|铜矿|铝土矿|电池片|工业母机|终端制品|替代品|副产品|期权|指数基金|硅片|铜杆|铝棒|再生铝"
)
_IMP = {"up": "bullish", "down": "bearish", "range": "range", "flat": "neutral"}


@lru_cache(maxsize=256)
def _head(target):
    owner = physical.owner(target).pattern
    noun = rf"(?:{owner})(?:{_PRICE})?|(?:{_PRICE})"
    if target in _ALIAS:
        noun += "|" + _ALIAS[target]
    modal = rf"(?:{_FORECAST}|依旧|依然|仍然|仍|继续|多以|维持|延续|保持|以|整体|主要|大致|或以|预计以|呈现|以偏|大概率|概率较高)"
    return re.compile(
        rf"(?P<before>(?:{_PRE}){{0,4}})(?P<subject>{noun})?"
        rf"(?P<after>(?:(?:{_TIME})|{modal}){{0,5}})(?P<move>{_SIDE.pattern}){_END}",
        re.I,
    )


def _premise(clause, target):
    if metrics._PAST_PRICE.fullmatch(clause):
        return not (set(detect_page_products({"text": clause})) - {target})
    return bool(
        _PREMISE.search(clause)
        and not _MKT.search(clause)
        and not (set(detect_page_products({"text": clause})) - {target})
    )


def _verdict(clause, target):
    m = _head(target).fullmatch(clause)
    if not m:
        return None
    name = m["subject"] or ""
    explicit = name == _ALIAS.get(target) or bool(name and physical.owner(target).match(name))
    side = next(k for k in _STATE if m[k] is not None)
    cue = m["before"] + m["after"]
    periods = set(re.findall(_TIME, cue))
    if len(periods) > 1 or _PAST.search(cue):
        return None
    period = next(iter(periods), None)
    opinion = bool(re.search(r"看待|对待|看多|看空", m[0]))
    forward = bool(
        opinion
        or period
        and period not in {"近期", "本周"}
        or re.search(_FORECAST, cue)
        or re.search(r"以.{1,12}为主$", clause)
    )
    return {
        "subject": name,
        "explicit": explicit,
        "direction": side,
        "implication": _IMP[side],
        "period": period,
        "forward": forward,
        "opinion": opinion,
        "move": m["move"],
        "literal": clause,
    }


def _parse(text, target):
    if (
        not 4 <= len(text) <= 460
        or _FORBIDDEN.search(text)
        or _SPEECH.search(text)
        or _ATTRIBUTION.search(text)
        or physical._ORDER.search(text)
        or _QUAL.search(text)
        or _CONDITION_CUE.search(text)
        or _CONTRACT.search(text)
        or _AMBIGUOUS_MARKET.search(text)
        or _TARGET_BLOCK.search(text)
    ):
        return None
    clauses = [c for c in _DELIM.split(_TITLE.sub("", text)) if c]
    if not clauses:
        return None
    verdict = _verdict(clauses[-1], target)
    lead = clauses[:-1]
    if not verdict or not lead and not verdict["subject"]:
        return None
    frame = _TIME_FRAME.fullmatch(lead[0]) if lead else None
    if frame:
        if verdict["period"] and verdict["period"] != frame["period"]:
            return None
        verdict["period"] = frame["period"]
        if frame["period"] not in {"本周", "近期"}:
            verdict["forward"] = True
        lead = lead[1:]
    if len(lead) > 8 or not all(_premise(c, target) for c in lead):
        return None
    return verdict


def surface(row, products=None):
    evidence = row.get("evidence") or {}
    target = _target(row)
    if (
        not _eligible(row)
        or row.get("condition_text")
        or target not in PRODUCT_CATALOG
        or evidence.get("source_kind") not in _NATIVE
        or not evidence.get("bboxes")
    ):
        return "outside_terminal_market_outlook", None
    quote = _text(row.get("quote"))
    if not _SIDE.search(quote):
        return "no_terminal_market_signal", None
    selected = _parse(quote, target)
    summary = _parse(_text(row.get("statement")), target)
    if (
        not selected
        or not summary
        or selected["direction"] != summary["direction"]
        or not selected["forward"]
    ):
        return "terminal_assessment_not_corresponding", None
    return "candidate", selected


def analyze(row, page, physical_page, products=None):
    reason, initial = surface(row, products)
    if not initial:
        return reason, None
    target = _target(row)
    resolved = metrics.evidence_window(row, page, physical_page, target)
    if not resolved:
        return "terminal_assessment_source_not_closed", None
    literal, bound, archived, layout = resolved
    text = _text(literal)
    final = _parse(text, target)
    if (
        not final
        or not final["forward"]
        or any(initial[k] != final[k] for k in ("subject", "direction", "literal"))
    ):
        return "terminal_assessment_changed_in_context", None
    if not final["explicit"]:
        scope = metrics.owner_scope(row, page, physical_page, products, target, literal, bound, layout)
        if not scope:
            return "terminal_assessment_owner_unproved", None
    else:
        scope = {"scope": "named_in_terminal_outlook", "product": target, "page_number": row["page_number"]}
    period = final["period"]
    old = _text(row.get("horizon_text"))
    if old and old != period and not re.fullmatch(_FORECAST, old):
        return "terminal_assessment_horizon_unproved", None
    # An author's directional bias carries sentiment. Only a stated market
    # movement gets a price_direction.
    side = None if final["opinion"] else final["direction"]
    level = (
        "high"
        if final["move"].startswith("高位")
        else "low"
        if final["move"].startswith("低位")
        else "unknown"
    )
    fields = {
        "statement": text,
        "quote": literal,
        "subject": final["subject"] or target,
        "topic_slot": "other" if final["opinion"] else "price",
        "stance_type": "fundamental_driver" if final["opinion"] else "price_outlook",
        "price_direction": side,
        "price_implication": final["implication"],
        "price_level": level,
        "metric_direction": side or "unknown",
        "direction": side or "unknown",
        "condition_text": None,
        "horizon_text": period,
        "horizon_bucket": physical._BUCKETS.get(period, "unspecified"),
        **retained_driver_fields(row, text, assessment=final["literal"]),
    }
    levels = {k for k, pattern in physical._QUALITIES.items() if pattern.search(final["literal"])}
    fields["conviction"] = next(iter(levels)) if len(levels) == 1 else "unknown"
    return "original_terminal_outlook", {
        "rule_version": VERSION,
        "fields": fields,
        "semantics": final,
        "product_scope": scope,
        "source_evidence": bound,
        "archived_evidence": archived,
        "layout": layout,
        "admission": False,
    }
