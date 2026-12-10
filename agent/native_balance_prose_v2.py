"""Read a stated supply-demand balance or physical level independently of price."""

import re

from . import native_physical_prose_v2 as prose
from .historical_driver_fields import retained_driver_fields
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_direction_claims import _continues_previous_page
from .native_driver_eligibility import eligible_state
from .historical_explicit_price_conclusions import _proven_quote, _table_contaminated
from .native_scope_binding import product_scope
from .native_metric_clause_v2 import _layout_receipt
from .native_watermarked_text import native_literal_lines

VERSION = "native-physical-balance-and-level-v2"
_METRIC = r"供需(?:平衡表|结构|格局|基本面|面)?|基本面|供应(?:端|面|格局)?|供给(?:端|面)?|需求(?:端|面)?|消费(?:端|面)?|库存|仓单|存栏|货源|产量|产能|开工(?:负荷|率)?|排产|到港量?|进口量?|订单|利润|成本"
_STATE = r"供过于求|供不应求|紧平衡|宽平衡|宽松|偏松|过剩|紧张|偏紧|短缺|偏强|偏弱|分化|双弱|双强|两弱|两旺|双增|双降|错配|平衡|改善|转弱|承压|充裕|充足|偏低|偏高|高位|低位|正常水平|中性|疲软|不振|强劲|低迷|旺盛|偏淡|淡季|旺季"
_BRIDGE = r"的|端|面|方面|水平|预期|整体|表现|略显|偏|延续|总体|总体上|阶段性|季节性|处于|处在|仍处于|保持|维持|预计|依旧|延续|仍然|相对|有所|再度|结构性|长期|中期|短期|当前|高于|低于|略|将|或|仍|较|尚|是"
_TYPED = re.compile(rf"(?P<metric>{_METRIC})(?:{_BRIDGE}){{0,5}}(?P<state>{_STATE})")
_PAIRED = re.compile(r"供(?:强需弱|弱需强|增需减|减需增|需两旺|需双[强弱增降]|大于求|不应求|过于求)")
_RAW_MARKET = re.compile(r"基差|成本支撑|近强远弱|近弱远强|强预期弱现实|升水|贴水|重心|下方|上方|上行空间|下行空间|多头|空头|多单|空单|对冲|利好|利空|盘中|现货(?:弱稳|偏强|偏弱|坚挺|疲软)|格局或难改|期指出现|趋势[偏向]|[上下]行驱动|影响行情|炒作|估值|抗跌|筑底|反转|偏空|偏多|投资建议|策略")
_LEVEL = re.compile(r"高位|低位|中高位|中低位|中位")
_QUALIFIED = re.compile(r"若|如果|一旦|反之|否则|在.{2,45}情况下|不排除|除非|相比|相较|取决于")
_TOPICS = {"supply", "demand", "inventory", "cost_profit", "other"}


def _states(text):
    return [(m["metric"], m["state"]) for m in _TYPED.finditer(text)] + [
        ("供需", m.group()) for m in _PAIRED.finditer(text)]


def _equivalent(a, b):
    groups = ({"供过于求", "过剩", "供大于求"}, {"宽松", "偏松"}, {"供应端", "供应", "供应面", "供给", "供给端"},
              {"基本面", "基本面格局"}, {"偏低", "低位"}, {"偏高", "高位"})
    return a == b or any(a in g and b in g for g in groups)


def _agrees(source, summary):
    return bool(summary) and all(
        any(_equivalent(metric, head) and _equivalent(state, value) for head, value in source)
        for metric, state in summary
    )


def _unsupported_levels(text):
    for m in _LEVEL.finditer(text):
        # An unqualified 'high' can still be an implicit price judgment.
        lead = text[max(0, m.start()-20):m.end()]
        if not re.search(rf"(?:{_METRIC})(?:{_BRIDGE}){{0,5}}{re.escape(m[0])}$", lead):
            if not re.match(rf"(?:{_METRIC})", text[m.end():]):
                return True
    return False


