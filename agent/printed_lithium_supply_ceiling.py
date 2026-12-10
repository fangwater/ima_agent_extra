"""Bind the lithium supply ceiling to the printed research team's trading logic."""

import re
from datetime import date

from .historical_view_fields import _text
from .luna_digest_v2_contract import build_template_statement
from .named_supply_price_support import _bound_route, _one, _physical_lines
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _inside, _paper_lines
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "printed-lithium-supply-ceiling-v1"
REASON = "printed_lithium_supply_ceiling_pending_review"
_CONFLICT = "non_price_topic_cannot_assert_price_direction"
_MASTHEAD = "中信期货研究（新能源金属每日报告）"
_LICENSE = "投资咨询业务资格：证监许可【2012】669号"
_LITERAL = "锂矿产能还处于上升阶段，碳酸锂供应高增将限制锂价上方高度"
_CAVEAT = "但需要密切关注需求超季节性的持续性"
_PERIOD = re.compile(r"(中长期|长期)来看，[^。！？；]{4,110}；$")


class _MastheadTrace:
    """The white masthead and red issue date use distinct template ink."""

    def __init__(self, page):
        self._page = page

    def __getattr__(self, name):
        return getattr(self._page, name)

    def get_texttrace(self):
        for span in self._page.get_texttrace():
            _, top, _, _ = span["bbox"]
            red, *rest = span["color"]
            if top < self._page.rect.height * .12 and (
                span["color"] == (1., 1., 1.) or (.85 < red <= 1 and rest == [0., 0.])
            ):
                yield {**span, "color": (0., 0., 0.)}
            else:
                yield span


def candidate(row):
    diagnostics = set(row.get("diagnostics", ()))
    return (
        row.get("review_status") == "needs_code_repair" and _CONFLICT in diagnostics
        and diagnostics <= {_CONFLICT, "price_implication_contradicts_price_direction"}
        and row.get("page_number") == 1 and row.get("target_product") == "碳酸锂"
        and row.get("topic_slot") == "supply" and row.get("stance_type") == "fundamental_driver"
        and row.get("kind") in {"viewpoint", "forecast"} and row.get("assertion_role") in {"forecast_or_view", "risk_factor"}
        and row.get("attribution_kind") == "author"
        and row.get("attribution_name") in {None, "中信期货", "中信期货研究", "中信期货研究团队"}
        and row.get("price_direction") in {"up", "down"} and row.get("price_implication") == "bearish"
        and row.get("strategy_action") in {None, "none"}
        and not any(row.get(k) for k in ("condition_text", "contract", "horizon_start", "horizon_end",
                                         "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone"))
        and (row.get("evidence") or {}).get("source_kind") == "native_block"
        and len((row.get("evidence") or {}).get("bboxes") or ()) == 1
        and _text(row.get("quote")) in {_LITERAL, _LITERAL + "。", _LITERAL + "，" + _CAVEAT + "。"}
    )


def prove(row, routed, document, active, *, day=None):
    if not candidate(row) or 1 not in active or not _bound_route(row, routed):
        return None
    page = document[0]
    lines = _paper_lines(page)
    masthead = _one(line for line in lines if line["text"] == _MASTHEAD and line["bbox"][1] < .12)
    date_line = _one(line for line in lines if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", line["text"])
                     and line["bbox"][0] > .75 and line["bbox"][1] < .12)
    license_line = _one(line for line in lines if line["text"] == _LICENSE and line["bbox"][1] < .08)
    if not masthead or not date_line or not license_line:
        return None
    if not all(native_line_visibility(_MastheadTrace(page), [masthead, date_line, license_line])):
        return None
    try:
        issue = date.fromisoformat(date_line["text"]).isoformat()
    except ValueError:
        return None
    if day and issue != day:
        return None
    bounds, = row["evidence"]["bboxes"]
    owned = [line for line in lines if _inside(line["bbox"], bounds)]
    compact = "".join(line["text"] for line in owned)
    heading = _one(line for line in owned if line["text"].startswith("交易逻辑："))
    if not heading or not owned[0]["text"].startswith("新能源观点：") or compact.count(_LITERAL) != 1:
        return None
    start = compact.index(_LITERAL)
    prefix = compact[:start]
    period = _PERIOD.search(prefix)
    if not period or prefix.index("交易逻辑：") > period.start():
        return None
    tail = compact[start + len(_LITERAL):]
    caveat = tail.startswith("，" + _CAVEAT + "。")
    suffix = "，" + _CAVEAT + "。" if caveat else "。"
    if tail != suffix or _text(row["quote"]) == _LITERAL + "。" and caveat:
        return None
    selected = _physical_lines(owned, period.start(), start + len(_LITERAL) + len(suffix))
    if not selected or not all(native_line_visibility(page, [heading, *selected])):
        return None
    if any(abs(line["bbox"][0] - heading["bbox"][0]) > .003 for line in selected):
        return None
    return {
        "issue": issue,
        "masthead": masthead,
        "date": date_line,
        "license": license_line,
        "source_section": {"heading": heading, "printed_lines": selected, "block_bounds": bounds},
        "horizon": period[1],
        "original_claim": _LITERAL + suffix,
        "demand_qualification": _CAVEAT if caveat else None,
    }


def correct(row, proof):
    fields = {
        "statement": f"{proof['horizon']}来看，{proof['original_claim']}",
        "kind": "viewpoint",
        "subject": "碳酸锂供应及锂价上方空间",
        "attribution_name": "中信期货研究",
        "driver_tags": ["锂矿产能上升", "碳酸锂供应高增", "锂价上方空间受限"],
        "horizon_text": proof["horizon"],
        "horizon_bucket": "long_term",
        "metric_direction": "up",
        "price_direction": "unknown",
        "price_level": "unknown",
        "direction": "unknown",
        "price_implication": "bearish",
    }
    result = {**row, **fields, "review_status": "review_required", "review_reason": REASON,
              "diagnostics": [PRODUCT_SENTIMENT_PENDING],
              "code_repairs": [*(row.get("code_repairs") or ()), {
                  "code": REASON, "rule_version": VERSION, "source_proof": proof,
                  "original_fields": {k: row.get(k) for k in (*fields, "template_statement")},
                  "original_review_status": row["review_status"],
                  "original_review_reason": row.get("review_reason"),
                  "original_diagnostics": row["diagnostics"],
              }]}
    return {**result, "template_statement": build_template_statement(result)}
