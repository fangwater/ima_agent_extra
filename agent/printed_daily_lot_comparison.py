"""Bind explicit daily lot changes to their printed contract and metric."""

import re
from collections import Counter

from .aluminum_inventory_series_scope import compact, ocr_quote_proof, prepared_sources
from .historical_fact_fields import _matches_scalar
from .luna_digest_v2_fact_norm import _products
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref

VERSION = "printed-daily-lot-comparison-v1"
REVISION = "revision-projection-v1-printed-daily-lot-comparison"
PROOF_KEY = "printed_daily_lot_comparison_proof"
REPROJECTION_DIAGNOSTIC = "printed_daily_lot_comparison_reprojection_required"
UNPROVED = "printed_daily_lot_comparison_source_unproved"
OVERLAP = "printed_daily_lot_comparison_same_report_overlap"
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_DIAGNOSTIC_FREE = True
KEEP_ROW_PROOF = True
DERIVED_NULL_FIELDS = ()
DIAGNOSTIC = "comparison_frequency_not_explicit"
REVIEW_REASON = "printed_daily_lot_comparison_awaiting_independent_review"

_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_CONTRACT = r"[A-Za-z]{1,4}\d{3,4}"
_METRIC = r"成交量|持仓量"
_TURN = rf"较前日(?:增加|减少){_NUMBER}手"
_CLAIM = re.compile(
    rf"(?P<owner>[^,。;:]{{2,35}}?)(?:昨日)?(?P<metric>{_METRIC})"
    rf"较前日(?P<verb>增加|减少)(?P<amount>{_NUMBER})手"
)
_FUTURES = re.compile(
    rf"^\(1\)(?P<ticker>{_CONTRACT})合约昨日收盘价\d+(?:\.\d+)?元,"
    rf"相较前日收盘(?:上涨|下跌)\d+(?:\.\d+)?元,"
    rf"(?:上涨|下跌)\d+(?:\.\d+)?%,"
)
_OPTIONS = re.compile(r"^(?:\(2\))?(?P<symbol>[A-Za-z]{1,4})看(?P<side>涨|跌)期权,昨日")
_LEG = re.compile(
    rf"(?P<metric>{_METRIC}){_NUMBER}手,(?P<turn>较前日"
    rf"(?P<verb>增加|减少)(?P<amount>{_NUMBER})手)(?=$|[,。])"
)
_TICKER = re.compile(_CONTRACT)
_SIDE = re.compile(r"看([涨跌])期权")


def eligible(row):
    return (
        row.get("review_status") == "needs_code_repair"
        and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed"
        and row.get("measure_type") == "absolute_change"
        and row.get("comparison_kind") == "dod"
        and row.get("comparison_basis_text") == "较前日"
        and row.get("period_text") == "昨日"
        and row.get("unit") == "手"
        and not any(row.get(key) for key in ("asof", "source_name", "region", "price_basis"))
        and row.get("source_role") in (None, "unknown")
        and (row.get("evidence") or {}).get("source_kind") == "ocr_line"
    )


def _owners(row, claim, *, ticker=None, side=None, symbol):
    root = ticker.rstrip("0123456789") if ticker else symbol
    product = row.get("canonical_product")
    if product:
        symbols = PRODUCT_CATALOG.get(product, {}).get("symbol", "").upper().split("/")
        if root.upper() not in symbols:
            return False
    subject = compact(row.get("subject"))
    names = [subject, claim["owner"]]
    if product and any(_products(name) - {product} for name in names):
        return False
    if side:
        if any(_SIDE.findall(name) != [side] or _TICKER.search(name) for name in names):
            return False
        if any(code.upper() != symbol.upper() for name in names for code in re.findall(r"[A-Za-z]+", name)):
            return False
        return all(
            bool(re.search(rf"(?i)(?<![A-Za-z]){re.escape(symbol)}(?![A-Za-z])", name))
            or bool(product and _products(name) == {product})
            for name in names
        )
    if any(_SIDE.search(name) for name in names):
        return False
    # An explicit ticker anywhere in the declared owner must match the source.
    if any(t.upper() != ticker.upper() for name in names for t in _TICKER.findall(name)):
        return False
    return all(
        ticker.upper() in name.upper() or bool(product and _products(name) == {product})
        for name in names
    ) and ticker.upper() in (subject + claim["owner"]).upper()


