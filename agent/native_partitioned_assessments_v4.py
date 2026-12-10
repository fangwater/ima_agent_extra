"""Recover one independently scoped assessment from an intact native quote."""

import re

from . import native_market_families_v3 as families
from . import native_market_prose_v2 as prose
from . import native_price_relations_v4 as relations
from . import native_terminal_outlooks_v4 as terminal
from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import _table_contaminated
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import detect_page_products

VERSION = "native-partitioned-assessments-v4"
_BOUNDARY = re.compile(r"[。！？!?；;]")
_DEPENDENT = re.compile(r"^(?:并且|同时|也|仍|亦|则|从而|因此|所以|综上|不过|但|而|反之|否则|另一方面|前者|后者)")
_ALTERNATIVE = re.compile(r"另外一种|另一情形|否则|反之|情景|两种情况|对应情形")
_EXCLUDED = re.compile(
    r"正套|反套|套利|月差|跨期|跨品种|期限结构|价差|基差|贴水|升水|加工费|价格区间|"
    r"近月|远月|外盘|内盘|海外价格|海外市场|海外盘面|进口利润|交易机会|仓位|多头头寸|空头头寸|"
    r"阻力位|支撑位|关注[0-9.,，-]+元|择机|买多|卖空"
)
_VIEW = re.compile(
    r"价格|报价|走势|行情|盘面|期价|[猪油糖铝铜锌铅锡镍蛋枣果煤]价|估值|"
    r"利空|利多|偏多|偏空|看多|看空|承压|止跌|见顶|易涨难跌|易跌难涨|"
    r"上行空间|下行空间|反弹空间|回调空间|托底|提涨|支撑|压制|走强|走弱|"
    r"上涨|下跌|上行|下行|企稳|持稳|震荡|反弹|回落|偏强|偏弱"
)
# A physical quantity changing is contextual. This exception requires a
# complete metric clause without any price vocabulary or relative qualifier.
_METRIC = re.compile(
    r"[^，,。；;]{0,30}(?:库存|订单|开工率?|发运|到港|利润率|产量|出货|出栏|"
    r"供给|供应|需求|消费|产能|排产|进口量|出口量)(?:预计|持续|整体|或将|或|将|明显|小幅|"
    r"进一步|有所|继续|仍|较|环比|同比){0,6}"
    r"(?:走强|走弱|持稳|上涨|下跌|高位震荡|低位震荡|偏强|偏弱|企稳|反弹|回落)"
)
_PRICE_MARK = re.compile(r"价格|报价|盘面|期价|[猪油糖铝铜锌铅锡镍蛋枣果煤]价|利多|利空|看多|看空|反套|正套")
_MARKET_RE = re.compile(r"现货|期货|期价|盘面|绝对[价格值]+")
_INLINE_BOUNDARY = re.compile(
    r"[，,](?=(?:而|但|不过)(?:短期|中期|中长期|远期|长期|后市)|"
    r"(?:短期|中期|中长期|远期|长期)(?:来看|而言))"
)
_PAST_MARKET = re.compile(r"(?:上周|昨日|昨夜|盘中|收盘|本周以来|截至|已经)[^。；;]{0,85}(?:收涨|收跌|上涨|下跌|反弹|回落|震荡|走强|走弱)")
_SOURCE_SIGNAL = re.compile(
    r"震荡偏强|震荡偏弱|偏强震荡|偏弱震荡|强势运行|弱势运行|偏强运行|偏弱运行|"
    r"承压回落|承压下行|承压下跌|承压走弱|反弹|回落|上涨|下跌|偏强|偏弱|走强|走弱|"
    r"上行|下行|震荡|持稳|企稳|支撑|托底|压制|承压|利多|利空|提振|压力|阻力|抬升|"
    r"受限|有限|不大|减弱|增强|上移|下移|波动|平稳"
)


def _named(text):
    return set(detect_page_products({"text": text}))


def _pieces(text):
    return [piece for sentence in _BOUNDARY.split(text.rstrip(prose._END))
            for piece in _INLINE_BOUNDARY.split(sentence) if piece]


def _market(priced):
    scopes = _MARKET_RE.findall(priced)
    return tuple(sorted({"期货" if word in {"期价", "盘面"} else
                         "绝对价格" if word.startswith("绝对") else word for word in scopes}))


def _looks_like_assessment(text):
    return bool(_VIEW.search(text) and (_PRICE_MARK.search(text) or not _METRIC.fullmatch(text)))


