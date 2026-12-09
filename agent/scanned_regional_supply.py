"""Bind a one-cell regional supply outlook without importing adjacent price advice."""

from functools import lru_cache
import re

import pymupdf

from . import scanned_daily_comment_scope as prior
from .historical_view_fields import _text
from .luna_digest_v2_contract import build_template_statement
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, price_evidence_hold
from .scanned_basis_prepared import load_scanned_basis_prepared_ref
from .scanned_daily_comment_rows import open_page, prove_row

VERSION = "scanned-regional-supply-v1"
REVIEW_REASON = "scanned_regional_supply_awaiting_independent_review"
REVIEW_CODE = "bound_scanned_regional_supply"
_STATES = {"偏宽松": "loose_or_build", "偏宽": "loose_or_build", "偏紧": "tight_or_draw"}


@lru_cache(maxsize=128)
def _pattern(product):
    name = re.escape(product)
    return re.compile(rf"(?P<outer>{name})?(?P<region>海外|国内)(?P<inner>{name})?"
                      r"(?P<carrier>供应|供给)(?P<mode>前景|预期)(?P<flow>仍|持续)?"
                      r"(?P<state>偏宽松|偏宽|偏紧)")


def _fields(text, product):
    match = _pattern(product).fullmatch(_text(text).rstrip("。"))
    if not match or (match["inner"] and match["outer"]):
        return None
    return {"region": match["region"], "carrier": match["carrier"], "mode": match["mode"],
            "flow": match["flow"], "metric_direction": _STATES[match["state"]]}


def candidate(row):
    if (row.get("topic_slot") != "supply" or row.get("attribution_name")
            or row.get("price_level") not in {None, "unknown", "high", "middle", "low"}):
        return False
    quote = _fields(row.get("quote"), row.get("target_product") or "")
    statement = _fields(row.get("statement"), row.get("target_product") or "")
    return bool(quote and quote == statement and quote["metric_direction"] == row.get("metric_direction")
                and prior.candidate({**row, "price_level": "unknown"}))


def decision(row, layout, others):
    if not candidate(row) or not layout:
        return None
    ticker = _text(layout["contract"]["text"]).upper()
    if row.get("contract") and _text(row["contract"]).upper() != ticker:
        return None
    clears = [repair for repair in row["evidence"].get("code_repairs", ())
              if repair.get("field") == "contract" and repair.get("code") == "contract_not_in_bound_evidence_cleared"]
    if any(_text(repair["from"]).upper() != ticker for repair in clears):
        return None
    original = layout["comment"]["text"]
    if _text(original) != _text(row["quote"]):
        return None
    proof = {"rule_version": VERSION, "layout": layout, "regional_supply": _fields(original, row["target_product"]),
             "independent_strategy": prior.strategy_sibling(row, others, layout), "admission": False}
    patch = {"statement": original, "direction": "unknown", "price_direction": None,
             "price_implication": "unknown", "price_level": "unknown"}
    return patch, proof


def correct(row, patch, proof):
    revised = {**row, **patch, "diagnostics": [PHYSICAL_ONLY], "review_reason": REVIEW_REASON,
               "review_status": "review_required",
               "code_repairs": [*(row.get("code_repairs") or ()), {
                   "code": REVIEW_CODE, "rule_version": VERSION, "source_proof": proof,
                   "from": {key: row.get(key) for key in patch}, "to": patch,
                   "original_diagnostics": row["diagnostics"], "original_review_status": row["review_status"],
                   "original_review_reason": row.get("review_reason"),
               }]}
    if price_evidence_hold(revised) != "no_price_evidence":
        raise ValueError("Scanned regional supply was treated as price evidence")
    return {**revised, "template_statement": build_template_statement(revised)}


def reconcile(rows, pages, pdf, digest, route):
    ref = route.get(prior.REFERENCE_KEY)
    if not ref or ref.get("pdf_sha256") != digest or set(pages) != {1} or not any(map(candidate, rows)):
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Scanned regional supply PDF differs from its original hash")
    _, prepared = load_scanned_basis_prepared_ref(ref)
    if prepared["page_count"] != 1 or len(prepared["pages"]) != 1:
        return rows
    with PYMUPDF_LOCK, pymupdf.open(path) as original:
        source = open_page(pages[1], prepared["pages"][0], original[0],
                           route.get("report_date"), prepared["parse_config"]["dpi"])
        if not source:
            return rows
        revised = []
        for row in rows:
            outcome = decision(row, prove_row(row, source), rows) if candidate(row) else None
            revised.append(correct(row, *outcome) if outcome else row)
    return revised