def bind_claim(row, physical_line):
    """Get the unique literal joint proof. Callers must verify the entire line."""
    if not eligible(row):
        return None
    line = compact(physical_line)
    quote = compact(row.get("quote")).removesuffix("。")
    claim = _CLAIM.fullmatch(compact(row.get("statement")).removesuffix("。"))
    if not claim or not quote or line.count(quote) != 1:
        return None
    metric = claim["metric"]
    if not re.search(rf"{metric}(?:变化|变动)$", compact(row.get("metric"))):
        return None
    sign = -1 if claim["verb"] == "减少" else 1
    if not _matches_scalar(row, claim["amount"], "手", sign=sign):
        return None
    matches = []
    for clause in line.rstrip("。").split("。"):
        future = _FUTURES.match(clause)
        option = _OPTIONS.match(clause)
        if future:
            if not _owners(row, claim, ticker=future["ticker"], symbol=""):
                continue
        elif option:
            if not _owners(row, claim, side=option["side"], symbol=option["symbol"]):
                continue
        else:
            continue
        remainder = clause[(future or option).end():]
        if not re.fullmatch(rf"成交量{_NUMBER}手,{_TURN},持仓量{_NUMBER}手,{_TURN}", remainder):
            continue
        for leg in _LEG.finditer(remainder):
            if (
                leg["metric"] == metric
                and leg["verb"] == claim["verb"]
                and leg["amount"].replace(",", "") == claim["amount"].replace(",", "")
                and leg["turn"] in quote
                and quote in clause
            ):
                matches.append({
                    "rule_version": VERSION, "printed_clause": clause,
                    "printed_metric": metric, "printed_change": leg["turn"],
                    "printed_owner": future["ticker"] if future else option[0],
                    "printed_observation_period": "昨日", "calendar_date": None,
                })
    return matches[0] if len(matches) == 1 else None


def verify_claim(row, page, route_page, prepared):
    candidate = bind_claim(row, (row.get("evidence") or {}).get("matched_text"))
    if not candidate:
        return None
    proof = ocr_quote_proof(row, page, route_page, prepared)
    if not proof or bind_claim(row, proof["crop"]) != candidate:
        return None
    return {**candidate, "physical_source": proof}



def plausible(row):
    return bind_claim(row, (row.get("evidence") or {}).get("matched_text")) is not None


def overlaps(facts):
    """Hold the same printed observation when another fact claims it."""
    def keys(row):
        evidence = row.get("evidence") or {}
        subject = compact(row.get("subject"))
        statement = compact(row.get("statement"))
        return (row.get("page_number"), tuple(evidence.get("block_ids") or ()),
                compact(row.get("quote")), subject.upper(), statement.upper())
    counts = Counter(keys(row) for row in facts)
    return {row["item_id"] for row in facts if plausible(row) and counts[keys(row)] > 1}


def discover(parent, pages):
    """Freeze the only parser artifact that reproduces the routed line coordinates."""
    rows = [row for row in parent["facts"] if plausible(row) and row["page_number"] in pages]
    candidates = []
    for path, prepared in prepared_sources(parent["pdf_sha256"], parent["page_count"]):
        for row in rows:
            number = row["page_number"]
            ev = row["evidence"]
            ocr = prepared["pages"][number - 1].get("ocr") or {}
            matches = [line for line in ocr.get("lines", ())
                       if [line["id"]] == ev["block_ids"] and [line["bbox"]] == ev["bboxes"]
                       and compact(line["text"]) == compact(ev["matched_text"])]
            if len(matches) == 1:
                candidates.append((path, prepared))
                break
    if len(candidates) != 1:
        return None
    path, prepared = candidates[0]
    return archive_scanned_basis_prepared(prepared, path)


def proof(row, route_page, pdf_page, digest, prepared_ref):
    if not prepared_ref or prepared_ref["pdf_sha256"] != digest:
        return None
    snapshot = load_scanned_basis_prepared_ref(prepared_ref)
    result = verify_claim(row, pdf_page, route_page, [snapshot])
    if result:
        return {**result, "prepared_ref": prepared_ref, "fields": {}}
    return None