def _blocked(text):
    return any(pattern.search(text) for pattern in (
        _EXCLUDED, _ALTERNATIVE, prose._TRADE, prose._CONTRACT, prose._ATTRIBUTION,
        prose._AMBIGUOUS_MARKET,
    ))


def _normalized(reading, text, *, relation=False, terminal_read=False):
    literal = reading["literal"]
    priced = reading.get("priced", reading.get("subject")) or ""
    if terminal_read:
        direct = not reading["opinion"]
        pulse = reading["move"]
    else:
        direct = reading["kind"] in {"price_judgment", "direction", "market_center", "follows_cost"}
        pulse = reading.get("pulse")
    # Modal strength and movement wording remain verbatim in the original
    # statement. For alignment retain a movement atom as well as its sign.
    if not pulse:
        matches = _SOURCE_SIGNAL.findall(literal)
        pulse = matches[-1] if matches else None
    if relation and reading["kind"] in {"upside_bound", "downside_bound", "follows_cost"}:
        pulse = literal
    return {
        "source": text, "literal": literal, "priced": priced, "pulse": pulse, "direct": direct,
        "market": _market(priced), "direction": reading["direction"] if direct else None,
        "implication": reading["implication"], "period": reading.get("period"),
        "condition": reading.get("condition"), "level": reading.get("price_level", "unknown"),
        "explicit": reading.get("explicit", not reading.get("needs_scope")),
    }


def _read(text, target, *, summary=False):
    if _blocked(text):
        return None
    reads = []
    if item := families._headline(text, target) or families._reading(text, target, headline=summary):
        reads.append(_normalized(item, text))
    if item := prose._unit(text, target):
        reads.append(_normalized(item, text))
    if (item := relations._scope(text, target)) and not item.get("components"):
        reads.append(_normalized(item, text, relation=True))
    if (item := terminal._parse(text, target)) and (item["forward"] or summary):
        reads.append(_normalized(item, text, terminal_read=True))
    if not reads:
        return None
    axes = ("direct", "market", "direction", "implication", "period", "condition", "level")
    if len({tuple(read[key] for key in axes) for read in reads}) != 1:
        return None
    exact = next((read for read in reads if read["explicit"] and read["pulse"]), None)
    return exact or reads[0]


def _without_transition(text):
    # A punctuation-delimited market can start with a contrast marker.
    # Dependent continuations remain unresolved unless that unit prints its
    # own market and the detector below can type the market independently.
    return re.sub(r"^(?:但是|不过|但|而)[，,]?", "", text)


def _focus(quote, statement, target, original_period, original_condition):
    parts = _pieces(quote)
    if not 2 <= len(parts) <= 9 or _blocked(quote) or _blocked(statement):
        return None
    summaries = _pieces(statement)
    if not summaries or not _VIEW.search(statement):
        return None
    tested = [(index, _read(_without_transition(part), target, summary=True))
              for index, part in enumerate(summaries)]
    focused = [(index, reading) for index, reading in tested if reading]
    if len(focused) != 1:
        return None
    (summary_index, summary), = focused
    if any(_looks_like_assessment(clause) or prose._CONDITION_CUE.search(clause)
           for index, part in enumerate(summaries) if index != summary_index
           for clause in prose._CLAUSE.split(part)):
        return None
    summary_owners = _named(statement)
    if not summary["explicit"] and summary_owners - {target}:
        return None
    if not summary["pulse"]:
        return None
    for clause in prose._CLAUSE.split(summaries[summary_index]):
        if summary["condition"] and clause in summary["condition"]:
            continue
        residual = clause.replace(summary["literal"], "", 1)
        if residual and _looks_like_assessment(residual):
            return None
    sources = [(index, _read(_without_transition(part), target)) for index, part in enumerate(parts)]
    def aligns(reading):
        keys = ("direct", "direction", "implication", "condition", "level", "pulse")
        return (all(reading[key] == summary[key] for key in keys)
                and (not summary["market"] or reading["market"] == summary["market"])
                and (not summary["period"] or reading["period"] == summary["period"]))

    matches = [(index, reading) for index, reading in sources
               if reading and reading["explicit"] and aligns(reading)]
    if len(matches) != 1:
        return None
    (index, focal), = matches
    if original_period and original_period != focal["period"] and not re.fullmatch(prose._FORECAST, original_period):
        return None
    if original_condition and original_condition != focal["condition"]:
        return None
    other = []
    for part, (i, reading) in zip(parts, sources):
        if i == index:
            continue
        if prose._CONDITION_CUE.search(part):
            return None
        if reading:
            # A repeated formulation is ambiguous. A differently marked
            # horizon is independent only when both carry their own horizon.
            distinct = reading["explicit"] and focal["period"] and reading["period"] and reading["period"] != focal["period"]
            distinct = distinct or reading["explicit"] and bool(reading["market"] and focal["market"]
                                                                  and set(reading["market"]).isdisjoint(focal["market"]))
            if not distinct:
                return None
            other.append({"index": i, "target": target, "scope": reading})
            continue
        owners = _named(part)
        if len(owners) == 1 and target not in owners:
            owner, = owners
            independent = _read(_without_transition(part), owner)
            if independent and independent["explicit"]:
                if not summary["explicit"] and not summary_owners and aligns(independent):
                    return None
                other.append({"index": i, "target": owner, "scope": independent})
                continue
        if _DEPENDENT.search(part) and i > index:
            return None
        if any(_looks_like_assessment(clause) for clause in prose._CLAUSE.split(part)):
            # An expressly historical foreign-market observation has no
            # forecast ownership. An unlabeled price move remains pending.
            if len(owners) != 1 or target in owners or not _PAST_MARKET.search(part):
                return None
    return {"focus_index": index, "focus": focal, "summary": summary,
            "partitions": parts, "separate_assessments": other}


