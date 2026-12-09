"""Bind previous-session futures closes and returns to both the narrative and the price table."""

import re

from . import historical_option_comparison as table, printed_previous_session_lots as session
from .printed_daily_lot_comparison import _NUMBER as LOT_COUNT, _TURN as LOT_CHANGE
from .aluminum_inventory_series_scope import compact, ocr_quote_proof
from .historical_fact_fields import _matches_scalar
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .previous_session_report_context import verify_issue_context

VERSION = "printed-previous-session-prices-v1"
REVISION = "revision-projection-v1-printed-previous-session-prices"
REOPENED_REVISION = "revision-projection-v1-reopened-printed-previous-session-prices"
PROOF_KEY = "printed_previous_session_price_proof"
REVIEW_REASON = "printed_previous_session_price_awaiting_independent_review"
DIAGNOSTIC = "comparison_frequency_not_explicit"
PROVABLE_DIAGNOSTICS = {DIAGNOSTIC, "comparison_basis_text_not_in_bound_evidence", "raw_value_text_not_in_bound_evidence"}
REPROJECTION_DIAGNOSTIC = "previous_session_price_reprojection_differs"
UNPROVED = "previous_session_price_or_issue_date_unproved"
OVERLAP = "previous_session_price_same_report_overlap"
DERIVED_NULL_FIELDS = ()
KEEP_ROW_PROOF = REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_ALL_REOPENED_FIELDS = True
NEEDS_REPORT_PAGES = REQUIRE_DIAGNOSTIC_FREE = True
discover = session.discover
overlaps = session.overlaps

_PRICE = re.compile(table._FUTURES.pattern, re.I)
_NUMBER = r"\d+(?:\.\d+)?"
_LEVEL = re.compile(rf"(?P<owner>.*?)(?:昨日)?收盘价(?:为|报)?(?P<num>{_NUMBER})元")
_CHANGE = re.compile(
    rf"(?P<owner>.*?)(?:昨日)?(?:收盘价)?(?:相?较前日(?:收盘)?)?"
    rf"(?P<verb>上涨|下跌|涨幅|跌幅|涨跌幅)(?:为)?(?P<num>{_NUMBER})(?P<unit>元|%)"
)
_LOT_TAIL = re.compile(rf",成交量{LOT_COUNT}手,{LOT_CHANGE},持仓量{LOT_COUNT}手,{LOT_CHANGE}。?")
_METRIC = {
    "level": ("收盘价",),
    "absolute_change": ("收盘价变化", "收盘价变动", "收盘价涨跌", "收盘价涨跌额", "价格变化", "价格变动"),
    "relative_change": ("收盘价涨跌幅", "收盘价涨幅", "收盘价跌幅", "涨跌幅", "涨幅", "跌幅"),
}


def plausible(row, *, fresh=False):
    status = row.get("review_status")
    diagnostics = row.get("diagnostics") or []
    eligible = (status == "needs_code_repair" and bool(diagnostics) and set(diagnostics) <= PROVABLE_DIAGNOSTICS
                or status == "code_validated" and not diagnostics and row.get("review_reason") == "single_pass_code_validated"
                or fresh and status == "ready_for_review" and not diagnostics)
    return bool(eligible and row.get("kind") == "observed" and row.get("metric_category") == "price"
                and row.get("measure_type") in _METRIC and row.get("period_text") == "昨日"
                and row.get("asof") and row.get("page_number", 0) > 1 and row.get("unit") in ("元", "%")
                and row.get("price_basis") in (None, "futures_close")
                and row.get("source_role") in (None, "unknown") and not row.get("source_name") and not row.get("region")
                and (row.get("evidence") or {}).get("source_kind") == "ocr_line"
                and _PRICE.match(compact(row["evidence"].get("matched_text"))))


def _owner_words(name, symbol, contract):
    canonical = PRODUCT_SYNONYMS.get(name, name)
    aliases = {canonical, name, *(s for s, k in PRODUCT_SYNONYMS.items() if k == canonical and len(s) >= 2)}
    names = "|".join(re.escape(alias) for alias in sorted(aliases, key=len, reverse=True))
    code = re.escape(contract)
    root = re.escape(symbol)
    # Allow a product alone, its exact symbol in parentheses, or its exact dated contract.
    return re.compile(rf"(?:(?:{names})(?:\({root}\))?(?:期货)?(?:\({code}\)|{code})?|{code})(?:合约|期货)?", re.I)


