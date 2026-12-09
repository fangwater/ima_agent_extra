"""Reconcile a risk watch only with the product printed above its numbered list."""

import re

import pymupdf

from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS, compute_view_score
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_CONFLICT, PRODUCT_SENTIMENT_PENDING, price_evidence_hold

VERSION = "numbered-risk-product-scope-v2"
PREVIOUS_VERSION = "numbered-risk-product-scope-v1"
REVIEW_REASON = "numbered_risk_product_scope_review_pending"
REPAIR_REASON = "numbered_risk_product_scope_other_fields_unproved"
REVIEW_CODE = "bound_numbered_risk_product_scope"
_ATTRIBUTION_UNPROVED = "numbered_risk_attribution_name_not_bound"
_STATEMENT_UNPROVED = "numbered_risk_statement_price_signal_not_bound"
_RISK = re.compile(r"[■◆◼▪➢✓⚫●•]*(?:风险|风险提示|风险关注)[:：]?")
_PRODUCT_HEADING = re.compile(r"(?P<product>[^：:]{1,14})[:：]")
_ITEM = re.compile(r"(?P<number>[1-9])[、.．](?P<body>[^：:]+)")
_PRICE_SIGNAL = re.compile(r"上涨|下跌|偏空|偏多|涨价|跌价|做多|做空|走强|走弱|承压|支撑")
_NATIVE_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES


def candidate(row):
    evidence = row.get("evidence") or {}
    return (row.get("diagnostics") == [PRODUCT_CONFLICT]
            and row.get("review_status") in {"ready_for_review", "needs_code_repair"}
            and row.get("review_reason") != REVIEW_REASON
            and row.get("stance_type") == "risk_watch" and row.get("topic_slot") == "risk"
            and row.get("assertion_role") in {"risk_factor", "monitoring"}
            and row.get("attribution_kind") == "author"
            and row.get("price_direction") is None and row.get("price_implication") == "unknown"
            and row.get("direction") == row.get("metric_direction") == "unknown"
            and row.get("strategy_action") in {None, "none"}
            and row.get("target_product") in PRODUCT_CATALOG
            and row.get("page_number") == evidence.get("page_number")
            and evidence.get("source_kind") == "native_block"
            and not any(row.get(field) for field in ("contract", "long_leg", "short_leg", "condition_text",
                                                     "entry_zone", "stop_loss", "target_zone")))


def _paper_lines(page):
    result = []
    for block in page.get_text("dict", flags=_NATIVE_FLAGS)["blocks"]:
        for line in block.get("lines", ()):
            text = _text("".join(span["text"] for span in line["spans"]))
            if text:
                rect = line["bbox"]
                bounds = [round(rect[i] / extent, 8) for i, extent in
                          enumerate((page.rect.width, page.rect.height, page.rect.width, page.rect.height))]
                result.append({"text": text, "bbox": bounds})
    return sorted(result, key=lambda line: (line["bbox"][1], line["bbox"][0]))


def _heading(line):
    match = _PRODUCT_HEADING.fullmatch(line["text"])
    if match:
        product = PRODUCT_SYNONYMS.get(match["product"], match["product"])
        if product in PRODUCT_CATALOG:
            return product
    return None


def _inside(inner, outer):
    margin = .001
    return (outer[0] - margin <= inner[0] <= inner[2] <= outer[2] + margin
            and outer[1] - margin <= inner[1] <= inner[3] <= outer[3] + margin)


def _risk_section(lines, quote_line, target):
    left = quote_line["bbox"][0]
    column = [line for line in lines if abs(line["bbox"][0] - left) <= .02]
    quote_index = column.index(quote_line)
    heading_index = next((i for i in reversed(range(quote_index)) if _heading(column[i])), None)
    if heading_index is None or _heading(column[heading_index]) != target:
        return None
    risk_index = next((i for i in reversed(range(heading_index + 1, quote_index))
                       if _RISK.fullmatch(column[i]["text"])), None)
    if risk_index is None:
        return None
    items = []
    previous = column[risk_index]
    for line in column[risk_index + 1:]:
        match = _ITEM.fullmatch(line["text"])
        if (not match or int(match["number"]) != len(items) + 1
                or not 0 <= line["bbox"][1] - previous["bbox"][3] <= .037):
            break
        items.append(line)
        previous = line
    if quote_line not in items:
        return None
    return column[heading_index], column[risk_index], items


