"""Distinguish an exact printed single-option order from futures and multi-leg orders."""

import re
from decimal import Decimal
from hashlib import sha256 as hash_bytes
from unicodedata import normalize

import pymupdf

from .bound_interval_claim import _window
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

LEGACY_VERSION = "printed-single-option-contract-v1"
VERSION = "printed-single-option-contract-v2"
DIAGNOSTIC = "invalid_contract_format"
PROOF_KEY = "printed_single_option_contract_proof"
REVIEW_REASON = "printed_single_option_order_awaiting_independent_review"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_TOKEN_BODY = (
    r"(?P<symbol>[A-Z]{1,3})\s*(?P<delivery>\d{3,4})\s*-?\s*"
    r"(?P<right>[CP])\s*-?\s*(?P<strike>\d{2,7}(?:\.\d{1,3})?)"
)
_TOKEN = re.compile(rf"(?<![A-Za-z0-9_.+/-]){_TOKEN_BODY}(?![A-Za-z0-9_.+/-])", re.I)
_FULL = re.compile(_TOKEN_BODY, re.I)
_MULTI_LEG = re.compile(r"跨期|跨月|跨式|套利|组合|价差|正套|反套|备兑|对冲|期货|多单|空单|"
                        r"买.{0,25}卖|卖.{0,25}买|或者|或考虑|移仓|换月")
_ORDER_LEAD = (r"(?:\d{1,2}[、.,])?(?:期权(?:策略)?[:、,])?"
               r"(?:建议|继续|可|谨慎者|逢高|逢低|新单|持有|参与|考虑|关注|短期){0,7}")
_OPTION_DESCRIPTORS = r"(?:深度|实值|虚值|平值|看涨|看跌|期权|头寸){0,6}"
_ORDER_END = r"(?:看涨|看跌|期权|头寸|继续|持有|入场){0,6}[。;]?"
_RIGHT = {"C": "看涨", "P": "看跌"}
_FUTURES_FIELDS = {
    "direction": "unknown", "price_direction": "unknown", "price_implication": "unknown",
    "metric_direction": "unknown", "strategy_action": "none", "derived_implication_v1": None,
    "template_statement": None,
}


def _text(value):
    return normalize("NFKC", value or "")


def _spec(match, market):
    if not match or not market:
        return None
    symbol, right = match["symbol"].upper(), match["right"].upper()
    delivery, strike = match["delivery"], match["strike"]
    if (symbol != market.get("symbol") or not 1 <= int(delivery[-2:]) <= 12
            or (len(delivery) == 3 and market.get("exchange") != "CZCE") or Decimal(strike) <= 0):
        return None
    return {"symbol": symbol, "delivery": delivery, "right": right, "strike_text": strike,
            "exchange": market["exchange"], "normalized_contract": f"{symbol}{delivery}-{right}-{strike}"}


def contract_from_text(value, product):
    """Parse the original delivery digits and strike without expanding contract years."""
    market = PRODUCT_CATALOG.get(PRODUCT_SYNONYMS.get(product, product))
    return _spec(_FULL.fullmatch(_text(value).strip()), market)


def render_review_page(physical):
    return physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")


