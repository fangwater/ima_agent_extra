"""Recover additional visible same-folio context for native V4 claims."""

from functools import lru_cache
import re

from . import native_physical_families_v3 as physical_v3
from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import _table_contaminated
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_claim_bylines import _visible
from .native_driver_projection import painted_binding
from .native_family_paragraphs_v3 import _body_col, _line_order
from .native_inline_chapter_scope import _heading
from .native_source_byline_v3 import prove as previous_byline
from .native_source_scope_v3 import product_scope as previous_product_scope
from .native_watermarked_text import native_literal_lines
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-original-context-v4"
_END = re.compile(r"[。！？!?]")
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_BOUNDARY = re.compile(r"^[【◆■●▪▶]|^(?:图表?|表|第)\d{1,3}[：:、.节章]|^[-—]?(?:法律声明|免责声明|投资建议|目录)")
_NEED_PARENT = re.compile(r"^(?:据|援引|而|但|不过|因此|从而|其中|相反|若|如果|这一|这将|与此同时|同时|也|此外|其余)")
_INCOMPLETE = re.compile(r"^[，,；;、：:]|[，,；;、：:]$|(?:因为|从而|因此|预计|预期|或将|带动|推动|维持|处于|保持|以及|另外|与此同时)$")
_TYPED_HEADER = re.compile(r"^(?:【(?:基本逻辑|市场逻辑|基本面|观点及策略|核心观点|核心逻辑|供需分析|供给端|供应端|需求端|库存)】[:：]?|"
                           r"(?:产业逻辑|供给端|供应端|需求端|库存|基本逻辑|核心观点|市场逻辑)[:：]?)$")
_CREDIT = re.compile(r"^(?:数据来源|资料来源|报告来源|引自|转载|据|某|有机构)|据.{1,19}(?:透露|表示|称|统计|消息)|"
                     r"(?:人士|机构|协会|行业媒体)(?:预计|认为|表示|称|指出)")
_ROLE = re.compile(r"^【(?P<author>[\u3400-\u9fff]{2,17}?)(?:观点|研判|评论)】[:：]?")
_RELATED = re.compile(r"副产品|替代品|原材料|原矿|进口矿|铜箔|铜杆|铝型材|电池片|硅片|炼厂利润|猪肉消费|铁合金|双硅|油脂板块")
_REPRINT = re.compile(r"外部(?:观点|研报)|观点摘编|转载(?:自|来源)|(?:以下|下文)转载|研报摘要汇编|本栏目由")


def _target(row):
    label = row.get("target_product")
    return PRODUCT_SYNONYMS.get(label, label)


def _names(text):
    return set(detect_page_products({"text": text}))


def _local_lines(row, page, physical):
    quote = _text(row.get("quote"))
    evidence = row.get("evidence") or {}
    if (not quote or len(quote) < 4 or physical.rotation or row.get("page_number") != page.get("page_number")
            or physical.number + 1 != row.get("page_number") or evidence.get("source_kind") not in _NATIVE):
        return None
    archived = _proof(row, page, evidence)
    ink = painted_binding(physical, archived, quote) if archived else None
    if not ink:
        return None
    printed = _paper_lines(physical)
    selected = _line_order(printed, ink["literal_lines"])
    if not selected:
        return None
    return quote, archived, ink, printed, selected


def _adjacent_line(lines, anchor, *, prior):
    x0, y0, x1, y1 = anchor["bbox"]
    h = y1 - y0
    found = []
    for line in lines:
        if line is anchor or not _body_col(line, anchor):
            continue
        left, top, right, bottom = line["bbox"]
        height = bottom - top
        gap = y0 - bottom if prior else top - y1
        if -.002 <= gap <= max(.016, .92 * h) and .73 * h <= height <= 1.38 * h:
            found.append((gap, line))
    if not found:
        return None
    found.sort(key=lambda pair: pair[0])
    return found[0][1] if len(found) == 1 or abs(found[1][0] - found[0][0]) > .003 else None


def _earlier(lines, anchor, count):
    result = []
    for _ in range(count):
        prior = _adjacent_line(lines, anchor, prior=True)
        if not prior or any(prior is item for item in result):
            break
        result.append(prior)
        anchor = prior
        if _BOUNDARY.match(anchor["text"]) or _heading(anchor):
            break
    return list(reversed(result))


def _later(lines, anchor, count):
    result = []
    for _ in range(count):
        following = _adjacent_line(lines, anchor, prior=False)
        if (not following or any(following is item for item in result)
                or _BOUNDARY.match(following["text"]) or _heading(following)):
            break
        result.append(following)
        anchor = following
        if _END.search(anchor["text"]):
            break
    return result


def _joined(lines):
    return "".join(line["text"] for line in lines)