def prove(row, page, physical, lines=None):
    """Bind archived native evidence to printed numbered items and their heading."""
    if not candidate(row) or physical.rotation or physical.number + 1 != row["page_number"]:
        return None
    evidence = _proof(row, page, row["evidence"])
    if not evidence or len(evidence["bboxes"]) != 1:
        return None
    box, = evidence["bboxes"]
    lines = _paper_lines(physical) if lines is None else lines
    bound = [line for line in lines if _inside(line["bbox"], box)]
    if not bound or "".join(line["text"] for line in bound) != _text(evidence["matched_text"]):
        return None
    quote = _text(row["quote"]).rstrip("。；;，,")
    if len(quote) < 5:
        return None
    section = _risk_section(lines, bound[0], row["target_product"])
    if section is None:
        return None
    product, label, items = section
    if any(line not in items for line in bound):
        return None
    # The old quote must select whole numbered items (or one item without its
    # numeral), even when the PDF block bundles several lines together.
    selections = []
    for start, line in enumerate(bound):
        body = _ITEM.fullmatch(line["text"])["body"].rstrip("。；;，,")
        if quote == body:
            selections.append([line])
        for end in range(start + 1, len(bound) + 1):
            selected = bound[start:end]
            if quote == "".join(item["text"] for item in selected).rstrip("。；;，,"):
                selections.append(selected)
    if len(selections) != 1:
        return None
    # Reject a competing heading within the evidence column, including a
    # slightly indented heading that is outside the narrow left-edge band.
    if any(_heading(line) not in {None, row["target_product"]}
           and product["bbox"][3] <= line["bbox"][1] <= selections[0][-1]["bbox"][3]
           and min(line["bbox"][2], box[2]) > max(line["bbox"][0], box[0]) for line in lines):
        return None
    return {"rule_version": VERSION, "page_number": row["page_number"], "target_product": row["target_product"],
            "product_heading": product, "risk_heading": label, "selected_items": selections[0],
            "nearby_numbered_items": items, "evidence": evidence, "admission": False}


def correct(row, proof, *, queue_review=False):
    if proof["rule_version"] == PREVIOUS_VERSION:
        return {
            **row, "review_status": "needs_code_repair", "review_reason": REVIEW_REASON,
            "code_repairs": [*row.get("code_repairs", ()),
                             {"code": "numbered_risk_product_scope", "source_proof": proof}],
        }
    unresolved = {}
    if row.get("attribution_name"):
        unresolved["attribution_name"] = _ATTRIBUTION_UNPROVED
    invented_price = set(_PRICE_SIGNAL.findall(_text(row.get("statement")))) - set(_PRICE_SIGNAL.findall(_text(row["quote"])))
    if invented_price:
        unresolved["statement"] = _STATEMENT_UNPROVED
    status = "needs_code_repair" if unresolved else "ready_for_review" if queue_review else "review_required"
    reason = REPAIR_REASON if unresolved else REVIEW_REASON
    result = {
        **row, "review_status": status, "review_reason": reason,
        "diagnostics": [*unresolved.values(), PRODUCT_SENTIMENT_PENDING],
        "code_repairs": [*(row.get("code_repairs") or ()), {
            "code": REVIEW_CODE, "rule_version": VERSION, "source_proof": proof,
            "unproved_fields": unresolved, "original_diagnostics": row["diagnostics"],
            "original_review_status": row["review_status"], "original_review_reason": row.get("review_reason"),
        }],
    }
    if not price_evidence_hold(result) or compute_view_score(row)[0] != compute_view_score(result)[0]:
        raise ValueError("Product-scope evidence changed price admission")
    return result


def reconcile(rows, pages, pdf, digest, active, *, run_review=False):
    """Optional ordinary reprojection: bind only selected, non-skipped source pages."""
    candidates = [row for row in rows if candidate(row) and row["page_number"] in active
                  and row["page_number"] in pages]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Numbered risk scope source hash differs")
    changes, paper = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(document):
                raise ValueError("Numbered risk scope page lies outside the source PDF")
            page = document[number - 1]
            if number not in paper:
                paper[number] = _paper_lines(page)
            if proof := prove(row, pages[number], page, paper[number]):
                changes[row["item_id"]] = correct(row, proof, queue_review=run_review)
    return [changes.get(row["item_id"], row) for row in rows]
