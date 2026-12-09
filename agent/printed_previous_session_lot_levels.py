"""Separate the issue date from a physically printed previous-session lot level."""

import re

from . import printed_daily_lot_comparison as comparison, printed_previous_session_lots as session
from .aluminum_inventory_series_scope import compact, ocr_quote_proof
from .historical_fact_fields import _matches_scalar
from .previous_session_report_context import verify_issue_context

VERSION = "printed-previous-session-lot-levels-v1"
REVISION = "revision-projection-v1-printed-previous-session-lot-levels"
REOPENED_REVISION = "revision-projection-v1-reopened-printed-previous-session-lot-levels"
PROOF_KEY = "printed_previous_session_lot_levels_proof"
REVIEW_REASON = "printed_previous_session_lot_levels_awaiting_independent_review"
DIAGNOSTIC = "raw_value_text_not_in_bound_evidence"
REPROJECTION_DIAGNOSTIC = "previous_session_lot_level_reprojection_differs"
UNPROVED = "previous_session_lot_level_or_issue_date_unproved"
OVERLAP = "previous_session_lot_level_same_report_overlap"
DERIVED_NULL_FIELDS = ()
KEEP_ROW_PROOF = REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_ALL_REOPENED_FIELDS = True
NEEDS_REPORT_PAGES = REQUIRE_DIAGNOSTIC_FREE = True
discover = session.discover
overlaps = session.overlaps

_COUNT = comparison._NUMBER
_FUTURES = comparison._FUTURES
_OPTIONS = re.compile(r"^(?:\(2\)|\))?(?P<symbol>[A-Za-z]{1,4})看(?P<side>涨|跌)期权,昨日")
_PAIR = re.compile(
    rf"(?P<volume>成交量(?P<volume_amount>{_COUNT})手),{comparison._TURN},"
    rf"(?P<position>持仓量(?P<position_amount>{_COUNT})手)(?:,较前日(?:增加|减少){_COUNT}手?)?(?=$|[。])"
)
_CLAIM = re.compile(
    rf"(?P<owner>[^,。;:]{{2,35}}?)(?:昨日)?(?P<metric>成交量|持仓量)(?:为|达)?(?P<amount>{_COUNT})手"
)
_USE = {"成交量": "volume", "持仓量": "position"}


def plausible(row, *, fresh=False):
    status = row.get("review_status")
    eligible = (
        status == "code_validated" and row.get("review_reason") == "single_pass_code_validated" and row.get("diagnostics") == []
        or status == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        or fresh and status == "ready_for_review" and row.get("diagnostics") == []
    )
    return bool(
        eligible and row.get("kind") == "observed" and row.get("measure_type") == "level"
        and row.get("unit") == "手" and row.get("comparison_kind") in (None, "unknown")
        and row.get("period_text") == "昨日" and row.get("asof") and row.get("page_number", 0) > 1
        and not any(row.get(key) for key in ("comparison_basis_text", "source_name", "region", "price_basis"))
        and row.get("source_role") in (None, "unknown")
        and (row.get("evidence") or {}).get("source_kind") == "ocr_line"
    )


def _option_owner(row, claim, symbol, side):
    subject = compact(row.get("subject"))
    metric = compact(row.get("metric"))
    if comparison._SIDE.findall(claim["owner"]) != [side]:
        return False
    if any(sides and sides != [side] for sides in map(comparison._SIDE.findall, (subject, metric))):
        return False
    if not comparison._SIDE.search(subject):
        # The subject can name only the product when the statement and print
        # both identify the exact option side.
        subject += f"看{side}期权"
    return comparison._owners({**row, "subject": subject}, claim, side=side, symbol=symbol)


def _future_owner(row, claim, ticker):
    if comparison._owners(row, claim, ticker=ticker, symbol=""):
        return True
    subject = compact(row.get("subject"))
    symbol = ticker.rstrip("0123456789")
    if (
        not comparison._TICKER.search(subject)
        and re.findall("[A-Za-z]+", subject.upper()) == [symbol.upper()]
        and ticker.upper() in claim["owner"].upper()
    ):
        return comparison._owners({**row, "subject": subject + ticker}, claim, ticker=ticker, symbol="")
    return False


def bind_level(row, source_line):
    """Identify a unique printed contract, call/put side, and lot level."""
    line = compact(source_line)
    quote = compact(row.get("quote")).removesuffix("。")
    claim = _CLAIM.fullmatch(compact(row.get("statement")).removesuffix("。"))
    if not quote or not claim or line.count(quote) != 1 or not compact(row.get("metric")).endswith(claim["metric"]):
        return None
    if not _matches_scalar(row, claim["amount"], "手"):
        return None
    matches = []
    for clause in line.rstrip("。").split("。"):
        futures, option = _FUTURES.match(clause), _OPTIONS.match(clause)
        if futures and _future_owner(row, claim, futures["ticker"]):
            owner = futures["ticker"]
            symbol = owner.rstrip("0123456789")
        elif option and _option_owner(row, claim, option["symbol"], option["side"]):
            owner, symbol = f'{option["symbol"]}看{option["side"]}期权', option["symbol"]
        else:
            continue
        totals = _PAIR.fullmatch(clause[(futures or option).end():])
        if not totals:
            continue
        metric = _USE[claim["metric"]]
        if (
            totals[metric] in quote and quote in clause
            and totals[f"{metric}_amount"].replace(",", "") == claim["amount"].replace(",", "")
        ):
            matches.append({"printed_owner": owner, "symbol": symbol, "metric": claim["metric"],
                            "printed_level": totals[metric], "printed_lot_clause": clause})
    return matches[0] if len(matches) == 1 else None


def proof(row, page, physical, digest, prepared_ref, *, pages, fresh=False):
    if not plausible(row, fresh=fresh) or not bind_level(row, row["evidence"]["matched_text"]):
        return None
    context = verify_issue_context(row, page, physical, digest, prepared_ref, pages=pages)
    if not context:
        return None
    bound = ocr_quote_proof(row, physical, page, [context.snapshot])
    level = bind_level(row, bound["crop"]) if bound else None
    if not level or level["symbol"].upper() != context.symbol.upper():
        return None
    return {"rule_version": VERSION, "issue_date": context.issue_date, "lot_level": level, "physical_source": bound,
            "cover_anchors": context.cover_anchors, "cover_render": context.cover_render, "page_anchors": context.page_anchors,
            "fields": {"asof": None}, "prepared_ref": prepared_ref}


def hold_overlap(row, peers):
    return {**row, "diagnostics": list(dict.fromkeys([*row["diagnostics"], OVERLAP])),
            "review_status": "needs_code_repair", "review_reason": None}
