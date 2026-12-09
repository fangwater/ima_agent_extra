"""Recover complete physical commentary from an image-backed daily opinion table."""

import re

from .historical_view_fields import _text
from .luna_digest_v2_contract import build_template_statement
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN, price_evidence_hold

VERSION = "scanned-daily-comment-scope-v1"
REVIEW_REASON = "scanned_daily_comment_awaiting_independent_review"
REVIEW_CODE = "bound_scanned_daily_physical_comment"
_SCOPE = {
    "supply": {
        "loose_or_build": r"(?:(?:海外|国内|进口|市场)?供应(?:前景|预期|端)?(?:仍|保持|持续)?(?:偏|趋于|较)?(?:宽松|充足)|新(?:棉|粮|果)(?:陆续|集中|开始)上市|供应压力(?:渐|逐步|继续|持续)?(?:增大|增加|加大|渐增|累积|集中释放)|(?:供应|供给)(?:端)?(?:继续|持续|小幅|明显|有所)?(?:恢复|增长|增加))",
        "tight_or_draw": r"(?:(?:海外|国内|进口|市场|短期)?供应(?:前景|预期|端)?(?:仍|保持|持续)?(?:偏|趋于|较)?(?:趋紧|紧张|紧缺|紧俏|紧)|供应(?:端)?(?:继续|持续|小幅|明显|有所)?(?:收缩|减少)|减产范围(?:仍将|继续|持续)?扩大)",
    },
    "demand": {
        "down": r"(?:(?:(?:下游|终端|内需|外需)?需求|下游市场)(?:预期|释放|表现|兑现)?(?:仍|保持|持续|继续|整体|有所)?(?:偏弱|弱势|疲弱|不足|低迷|走弱|转弱|回落|下滑|放缓)|(?:下游|终端)?采购(?:意愿)?(?:仍|持续|继续|有所)?(?:不足|偏弱|放缓))",
        "up": r"(?:(?:下游|终端)?需求(?:表现|兑现)?(?:仍|保持|持续|继续|整体|有所)?(?:偏强|旺盛|改善|回暖|回升|恢复)|(?:下游|终端|客商)采购(?:意愿)?(?:仍|持续|继续|有所)?(?:积极|增强|回暖|回升))",
    },
    "inventory": {
        "tight_or_draw": r"(?:社会|港口|厂内|钢厂|企业|行业|显性|国内|整体|节后|近期|各环节)?库存(?:延续|持续|继续|小幅|有所|首次|明显|仍)?(?:去化|去库|回落|下降|下滑|减少)",
        "loose_or_build": r"(?:社会|港口|厂内|钢厂|企业|行业|显性|国内|整体|节后|近期|各环节)?库存(?:延续|持续|继续|小幅|有所|首次|明显|仍)?(?:累库|累积|回升|增加|上升)",
    },
    "cost_profit": {
        "flat": r"(?:原料)?成本(?:端)?(?:仍|保持|继续)?(?:持稳|平稳|持平)",
    },
}
_PHYSICAL = [(topic, metric, re.compile(pattern))
             for topic, metrics in _SCOPE.items() for metric, pattern in metrics.items()]
_WRONG_PRICE_SUFFIX = re.compile(
    r"(?:对|给)(?P<product>[^，。:：]{1,15}?)(?:期货|期|现货)?(?:价格|价|盘面)"
    r"(?:形成|带来|构成|提供)(?:较强|一定|一定的)?(?:压力|压制|支撑|提振|利多|利空)"
)
_SEPARATORS = re.compile(r"[，,；;。]+")
_HOLD_STATUS = {"needs_code_repair", "ready_for_review"}
_ACTION = re.compile(r"做多|做空|偏多|偏空|反套|正套|观望|多单|空单|逢高|逢低")


def candidate(row):
    evidence = row.get("evidence") or {}
    return (row.get("diagnostics") == [UNPROVEN] and row.get("review_status") in _HOLD_STATUS
            and row.get("stance_type") == "fundamental_driver" and row.get("assertion_role") == "forecast_or_view"
            and row.get("topic_slot") in _SCOPE and row.get("attribution_kind") == "author"
            and row.get("attribution_name") in {None, "", "广发期货"}
            and row.get("price_direction") in {"up", "down", "flat", "range"}
            and row.get("price_implication") in {"bullish", "bearish", "neutral", "range"}
            and row.get("strategy_action") in {None, "none"}
            and row.get("price_level") in {None, "unknown"}
            and row.get("horizon_bucket") in {None, "unspecified"}
            and row.get("page_number") == evidence.get("page_number") == 1
            and evidence.get("source_kind") == "ocr_line"
            and not any(row.get(field) for field in ("condition_text", "horizon_text", "horizon_start", "horizon_end",
                                                     "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg"))
            and not any(re.search(r"盘面|价|期货|(?<!宽)空|做多|利多|偏多", tag)
                        for tag in (row.get("driver_tags") or ())))


def _physical(row, quote):
    """Accept only complete clauses with a stated physical subject and predicate."""
    parts = [part for part in _SEPARATORS.split(_text(quote)) if part]
    if not parts or len(parts) > 3:
        return None
    matches = [[(topic, metric) for topic, metric, pattern in _PHYSICAL if pattern.fullmatch(part)] for part in parts]
    if any(len(match) != 1 for match in matches):
        return None
    axes = [match[0] for match in matches]
    if len({topic for topic, _ in axes}) != len(set(axes)) or (row["topic_slot"], row["metric_direction"]) not in axes:
        return None
    return [{"text": part, "axis": topic, "metric_direction": metric} for part, (topic, metric) in zip(parts, axes)]


