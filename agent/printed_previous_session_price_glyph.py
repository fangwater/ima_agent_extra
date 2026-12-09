"""Reconcile a malformed table OCR cell only when its original glyphs prove the price grid."""

from . import historical_option_comparison as table, printed_previous_session_prices as price
from . import printed_previous_session_lots as session
from .aluminum_inventory_series_scope import compact, ocr_quote_proof
from .previous_session_report_context import verify_issue_context
from .same_page_numeric_glyphs import recover_signed_integer

VERSION = "printed-previous-session-price-glyph-v1"
REVISION = "revision-projection-v1-printed-previous-session-price-glyph"
PROOF_KEY = "printed_previous_session_price_glyph_proof"
REVIEW_REASON = "printed_previous_session_price_glyph_awaiting_independent_review"
DIAGNOSTIC = "comparison_basis_text_not_in_bound_evidence"
REPROJECTION_DIAGNOSTIC = "previous_session_price_glyph_reprojection_differs"
UNPROVED = "scope_or_exact_numeric_glyph_unproved"
OVERLAP = "previous_session_price_glyph_same_report_overlap"
DERIVED_NULL_FIELDS = ()
KEEP_ROW_PROOF = REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_DIAGNOSTIC_FREE = NEEDS_REPORT_PAGES = True
discover = session.discover
overlaps = session.overlaps
hold_overlap = price.hold_overlap


def plausible(row, *, fresh=False):
    # Apply this proof only to the print's price-return claim; adjacent facts
    # from the same table still require their own source-bound validation.
    return price.plausible(row, fresh=fresh) and row.get("measure_type") == "relative_change"


def _table_with_glyph_proof(physical, lines, name, symbol, prices, frozen):
    headers = table._header_row(lines, "标的期货市场数据", table._FUTURE_HEADERS)
    if not headers:
        return None
    title = headers[0]
    label = table._one(
        row for row in lines if table._text(row["text"]).casefold() == prices["code"].casefold()
        and .003 < row["bbox"][1] - title["bbox"][3] < .032
        and abs(table._xy(row, 0) - table._xy(title, 0)) < .028
    )
    cells = table._cells(lines, headers[1:], label) if label else None
    if not cells:
        return None
    close, uncertain, percent = cells
    printed_rate = table._text(percent["text"])
    if (
        table._number(table._text(close["text"])) != table._number(prices["price"])
        or not printed_rate.endswith("%")
        or table._number(printed_rate.removesuffix("%")) != table._signed(prices, "pct", "speed")
    ):
        return None
    glyphs = recover_signed_integer(physical, uncertain, lines, frozen)
    if not glyphs:
        return None
    corrected = [
        {**row, "text": glyphs["glyph_reading"]} if row["ocr_id"] == uncertain["ocr_id"] else row
        for row in lines
    ]
    validated = table._future_table(corrected, name, symbol, prices["code"], prices)
    if not validated:
        return None
    grid = validated[0]
    # Keep the frozen OCR cell and its coordinates. Only the table validator
    # sees the temporary glyph reading.
    headings = dict(zip(("contract_heading", "close_heading", "change_heading", "percent_heading"), headers))
    values = dict(zip(("close", "change", "percent"), cells))
    anchors = session._anchors({**headings, **values, "contract": label, "product": grid["product_cell"]}, frozen)
    if not anchors:
        return None
    return anchors, glyphs


def proof(row, page, physical, digest, prepared_ref, *, pages, fresh=False):
    if not plausible(row, fresh=fresh):
        return None
    context = table._line_context(page)
    if not context:
        return None
    lines, _, _, _, name, symbol = context
    source = row["evidence"]["matched_text"]
    claim = price.price_claim(row, source, name, symbol)
    if not claim:
        return None
    prices = price._PRICE.match(compact(source))
    if table._future_table(lines, name, symbol, claim["contract"], prices):
        return None
    issue = verify_issue_context(row, page, physical, digest, prepared_ref, pages=pages)
    if not issue or issue.symbol != symbol:
        return None
    bound = ocr_quote_proof(row, physical, page, [issue.snapshot])
    if not bound or price.price_claim(row, bound["crop"], name, symbol) != claim:
        return None
    frozen = issue.snapshot[1]["pages"][row["page_number"] - 1]
    backed = _table_with_glyph_proof(physical, lines, name, symbol, prices, frozen)
    if not backed:
        return None
    anchors, glyphs = backed
    fields = {"asof": None}
    raw = compact(row.get("raw_value_text"))
    if raw.startswith("-"):
        amount = prices["pct"]
        if prices["move"] != "下跌" or raw[1:] not in {amount, amount + row["unit"]}:
            return None
        fields["raw_value_text"] = raw[1:]
    for key, value in (("comparison_kind", "dod"), ("comparison_basis_text", "相较前日收盘")):
        if row.get(key) != value:
            fields[key] = value
    return {"rule_version": VERSION, "issue_date": issue.issue_date, "claim": claim, "price_table": anchors,
            "physical_source": bound, "cover_anchors": issue.cover_anchors, "cover_render": issue.cover_render,
            "page_anchors": issue.page_anchors, "prepared_ref": prepared_ref, "glyph_proof": glyphs,
            "input_diagnostics": list(row["diagnostics"]), "fields": fields}
