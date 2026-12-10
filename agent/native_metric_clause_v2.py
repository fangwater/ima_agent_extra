"""Read complete physical metric blocks, including explicit cross-product premises."""

from statistics import median
import re

import pymupdf

from . import native_physical_prose_v2 as prose
from .historical_driver_fields import retained_driver_fields
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_direction_claims import _continues_previous_page, _table_contaminated
from .native_driver_eligibility import eligible_state
from .native_line_visibility import native_line_visibility
from .native_scope_binding import product_scope
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-metric-clause-v2"
_FLAGS = pymupdf.TEXTFLAGS_BLOCKS & ~pymupdf.TEXT_PRESERVE_IMAGES
_BULLET = re.compile(r"^(?:[◆●■▪▶]|[①②③④⑤⑥⑦⑧⑨⑩]|\(?\d{1,2}[、）.)])")
_INDEPENDENT = re.compile(r"^(?:【[^】；。]{1,25}】|(?:图|表)\d{1,3}|风险提示|免责声明|数据来源|(?:[一二三四五六七八九十]+|\d{1,2})、)")
_INCOMPLETE = re.compile(
    r"[，,、:：/\\+＋—-]$|(?:以及|并且|并将|预计|意味着|因此|短期|长期|中期|继续|将会|正在|对标|压力有待|"
    r"在反内卷|但[^；。]{1,18}(?:出口|进口)|[支继拖受及向])$"
)
_DIRECTIONAL = re.compile(
    r"投资建议|期指|期权|单边|追涨|买盘|卖盘|多单|空单|持仓|资金|跟随.{0,8}偏[强弱]|"
    r"(?:短期|中期|后续|后期|盘中)偏[强弱]|(?:向[上下]|[上下]方)想象力|[上下]行驱动"
)
_COMPOUND_LABEL = re.compile(r"[&＆]|(?:锂矿[、与和]锂盐|锂盐[、与和]锂矿)")
_FRAGMENT_START = re.compile(r"^(?:[高低多空]|(?:略|稍|小幅)?(?:收窄|回落|增加|下滑|回升|走强|走弱|延续))[，,。]")
_PREMISE = re.compile(
    r"^(?P<premise>(?:后期|后续|近期|短期|\d{1,2}月)?"
    r"(?:随着|由于|因为|受|考虑到|在|若|如果|一旦)[^，,；;。！？!?]{4,85})[，,](?P<outcome>.+)$"
)
_LINKED = re.compile(
    r"^(?P<premise>[^；;。！？!?]{6,85}?)[，,]?(?:预计|或将|或|有望)?(?:带动|导致|促使|推动|令|使)(?P<outcome>.+)$"
)
_PREFIX = r"(?:(?:预计|预期|短期|后续|后期|国内|海外|全球|全国|则)){0,3}"
_ENDING = "。！？!?；;"


def _target(row):
    target = row.get("target_product")
    return PRODUCT_SYNONYMS.get(target, target)


def _known_layout_start(text, target):
    label = rf"(?:{_owner_pattern(target)})(?:方面|开工率?|供应|供给|需求|消费|产量|库存|成本|利润|加工费)?[:：]"
    return bool(_BULLET.match(text) or _INDEPENDENT.match(text) or prose._HEADING.match(text)
                or re.match(label, text, re.I))


def _metric_body(text):
    text = _BULLET.sub("", text, count=1)
    return prose._HEADING.sub("", text, count=1)


def _reading(text, topic, target, row):
    """The related product may occur in a premise, never as owner of the outcome."""
    if (not 8 <= len(text) <= 280 or prose._MARKET.search(text) or prose._SOURCE.search(text)
            or _DIRECTIONAL.search(text) or _INCOMPLETE.search(text) or _COMPOUND_LABEL.search(text)
            or _FRAGMENT_START.search(text) or prose._BROKEN_START.search(text)):
        return None
    body = _metric_body(text)
    named = set(detect_page_products({"text": body}))
    competitors = named - {target}
    if not competitors:
        reading = prose._reading(body, topic, target, row)
        if not reading:
            return None
        return {**reading, "premise": None, "premise_products": [], "outcome": body}
    pair = _PREMISE.fullmatch(body) or _LINKED.fullmatch(body)
    if not pair:
        return None
    premise, outcome = pair["premise"], pair["outcome"]
    outcome_products = set(detect_page_products({"text": outcome}))
    if (outcome_products != {target} or
            set(detect_page_products({"text": premise})) - {target} != competitors):
        return None
    first = prose._CLAUSE.search(outcome)
    if not first or not re.match(rf"{_PREFIX}(?:{_owner_pattern(target)})", first.group(), re.I):
        return None
    # Preserve a printed if-clause and keep ordinary causal premises verbatim.
    conditional = prose._CONDITION.search(premise)
    original = _text(row.get("condition_text"))
    if original and (not conditional or original != premise):
        return None
    if conditional and not prose._CONDITION_CLAUSE.match(premise + "，"):
        return None
    reading = prose._reading(outcome, topic, target, {**row, "condition_text": None})
    if not reading or not reading["explicit_owner"]:
        return None
    return {**reading, "condition": premise if conditional else None, "premise": premise,
            "premise_products": sorted(competitors), "outcome": outcome}


