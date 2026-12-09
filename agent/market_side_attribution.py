"""Bind reported market positions independently of the report author's view."""

import re

import pymupdf

from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import _native_blocks_compatible, normalize_binding_text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import MARKET_SIDE_ATTRIBUTION as DIAGNOSTIC

VERSION = "market-side-attribution-v1"
ROLE_PATTERN = r"(多头|空头|多方|空方)(?:则|却|也)?认为"
_ROLE = re.compile(ROLE_PATTERN)
_AUTHOR = re.compile(
    r"作者|本报告|本机构|我们|笔者|总体而言|综合来看|操作建议|策略建议|观点总结|"
    r"建议(?:逢|做|持|减|观望)|当前判断|值得注意|总的来看"
)
_UNATTRIBUTED_PRICE = re.compile(
    r"^[^。；;]{0,24}?(?:现货|期货|盘面|期价|价格|运价)(?:短期|近期|仍|将|或|有望|预计|维持|继续|震荡)*"
    r"(?:走强|走弱|偏强|偏弱|下跌|上涨|回调|反弹|筑底)"
)
_PRINTED_DIRECTION = re.compile(
    r"(?:现货|期货|盘面|期价|价格|运价)(?:短期|近期|仍|将|或|有望|预计|维持|继续|震荡|有)*"
    r"(?:冲高空间|下行空间|上行空间|走强|走弱|上涨|下跌|反弹|回调)"
)
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_END = "。！？；;!?"
_STATUSES = {"ready_for_review", "needs_code_repair", "review_required", "code_validated", "verified"}


def _compact(text):
    return normalize_binding_text(text or "")


def surface(row):
    if (row.get("review_status") not in _STATUSES or row.get("strategy_action") not in {None, "none"}
            or DIAGNOSTIC in (row.get("diagnostics") or ())):
        return False
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return False
    quote = _compact(row.get("quote"))
    statement = _compact(row.get("statement"))
    return (bool(_ROLE.search(quote)) and quote.endswith(tuple(_END))
            and not _AUTHOR.search(quote + statement)
            and (row.get("attribution_kind") != "cited_source"
                 or row.get("price_implication") not in {"unknown", None}
                 or row.get("price_direction") not in {"unknown", None}))


def _labels(row):
    product = _compact(row.get("target_product"))
    canonical = PRODUCT_SYNONYMS.get(product, product)
    names = {product, canonical} - {""}
    symbol = PRODUCT_CATALOG.get(canonical, {}).get("symbol")
    if symbol:
        names |= {name + symbol.upper() for name in names} | {symbol.upper()}
    alternatives = "|".join(re.escape(name) for name in sorted(names, key=lambda name: (-len(name), name)))
    prefix = rf"(?P<product>{alternatives})?" if alternatives else ""
    return re.compile(
        rf"(?:^|(?<=[。！？；;])){prefix}(?P<side>多头|空头|多方|空方)(?:则|却|也)?认为",
        re.I,
    )


def _bounds(physical, boxes):
    width, height = physical.rect.width, physical.rect.height
    return [
        physical.get_textbox((x0 * width - .35, y0 * height - .35, x1 * width + .35, y1 * height + .35))
        for x0, y0, x1, y1 in boxes
    ]


def _source_scope(row, page, physical):
    evidence = row["evidence"]
    number = row["page_number"]
    if physical.number + 1 != number or page["page_number"] != number or physical.rotation:
        return None
    quote = _compact(row["quote"])
    proof = _compact(evidence.get("matched_text"))
    boxes = evidence["bboxes"]
    if proof.count(quote) != 1 or _compact("".join(_bounds(physical, boxes))) != proof:
        return None
    blocks = [block for block in page.get("blocks", ()) if block.get("bbox") and block.get("text")]
    indices = [i for i, block in enumerate(blocks) if block["id"] in evidence.get("block_ids", ())]
    if not indices or len(indices) != len(boxes):
        return None
    return quote, proof, blocks, indices


def _extract_spans(label, text):
    ends = list(label.finditer(text))
    return [
        (match, text[match.start():ends[index + 1].start() if index + 1 < len(ends) else len(text)])
        for index, match in enumerate(ends)
    ]


def _pure_side(raw):
    return (
        len(raw) >= 10 and raw.endswith(tuple(_END)) and not _AUTHOR.search(raw)
        and not any(_UNATTRIBUTED_PRICE.match(sentence) for sentence in re.split(r"[。！？；;]", raw)[1:])
    )


