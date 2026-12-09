"""Identify a price outlook whose second clause limits the size of its stated move."""

import re

from .bound_interval_claim import _literal_span, _window
from .historical_comparison_scope_revision import _verify_native_span
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import bind_quote_to_page, compact_text

VERSION = "limited-price-outlook-v2"
CONFLICT_VERSION = "printed-price-outlook-conflict-v1"
DIAGNOSTIC = "negated_direction_contradicts_quote"
PERIOD = {"短期": "short_term", "近期": "short_term", "中期": "medium_term", "长期": "long_term"}
_DIRECTIONS = {"up": ("偏强", "上(?:行|涨)", "bullish"), "down": ("偏弱", "下(?:行|跌)", "bearish")}
_MACRO_LEAD = re.compile(
    r"(?:美联储|央行|欧洲央行)(?:货币)?政策(?:方向|拐点|路径)(?:尚未|仍未)(?:明确|明朗)[，,]"
    r"(?:原油|能源|商品)价格波动(?:会|将)?(?:持续|继续)?(?:影响|改变)(?:加息|降息|通胀)预期[，,]"
)


def _match_outlook(row, direction):
    target = row.get("target_product")
    if (row.get("kind") not in {"forecast", "viewpoint"} or row.get("stance_type") != "price_outlook"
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


def surface(row):
    if row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]:
        return _match_outlook(row, row.get("price_direction"))
    return None


def different_printed_direction(row):
    """An explicit price instrument and a complete indication of the direction are required."""
    for direction in _DIRECTIONS:
        if direction == row.get("price_direction"):
            continue
        match = _match_outlook(row, direction)
        if match and match["modal"] and match["instrument"] != row["target_product"]:
            return direction, match
    return None


def field_gaps(row, outlook, direction=None):
    """The evidence for the direction cannot establish extra claims in the extraction."""
    target = row["target_product"]
    direction = direction or row["price_direction"]
    q = _text(row["quote"])
    gaps = []
    if _text(row.get("statement")) != q:
        gaps.append("statement")
    if row.get("subject") not in {target, outlook["instrument"], target + "价格"}:
        gaps.append("subject")
    if (row.get("price_direction") != direction or row.get("direction") != direction
            or row.get("metric_direction") not in {"unknown", direction}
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
    return _prove_printed(row, page, physical, surface(row), row.get("price_direction"))


def prove_direction_conflict(row, page, physical):
    found = different_printed_direction(row)
    if found:
        direction, _ = found
        proof = prove_scoped_price_outlook(row, page, physical)
        if proof:
            return {**proof, "rule_version": CONFLICT_VERSION, "printed_direction": direction,
                    "extracted_direction": row.get("price_direction")}
    return None


def prove_scoped_price_outlook(row, page, physical):
    """Check the printed direction independently of both stored price fields."""
    for side in _DIRECTIONS:
        match = _match_outlook(row, side)
        if match and match["modal"] and match["instrument"] != row["target_product"]:
            proof = _prove_printed(row, page, physical, match, side, allow_strategy_context=True)
            if proof:
                return {**proof, "rule_version": CONFLICT_VERSION, "printed_direction": side}
    return None


def _strategy_context(prefix, quote, page, physical):
    headers = list(re.finditer(r"【[^】]{1,12}】", prefix))
    if not headers or headers[-1][0] not in {"【策略观点】", "【策略建议】"}:
        return None
    scoped = prefix[headers[-1].start():]
    if re.search(r"[“”「」『』]|转述|援引|据称|据.{1,16}(?:称|预测|预计)|认为|曾预计|若|如果|假设|一旦|除非", scoped):
        return None
    lead = re.split(r"[。！？!?]", scoped)[-1]
    if not _MACRO_LEAD.fullmatch(lead):
        return None
    if compact_text(physical.get_text()).count(compact_text(scoped + quote)) != 1:
        return None
    checked = {}
    # Include the start of this section so repeated headings do not bind to a neighbor.
    for name, span in (("section_heading", scoped[:len(headers[-1][0]) + 12]),
                       ("complete_sentence", lead + quote)):
        literal = _literal_span(span, page)
        evidence = bind_quote_to_page(literal, page) if literal else None
        if not evidence or not evidence.get("bboxes") or not evidence["source_kind"].startswith("native_"):
            return None
        crop = _verify_native_span(physical, {"source_span": literal, "evidence": evidence})
        if not crop:
            return None
        checked[name] = {"source_span": literal, "evidence": evidence, "native_crop": crop}
    return checked


def _prove_printed(row, page, physical, outlook, direction, *, allow_strategy_context=False):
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
    scope = None
    if not prefix.endswith(("。", "！", "？", "!", "?")):
        scope = _strategy_context(window[1], quote, page, physical) if allow_strategy_context else None
        if not scope:
            return None
    source = compact_text(physical.get_text())
    crop = _verify_native_span(physical, {"evidence": evidence, "source_span": row["quote"]})
    if not crop or compact_text(crop) != compact_text(evidence["matched_text"]) or source.count(compact_text(row["quote"])) != 1:
        return None
    return {
        "rule_version": VERSION, "outlook": outlook, "source_quote": row["quote"], "page_number": number,
        "native_crop": crop, "evidence": evidence, "other_unproved_fields": field_gaps(row, outlook, direction),
        **({"strategy_context": scope} if scope else {}),
    }