def window(row, page, physical, target):
    """Recover a full printed sentence without reaching into another column or folio."""
    local = _local_lines(row, page, physical)
    if not local:
        return None
    quote, archived, _, printed, selected = local
    if _table_contaminated(archived, page):
        return None
    if any(_adjacent_line(printed, left, prior=False) != right for left, right in zip(selected, selected[1:])):
        return None
    before = _earlier(printed, selected[0], 4)
    after = _later(printed, selected[-1], 4)
    lines = [*before, *selected, *after]
    text = _joined(lines)
    if text.count(quote) != 1:
        return None
    left, _, right = text.partition(quote)
    last_stop = max((match.end() for match in _END.finditer(left)), default=0)
    if last_stop:
        line_end = 0
        anchor = None
        for line in lines:
            line_end += len(line["text"])
            if line_end >= last_stop:
                anchor = line
                break
        left = left[last_stop:]
    elif before and _TYPED_HEADER.fullmatch(before[0]["text"]) and left.startswith(before[0]["text"]):
        anchor = before[0]
        left = left[len(before[0]["text"]):]
    else:
        return None
    suffix = "" if _END.fullmatch(quote[-1]) else (m[0] if (m := re.match(r"[^。！？!?]{0,135}[。！？!?]", right)) else None)
    if suffix is None or _NEED_PARENT.match(left + quote) or _CREDIT.search(left) or _NEED_PARENT.match(right[len(suffix):]):
        return None
    full = left + quote + suffix
    if not 5 <= len(full) <= 400 or _INCOMPLETE.search(full.rstrip("。！？!?")):
        return None
    raw = row["quote"] if full == quote else _literal_span(full, page)
    if not raw:
        return None
    bound = archived if full == quote else _proof({**row, "quote": raw}, page)
    if (not bound or not set(bound["block_ids"]) & set(archived["block_ids"]) or _table_contaminated(bound, page)):
        return None
    ink = painted_binding(physical, bound, raw)
    if not ink:
        return None
    supports = _visible(physical, [anchor]) if anchor else None
    if not supports:
        return None
    return raw, bound, archived, {"version": VERSION, "kind": "reconstructed_native_column_sentence",
                                   "page_number": physical.number + 1, "lines": supports, "quote_lines": ink["literal_lines"]}


@lru_cache(maxsize=400)
def _owner_pattern_for(target):
    alias = _owner_pattern(target)
    return re.compile(rf"^(?:【(?:{alias})】|(?:{alias})(?:核心观点|一周观点|观点摘要|基本面分析|供需跟踪)[:：]?"
                      rf"|(?:本周|短期|近期|当前|国内)?(?:{alias})(?:的|行业|市场)?(?:供应|需求|库存|供需|开工|产量|总体|基本面)"
                      rf"|(?:{alias})[:：])", re.I)


def _same_column_owner(row, page, physical, target):
    local = _local_lines(row, page, physical)
    if not local:
        return None
    quote, _, _, printed, selected = local
    if _names(quote) - {target} or _RELATED.search(quote) or _CREDIT.search(quote):
        return None
    before = _earlier(printed, selected[0], 8)
    lines = [*before, *selected]
    text = _joined(lines)
    if text.count(quote) != 1:
        return None
    quote_start = text.index(quote)
    line_starts, start = [], 0
    for line in lines:
        line_starts.append(start)
        start += len(line["text"])
    sentence_starts = {0, *(match.end() for match in _END.finditer(text))}
    for i, line in enumerate(lines):
        if _owner_pattern_for(target).match(line["text"]):
            sentence_starts.add(line_starts[i])
    starts = [start for start in sentence_starts if start < quote_start and _owner_pattern_for(target).match(text[start:])]
    if not starts:
        return None
    anchor = max(starts)
    context = text[anchor:]
    if _names(context) - {target} or _RELATED.search(context) or _CREDIT.search(context):
        return None
    if quote_start - anchor > 300 or any(_BOUNDARY.match(line["text"]) for pos, line in zip(line_starts, lines, strict=True)
                                        if anchor < pos < quote_start):
        return None
    anchors = _visible(physical, [line for pos, line in zip(line_starts, lines, strict=True)
                                  if pos <= quote_start and pos + len(line["text"]) > anchor])
    if not anchors:
        return None
    return {"version": VERSION, "product": target, "scope": "original_same_column_named_metric_paragraph",
            "support_pages": [physical.number + 1], "lines": anchors}


def product_scope(row, page, physical, products):
    """V4 override preserving existing source scopes and otherwise proving a contiguous column."""
    target = _target(row)
    if target not in PRODUCT_CATALOG:
        return None
    return previous_product_scope(row, page, physical, products) or _same_column_owner(row, page, physical, target)


def surface(row, products=None):
    """Only reopen source context for the established physical semantic family."""
    return physical_v3.surface(row, products)