def _eligible(row):
    return (eligible_state(row) and row.get("topic_slot") in prose._METRICS
            and row.get("stance_type") == "fundamental_driver" and row.get("assertion_role") == "forecast_or_view"
            and row.get("attribution_kind") == "author" and row.get("strategy_action") in {None, "none"}
            and row.get("price_level") in {None, "unknown"}
            and not any(row.get(k) for k in ("contract", "entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg",
                                              "horizon_start", "horizon_end")))


def surface(row, products=None):
    target = _target(row)
    if not _eligible(row) or target not in PRODUCT_CATALOG:
        return "outside_metric_clause_scope", None
    evidence = row.get("evidence") or {}
    quote = _text(row.get("quote"))
    block = _text(evidence.get("matched_text"))
    if (evidence.get("source_kind") not in prose._NATIVE or not evidence.get("bboxes")
            or not 8 <= len(quote) <= 260 or block.count(quote) != 1):
        return "unproved_metric_clause_binding", None
    from . import native_metric_claims, native_physical_forecasts
    if native_metric_claims.surface(row)[1] or native_physical_forecasts.surface(row, products)[1]:
        return "covered_by_specific_physical_surface", None
    closed = prose._sentence(evidence["matched_text"], quote)
    if closed:
        literal, _, _ = closed
        reading = _reading(_text(literal), row["topic_slot"], target, row)
        if not reading or not reading["premise_products"]:
            return "outside_linked_product_sentence", None
        return "metric_clause_surface", {"literal": literal, "target": target, "layout": False, **reading}
    # Archived native binding can contain just the routed lines intersecting a
    # clipped quotation. Its printed paragraph is verified during analysis.
    reading = _reading(quote.rstrip("；;"), row["topic_slot"], target, row)
    if not reading:
        return "unproved_metric_clause_predicate", None
    return "metric_clause_surface", {"literal": None, "target": target, "layout": True, **reading}


def _native_blocks(physical):
    width, height = physical.rect.width, physical.rect.height
    return [([x0 / width, y0 / height, x1 / width, y1 / height], text.strip())
            for x0, y0, x1, y1, text, _, kind in physical.get_text("blocks", flags=_FLAGS)
            if kind == 0 and _text(text)]


def _continuous_runs(physical, evidence, target):
    """Join neighboring printed wraps in the quotation's own page column."""
    anchors = evidence["bboxes"]
    native = []
    for bounds, text in _native_blocks(physical):
        left, top, right, bottom = bounds
        if not any(abs(left - box[0]) <= .028
                   and min(right, box[2]) - max(left, box[0]) > .45 * min(right - left, box[2] - box[0])
                   and top <= box[3] + .12 and bottom >= box[1] - .12 for box in anchors):
            continue
        native.append((bounds, text))
    native.sort(key=lambda item: (item[0][1], item[0][0]))
    run = []
    for box, text in native:
        if run:
            previous, _ = run[-1]
            size = min(box[3] - box[1], previous[3] - previous[1])
            gap = box[1] - previous[3]
            if not -.0015 <= gap <= .70 * size or _known_layout_start(_text(text), target):
                yield run
                run = []
        run.append((box, text))
    if run:
        yield run


def _restore(row, physical, target):
    quote = _text(row["quote"])
    runs = ["\n".join(text for _, text in blocks) for blocks in _continuous_runs(physical, row["evidence"], target)]
    matches = {}
    for raw in runs:
        closed = prose._sentence(raw, quote)
        if not closed:
            continue
        literal, before, after = closed
        prior = prose._SENTENCE.split(before.rstrip(prose._TERMINAL))[-1]
        if prose._SOURCE.search(prior) or prose._DEPENDENT.search(after):
            return None
        matches[_text(literal)] = literal
    if len(matches) > 1:
        return None
    if matches:
        literal, = matches.values()
        layout = False
    else:
        blocks = [raw for _, raw in _native_blocks(physical) if quote in _text(raw)]
        if len(blocks) != 1:
            return None
        literal, = blocks
        layout = True
    reading = _reading(_text(literal).rstrip("；;"), row["topic_slot"], target, row)
    if not reading:
        return None
    return {"literal": literal, "target": target, "layout": layout, "restored": True, **reading}


