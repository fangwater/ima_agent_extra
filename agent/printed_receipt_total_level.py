"""Recover the printed total of explicitly labeled warehouse and factory receipts."""

import re

from .bound_interval_claim import _window
from .historical_percentage_change import decimal, text
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines

VERSION = "printed-receipt-total-level-v1"
REVISION = "revision-projection-v1-printed-receipt-total-level"
DIAGNOSTIC = "qualitative_state_cannot_have_scalar_value"
PROOF_KEY = "printed_receipt_total_level_proof"
REVIEW_REASON = "printed_receipt_total_level_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_receipt_total_level_reprojection_differs"
UNPROVED = "receipt_total_and_distinct_components_not_bound_to_visible_source"
DERIVED_NULL_FIELDS = ()
REQUIRE_DIAGNOSTIC_FREE = REQUIRE_ORIGINAL_EXTRACTION = KEEP_ROW_PROOF = True

_NUMBER = r"(?:0|[1-9]\d*)(?:\.\d+)?"
_UNITS = "万吨|吨|张|手"
_DELTA = rf"(?:[+-]{_NUMBER}|±0(?:\.0+)?)"
_TOTAL = re.compile(rf"总计(?P<total>{_NUMBER})(?P<unit>{_UNITS})\((?P<total_delta>{_DELTA})\)")


def _claim(row):
    total = _TOTAL.fullmatch(text(row.get("quote")).rstrip("。"))
    if not total:
        return None
    subject = text(row.get("subject"))
    unit, amount = total["unit"], total["total"]
    statement = re.fullmatch(rf"{re.escape(subject)}(?:总仓单|仓单总计)(?:为)?(?P<total>{_NUMBER}){re.escape(unit)}",
                             text(row.get("statement")).rstrip("。"))
    if (
        not subject or not statement or decimal(statement["total"]) != decimal(amount)
        or text(row.get("metric")) not in {subject + "总仓单", subject + "总仓单量"}
        or decimal(row.get("value")) != decimal(amount) or text(row.get("unit")) != unit
        or text(row.get("raw_value_text")) not in {amount, amount + unit}
    ):
        return None
    return total.groupdict()


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed" and row.get("measure_type") == "qualitative_state"
        and row.get("metric_category") == "inventory" and row.get("comparison_kind") == "unknown"
        and not any(row.get(key) for key in ("period_text", "asof", "source_name", "region", "comparison_basis_text"))
        and row.get("source_role") in (None, "unknown")
        and _claim(row) is not None
    )


def _receipt_list(row, claim, evidence):
    unit = re.escape(claim["unit"])
    subject = re.escape(text(row.get("subject")))
    quote = text(row["quote"]).rstrip("。")
    printed = re.compile(
        rf"(?:^|(?<=[。!?;]))(?P<list>{subject}仓库仓单(?P<warehouse>{_NUMBER}){unit}\({_DELTA}\),"
        rf"厂库仓单(?P<factory>{_NUMBER}){unit}\({_DELTA}\),{re.escape(quote)}。)"
    )
    observations = list(printed.finditer(text(evidence["matched_text"])))
    if len(observations) != 1:
        return None
    parts, = observations
    if decimal(parts["warehouse"]) + decimal(parts["factory"]) != decimal(claim["total"]):
        return None
    return parts


def proof(row, page, physical, digest, prepared_ref):
    if not plausible(row) or physical.rotation or physical.number + 1 != row.get("page_number"):
        return None
    evidence = row["evidence"]
    if not _window(row, evidence, page):
        return None
    claim = _claim(row)
    parts = _receipt_list(row, claim, evidence)
    if not parts:
        return None
    lines = native_literal_lines(physical, evidence, parts["list"])
    if not lines or not all(native_line_visibility(physical, lines)):
        return None
    return {
        "rule_version": VERSION, "claim": claim, "source_span": row["quote"],
        "printed_components": {key: parts[key] for key in ("warehouse", "factory")},
        "native_lines": lines, "evidence": evidence, "fields": {"measure_type": "level"},
    }