def price_claim(row, source_line, name, symbol):
    """Match each authored field and the quote to the appropriate printed amount."""
    line = compact(source_line)
    prices = _PRICE.match(line)
    if (not prices or line[prices.end():prices.end()+1] not in {"", ",", "。"}
            or any(prices[k].startswith(("+", "-", "−")) for k in ("price", "delta", "pct"))
            or prices["code"].rstrip("0123456789").upper() != symbol.upper() or prices["move"] != prices["speed"]):
        return None
    product = PRODUCT_SYNONYMS.get(name, name)
    if row.get("canonical_product") not in (None, product):
        return None
    known = PRODUCT_CATALOG.get(product, {}).get("symbol")
    if known and symbol.upper() not in known.upper().split("/"):
        return None
    owner = _owner_words(name, symbol, prices["code"])
    subject, metric, statement = (compact(row.get(k)).rstrip("。") for k in ("subject", "metric", "statement"))
    kind = row["measure_type"]
    if not owner.fullmatch(subject):
        return None
    suffix = next((s for s in _METRIC[kind] if metric.endswith(s)), None)
    if not suffix:
        return None
    prefix = metric[:-len(suffix)].removesuffix("昨日")
    if prefix and not owner.fullmatch(prefix):
        return None
    claim = (_LEVEL if kind == "level" else _CHANGE).fullmatch(statement)
    if not claim or claim["owner"] and not owner.fullmatch(claim["owner"]):
        return None
    quote = compact(row.get("quote")).rstrip("。")
    price_span = prices[0]
    full_market_line = quote.casefold() == line.rstrip("。").casefold() and _LOT_TAIL.fullmatch(line[prices.end():])
    if (not quote or (quote.casefold() not in price_span.casefold() and not full_market_line)
            or line.casefold().count(quote.casefold()) != 1):
        return None
    change = kind != "level"
    basis = row.get("comparison_basis_text")
    unit = "%" if kind == "relative_change" else "元"
    if change:
        sign = -1 if prices["move"] == "下跌" else 1
        amount = prices["pct" if unit == "%" else "delta"]
        literal = prices["move"] + amount + unit
        allowed_verbs = {prices["move"]}
        if unit == "%":
            allowed_verbs.add("跌幅" if sign < 0 else "涨幅")
            if sign > 0:
                allowed_verbs.add("涨跌幅")
        if (claim["verb"] not in allowed_verbs or claim["unit"] != unit
                or suffix.endswith("跌幅") and not suffix.endswith("涨跌幅") and sign > 0
                or suffix.endswith("涨幅") and sign < 0
                or row.get("comparison_kind") not in (None, "unknown", "dod", "explicit_reference")
                or basis not in (None, "相较前日收盘", "较前日收盘", prices["move"], literal,
                                 "相较前日收盘" + prices["move"])):
            return None
    else:
        amount, sign = prices["price"], 1
        literal = "昨日收盘价" + amount + "元"
        if row.get("comparison_kind") not in (None, "unknown") or basis:
            return None
    if (literal not in quote or table._number(claim["num"]) != table._number(amount)
            or not _matches_scalar(row, amount, unit, sign=sign)):
        return None
    return {"contract": prices["code"], "printed_price_span": price_span, "measure_type": kind,
            "printed_measure": literal, "previous_close_comparison": change}


def proof(row, page, physical, digest, prepared_ref, *, pages, fresh=False):
    if not plausible(row, fresh=fresh):
        return None
    context = table._line_context(page)
    if not context:
        return None
    lines, _, _, _, name, symbol = context
    original = row["evidence"]["matched_text"]
    claim = price_claim(row, original, name, symbol)
    if not claim:
        return None
    prices = _PRICE.match(compact(original))
    grid = table._future_table(lines, name, symbol, claim["contract"], prices)
    if not grid:
        return None
    issue = verify_issue_context(row, page, physical, digest, prepared_ref, pages=pages)
    if not issue or issue.symbol != symbol:
        return None
    bound = ocr_quote_proof(row, physical, page, [issue.snapshot])
    if not bound or price_claim(row, bound["crop"], name, symbol) != claim:
        return None
    cells = grid[0]
    headings = dict(zip(("contract_heading", "close_heading", "change_heading", "percent_heading"), cells["headers"]))
    values = dict(zip(("close", "change", "percent"), cells["cells"]))
    anchors = session._anchors({**headings, **values, "contract": cells["row_label"], "product": cells["product_cell"]},
                              issue.snapshot[1]["pages"][row["page_number"] - 1])
    if not anchors:
        return None
    fields = {"asof": None}
    raw = compact(row.get("raw_value_text"))
    if raw.startswith("-"):
        # The report prints 下跌 followed by an unsigned literal. Keep the signed numeric value.
        amount = prices["pct" if row["unit"] == "%" else "delta"]
        if prices["move"] != "下跌" or raw[1:] not in {amount, amount + row["unit"]}:
            return None
        fields["raw_value_text"] = raw[1:]
    if claim["previous_close_comparison"]:
        for key, value in (("comparison_kind", "dod"), ("comparison_basis_text", "相较前日收盘")):
            if row.get(key) != value:
                fields[key] = value
    return {"rule_version": VERSION, "issue_date": issue.issue_date, "claim": claim, "price_table": anchors,
            "physical_source": bound, "cover_anchors": issue.cover_anchors, "cover_render": issue.cover_render,
            "page_anchors": issue.page_anchors, "prepared_ref": prepared_ref,
            "input_diagnostics": list(row["diagnostics"]), "fields": fields}


def hold_overlap(row, peers):
    return {**row, "diagnostics": list(dict.fromkeys([*row["diagnostics"], OVERLAP])),
            "review_reason": None, "review_status": "needs_code_repair"}


def original_extraction(matches, row, page, digest, products):
    """Recover the original level after replaying the ordinary level/comparator normalization."""
    from .claim_review import FIELDS
    from .historical_native_fact_revision import _original_extraction
    from .luna_digest_v2_contract import project_page_extraction

    if len(matches) != 1 or row["measure_type"] != "level":
        return None
    raw = matches[0][1]
    changed = {k for k in FIELDS["facts"] if raw.get(k) != row.get(k)}
    if (changed != {"comparison_kind", "comparison_basis_text"} or raw.get("comparison_kind") != "dod"
            or raw.get("comparison_basis_text") != "相较前日收盘" or row.get("comparison_kind") != "unknown"
            or row.get("comparison_basis_text") is not None):
        return None
    source = _original_extraction(matches, {**row, **raw}, all_fields=True)
    if not source:
        return None
    original, = project_page_extraction({"facts": [raw]}, page, digest, report_products=products,
                                        apply_evidence_repairs=False)["facts"]
    if (original.get("item_id") != row.get("item_id") or original.get("evidence") != row.get("evidence")
            or original.get("diagnostics") or any(original.get(k) != row.get(k) for k in FIELDS["facts"])):
        return None
    return {**source, "replayed_original_fields": {k: raw[k] for k in sorted(changed)}}