def _layout_receipt(physical, evidence, quote, glyphs, target):
    """Prove both paragraph edges from physical block and line geometry."""
    literal = _text(quote)
    boxes = [(bounds, _text(raw)) for bounds, raw in _native_blocks(physical)]
    matched = [(box, text) for box, text in boxes if text == literal]
    if len(matched) != 1:
        return None
    bounds, _ = matched[0]
    left, top, right, bottom = bounds
    if not all(any(container[0] - .003 <= line["bbox"][0] <= line["bbox"][2] <= container[2] + .003
                   and container[1] - .003 <= line["bbox"][1] <= line["bbox"][3] <= container[3] + .003
                   for container in evidence["bboxes"]) for line in glyphs):
        return None
    line_height = median(line["bbox"][3] - line["bbox"][1] for line in glyphs)
    column = [(box, line) for box, line in boxes if box != bounds and
              min(right, box[2]) - max(left, box[0]) >= .45 * min(right - left, box[2] - box[0])]
    prior = max(((box, line) for box, line in column if box[3] <= top + .001),
                key=lambda item: item[0][3], default=None)
    following = min(((box, line) for box, line in column if box[1] >= bottom - .001),
                    key=lambda item: item[0][1], default=None)
    opening = _known_layout_start(literal, target)
    if prior:
        box, text = prior
        if (prose._SOURCE.search(text) and top - box[3] < 2 * line_height
                or not opening and not text.endswith(tuple(_ENDING)) and top - box[3] < .65 * line_height):
            return None
    elif not opening and _continues_previous_page(physical):
        return None
    if not following:
        return None
    box, text = following
    if prose._DEPENDENT.search(text):
        return None
    if not _known_layout_start(text, target) and box[1] - bottom < .75 * line_height:
        return None
    if not opening and not prior and top < .15:
        return None
    return {"native_block_bbox": bounds, "opens_with_label": opening,
            "preceding_block_bbox": prior[0] if prior else None, "following_block_bbox": box}


def analyze(row, page, physical, products=None):
    reason, candidate = surface(row, products)
    if not candidate:
        return reason, None
    if physical.rotation or page["page_number"] != row["page_number"] or physical.number + 1 != row["page_number"]:
        return "unproved_metric_clause_page", None
    if candidate["literal"] is None:
        candidate = _restore(row, physical, candidate["target"])
        if not candidate:
            return "unproved_full_printed_metric_paragraph", None
    literal, target = candidate["literal"], candidate["target"]
    archived, bound = _proof(row, page, row["evidence"]), _proof({**row, "quote": literal}, page)
    if (not archived or not bound or not set(bound["block_ids"]) & set(archived["block_ids"])
            or _table_contaminated(bound, page)):
        return "unproved_metric_clause_original_binding", None
    if candidate["explicit_owner"]:
        scope = {"product": target, "scope": "named_metric_clause_owner", "page_number": row["page_number"],
                 "linked_products": candidate["premise_products"]}
    else:
        scope = product_scope({**row, "quote": literal, "evidence": bound}, page, physical, products)
        if not scope:
            return "unproved_metric_clause_product_scope", None
    glyphs = native_literal_lines(physical, bound, literal)
    if not glyphs:
        return "unproved_metric_clause_glyphs", None
    watermark = None
    if not all(native_line_visibility(physical, glyphs)):
        watermark = watermarked_native_line_proof(physical, glyphs)
        if not watermark:
            return "unproved_metric_clause_visibility", None
    layout = _layout_receipt(physical, bound, literal, glyphs, target) if candidate["layout"] else None
    if candidate["layout"] and not layout:
        return "unproved_printed_metric_block_boundary", None
    if not candidate["layout"]:
        # A printed sentence near the top can still be a continuation of a report folio.
        if min(box[1] for box in bound["bboxes"]) <= .15 and _continues_previous_page(physical):
            return "unproved_previous_folio_scope", None
        if any(prose._SOURCE.search(line["text"]) for line in _paper_lines(physical)
               if min(box[1] for box in bound["bboxes"]) - .026 <= line["bbox"][3]
               <= min(box[1] for box in bound["bboxes"])):
            return "unproved_metric_clause_attribution", None
    text = _text(literal)
    old_time = _text(row.get("horizon_text"))
    visible_time = old_time if old_time and old_time in text and prose._TIME.fullmatch(old_time) else None
    subject = row.get("subject")
    fields = {
        "quote": literal, "statement": text,
        "subject": subject if not candidate["premise_products"] and subject and _text(subject) in text else row["target_product"],
        "metric_direction": candidate["direction"], "direction": "unknown", "price_level": "unknown",
        "price_direction": None, "price_implication": "unknown", "condition_text": candidate["condition"],
        "horizon_text": row["horizon_text"] if visible_time else None,
        "horizon_bucket": prose._HORIZON.get(visible_time, "unspecified"),
        **retained_driver_fields(row, text, assessment=candidate["outcome"]),
    }
    return "native_metric_clause_pending_review", {
        "rule_version": VERSION, "fields": fields, "archived_evidence": archived, "source_evidence": bound,
        "layout_boundary": layout, "product_scope": scope, "reading": candidate,
        "native_lines": glyphs, "watermark_proof": watermark, "admission": False,
    }