def decision(row, page, physical):
    """Return sourced attribution without converting participants' views into an author call."""
    if not surface(row) or not (scope := _source_scope(row, page, physical)):
        return None
    quote, proof, blocks, indices = scope
    labels = _labels(row)
    spans = _extract_spans(labels, quote)
    if not spans or len(spans) > 2 or spans[0][0].start() != 0 or any(not _pure_side(span) for _, span in spans):
        return None
    if len(list(_ROLE.finditer(quote))) != len(spans):
        return None
    groups = {match["side"][0] for match, _ in spans}
    if len(spans) == 2 and groups != {"多", "空"}:
        return None
    name = row.get("attribution_name")
    if row.get("attribution_kind") == "cited_source" and name:
        quoted_roles = {quote[match.start():match.start("side")] + match["side"] for match, _ in spans}
        quoted_roles |= {match["side"] for match, _ in spans}
        if _compact(name) not in quoted_roles:
            return None
    opposite = None
    if len(spans) == 1:
        opposite = _opposite_span(labels, groups, proof, blocks, indices, physical)
        if not opposite:
            return None
    patch = {"attribution_kind": "cited_source"}
    if len(spans) == 2 and row.get("price_implication") == "two_sided":
        patch["price_implication"] = "unknown"
    first = spans[0][0]
    printed_role = quote[first.start():first.end("side")]
    patch["attribution_name"] = (name if name and row["attribution_kind"] == "cited_source"
                                 else printed_role) if len(spans) == 1 else None
    patch = {key: value for key, value in patch.items() if row.get(key) != value}
    return patch, {
        "rule_version": VERSION, "physical_page": page["page_number"],
        "source_kind": row["evidence"]["source_kind"], "source_bboxes": row["evidence"]["bboxes"],
        "quote": row["quote"], "matched_text": row["evidence"]["matched_text"],
        "side_spans": [{"side": match["side"], "quote": span,
                        "explicit_price_phrases": _PRINTED_DIRECTION.findall(span)} for match, span in spans],
        "opposite_context": opposite, "admission": False,
        "original_price_fields": {key: row.get(key) for key in ("price_implication", "price_direction")},
    }


def _opposite_span(labels, groups, proof, blocks, indices, physical):
    # A nearby opposite paragraph is evidence only in the same native text flow.
    # Check the actual source crop for every block selected in the window.
    section_start, section_end = min(indices), max(indices)
    candidates = []
    for index in range(max(0, section_start - 3), min(len(blocks), section_end + 4)):
        if index in indices:
            continue
        chain = blocks[min(index, section_start):max(index, section_end) + 1]
        unit = blocks[index]
        if not _native_blocks_compatible(chain) or any(
            following["bbox"][1] - previous["bbox"][3] > .06 for previous, following in zip(chain, chain[1:])
        ):
            continue
        text = _compact(unit["text"])
        matches = _extract_spans(labels, text)
        for match, span in matches:
            if match["side"][0] not in groups and _pure_side(span):
                if _compact(_bounds(physical, [unit["bbox"]])[0]) != text:
                    continue
                candidates.append((match["side"], unit, span))
    for match, span in _extract_spans(labels, proof):
        if match["side"][0] not in groups and _pure_side(span):
            candidates.append((match["side"], None, span))
    if len(candidates) != 1:
        return None
    side, unit, span = candidates[0]
    return {"side": side, "quote": span, "raw_text": unit["text"] if unit else proof,
            "explicit_price_phrases": _PRINTED_DIRECTION.findall(span),
            "block_id": unit["id"] if unit else None,
            "bbox": unit["bbox"] if unit else None}


def project_candidate(row, page, physical):
    """Keep the quote/statement and raw reasoning, pending independent review."""
    if row.get("review_status") in {"verified", "code_validated"}:
        return None
    result = decision(row, page, physical)
    if not result:
        return None
    patch, proof = result
    trace = {"code": "bound_market_side_attribution", "rule_version": VERSION,
             "source_proof": proof, "from": {key: row.get(key) for key in patch}, "to": patch}
    candidate = {**row, **patch, "review_status": "needs_code_repair",
                 "review_reason": "market_side_attribution_corrected_awaiting_independent_review",
                 "diagnostics": list(dict.fromkeys([*(row.get("diagnostics") or ()), DIAGNOSTIC])),
                 "code_repairs": [*(row.get("code_repairs") or ()), trace]}
    candidate["template_statement"] = build_template_statement(candidate)
    return candidate


def reconcile_market_side_views(rows, pages, pdf, digest):
    """Share the physical attribution proof between fresh pages and historical replay."""
    if not any(surface(row) and row["page_number"] in pages for row in rows):
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Market-side attribution original PDF differs")
    revised = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for index, row in enumerate(rows):
            number = row["page_number"]
            if number in pages and 1 <= number <= len(source) and surface(row):
                revised[index] = project_candidate(row, pages[number], source[number - 1]) or row
    return revised
