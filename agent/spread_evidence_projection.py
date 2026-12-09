"""Project proved spread fields from the original native PDF for old and new runs."""

import re

import pymupdf

from .luna_digest_v2_contract import build_template_statement, page_extraction_schema, project_page_extraction
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .spread_evidence_recovery import (
    DIAGNOSTIC, VERSION, _MONTH_PAIR, _OUTLOOK, _POLYOLEFIN_SPREAD_NAMES, _WEIGHTED_PAIR, _clean,
    _product_symbols, _proposal, _sentence_context_safe, supported_strategy,
)

_ALLOWED_STATUSES = {"needs_code_repair", "ready_for_review"}
_RAW_FIELDS = page_extraction_schema()["properties"]["views"]["items"]["properties"]
_SUBJECT_STOP = re.compile(r"【|】|新闻|来源|止盈|止损|观点汇总|风险提示")
_EXTERNAL = re.compile(r"据悉|据报道|市场传言|受访者|调研对象|交易员称|引述|引用|第三方")
_CREDIT = re.compile(r"(?:资料|数据|信息|图片)?来源|图表?\d|制图|作者以外")
_PUBLISHER = re.compile(r"期货|证券|研究院|研究咨询部|研究发展部|研究中心")
_SIGNATURE = re.compile(r"投资咨询证|交易咨询证|执业资格|[FZ]\d{6,9}")
CONTEXT_DIAGNOSTIC = "spread_source_context_unproved"
_NARROW = {"缩小", "收窄", "偏弱运行", "走弱", "回落"}


def eligible(row):
    return row.get("review_status") in _ALLOWED_STATUSES and row.get("diagnostics") == [DIAGNOSTIC]


def _subject_supported(row, quote):
    subject = _clean(row.get("subject"))
    if not subject or _SUBJECT_STOP.search(subject):
        return False
    products, symbols = _product_symbols(row)
    weighted = _WEIGHTED_PAIR.fullmatch(quote)
    if weighted:
        contracts = {weighted[key].upper() for key in ("left", "right")}
        return set(re.findall(r"[A-Z]{1,3}\d{2,4}", subject.upper())) <= contracts and (
            "价差" in subject or "跨品种" in subject
        )
    if _OUTLOOK.fullmatch(quote):
        return any(key in subject for key in ("价差", "LP", "L-P", "L-PP"))
    return not re.search(r"\d{3,4}", subject) and (
        subject in {"套利", "跨期套利", "跨期价差", "月间套利"}
        or any(product in subject for product in products)
        or any(re.search(rf"(?<![A-Z]){re.escape(symbol)}(?![A-Z])", subject, re.I) for symbol in symbols)
    )


def _role_lines(name, text):
    if not name:
        return []
    name = normalize_binding_text(name)
    lines = [normalize_binding_text(line) for line in text.splitlines() if line.strip()]
    matches = []
    for index, line in enumerate(lines):
        if name not in line or _CREDIT.search(line):
            continue
        if _SIGNATURE.search(line) or (
            _SIGNATURE.search("".join(lines[index + 1:index + 3])) and len(line) <= 24
        ) or (_PUBLISHER.search(name) and line == name):
            matches.append(line)
    return list(dict.fromkeys(matches))


def _physical_proof(row, evidence, page, physical):
    number = row["page_number"]
    if physical.number + 1 != number or page["page_number"] != number or physical.rotation:
        return None
    rebound = bind_quote_to_page(row["quote"], page)
    fields = ("page_number", "source_kind", "block_ids", "bboxes", "matched_text")
    if not rebound or any(rebound.get(key) != evidence.get(key) for key in fields):
        return None
    width, height = physical.rect.width, physical.rect.height
    boxes = [
        physical.get_textbox((x0 * width - .35, y0 * height - .35, x1 * width + .35, y1 * height + .35))
        for x0, y0, x1, y1 in evidence["bboxes"]
    ]
    quote = _clean(row["quote"])
    matched = normalize_binding_text(evidence["matched_text"])
    if normalize_binding_text("".join(boxes)) != matched:
        return None
    text = physical.get_text("text")
    compact = normalize_binding_text(text)
    if compact.count(quote) != 1 or matched.count(quote) != 1 or not _subject_supported(row, quote):
        return None
    before, _, after = matched.partition(quote)
    if _EXTERNAL.search(before[-32:] + quote + after[:32]):
        return None
    if row["strategy_action"] == "none" and not _sentence_context_safe(quote, matched):
        return None
    role_lines = _role_lines(row.get("attribution_name"), text)
    if row.get("attribution_name") and not role_lines:
        return None
    return {"quote": row["quote"], "page_number": number, "source_kind": evidence["source_kind"],
            "block_ids": evidence["block_ids"], "bboxes": evidence["bboxes"],
            "adjacent_text": [before[-96:], after[:96]],
            "target_product": row["target_product"], "subject": row["subject"],
            "attribution_kind": row["attribution_kind"], "attribution_name": row.get("attribution_name"),
            "assertion_role": row["assertion_role"], "role_lines": role_lines, "contract": row.get("contract"),
            "contract_units": "formula_weight_as_printed" if _WEIGHTED_PAIR.fullmatch(quote) else "no_lot_size_inferred"}