def analyze(row, page, physical, products=None):
    """Replay the established physical reading where a new original anchor is needed."""
    reason, initial = surface(row, products)
    if not initial:
        return reason, None
    reason, already = physical_v3.analyze(row, page, physical, products)
    if already:
        return "original_context_already_proved", None
    target = _target(row)
    if reason == "physical_clause_printed_boundaries_unproved":
        restored = window(row, page, physical, target)
    elif reason == "physical_clause_has_no_verified_product":
        restored = (physical_v3.printed_window(row, page, physical, target)
                    or physical_v3.quoted_paragraph(row, page, physical, target))
    else:
        return reason, None
    if not restored:
        return reason, None
    literal, bound, archived, geometry = restored
    text = _text(literal)
    if (not text.endswith(tuple("。！？!?"))
            and not physical_v3._CLOSED_TAIL.search(re.split(r"[，,；;。！？!?]", text)[-1])):
        return "physical_clause_open_predicate", None
    if physical_v3.missing_physical_assertion(_text(row.get("statement")), text):
        return "another_summarized_metric_lacks_printed_context", None
    final = physical_v3._reading(row, text)
    if (not final or any(initial[key] != final[key] for key in ("family", "assertion"))
            or initial["condition"] and initial["condition"] != final["condition"]
            or initial["period"] and initial["period"] != final["period"]):
        return "expanded_physical_clause_has_different_role", None
    scoped = {**row, "quote": literal, "evidence": bound}
    if final["explicit_owner"]:
        scope = {"product": target, "scope": "named_in_physical_outcome", "page_number": row["page_number"]}
    else:
        scope = physical_v3.product_scope(scoped, page, physical, products) or _same_column_owner(scoped, page, physical, target)
        if not scope:
            return "physical_clause_has_no_verified_product", None
    if geometry.get("version") != VERSION and scope.get("version") != VERSION:
        return "original_context_already_proved", None
    family, action, conclusion = final["family"], final["assertion"], final["outcome"]
    topic = row.get("topic_slot")
    metric = "unknown"
    if action != "forecast_or_view":
        topic = "risk"
    elif family != "balance":
        if topic in {"risk", "policy", "other"}:
            topic = family
        same_summary = physical_v3._metric_sign(_text(row.get("statement")), family)
        source_sign = physical_v3._metric_sign(conclusion, family)
        if same_summary == source_sign:
            metric = source_sign
    subject, period = row.get("subject"), final["period"]
    fields = {
        "statement": text, "quote": literal,
        "subject": subject if subject and _text(subject) in text else target,
        "topic_slot": topic, "assertion_role": action,
        "stance_type": "fundamental_driver" if action == "forecast_or_view" else "risk_watch",
        "price_direction": None, "price_implication": "unknown", "price_level": "unknown",
        "direction": "unknown", "metric_direction": metric, "condition_text": final["condition"],
        "horizon_text": period, "horizon_bucket": physical_v3._BUCKETS.get(period, "unspecified"),
        **retained_driver_fields(row, text),
    }
    if action == "forecast_or_view":
        fields["conviction"] = physical_v3._printed_conviction(conclusion, family)
    return "bound_physical_original_context", {
        "fields": fields, "rule_version": VERSION, "source_evidence": bound,
        "archived_evidence": archived, "semantics": final, "product_scope": scope,
        "layout": geometry, "admission": False,
    }


def _scoped_organization(row, physical):
    name = _text(row.get("attribution_name"))
    if not name or not re.fullmatch(r"[\u3400-\u9fff]{2,19}", name):
        return None
    quote = _text(row.get("quote"))
    evidence = row.get("evidence") or {}
    glyphs = native_literal_lines(physical, evidence, row["quote"]) if quote else None
    printed = _paper_lines(physical)
    selected = _line_order(printed, glyphs) if glyphs else None
    if not selected:
        return None
    first, last = selected[0], selected[-1]
    top, bottom = first["bbox"][1], last["bbox"][3]
    candidates = [(line, match["author"]) for line in printed if line["bbox"][1] <= top + .002
                  and top - line["bbox"][1] <= .28 and (match := _ROLE.match(line["text"]))
                  and abs(line["bbox"][0] - first["bbox"][0]) <= .032]
    if not candidates:
        return None
    banner, signer = max(candidates, key=lambda pair: pair[0]["bbox"][1])
    if any(
        _REPRINT.search(line["text"]) and banner["bbox"][1] - .15 <= line["bbox"][1] < banner["bbox"][1]
        and abs(line["bbox"][0] - first["bbox"][0]) <= .08
        for line in printed
    ):
        return None
    if signer != name:
        return None
    if any(
        banner["bbox"][1] + .003 < line["bbox"][1] <= bottom + .002
        and abs(line["bbox"][0] - first["bbox"][0]) <= .05
        and (_BOUNDARY.match(line["text"]) or _heading(line) or _CREDIT.search(line["text"]))
        for line in printed
    ):
        return None
    anchors = _visible(physical, [banner])
    if not anchors or _CREDIT.search(quote):
        return None
    return {"version": VERSION, "rule": "explicit_institution_scope_opinion_banner", "name": name,
            "support_pages": sorted({line["page_number"] for line in anchors}), "lines": anchors}


def prove_byline(row, physical, active):
    """Keep existing byline evidence; extend only explicit original institutional authorship."""
    number = physical.number + 1
    if (row.get("attribution_kind") != "author" or row.get("page_number") != number
            or number not in active or physical.rotation):
        return None
    return previous_byline(row, physical, active) or _scoped_organization(row, physical)
