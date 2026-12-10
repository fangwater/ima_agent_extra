"""Prove native prose observations without transferring their direction to price."""

from functools import lru_cache
import re

from .historical_driver_fields import retained_driver_fields
from .historical_price_field_correction import _MARKET, _NATIVE, _SCOPE_BLOCKED, _bound_prose
from .historical_view_fields import _text
from .historical_single_fundamental_view import _owner_pattern
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .physical_observation_scope import _POLICY_RISK, _claim, _title_anchors
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN

VERSION = "native-metric-claims-v1"
REVIEW_REASON = "native_physical_metrics_awaiting_independent_review"
_TOPICS = {"inventory", "supply", "demand"}
_DIRECTIONS = {
    "inventory": {"up": {"up", "loose_or_build"}, "down": {"down", "tight_or_draw"},
                  "high": {"loose_or_build"}, "low": {"tight_or_draw"}},
    "supply": {"up": {"up", "loose_or_build"}, "down": {"down", "tight_or_draw"}},
    "demand": {"up": {"up", "tight_or_draw"}, "down": {"down", "loose_or_build"}},
}
_SEMANTIC_FIELDS = ("metric", "direction", "time", "region", "comparison", "flow", "scale", "change", "level", "end", "asset")
_COMPLETE = re.compile(r"库存|仓单|社库|港库|厂库|累库|去库|供[给应需]|产量|开工|装置负荷|发运|到港|进口|需求|表需|消费|订单|采购")
_OPEN = re.compile(r"因此|因而|从而|由此|这将|意味着|仍需|有待|关注|压制|支撑|利多|利空|背景下")
_END = "。"
_BRACKET_HEADING = re.compile(r"^【(?:基本逻辑|库存方面|供应端|供给端|需求端)】[:：]")
_NUMBERED_HEADING = re.compile(r"^(?P<number>\d{1,2})、(?P<topic>库存|需求|供应|供给)方面[，,：:]")
_DATED_STOCK_HEADING = re.compile(r"^\d{1,2}、库存方面[,，](?:截至|截止)\d{1,2}月\d{1,2}日[,，]$")


_STATIC = {
    "inventory": (r"(?:港口|企业|全国|国内|社会|商业|工厂|总|样本)?(?:库存(?:量)?|仓单(?:量)?)|厂库|港库|社库",
                  {"high": "高位|偏高|较高", "low": "低位|偏低|较低", "flat": "持平|持稳|稳定|平稳"}),
    "supply": (r"(?:供应|供给)(?:端)?压力|供应(?:量|端)?|供给(?:量|端)?|周产量|日产量|产量|开工(?:率)?|开工负荷|装置负荷",
                {"high": "高位|偏高|较高", "low": "低位|偏低|较低", "flat": "持平|持稳|稳定|平稳",
                 "loose_or_build": "偏宽松|宽松|偏宽裕|宽裕|充足|充沛|过剩", "tight_or_draw": "偏紧|紧张|短缺", "up": "增加|加大|上升", "down": "缓解|下降|减轻"}),
    "demand": (r"(?:表观|终端|下游)?(?:消费(?:量)?|需求(?:量)?)|表需",
                {"up": "旺盛|强劲", "down": "不振|低迷|疲软|疲弱|偏弱|不佳",
                 "flat": "持平|持稳|稳定|平稳"}),
}
_STATIC_LABEL = re.compile(r"^(?:基本面|供应端|供给端|需求端|库存端|库存方面)[:：]")
_STATIC_TIME = r"截至(?:20\d{2}年)?\d{1,2}月\d{1,2}日|目前|当前|本周|上周|本月|上月|当周|周内|近[日期]"


