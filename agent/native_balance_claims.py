"""Separate a named product's fundamental assessment from a price forecast."""

from functools import lru_cache
import re

from .native_driver_eligibility import eligible_state
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .physical_observation_scope import _title_anchors
from .luna_digest_v2_router import detect_page_products
from .price_read_protection import UNPROVEN

VERSION = "native-named-fundamental-assessment-v1"
_TIME = {"短期": "short_term", "短期内": "short_term", "本周": "short_term", "下周": "short_term",
         "中期": "medium_term", "长期": "long_term", "长周期": "long_term"}
_EXPECT = r"(?:预计|预期|有望|仍将|或将|可能|预计将|将)"
_MODIFIER = r"整体|总体|依旧|维持|仍然|依然|相对|仍|保持|较为|小幅|稍显|目前|当前|呈现|延续|继续|有所|比较|依旧呈现|偏向"
_END = "。！？!?"
_ATTRIBUTED = re.compile(r'据|称|预计值|调研|市场(?:预期|预计|认为)|表示|指出|认为|转述|多头|空头|[“”「」"]')
_DEPENDENT = re.compile(r"^(?:但|不过|而|然而|所以|因而|故|因此|相应|若|预计.{0,5}价|这|对.{0,8}价)")
_STATE = {"偏弱": "weak", "弱势": "weak", "偏强": "strong", "强势": "strong",
          "宽松": "loose", "偏宽松": "loose", "偏松": "loose", "过剩": "loose", "供过于求": "loose",
          "紧平衡": "tight", "紧张": "tight", "偏紧": "tight", "缺口": "tight", "短缺": "tight",
          "双弱": "both_weak", "两弱": "both_weak", "双强": "both_strong", "两旺": "both_strong",
          "转弱": "weakening", "走弱": "weakening", "趋弱": "weakening", "改善": "improving",
          "好转": "improving", "趋紧": "tightening", "趋松": "loosening", "平衡": "balanced"}


@lru_cache(maxsize=512)
def _pattern(target):
    states = "|".join(sorted(_STATE, key=len, reverse=True))
    periods = "|".join(sorted(_TIME, key=len, reverse=True))
    return re.compile(
        rf"(?:(?:整体而言|综合来看|整体来看|总体来看|总体而言|基本面来看|整体看|综合看)[,，])?"
        rf"(?P<modal>{_EXPECT})?(?P<time>{periods})?(?:来看[,，])?(?P<region>国内|全球|海外)?"
        rf"(?P<owner>{_owner_pattern(target)})?(?:市场|现实|基本面(?=供需))?"
        rf"(?P<subject>基本面|供需(?:基本面|格局|结构|关系|面)?|供给格局|供应格局)"
        rf"(?P<after_period>{periods})?(?P<after_modal>{_EXPECT})?"
        rf"(?:{_MODIFIER}){{0,4}}(?P<state>{states})(?:格局|局面|态势)?(?:延续|不变|不改)?", re.I
    )


def _semantic_subject(match):
    return match["subject"] if match["subject"] in {"供应格局", "供给格局", "基本面"} else "供需"


def surface(row, products=None):
    if (not eligible_state(row)
            or row.get("stance_type") != "fundamental_driver" or row.get("attribution_kind") != "author"
            or row.get("assertion_role") != "forecast_or_view" or row.get("strategy_action") != "none"
            or any(row.get(k) for k in ("attribution_name", "condition_text", "contract", "entry_zone",
                                        "stop_loss", "target_zone", "long_leg", "short_leg", "horizon_start", "horizon_end"))):
        return "outside_named_balance_scope", None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return "unresolved_product", None
    pattern = _pattern(target)
    q, s = (pattern.fullmatch(_text(row.get(k)).rstrip(_END)) for k in ("quote", "statement"))
    if not q or not s or not (q["owner"] or s["owner"]):
        return "no_standalone_named_assessment", None
    time = q["time"] or q["after_period"]
    if ((q["time"] and q["after_period"]) or (_semantic_subject(q) != _semantic_subject(s))
            or s["time"] and s["time"] != time or s["after_period"] and s["after_period"] != time
            or _STATE[q["state"]] != _STATE[s["state"]]
            or s["region"] and s["region"] != q["region"]):
        return "assessment_qualifiers_differ", None
    if ((row.get("horizon_text") or None) not in (None, time)
            or not time and row.get("horizon_bucket") not in ("unspecified", None)):
        return "unresolved_period", None
    return "surface_candidate", {"product": target, "owner": q["owner"], "subject": q["subject"],
                                 "state": q["state"], "time": time, "region": q["region"],
                                 "modal": q["modal"] or q["after_modal"]}


