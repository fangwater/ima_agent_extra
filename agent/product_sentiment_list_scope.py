"""Bind a numbered driver to its printed product and polarity on a standalone PDF page."""

import re

import pymupdf

from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK, _bbox
from .price_read_protection import PRODUCT_CONFLICT, PRODUCT_SENTIMENT_PENDING
from .view_usage import product_scope

VERSION = "product-sentiment-list-scope-v1"
PENDING_DIAGNOSTIC = PRODUCT_SENTIMENT_PENDING
PENDING_REASON = "product_sentiment_list_scope_corrected_awaiting_semantic_review"
_HEAD = re.compile(r"利(?P<side>多|空)[:：](?P<item>.+)")
_ITEM = re.compile(r"^(?P<index>[1-9]\d?)[.．、)）](?P<body>.+)$")
_EXCHANGE_CONTRACT = re.compile(r"合约|期货|盘面|看涨|看跌|做多|做空|逢高|逢低|套利|止损|止盈")
_PARTY_OR_CONDITION = re.compile(r"据|认为|表示|声称|称|传言|如果|若|一旦|前提|除非|[“”]")
_COPPER_MATERIAL = re.compile(r"铜精矿|铜矿|精铜|电解铜|精炼铜|锗|伦铜|美铜|铜现货")
_ALLOWED_NATIVE = frozenset({"native_block", "native_adjacent_blocks", "native_multi_blocks"})
_SIGNS = {"空": "bearish", "多": "bullish"}
_SIGNED_BYLINE = re.compile(r"(?P<department>[\u4e00-\u9fff]{3,26}(?:投资咨询部|研究所|研究院))(?P<name>[\u4e00-\u9fff]{2,4})")
_F_LINE = re.compile(r"(?:期货)?从业资格(?:证)?(?:号)?[:：]F\d{6,9}", re.I)
_Z_LINE = re.compile(r"(?:期货)?投资咨询(?:从业资格|资格)?(?:证)?(?:号)?[:：]Z\d{6,9}", re.I)


def _canonical(label):
    label = _text(label)
    if not label or _COPPER_MATERIAL.search(label):
        return None
    name = PRODUCT_SYNONYMS.get(label) or PRODUCT_SYNONYMS.get(label.casefold()) or label
    return name if name in PRODUCT_CATALOG else None


def surface(row):
    target = _canonical(row.get("target_product"))
    evidence = row.get("evidence") or {}
    quote = _text(row.get("quote"))
    diagnoses = row.get("diagnostics") or ()
    if (
        row.get("review_status") != "needs_code_repair"
        or PRODUCT_CONFLICT not in diagnoses or PENDING_DIAGNOSTIC in diagnoses
        or row.get("stance_type") not in {"fundamental_driver", "risk_watch"}
        or row.get("attribution_kind") != "author"
        or row.get("price_implication") not in _SIGNS.values()
        or row.get("price_direction") not in {None, "unknown"}
        or row.get("strategy_action") not in {None, "none"}
        or any(row.get(k) for k in ("condition_text", "contract", "entry_zone", "target_zone", "stop_loss",
                                    "long_leg", "short_leg"))
        or evidence.get("source_kind") not in _ALLOWED_NATIVE or not evidence.get("bboxes")
        or not target or not 4 <= len(quote) <= 180
        or _EXCHANGE_CONTRACT.search(quote) or _PARTY_OR_CONDITION.search(quote)
    ):
        return False
    if target == "铜" and (_COPPER_MATERIAL.search(quote) or product_scope(row)[1]):
        return False
    return bool(_HEAD.search(_text(evidence.get("matched_text"))))


def _native_lines(physical):
    result = []
    for block in physical.get_text("dict", sort=True)["blocks"]:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            text = _text("".join(span["text"] for span in line["spans"]))
            if text:
                result.append({"text": text, "bbox": _bbox(line["bbox"], physical)})
    return result


def _parse_page(lines, target):
    # The standalone page has one product title and two opposite, contiguous
    # numbered groups. Any extra heading, row, footer or continuation fails.
    if len(lines) < 5 or len(lines) > 24 or _canonical(lines[0]["text"]) != target:
        return None
    heading, *body = lines
    common_left = heading["bbox"][0]
    if not .06 <= heading["bbox"][1] <= .3:
        return None
    groups = []
    for line in body:
        old = groups[-1] if groups else None
        if old and line["bbox"][1] <= old["lines"][-1]["bbox"][1]:
            return None
        if scope := _HEAD.fullmatch(line["text"]):
            if abs(line["bbox"][0] - common_left) > .018 or old and old["side"] == scope["side"]:
                return None
            groups.append({"side": scope["side"], "lines": [], "items": []})
            item = _ITEM.fullmatch(scope["item"])
        elif old and abs(line["bbox"][0] - common_left) <= .06:
            item = _ITEM.fullmatch(line["text"])
        else:
            return None
        group = groups[-1]
        if not item or int(item["index"]) != len(group["items"]) + 1:
            return None
        group["lines"].append(line)
        group["items"].append(item["body"])
    if len(groups) != 2 or any(len(g["items"]) < 2 for g in groups):
        return None
    return heading, groups