def _context_audit(row, proof):
    """Audit retained interpretation separately from verifiable legs."""
    quote = _clean(row["quote"])
    tags = {_clean(tag) for tag in row.get("driver_tags") or ()}
    equivalent_quote = quote.replace("做", "")
    supported = {tag for tag in tags if tag.replace("做", "") in equivalent_quote}
    outlook = _OUTLOOK.fullmatch(quote.removeprefix("预计"))
    direction = None
    if weighted := _WEIGHTED_PAIR.fullmatch(quote):
        supported.add("跨品种价差")
        symbols = {weighted[key].upper() for key in ("left_symbol", "right_symbol")}
        supported.update(product for product in tags if _product_symbols({"target_product": product})[1] & symbols)
    elif _MONTH_PAIR.fullmatch(quote):
        products, _ = _product_symbols(row)
        supported.update({"跨期价差", "跨期套利", *(product + suffix for product in products for suffix in ("跨期", "跨期套利"))})
        bare = equivalent_quote.replace("月", "").replace("合约", "")
        supported.update(tag for tag in tags if tag.replace("月", "").replace("合约", "") in bare)
    elif outlook:
        direction = "down" if outlook["direction"] in _NARROW else "up"
        supported.add("价差" + outlook["direction"])
        if outlook["series"] in _POLYOLEFIN_SPREAD_NAMES:
            supported.update({"跨品种价差", *(name + "价差" for name in _POLYOLEFIN_SPREAD_NAMES)})
    blocked = []
    if tags - supported:
        blocked.append("driver_tags")
    horizon = _clean(row.get("horizon_text"))
    if (horizon and (horizon in {"预计", "可能", "或"} or horizon not in quote)
            or row.get("horizon_bucket") not in {None, "unspecified"}
            and not (row["horizon_bucket"] == "short_term" and horizon == "短期" and horizon in quote)):
        blocked.append("horizon")
    if row.get("conviction") not in {None, "moderate"}:
        blocked.append("conviction")
    for field in ("direction", "metric_direction"):
        if row.get(field) not in {None, "unknown", direction}:
            blocked.append(field)
    return {
        **proof, "statement": row["statement"], "strategy_action": row["strategy_action"],
        "conviction": row.get("conviction"), "horizon_text": row.get("horizon_text"),
        "horizon_bucket": row.get("horizon_bucket"),
        "supported_driver_tags": sorted(tags & supported), "unproved_driver_tags": sorted(tags - supported),
        "unproved_fields": blocked,
    }


def project_candidate(row, page, physical, digest, options, *, additional_unproved=()):
    """Preserve review only for complete proof, and mark partial proof explicitly."""
    if not eligible(row):
        return None
    evidence = row.get("evidence") or {}
    products = options.get("report_products") or ()
    legs = _proposal(row, evidence, page, products)
    if legs is None or not (proof := _physical_proof(row, evidence, page, physical)):
        return None
    raw = {key: row.get(key) for key in _RAW_FIELDS}
    proposed = {**raw, "long_leg": legs[0], "short_leg": legs[1]}
    # Spread direction and expression sign never assert outright price direction.
    if proposed.get("price_direction") not in {None, "unknown"}:
        proposed["price_direction"] = None
    if proposed.get("price_implication") not in {None, "unknown"}:
        proposed["price_implication"] = "unknown"
    checked, = project_page_extraction(
        {"views": [proposed]}, page, digest, apply_evidence_repairs=False, **options,
    )["views"]
    if any(checked.get(key) != value for key, value in proposed.items()) or checked.get("evidence") != evidence:
        return None
    diagnostics = checked.get("diagnostics") or []
    if diagnostics and (
        diagnostics != [DIAGNOSTIC] or not supported_strategy(checked, evidence, page, report_products=products)
    ):
        return None
    proof = _context_audit(row, proof)
    proof["unproved_fields"].extend(additional_unproved)
    incomplete = bool(proof["unproved_fields"])
    patch = {key: value for key, value in proposed.items() if raw[key] != value}
    trace = {"code": "spread_source_fields", "rule_version": VERSION,
             "from": {key: raw[key] for key in patch}, "to": patch, "source_proof": proof}
    candidate = {**row, **patch, "review_status": "needs_code_repair" if incomplete else "review_required",
                 "diagnostics": [CONTEXT_DIAGNOSTIC] if incomplete else [],
                 "review_reason": "spread_fields_proved_context_pending" if incomplete else
                                  "source_bound_spread_fields_awaiting_independent_review",
                 "code_repairs": [*(row.get("code_repairs") or []), trace]}
    candidate["template_statement"] = build_template_statement(candidate)
    return candidate, trace


def reconcile_spread_fields(rows, pages, pdf, digest, options):
    """Reconcile only selected active source pages before independent admission review."""
    if not any(eligible(row) and row["page_number"] in pages for row in rows):
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Spread source PDF checksum differs from the extraction")
    revised = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for index, row in enumerate(rows):
            number = row["page_number"]
            if eligible(row) and number in pages and 1 <= number <= len(source):
                result = project_candidate(row, pages[number], source[number - 1], digest, options)
                if result:
                    revised[index] = result[0]
    return revised