def surface(row, products=None):
    proof = row.get("evidence") or {}
    target = prose._target(row)
    if (not prose._eligible(row) or target not in PRODUCT_CATALOG
            or proof.get("source_kind") not in prose._NATIVE or not proof.get("bboxes")):
        return "unsupported_partitioned_assessment_row", None
    quote, statement = (_text(row.get(key)) for key in ("quote", "statement"))
    if not (12 <= len(quote) <= 540 and 4 <= len(statement) <= 330
            and (_BOUNDARY.search(quote.rstrip(prose._END)) or _INLINE_BOUNDARY.search(quote))):
        return "no_partitioned_market_prose", None
    selected = _focus(quote, statement, target, _text(row.get("horizon_text")), _text(row.get("condition_text")))
    return ("surface_candidate", selected) if selected else ("partitioned_summary_alignment_unproved", None)


def analyze(row, page, physical, products=None):
    reason, selected = surface(row, products)
    if not selected:
        return reason, None
    archival = relations._fresh_original(row, page, physical)
    if not archival or _table_contaminated(archival, page):
        return "partitioned_original_binding_unproved", None
    quote = row["quote"]
    normalized = _text(quote)
    whole = prose._physical_window(physical, normalized.rstrip(prose._END))
    if not whole:
        return "partitioned_full_sentence_unproved", None
    target = prose._target(row)
    final = _focus(whole, _text(row["statement"]), target, _text(row.get("horizon_text")), _text(row.get("condition_text")))
    if not final or final["focus"] != selected["focus"]:
        return "physical_partition_changes_aligned_assessment", None
    source = archival
    if normalized != whole:
        literal = _literal_span(whole, page)
        bound = _proof({**row, "quote": literal}, page) if literal else None
        if not bound or not set(bound["block_ids"]) & set(archival["block_ids"]):
            return "partitioned_extension_unbound", None
        source = relations._fresh_original({**row, "quote": literal, "evidence": bound}, page, physical)
        if not source or _table_contaminated(source, page):
            return "partitioned_extended_geometry_unproved", None
        quote = literal
    focal = final["focus"]
    if target == "原油" and focal["priced"] == "油价":
        if "原油" not in whole or _named(whole) & {"豆油", "菜油", "棕榈油", "燃料油"}:
            return "partitioned_oil_owner_unproved", None
    if target == "铸造铝合金" and "铸造" not in focal["priced"]:
        return "partitioned_grade_unproved", None
    direction = focal["direction"]
    fields = {
        "quote": quote, "statement": row["statement"], "subject": focal["priced"],
        "topic_slot": "price" if focal["direct"] else "other",
        "stance_type": "price_outlook" if focal["direct"] else "fundamental_driver",
        "price_direction": direction, "metric_direction": direction or "unknown", "direction": direction or "unknown",
        "price_implication": focal["implication"], "price_level": focal["level"], "condition_text": focal["condition"],
        "horizon_text": focal["period"], "horizon_bucket": prose._PERIODS.get(focal["period"], "unspecified"),
        **retained_driver_fields(row, quote, assessment=focal["literal"]),
    }
    return "source_bound_candidate", {"rule_version": VERSION, "admission": False, "fields": fields,
            "source_evidence": source, "archived_evidence": archival, "semantics": {**final, "whole_quote": whole}}