def surface(row, products=None):
    if (not eligible_state(row) or row.get("topic_slot") not in _TOPICS or
            row.get("stance_type") != "fundamental_driver" or row.get("attribution_kind") != "author" or
            row.get("assertion_role") != "forecast_or_view" or row.get("strategy_action") not in (None, "none") or
            any(row.get(k) for k in ("contract","entry_zone","stop_loss","target_zone","long_leg","short_leg","horizon_start","horizon_end","condition_text"))):
        return "outside_physical_balance_scope", None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    quote, statement = _text(row.get("quote")), _text(row.get("statement"))
    bound = row.get("evidence") or {}
    if (target not in PRODUCT_CATALOG or bound.get("source_kind") not in prose._NATIVE
            or not bound.get("bboxes") or not 5 <= len(quote) <= 360):
        return "unbound_physical_balance", None
    window = prose._sentence(bound.get("matched_text") or "", quote)
    literal = _text(window[0]) if window else quote
    if not window and (len(quote) > 100 or re.search(r"[。！？!?].|[，,、：:]$", quote)
                       or _text(bound.get("matched_text")).count(quote) != 1):
        return "open_physical_balance_sentence", None
    joined = literal + "。" + statement
    if (re.match(r"^(?:调预期|降预期|端来看|度有所|幅扩大|面宽松|方承压)[，,；;]", literal)
            or prose._MARKET.search(joined) or _RAW_MARKET.search(joined) or prose._SOURCE.search(joined)
            or _QUALIFIED.search(joined) or prose._SCOPE_OR_WATCH.search(joined)
            or prose._DEPENDENT.search(literal) or _unsupported_levels(literal)
            or set(detect_page_products({"text": literal})) - {target}):
        return "has_other_market_or_condition", None
    source, summary = _states(literal), _states(statement)
    typed = bool(source and summary and _agrees(source, summary))
    # Whole-prose recognition normally requires an empty price level. Independently
    # establish that the printed level belongs to the physical metric. Unqualified
    # highs or lows and separate price predicates never reach this branch.
    if not typed and not summary and row.get("price_level") in ("middle", "high", "low") and row["topic_slot"] in prose._METRICS:
        reading = prose._reading(literal, row["topic_slot"], target, row)
        summarized = prose._metric_readings(statement, row["topic_slot"])
        if reading and summarized:
            stated = {(x["carrier"], x["direction"]) for x in reading["readings"]}
            typed = all((x["carrier"], x["direction"]) in stated for x in summarized)
    if not typed:
        return "physical_state_not_owned_by_both_texts", None
    return "surface_candidate", {"target": target, "literal": window[0] if window else row["quote"],
                                "requires_layout": not window, "source_states": source,
                                "summary_states": summary}


def analyze(row, page, physical, products=None):
    reason, parsed = surface(row, products)
    if not parsed:
        return reason, None
    bound = _proven_quote(row, page, physical)
    if not bound or _table_contaminated(bound, page):
        return "physical_state_source_not_bound", None
    literal = parsed["literal"]
    text = _text(literal)
    archived = bound
    source_quote = row["quote"]
    if text.rstrip("。！？!?") != _text(source_quote).rstrip("。！？!?"):
        # Only extend the same physical claim from its routed source block.
        # An extracted fragment must already contain the indicator and state.
        if not _agrees(_states(_text(source_quote)), parsed["summary_states"]):
            return "physical_state_not_present_in_original_fragment", None
        source_quote = literal
        rebound = _proof({**row, "quote": literal}, page)
        if (not rebound or not set(rebound["block_ids"]) <= set(archived["block_ids"])
                or _table_contaminated(rebound, page)):
            return "expanded_physical_state_not_bound", None
        bound = _proven_quote({**row, "quote": literal, "evidence": rebound}, page, physical)
        if not bound:
            return "expanded_physical_state_not_bound", None
    physical_text = _text(physical.get_text())
    if physical_text.count(text) != 1:
        return "physical_state_not_unique", None
    before, _, after = physical_text.partition(text)
    layout = None
    if prose._DEPENDENT.search(after):
        return "physical_state_continues", None
    independent_start = (before and (before[-1] in "。！？!?" or re.search(r"(?:基本面|供应|需求|库存|逻辑分析)[:：]$", before))
                         or not before and not _continues_previous_page(physical))
    if not independent_start or parsed["requires_layout"]:
        glyphs = native_literal_lines(physical, bound, literal)
        layout = glyphs and _layout_receipt(physical, bound, literal, glyphs, parsed["target"])
        if not layout:
            return "physical_state_source_context_open", None
    if prose._SOURCE.search(re.split(r"[。！？!?]", before.rstrip("。！？!?"))[-1]):
        return "physical_state_source_attribution_unclear", None
    scope = product_scope({**row, "quote": source_quote, "evidence": bound}, page, physical, products)
    if not scope:
        return "physical_state_product_unproved", None
    target = parsed["target"]
    horizon = row.get("horizon_text")
    horizon = horizon if horizon and _text(horizon) in text and prose._TIME.fullmatch(_text(horizon)) else None
    subject = row.get("subject")
    fields = {"quote": source_quote, "subject": subject if subject and _text(subject) in text else target,
              "statement": text, "direction": "unknown", "metric_direction": "unknown", "price_direction": None,
              "price_level": "unknown", "price_implication": "unknown", "horizon_text": horizon,
              "horizon_bucket": prose._HORIZON.get(_text(horizon), "unspecified"), "condition_text": None,
              **retained_driver_fields(row, text)}
    if row["topic_slot"] in prose._METRICS:
        reading = prose._reading(literal, row["topic_slot"], target, row)
        if reading:
            fields["metric_direction"] = reading["direction"]
    return "source_bound_candidate", {"fields": fields, "rule_version": VERSION, "admission": False,
                                      "source_evidence": bound, "archived_evidence": archived, "physical_state": parsed, "product_scope": scope,
                                      "layout_boundary": layout}
