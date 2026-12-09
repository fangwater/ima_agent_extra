"""Product-bound non-price predicates recovered from archived report prose."""

import re
from decimal import Decimal

from .historical_view_fields import _author_forecast, _proof, _text
from .luna_digest_v2_contract import _resolve_single_symbol
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS

VERSION = "historical-non-price-clauses-v1"
_DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
_BOUNDARY = r"[。！？!?；;]"
_FEE = r"(?:主力)?(?:盘面|现货)?加工费"
_MARKER = re.compile(r"若|如果|一旦|预计|称|表示|认为|转述|援引|据|引自|[“”「」]")


def _symbols(target):
    canonical = PRODUCT_SYNONYMS.get(target, target)
    if canonical not in PRODUCT_CATALOG:
        return set()
    surfaces = {target, canonical}
    symbol = _resolve_single_symbol(canonical)
    if symbol:
        surfaces.add(symbol.upper())
    return surfaces


def _range(text, surfaces):
    symbols = "|".join(re.escape(x) for x in sorted(surfaces, key=lambda s: (-len(s), s)))
    number = r"\d+(?:\.\d+)?"
    match = re.fullmatch(
        rf"(?:预计)?(?P<target>{symbols})(?P<fee>{_FEE})(?:预计在|预计维持在|将在|将维持在)"
        rf"(?P<lower>{number})(?:至|到|-)(?P<upper>{number})(?:元/吨|元/公吨)(?:的)?(?:区间|范围)"
        rf"(?:内)?(?:运行|波动|震荡)", text,
    )
    if not match:
        return None
    lower, upper = Decimal(match["lower"]), Decimal(match["upper"])
    if not lower < upper:
        return None
    return lower, upper, match["fee"]


def _bound_fee_subclause(proof, quote):
    source = _text(proof.get("matched_text"))
    if source.count(quote) != 1:
        return False
    before, _, after = source.partition(quote)
    prefix = re.split(_BOUNDARY, before)[-1]
    # These duplicate strategy labels attach a preceding instrument pair to
    # its own sentence. The next named predicate still supplies its own target.
    if prefix and not (
        re.fullmatch(r"[A-Z]{1,3}单边同[A-Z]{1,3}[:：]", prefix)
        and not _MARKER.search(prefix)
    ):
        return False
    if not after or re.match(_BOUNDARY, after):
        return True
    return bool(re.match(r"[，,](?:关注|留意)(?:区间)?(?:上沿|下沿)[^。！？；]{0,18}机会[。！？]?$", after))


def decision(row, evidence, page, pages):
    if (
        row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [_DIAGNOSTIC]
        or row.get("topic_slot") != "cost_profit" or not _author_forecast(row)
        or row.get("page_number") != page.get("page_number")
        or (pages is not None and pages.get(page["page_number"]) != page)
        or row.get("direction") != "range" or row.get("metric_direction") != "range"
        or row.get("price_direction") != "range" or row.get("price_implication") != "range"
        or row.get("horizon_bucket") != "unspecified" or row.get("horizon_text")
    ):
        return None
    target = row.get("target_product") or ""
    surfaces = _symbols(target)
    quote = _text(row.get("quote")).rstrip("。")
    statement = _text(row.get("statement")).rstrip("。")
    if not surfaces or not quote:
        return None
    original = _range(quote, surfaces)
    normalized = _range(statement, surfaces)
    if not original or original != normalized:
        return None
    subject = _text(row.get("subject"))
    if subject not in surfaces and not any(re.fullmatch(re.escape(alias) + _FEE, subject) for alias in surfaces):
        return None
    proof = _proof(row, page, evidence)
    if not proof or not _bound_fee_subclause(proof, quote):
        return None
    return {
        "fields": {"price_direction": None, "price_implication": "unknown"}, "evidence": proof,
        "rule": "named_processing_fee_band", "rule_version": VERSION,
    }
