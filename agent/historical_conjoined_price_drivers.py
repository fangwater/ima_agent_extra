"""Source-bound fundamental claims sharing a named price and profit predicate."""

import re

from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_single_fundamental_view import _author_anchor
from .historical_view_fields import _author_forecast, _proof, _text
from .luna_digest_v2_router import detect_page_products
from .view_driver_cells import _ROW_TARGETS

VERSION = "historical-conjoined-price-drivers-v2"
DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
_END = re.compile(r"[。！？!?]")
_PERIODS = {"": "unspecified", "短期": "short_term", "中期": "medium_term", "长期": "long_term"}
_NEGATION = re.compile(r"但|不过|然而|尽管|除非|若|一旦|如果|未必|不再|不一定|仍未|转述|报道称|表示|认为|建议")
_PAIR = r"(?P<metric>利润|盈利空间|毛利率)[和及与](?P<market>价格|期价|期货价格|现货价格|盘面)"
_EFFECT = r"(?P<effect>承压|承压运行|受到支撑|获得支撑)"


def _own_names(target):
    return {name for name, product in _ROW_TARGETS.items() if product == target}


def _parts(full, aliases):
    expanded = "|".join(re.escape(name) for name in sorted(aliases, key=lambda name: (-len(name), name)))
    return re.search(
        rf"(?:^|(?<=[，,]))(?P<period>短期|中期|长期)?(?P<owner>{expanded}){_PAIR}"
        rf"(?P<time>短期|中期|长期)?(?P<qualifier>(?:也|仍|继续|持续|相对|或将|可能|预计|有望|将){{0,4}}){_EFFECT}$",
        full, re.IGNORECASE,
    )


def _inventory_context(prefix, names, measure):
    subject = "|".join(re.escape(name) for name in sorted(names, key=lambda name: (-len(name), name)))
    # Require the inventory observation to name its own product and end before
    # the shared price predicate. Multi-clause causal scope needs separate proof.
    observation = re.fullmatch(
        rf"(?P<owner>{subject})(?P<time>短期|中期|长期)?"
        r"(?P<state>(?:总)?库存压力(?:仍|持续)?(?:较大|偏大|加大)|"
        r"(?:仍|持续)?累库)[，,]",
        prefix, re.IGNORECASE,
    )
    if observation and measure in {"unknown", "loose_or_build"}:
        return observation["time"] or "", observation.group(0).rstrip("，,")
    return None


def analyze(row, evidence, page, pages):
    if (
        row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [DIAGNOSTIC]
        or row.get("topic_slot") not in {"cost_profit", "inventory"} or not _author_forecast(row)
        or row.get("page_number") != page.get("page_number")
        or (pages is not None and pages.get(page.get("page_number")) != page)
    ):
        return "unsupported_row", None
    target = _ROW_TARGETS.get(_text(row.get("target_product")).casefold())
    names = _own_names(target)
    quoted = _text(row.get("quote")).rstrip("。")
    if not target or not names or not _parts(quoted, names):
        return "quote_not_named_shared_predicate", None
    original = _proof(row, page, evidence)
    if not original or not original["source_kind"].startswith("native_"):
        return "original_quote_binding_unproved", None
    raw = _text(original["matched_text"])
    if raw.count(quoted) != 1:
        return "ambiguous_quote", None
    before, _, after = raw.partition(quoted)
    if not after.startswith("。"):
        return "quote_has_unresolved_continuation", None
    beginning = _END.split(before)[-1]
    sentence = beginning + quoted
    pair = _parts(sentence, names)
    if (
        not pair or _NEGATION.search(sentence)
        or set(detect_page_products({"text": sentence})) != {target}
        or re.match(r"。(?:但|不过|然而|除非|前提)", after)
    ):
        return "conflicting_or_incomplete_source_sentence", None
    interval = [part for part in (pair["period"], pair["time"]) if part]
    direction = "unknown"
    inventory_observation = None
    if row["topic_slot"] == "inventory":
        context = _inventory_context(sentence[:pair.start()], names, row.get("metric_direction"))
        if not context:
            return "inventory_claim_lacks_complete_named_context", None
        source_period, inventory_observation = context
        direction = "loose_or_build"
        if source_period:
            interval.append(source_period)
    elif beginning or row.get("metric_direction") not in {"unknown", row.get("price_direction")}:
        return "profit_context_has_other_claims", None
    if len(set(interval)) > 1:
        return "conflicting_horizons", None
    period = next(iter(interval), "")
    if _text(row.get("horizon_text")) != period or row.get("horizon_bucket") != _PERIODS[period]:
        return "structured_horizon_not_proved", None
    implications = ("bearish", "down") if "承压" in pair["effect"] else ("bullish", "up")
    if row.get("price_implication") not in {implications[0], "unknown"} or row.get("price_direction") != implications[1]:
        return "stored_direction_conflicts_with_source", None
    byline = _author_anchor(row.get("attribution_name"), pages or {page["page_number"]: page})
    if byline is None:
        return "attribution_not_proved", None
    literal = _literal_span(sentence + "。", page)
    proof = _proof({**row, "quote": literal}, page) if literal else None
    if not proof or not set(original["block_ids"]) <= set(proof["block_ids"]):
        return "complete_sentence_geometry_unproved", None
    return "proved", {
        "rule": "shared_named_profit_and_price_predicate", "rule_version": VERSION, "evidence": proof,
        "fields": {
            "statement": literal.replace("\n", ""), "quote": literal, "direction": "unknown",
            "metric_direction": direction, "price_direction": None, "price_implication": implications[0],
            **retained_driver_fields(row, sentence),
        },
        "source_proof": {"owner": target, "metric": pair["metric"], "market": pair["market"],
                         "shared_qualifier": pair["qualifier"], "shared_predicate": pair["effect"],
                         "inventory_observation": inventory_observation,
                         "original_binding": original, "author_anchor": byline},
    }


def decision(row, evidence, page, pages):
    return analyze(row, evidence, page, pages)[1]