@lru_cache(maxsize=256)
def _state_pattern(topic, target):
    labels, states = _STATIC[topic]
    alternatives = "|".join(rf"(?P<{key}>{forms})" for key, forms in states.items())
    return re.compile(
        rf"(?P<time>{_STATIC_TIME})?(?P<region>国内|海外|全国|全球|下游|上游|终端)?"
        rf"(?P<owner>{_owner_pattern(target)})?(?:的|[:：])?(?P<metric>{labels})(?P<time_after>{_STATIC_TIME})?"
        rf"(?P<flow>依然|仍然|仍|继续|延续)?(?P<scale>相对|整体|明显|略有|有所|小幅)?(?:保持|维持|处于|处)?"
        rf"(?:{alternatives})(?P<scale_after>明显)?(?P<end>水平|格局|状态)?", re.I,
    )


_INVENTORY_LEVEL = re.compile(r"(?P<metric>.+?库存(?:量)?)为(?P<amount>\d+(?:\.\d+)?(?:万吨|吨|万桶|万手|万重箱))[,，]"
                              r"(?=(?:依然|仍然|仍)?(?:维持|处于|处)?(?:高位|低位))")
_REDUPLICATED_OWNER = re.compile(r"^表明(?:目前|当前)")
_STATIC_EQUIVALENTS = {"仍然": "仍", "依然": "仍"}


@lru_cache(maxsize=256)
def _maintenance_pattern(target):
    return re.compile(rf"(?P<owner>{_owner_pattern(target)})(?:的)?(?P<asset>装置|生产线|产线)按计划检修", re.I)


def _observations(value, target):
    value = _STATIC_LABEL.sub("", value, count=1)
    level = _INVENTORY_LEVEL.match(value)
    if level:
        value = level["metric"] + value[level.end():]
    clauses = re.split(r"[，,、；;。]", value.rstrip("。；;"))
    if not 1 <= len(clauses) <= 3:
        return None
    result = {}
    for clause in clauses:
        maintenance = _maintenance_pattern(target).fullmatch(clause)
        if maintenance:
            if "maintenance" in result:
                return None
            result["maintenance"] = {
                "metric": "planned_maintenance", "owner": maintenance["owner"], "direction": "flat",
                "asset": maintenance["asset"],
                "time": None, "region": None, "flow": None, "scale": None, "end": None,
                "comparison": None, "change": None, "level": None,
            }
            continue
        clause = _REDUPLICATED_OWNER.sub("当前", clause)
        readings = []
        for topic in _TOPICS:
            motion = _claim(clause, topic, target)
            state = _state_pattern(topic, target).fullmatch(clause)
            if motion and motion["metric"] != "balance" and not state:
                readings.append((topic, motion))
            elif state and not motion and not (state["time"] and state["time_after"]):
                readings.append((topic, {
                    "metric": state["metric"], "owner": state["owner"], "time": "当前" if (state["time"] or state["time_after"]) == "目前" else state["time"] or state["time_after"],
                    "region": state["region"], "flow": _STATIC_EQUIVALENTS.get(state["flow"], state["flow"]),
                    "scale": state["scale"] or state["scale_after"], "end": state["end"],
                    "direction": next(key for key in _STATIC[topic][1] if state[key]),
                    "literal_verb": next(state[key] for key in _STATIC[topic][1] if state[key]),
                    "comparison": None, "change": None, "level": None,
                }))
        if len(readings) != 1 or readings[0][0] in result:
            return None
        topic, proof = readings[0]
        result[topic] = proof
    if level and "inventory" in result:
        result["inventory"]["reported_level_with_state"] = level["amount"]
    return result