def inspect(row, page=None, physical=None, *, version=VERSION):
    """Return the bounded evidence decision and a receipt for an exact plain order."""
    product = row.get("target_product")
    spec = contract_from_text(row.get("contract"), product)
    if not spec:
        return "format_product_month_or_strike_unproved", None
    quote = _text(row.get("quote")).strip()
    found = list(_TOKEN.finditer(quote))
    if not found:
        return "full_code_absent_from_exact_quote", None
    first = found[0]
    market = PRODUCT_CATALOG[PRODUCT_SYNONYMS.get(product, product)]
    if len(found) != 1:
        return "multiple_option_codes_in_quote", None
    if _spec(first, market) != spec:
        return "quoted_code_differs_from_extracted_fields", None
    if row.get("long_leg") or row.get("short_leg") or _MULTI_LEG.search(quote):
        return "multi_leg_or_futures_language", None
    if row.get("stance_type") != "trading_strategy":
        return "option_embedded_in_other_claim_type", None
    outside = quote[:first.start()] + "@" + quote[first.end():]
    owner = "|".join(map(re.escape, (spec["symbol"], product)))
    order_pattern = rf"{_ORDER_LEAD}(?:{owner})?(?P<side>买入|卖出|买|卖)(?:{owner})?{_OPTION_DESCRIPTORS}@{_ORDER_END}"
    order = re.fullmatch(order_pattern, re.sub(r"\s+", "", outside), re.I)
    if not order or any(word in outside and word != _RIGHT[spec["right"]] for word in _RIGHT.values()):
        return "order_role_or_side_not_explicit", None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE:
        return "requires_original_table_or_raster_proof", None
    if page is None or physical is None:
        return "physical_page_not_supplied", None
    if (physical.rotation or row.get("page_number") != physical.number + 1
            or row.get("page_number") != page.get("page_number") or not _window(row, evidence, page)):
        return "stored_quote_geometry_not_reproduced", None
    lines = native_literal_lines(physical, evidence, row["quote"])
    if not lines:
        return "literal_not_unique_in_native_evidence", None
    watermark = None
    if not all(native_line_visibility(physical, lines)):
        watermark = watermarked_native_line_proof(physical, lines)
        if not watermark:
            return "glyph_not_proved_visible", None
    proof = {
        "rule_version": version, "option": spec, "quote": row["quote"], "printed_token": first[0],
        "printed_order_verb": order["side"], "option_order_side": "buy" if order["side"].startswith("买") else "sell",
        "evidence": evidence, "native_lines": lines,
        "watermark_proof": watermark, "admission": False,
    }
    if version == VERSION:
        proof["original_review_image_sha256"] = hash_bytes(render_review_page(physical)).hexdigest()
    elif version != LEGACY_VERSION:
        raise ValueError("Unsupported single-option proof version")
    return "proved_single_option_order", proof


def eligible(row):
    return row.get("review_status") == "needs_code_repair" and DIAGNOSTIC in (row.get("diagnostics") or ())


def pending_projection(row, proof):
    """Keep the derivative order in the receipt and clear generic futures interpretations."""
    if not eligible(row) or not proof or proof.get("admission") is not False:
        raise ValueError("Single-option protection requires its original source proof")
    fields = {**_FUTURES_FIELDS, "contract": proof["option"]["normalized_contract"]}
    diagnostics = [issue for issue in row["diagnostics"] if issue not in {
        DIAGNOSTIC, "trading_strategy_missing_action",
        "non_price_topic_cannot_assert_price_direction",
    }]
    order = {
        **proof["option"], "order_side": proof["option_order_side"],
        "printed_token": proof["printed_token"], "printed_order_verb": proof["printed_order_verb"],
        "rule_version": proof["rule_version"],
    }
    return {
        **row, **fields, "evidence": {**row["evidence"], "option_order": order}, "diagnostics": diagnostics,
        "review_status": "needs_code_repair" if diagnostics else "review_required",
        "review_reason": REVIEW_REASON,
        PROOF_KEY: {
            **proof, "original_fields": {field: row.get(field) for field in fields},
            "original_diagnostics": row["diagnostics"], "original_review_reason": row.get("review_reason"),
        },
    }


def reconcile_initial(views, pages, pdf, digest):
    """Apply the same source proof to newly extracted views on active routed pages."""
    candidates = [row for row in views if eligible(row) and row.get("page_number") in pages]
    if not candidates:
        return views
    pdf = local_path(pdf)
    if sha256(pdf) != digest:
        raise ValueError("Single-option original PDF checksum differs")
    changed = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(source):
                continue
            _, proof = inspect(row, pages[number], source[number - 1])
            if proof:
                changed[row["item_id"]] = pending_projection(row, proof)
    return [changed.get(row["item_id"], row) for row in views]


def verify_review_source(row, page, physical):
    """Reproduce review fields from the original geometry, ignoring status changes."""
    receipt = row.get(PROOF_KEY)
    order = (row.get("evidence") or {}).get("option_order")
    if not receipt or not order:
        return None
    original = {**row, **receipt["original_fields"], "evidence": receipt["evidence"],
                "diagnostics": receipt["original_diagnostics"], "review_status": "needs_code_repair",
                "review_reason": receipt["original_review_reason"]}
    _, proof = inspect(original, page, physical, version=receipt["rule_version"])
    if not proof:
        return None
    recovered = pending_projection(original, proof)
    if any(recovered.get(key) != row.get(key) for key in (*_FUTURES_FIELDS, "contract", "evidence", PROOF_KEY)):
        return None
    return order
