"""Identify a price outlook whose second clause limits the size of its stated move."""

import re

from .bound_interval_claim import _window
from .historical_comparison_scope_revision import _verify_native_span
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import compact_text

VERSION = "limited-price-outlook-v2"
DIAGNOSTIC = "negated_direction_contradicts_quote"
PERIOD = {"短期": "short_term", "近期": "short_term", "中期": "medium_term", "长期": "long_term"}
_DIRECTIONS = {"up": ("偏强", "上(?:行|涨)", "bullish"), "down": ("偏弱", "下(?:行|跌)", "bearish")}


def surface(row):
    target, direction = row.get("target_product"), row.get("price_direction")
    if (row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [DIAGNOSTIC]
            or row.get("kind") not in {"forecast", "viewpoint"} or row.get("stance_type") != "price_outlook"
            or row.get("topic_slot") != "price" or row.get("assertion_role") != "forecast_or_view"
            or row.get("attribution_kind") != "author" or direction not in _DIRECTIONS or target not in PRODUCT_CATALOG):
        return None
    wording, cap, _ = _DIRECTIONS[direction]
    horizon = r"短期|近期|中期|长期"
    pattern = re.compile(
        rf"(?P<modal>预计|预期)?(?P<before>{horizon})?(?P<instrument>{re.escape(target)}(?:价格|期价|价)?)"
        rf"(?P<after>{horizon})?(?:总体|整体)?(?P<motion>{wording})(?:为主|运行)?"
        rf"[,，]?但(?:预计)?(?:进一步)?(?P<limit>{cap}(?:的)?空间有限)。"
    )
    match = pattern.fullmatch(_text(row.get("quote")))
    if match and not (match["before"] and match["after"]):
        return match.groupdict()
    return None


def field_gaps(row, outlook):
    """The evidence for the direction cannot establish extra claims in the extraction."""
    target, direction = row["target_product"], row["price_direction"]
    q = _text(row["quote"])
    gaps = []
    if _text(row.get("statement")) != q:
        gaps.append("statement")
    if row.get("subject") not in {target, outlook["instrument"], target + "价格"}:
        gaps.append("subject")
    if (row.get("direction") != direction or row.get("metric_direction") not in {"unknown", direction}
            or row.get("price_implication") != _DIRECTIONS[direction][2]):
        gaps.append("direction_fields")
    if row.get("attribution_name"):
        gaps.append("attribution_name")
    period = outlook["before"] or outlook["after"]
    if row.get("horizon_text") != period or row.get("horizon_bucket") != PERIOD.get(period, "unspecified"):
        gaps.append("horizon")
    # The extraction contract assigns 预计/偏 to moderate. A bound on the magnitude
    # of the move is not itself an uncertainty qualifier like 或 or 可能.
    if row.get("conviction") != "moderate":
        gaps.append("conviction")
    # This grammar covers a price forecast and its magnitude. Even an exact
    # substring ("短期偏强") cannot establish a separate causal driver.
    if row.get("driver_tags"):
        gaps.append("driver_tags")
    if (any(row.get(key) for key in ("condition_text", "horizon_start", "horizon_end", "contract", "entry_zone",
                                     "stop_loss", "target_zone", "long_leg", "short_leg"))
            or row.get("strategy_action") != "none" or row.get("price_level") not in {None, "unknown"}):
        gaps.append("trade_or_conditional_scope")
    return gaps


def prove(row, page, physical):
    outlook = surface(row)
    number = row.get("page_number")
    if not outlook or page.get("page_number") != number or physical.number + 1 != number or physical.rotation:
        return None
    evidence = row.get("evidence")
    if not evidence or _proof(row, page, evidence) != evidence:
        return None
    window = _window(row, evidence, page)
    if not window:
        return None
    # Require an actual sentence break just before the forecast, not the edge of a PDF block.
    quote = _text(row["quote"])
    matched = _text(evidence.get("matched_text"))
    prefix, _, _ = matched.partition(quote)
    if not prefix.endswith(("。", "！", "？", "!", "?")):
        return None
    source = compact_text(physical.get_text())
    crop = _verify_native_span(physical, {"evidence": evidence, "source_span": row["quote"]})
    if not crop or compact_text(crop) != compact_text(evidence["matched_text"]) or source.count(compact_text(row["quote"])) != 1:
        return None
    return {
        "rule_version": VERSION, "outlook": outlook, "source_quote": row["quote"], "page_number": number,
        "native_crop": crop, "evidence": evidence, "other_unproved_fields": field_gaps(row, outlook),
    }