def surface(row):
    """Compare complete typed observations while retaining all printed qualifications."""
    evidence = row.get("evidence") or {}
    diagnostics = row.get("diagnostics")
    if (row.get("topic_slot") not in _TOPICS or row.get("review_status") not in {"needs_code_repair", "ready_for_review"}
            or diagnostics not in ([UNPROVEN], [PHYSICAL_ONLY])
            or row.get("stance_type") != "fundamental_driver" or row.get("assertion_role") not in {"forecast_or_view", "monitoring", "risk_factor"}
            or row.get("attribution_kind") != "author" or row.get("attribution_name")
            or row.get("strategy_action") not in {None, "none"} or row.get("price_level") not in {None, "unknown", "high", "low"}
            or any(row.get(k) for k in ("condition_text", "contract", "entry_zone", "target_zone", "stop_loss",
                                       "long_leg", "short_leg", "horizon_start", "horizon_end"))
            ):
        return "outside_physical_metric_scope", None
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "not_native_prose", None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return "unknown_product", None
    quote, statement, subject = (_text(row.get(k)) for k in ("quote", "statement", "subject"))
    if not (4 <= len(quote) <= 110 and 4 <= len(statement) <= 110 and _COMPLETE.search(quote)
            and _COMPLETE.search(statement)):
        return "outside_physical_metric_length_or_vocabulary", None
    if any(pattern.search(quote + "。" + statement + "。" + subject)
           for pattern in (_MARKET, _SCOPE_BLOCKED, _POLICY_RISK, _OPEN)):
        return "market_forecast_or_unbounded_referent", None
    if set(detect_page_products({"text": quote + "。" + statement + "。" + subject})) - {target}:
        return "conflicting_product", None
    original, summary = _observations(quote, target), _observations(statement, target)
    topic = row["topic_slot"]
    if not original or not summary or topic not in original or original.keys() != summary.keys():
        return "unproved_physical_metric_structure", None
    if any(original[key].get(field) != summary[key].get(field) for key in original for field in _SEMANTIC_FIELDS):
        return "changed_physical_metric_qualification", None
    if any(item.get("reported_level_with_state") and item["reported_level_with_state"] !=
           original[key].get("reported_level_with_state") for key, item in summary.items()):
        return "changed_reported_level", None
    observed_level = row.get("price_level")
    if observed_level in {"high", "low"} and (
        topic != "inventory" or original[topic]["direction"] != observed_level or not original[topic].get("reported_level_with_state")
    ):
        return "unproved_price_level_removal", None
    if row.get("assertion_role") == "risk_factor" and observed_level not in {"high", "low"}:
        return "unproved_physical_risk_scope", None
    all_owned = all(item["owner"] for item in original.values()) and any(item["owner"] for item in summary.values())
    has_maintenance_owner = (tuple(original) == ("maintenance", "supply") and tuple(summary) == tuple(original)
                             and original["maintenance"]["owner"] and summary["maintenance"]["owner"]
                             and original["supply"]["metric"].endswith("压力"))
    if not all_owned and not has_maintenance_owner and len(original) != 1:
        return "unproved_referent_scope", None
    direction = original[topic]["direction"]
    allowed = _DIRECTIONS[topic].get(direction, {direction})
    if row.get("metric_direction") not in {None, "unknown", *allowed}:
        return "conflicting_physical_direction", None
    horizon = _text(row.get("horizon_text"))
    if (horizon and horizon != original[topic]["time"]
            or not original[topic]["time"] and row.get("horizon_bucket") not in {None, "unspecified", "daily"}):
        return "conflicting_observation_window", None
    return "physical_metric_surface", {"target_product": target, "selected_topic": topic,
                                       "printed_metrics": original, "stated_metrics": summary, "explicit_product_scope": bool(all_owned or has_maintenance_owner)}