def _fits(box, allowed):
    left, top, right, bottom = box
    return any(a - .001 <= left < right <= c + .001 and b - .001 <= top < bottom <= d + .001
               for a, b, c, d in allowed)


def _author_signature(physical, claimed):
    name = _text(claimed)
    if not name or name == "unknown":
        return {} if not name else None
    cover = physical.parent[0]
    if cover.rotation:
        return None
    lines = _native_lines(cover)
    matches = []
    for signer, f_line, z_line in zip(lines, lines[1:], lines[2:]):
        byline = _SIGNED_BYLINE.fullmatch(signer["text"])
        if name != signer["text"] and (not byline or name not in {byline["department"], byline["name"]}):
            continue
        if (_F_LINE.fullmatch(f_line["text"]) and _Z_LINE.fullmatch(z_line["text"])
                and abs(signer["bbox"][0] - f_line["bbox"][0]) < .04
                and abs(f_line["bbox"][0] - z_line["bbox"][0]) < .04
                and 0 < z_line["bbox"][1] - signer["bbox"][1] < .14):
            matches.append({"page_number": 1, "printed_signature": signer,
                            "credentials": [f_line, z_line], "archived_name": claimed})
    return matches[0] if len(matches) == 1 else None


def proof(row, page, physical):
    """Return a scope proof without admitting the view or rewriting its claim."""
    if (not surface(row) or physical.rotation or row["page_number"] != page["page_number"]
            or physical.number + 1 != row["page_number"]):
        return None
    evidence = row["evidence"]
    original = _proof(row, page, evidence)
    if not original or any(original.get(k) != evidence.get(k) for k in ("source_kind", "matched_text")):
        return None
    width, height = physical.rect.width, physical.rect.height
    crops = [
        physical.get_textbox((a * width - .35, b * height - .35, c * width + .35, d * height + .35))
        for a, b, c, d in original["bboxes"]
    ]
    if _text("".join(crops)) != _text(original["matched_text"]):
        return None
    target = _canonical(row["target_product"])
    page_scope = _parse_page(_native_lines(physical), target)
    if not page_scope:
        return None
    attribution = _author_signature(physical, row.get("attribution_name"))
    if attribution is None:
        return None
    heading, groups = page_scope
    quote = _text(row["quote"])
    matched = [
        (g, group_line, item)
        for g in groups for group_line, item in zip(g["lines"], g["items"])
        if quote in {item, group_line["text"], re.sub(r"^利[多空][:：]", "", group_line["text"])}
    ]
    for g in groups:
        if quote == "".join(line["text"] for line in g["lines"]):
            matched.append((g, None, "".join(g["items"])))
    if len(matched) != 1:
        return None
    group, selected, item = matched[0]
    if _SIGNS[group["side"]] != row["price_implication"]:
        return None
    selected = [selected] if selected else group["lines"]
    if not all(_fits(line["bbox"], original["bboxes"]) for line in selected):
        return None
    return {
        "rule_version": VERSION, "page_number": page["page_number"], "target_product": target,
        "source_product": heading, "sentiment": "利" + group["side"], "sentiment_header": group["lines"][0],
        "selected_lines": selected, "opposite_header": next(g["lines"][0] for g in groups if g is not group),
        "driver_words": item, "original_binding": original, "cover_attribution": attribution,
        "admission": False,
    }


def correct(row, source_proof, *, queue_review=False):
    """Replace only the disproved product diagnosis, preserving the review hold."""
    remaining = [reason for reason in row["diagnostics"] if reason != PRODUCT_CONFLICT]
    status = "needs_code_repair" if remaining else ("ready_for_review" if queue_review else "review_required")
    return {
        **row,
        "review_status": status,
        "review_reason": PENDING_REASON,
        "diagnostics": [*remaining, PENDING_DIAGNOSTIC],
        "code_repairs": [*(row.get("code_repairs") or ()), {
            "code": "bound_product_sentiment_list_scope",
            "rule_version": VERSION,
            "source_proof": source_proof,
            "original_review_status": row["review_status"],
            "original_review_reason": row.get("review_reason"),
            "original_diagnostics": row["diagnostics"],
        }],
    }


def review_source(row):
    if PENDING_DIAGNOSTIC not in row.get("diagnostics", ()):
        return {}
    for repair in reversed(row.get("code_repairs") or ()):
        if repair.get("rule_version") == VERSION and repair.get("code") == "bound_product_sentiment_list_scope":
            binding = repair["source_proof"]
            return {key: binding[key] for key in ("source_product", "sentiment", "sentiment_header", "selected_lines")}
    return {}


def reconcile_initial_views(rows, pages, pdf, digest, *, run_review):
    candidates = [(i, row) for i, row in enumerate(rows)
                  if row["page_number"] in pages and surface(row)]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Numbered driver list PDF differs from its pinned source")
    revised = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for index, row in candidates:
            number = row["page_number"]
            if 1 <= number <= len(source) and (binding := proof(row, pages[number], source[number - 1])):
                revised[index] = correct(row, binding, queue_review=run_review)
    return revised