def analyze(row, page, physical, products=None, *, pages=None):
    reason, assessment = surface(row, products)
    if not assessment:
        return reason, None
    if physical.rotation or physical.number + 1 != row["page_number"] or page.get("page_number") != row["page_number"]:
        return "page_identity_differs", None
    evidence = _proof(row, page, row["evidence"])
    if not evidence or evidence != row["evidence"] or not evidence["source_kind"].startswith("native_"):
        return "native_binding_differs", None
    quote = _text(row["quote"]).rstrip(_END)
    whole = _text(evidence["matched_text"])
    if whole.count(quote) != 1 or _text(physical.get_text()).count(quote) != 1:
        return "original_quote_not_unique", None
    # A routed block may start midway through a sentence; use the full physical
    # text for punctuation, attribution and adjoining qualifiers.
    original = _text(physical.get_text())
    before, _, after = original.partition(quote)
    preceding = re.split(r"[。！？!?；;]", before.rstrip(_END + "；;"))[-1]
    # A semicolon can introduce an explicitly marked summary of the preceding evidence.
    boundary = not before or before[-1] in _END or (
        before[-1] in "；;" and quote.startswith(("综合来看", "整体来看", "整体而言", "总体来看"))
    )
    if (not boundary or not after or after[0] not in _END or _ATTRIBUTED.search(preceding)
            or preceding.count('"') % 2 or _DEPENDENT.match(after.lstrip(_END))):
        return "assessment_in_keyed_or_qualified_clause", None
    title = None
    if not assessment["owner"]:
        headings = _title_anchors(page, physical, assessment["product"], above=min(b[1] for b in evidence["bboxes"]))
        if len(headings) != 1 or set(detect_page_products({"text": original})) - {assessment["product"]}:
            return "missing_unique_printed_product_heading", None
        title, = headings
        title_lines = native_literal_lines(physical, {"page_number": row["page_number"], "bboxes": [title["bbox"]]},
                                          title["quote"])
        if not title_lines or not all(native_line_visibility(physical, title_lines)):
            return "product_heading_not_painted", None
    lines = native_literal_lines(physical, evidence, row["quote"])
    if not lines or not (all(native_line_visibility(physical, lines)) or watermarked_native_line_proof(physical, lines)):
        return "assessment_not_visibly_painted", None
    state = _STATE[assessment["state"]]
    metric = {"loose": "loose_or_build", "tight": "tight_or_draw",
              "tightening": "tight_or_draw", "loosening": "loose_or_build"}.get(state, "unknown")
    horizon = assessment["time"]
    fields = {
        "subject": (assessment["owner"] or assessment["product"]) + assessment["subject"], "topic_slot": "supply" if assessment["subject"] in {"供给格局", "供应格局"} else "other",
        "metric_direction": metric, "kind": "forecast" if assessment["modal"] else "viewpoint", "direction": "unknown", "price_direction": None,
        "price_implication": "unknown", "price_level": "unknown", "statement": row["quote"],
        "conviction": "unknown", "horizon_text": horizon, "horizon_bucket": _TIME.get(horizon, "unspecified"),
        "driver_tags": [assessment["subject"] + assessment["state"]],
    }
    return "source_bound_candidate", {"rule_version": VERSION, "assessment": assessment,
                                      "fields": fields, "lines": lines, "product_heading": title, "admission": False}