def analyze(row, page, physical, products=None):
    """Reproduce exact bound prose and visible glyphs before clearing price fields."""
    status, semantic = surface(row)
    if not semantic:
        return status, None
    target = semantic["target_product"]
    if physical.number + 1 != row["page_number"] or page["page_number"] != row["page_number"]:
        return "page_scope_unproved", None
    def typed_section(prefix, suffix, following, quote):
        ordinary = re.fullmatch(r"(?:【)?(?:基本逻辑|基本面|库存方面|供应端|供给端|需求端)(?:】)?[:：]", prefix)
        dated_inventory = _DATED_STOCK_HEADING.fullmatch(prefix)
        if suffix or not (ordinary or dated_inventory):
            return None
        return "。".join((prefix + quote, following[0] if following else ""))

    def prior_closed_section(text, block, archived):
        head = _text(archived["matched_text"])
        if block["bbox"][3] > min(box[1] for box in archived["bboxes"]) or not text.endswith("。"):
            return None
        current, previous = _NUMBERED_HEADING.match(head), _NUMBERED_HEADING.match(text)
        if (current and previous and int(current["number"]) == int(previous["number"]) + 1
                and previous["topic"] != current["topic"]):
            return "preceding_distinct_numbered_physical_section"
        if _BRACKET_HEADING.match(head) and not _SCOPE_BLOCKED.search(text) and _MARKET.search(text):
            return "preceding_completed_paragraph_before_printed_physical_heading"
        return None

    status, binding = _bound_prose(row, page, [target], physical, check_neighbors=True,
                                  scoped_clause=typed_section, neighbor_scope=prior_closed_section)
    if binding is None:
        return status, None
    separate = dict(binding.get("separate_neighbor_scopes", {}))
    for block in binding["neighbor_blocks"]:
        if not (_POLICY_RISK.search(block["text"]) or _OPEN.search(block["text"])) or block["block_id"] in separate:
            continue
        boundary = prior_closed_section(_text(block["text"]), block, binding["original"])
        if boundary != "preceding_distinct_numbered_physical_section":
            return "nearby_forecast_attribution_or_strategy", None
        separate[block["block_id"]] = boundary
    if separate:
        binding["separate_neighbor_scopes"] = separate
    if _POLICY_RISK.search(binding["checked_context"]) or _OPEN.search(binding["checked_context"]):
        return "neighboring_dependent_scope", None
    evidence = binding["original"]
    heading = None
    if not semantic["explicit_product_scope"]:
        top = min(box[1] for box in evidence["bboxes"])
        headings = _title_anchors(page, physical, target, above=top)
        if len(headings) != 1 or set(detect_page_products({"text": physical.get_text()})) - {target}:
            return "unproved_physical_product_heading", None
        heading, = headings
    literal = row["quote"]
    if binding.get("separate_neighbor_scopes"):
        raw = evidence["matched_text"]
        normalized, quote = _text(raw), _text(row["quote"])
        if normalized.count(quote) != 1:
            return "physical_heading_glyphs_unproved", None
        quote_start = normalized.index(quote)
        prefix = normalized[:quote_start]
        if not (_BRACKET_HEADING.fullmatch(prefix) or _DATED_STOCK_HEADING.fullmatch(prefix)):
            return "physical_heading_glyphs_unproved", None
        offsets = [i for i, char in enumerate(raw) for _ in _text(char)]
        literal = raw[:offsets[quote_start + len(quote) - 1] + 1]
    glyphs = native_literal_lines(physical, evidence, literal)
    if not glyphs:
        return "native_visible_glyph_alignment_unproved", None
    watermark = None
    if not all(native_line_visibility(physical, glyphs)):
        watermark = watermarked_native_line_proof(physical, glyphs)
        if not watermark:
            return "native_visible_glyph_alignment_unproved", None
    metadata = retained_driver_fields(row, row["quote"])
    backed_tags = set(metadata["driver_tags"])
    printed = semantic["printed_metrics"]
    if "maintenance" in printed:
        backed_tags.add(printed["maintenance"]["asset"] + "检修")
    if (supply := printed.get("supply")) and supply["metric"].endswith("压力"):
        backed_tags.add(supply["metric"].replace("端", "") + supply["literal_verb"])
    if (inventory := printed.get("inventory")) and inventory.get("reported_level_with_state"):
        backed_tags.add("库存" + inventory["literal_verb"])
    metadata["driver_tags"] = [tag for tag in row.get("driver_tags") or () if tag in backed_tags]
    fields = {"direction": "unknown", "price_direction": None, "price_implication": "unknown",
              "statement": row["statement"], **metadata}
    if row.get("price_level") in {"high", "low"}:
        fields["price_level"] = "unknown"
    return "native_metric_pending_review", {
        "rule_version": VERSION, "fields": fields,
        **semantic, "binding": binding, "native_lines": glyphs, "watermark_proof": watermark,
        "title_anchor": heading, "admission": False,
    }
