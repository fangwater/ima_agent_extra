"""Identify repeated printed egg supply commentary within one Changjiang weekly issue."""

from datetime import date
from hashlib import sha256 as hash_bytes
import re

from .historical_quote_claim_identity import _FIELDS
from .historical_view_fields import _text
from .luna_digest_v2_contract import build_template_statement
from .named_supply_price_support import _bound_route, _one, _physical_lines
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _inside, _paper_lines

VERSION = "printed-egg-summary-repeat-v1"
REASON = "repeated_egg_supply_commentary_pending_review"
DUPLICATE = "exact_printed_egg_summary_repeats_detail"
_CONFLICT = "non_price_topic_cannot_assert_price_direction"
_LITERAL = "整体高补苗量下，远期供应增势或难逆转"
_SUPPLY = re.compile(
    r"(?P<horizon>中长期|中期)来看，(?P<rest>[^。！？]{20,125}?"
    + _LITERAL + r"，关注近端淘汰情况。)"
)


def candidate(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [_CONFLICT]
        and row.get("target_product") == "鸡蛋" and row.get("topic_slot") == "supply"
        and row.get("stance_type") == "fundamental_driver"
        and row.get("attribution_kind") == "author" and row.get("attribution_name") in {None, "长江期货"}
        and row.get("assertion_role") == "forecast_or_view"
        and row.get("price_direction") == "down" and row.get("price_implication") == "bearish"
        and row.get("strategy_action") in {None, "none"}
        and not any(row.get(key) for key in (
            "contract", "condition_text", "horizon_start", "horizon_end", "long_leg", "short_leg",
            "entry_zone", "stop_loss", "target_zone"
        ))
        and (row.get("evidence") or {}).get("source_kind") == "native_block"
        and len((row.get("evidence") or {}).get("bboxes") or ()) == 1
        and _LITERAL in _text(row.get("quote"))
    )


class _CoverTrace:
    """Recognize the original white, red and gold template inks on the front matter."""

    def __init__(self, page):
        self._page = page

    def __getattr__(self, name):
        return getattr(self._page, name)

    def get_texttrace(self):
        for span in self._page.get_texttrace():
            color = tuple(round(value, 3) for value in span["color"])
            if color in {(1., 1., 1.), (.859, .678, .471), (.882, 0., 0.)}:
                yield {**span, "color": (0., 0., 0.)}
            else:
                yield span


def _date_source(cover, contents, day):
    paper = _paper_lines(cover)
    masthead = _one(line for line in paper if line["text"] == "长江期货饲料养殖产业周报")
    witness = _one(line for line in paper if line["text"].startswith("长江期货股份有限公司交易咨询业务资格"))
    dated = _one((line, m) for line in paper if (m := re.fullmatch(r"(20\d{2})-(\d{1,2})-(\d{1,2})", line["text"])))
    if not masthead or not witness or not dated:
        return None
    date_line, printed = dated
    try:
        issue = date(*map(int, printed.groups())).isoformat()
    except ValueError:
        return None
    catalogue = _text(contents.get_text("text"))
    labels = [line for line in _paper_lines(contents)
              if line["text"] in {"01", "02", "饲料养殖观点汇总", "品种产业数据分析"}]
    if (day != issue or "01饲料养殖观点汇总02品种产业数据分析" not in catalogue or len(labels) != 4
            or not all(native_line_visibility(_CoverTrace(contents), labels))):
        return None
    if not all(native_line_visibility(_CoverTrace(cover), [masthead, witness, date_line])):
        return None
    return {"issue": issue, "title": masthead, "date": date_line, "publisher": witness, "contents": catalogue}


def _page_location(row, page, routed, section):
    if not _bound_route(row, routed):
        return None
    outline = [line for line in page.get_text("text").splitlines() if line.strip()]
    if len(outline) < 4 or outline[0] != section or not outline[1].startswith("鸡蛋："):
        return None
    bounds, = row["evidence"]["bboxes"]
    physical = [line for line in _paper_lines(page) if _inside(line["bbox"], bounds)]
    compact = "".join(line["text"] for line in physical)
    match = _one(_SUPPLY.finditer(compact))
    quote = _text(row["quote"])
    if not match or compact.count(quote) != 1 or quote not in match[0]:
        return None
    fitted = _physical_lines(physical, match.start(), match.end())
    if not fitted or not all(native_line_visibility(page, fitted)):
        return None
    return {
        "page_number": row["page_number"], "section_number": section, "title": outline[1],
        "page_content": _text("".join(outline[1:])), "printed_lines": fitted,
        "statement": match[0], "horizon": match["horizon"],
        "bounds": bounds, "original_binding": row["evidence"],
    }


def prove(summary, detail, routed, document, active, day):
    a, b = summary["page_number"], detail["page_number"]
    if (not all(candidate(row) for row in (summary, detail))
            or not {1, 2, a - 1, a, b - 1, b} <= active or not {a, b} <= routed.keys()
            or not 2 < a < b <= len(document) or a == b - 1
            or summary["item_id"] == detail["item_id"]
            or _text(summary["quote"]) != _text(detail["quote"])
            or any(summary.get(k) != detail.get(k) for k in _FIELDS["views"])):
        return None
    cover = _date_source(document[0], document[1], day)
    if not cover or not _text(document[a - 2].get_text("text")).startswith("生猪："):
        return None
    prior = _text(document[b - 2].get_text("text"))
    if not prior.startswith("重点数据跟踪03") or "长江期货饲料养殖中心" not in prior:
        return None
    synopsis = _page_location(summary, document[a - 1], routed[a], "02")
    chapter = _page_location(detail, document[b - 1], routed[b], "04")
    if not synopsis or not chapter or any(synopsis[k] != chapter[k] for k in (
        "title", "page_content", "printed_lines", "statement", "horizon", "bounds"
    )):
        return None
    for source in (synopsis, chapter):
        source["page_content_sha256"] = hash_bytes(source.pop("page_content").encode()).hexdigest()
    return {"issue": cover, "summary": synopsis, "detail": chapter,
            "summary_predecessor": a - 1, "detail_predecessor": b - 1}


def correct(row, proof):
    section = proof["detail"]
    fields = {
        "statement": section["statement"], "subject": "鸡蛋供应",
        "attribution_name": "长江期货", "kind": "viewpoint",
        "driver_tags": ["补栏量偏高", "新开产蛋鸡较多", "供应增长趋势"],
        "horizon_text": section["horizon"],
        "horizon_bucket": "long_term" if section["horizon"] == "中长期" else "medium_term",
        "metric_direction": "up", "price_direction": "unknown", "price_level": "unknown",
        "direction": "unknown", "price_implication": "unknown",
    }
    result = {**row, **fields, "review_status": "review_required", "review_reason": REASON, "diagnostics": [],
              "code_repairs": [*(row.get("code_repairs") or ()), {
                  "code": REASON, "rule_version": VERSION, "source_proof": proof,
                  "original_fields": {key: row.get(key) for key in (*fields, "template_statement")},
                  "original_review_status": row["review_status"],
                  "original_review_reason": row.get("review_reason"),
                  "original_diagnostics": row["diagnostics"],
              }]}
    return {**result, "template_statement": build_template_statement(result)}