def _statement_supported(row, quote):
    """Keep complete quoted clauses and remove only a bounded extra price assertion."""
    normalized = _text(row["statement"]).rstrip("。")
    maybe_prefixed = normalized.removeprefix(row["target_product"])
    body = _text(quote).rstrip("。")
    for text in {normalized, maybe_prefixed}:
        if text == body:
            return True
        lead, same, tail = text.partition(body)
        if not lead and same and tail.startswith(("，", ",")):
            suffix = _WRONG_PRICE_SUFFIX.fullmatch(tail[1:])
            if suffix and suffix["product"] == row["target_product"]:
                return True
    return False


def strategy_sibling(row, others, layout):
    """Identify a separately extracted actionable item in the right-hand cell."""
    anchors = layout["strategy"]
    chars = _text("".join(anchor["text"] for anchor in anchors))
    if not _ACTION.search(chars):
        return None
    matches = []
    units = {anchor["ocr_id"]: anchor for anchor in anchors}
    for other in others:
        evidence = other.get("evidence") or {}
        ids = evidence.get("block_ids") or []
        matched = _text(evidence.get("matched_text"))
        if (other["item_id"] == row["item_id"] or other.get("target_product") != row["target_product"]
                or other.get("page_number") != 1 or evidence.get("page_number") != 1
                or other.get("stance_type") != "trading_strategy"
                or other.get("review_status") not in {"code_validated", "ready_for_review", "verified"} or other.get("diagnostics")
                or not ids or not set(ids) <= units.keys()
                or [units[key]["bbox"] for key in ids] != evidence.get("bboxes")
                or not matched or matched not in chars or _text(other["quote"]).rstrip("。") not in matched):
            continue
        matches.append({"item_id": other["item_id"], "quote": other["quote"], "block_ids": ids})
    return matches[0] if len(matches) == 1 else None


def decision(row, layout, others):
    if not candidate(row) or not layout:
        return None
    printed_ticker = _text(layout["contract"]["text"]).upper()
    if row.get("contract") and _text(row["contract"]).upper() != printed_ticker:
        return None
    clears = [repair for repair in (row.get("evidence") or {}).get("code_repairs", ())
              if repair.get("field") == "contract" and repair.get("code") == "contract_not_in_bound_evidence_cleared"]
    if any(_text(repair["from"]).upper() != printed_ticker for repair in clears):
        return None
    quote = layout["comment"]["text"]
    clauses = _physical(row, quote)
    sibling = strategy_sibling(row, others, layout)
    if not clauses or not _statement_supported(row, quote):
        return None
    patch = {"statement": quote, "direction": "unknown", "price_direction": None, "price_implication": "unknown"}
    proof = {"rule_version": VERSION, "layout": layout, "physical_clauses": clauses,
             "independent_strategy": sibling, "admission": False}
    return patch, proof


def correct(row, patch, proof):
    old = {key: row.get(key) for key in patch}
    new = {**row, **patch, "diagnostics": [PHYSICAL_ONLY], "review_reason": REVIEW_REASON,
           "review_status": "review_required",
           "code_repairs": [*(row.get("code_repairs") or ()), {
               "code": REVIEW_CODE, "rule_version": VERSION, "source_proof": proof, "from": old, "to": patch,
               "original_diagnostics": row["diagnostics"], "original_review_status": row["review_status"],
               "original_review_reason": row.get("review_reason"),
           }]}
    if price_evidence_hold(new) != "no_price_evidence":
        raise ValueError("Scanned commentary correction left a price conclusion")
    return {**new, "template_statement": build_template_statement(new)}


REFERENCE_KEY = "scanned_daily_comment_prepared_ref"


def pin(prepared, prepared_path):
    from .luna_digest_v2_router import _page_ocr_lines
    from .scanned_basis_prepared import archive_scanned_basis_prepared

    pages = prepared.get("pages", ())
    if len(pages) != 1 or not any(_text(line["text"]) == "广发期货日评" for line in _page_ocr_lines(pages[0])):
        return None
    return archive_scanned_basis_prepared(prepared, prepared_path)


def reconcile(rows, pages, pdf, digest, route, *, run_review=False):
    from .prepare import PYMUPDF_LOCK
    from .paths import local_path, sha256
    from .scanned_basis_prepared import load_scanned_basis_prepared_ref
    from .scanned_daily_comment_rows import open_page, prove_row
    import pymupdf

    ref = route.get(REFERENCE_KEY)
    if not ref or ref.get("pdf_sha256") != digest or set(pages) != {1} or not any(map(candidate, rows)):
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Scanned daily commentary PDF differs from its route")
    _, stored = load_scanned_basis_prepared_ref(ref)
    if stored["page_count"] != 1 or len(stored["pages"]) != 1:
        return rows
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        source = open_page(pages[1], stored["pages"][0], doc[0], route.get("report_date"), stored["parse_config"]["dpi"])
    if not source:
        return rows
    revised = []
    for row in rows:
        proof = prove_row(row, source) if candidate(row) else None
        outcome = decision(row, proof, rows)
        revised.append(correct(row, *outcome) if outcome else row)
    return revised
