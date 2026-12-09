"""Reconcile a scalar copied from a volatility benchmark into a relative-state observation."""
import re

from .historical_option_comparison import _line_context, _text
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref
from .scanned_option_volatility_reference import is_state_scalar, source_cells

VERSION = "option-volatility-reference-state-v1"
REVISION = "revision-projection-v1-option-volatility-state"
REOPENED_REVISION = "revision-projection-v1-reopened-option-volatility-state"
DIAGNOSTIC = "qualitative_state_cannot_have_scalar_value"
UNPROVED = "option_volatility_reference_source_unproved"
REPROJECTION_DIAGNOSTIC = "option_volatility_state_reprojection_differs"
REVIEW_REASON = "option_volatility_reference_awaiting_independent_review"
PROOF_KEY = "option_volatility_reference_proof"
REFERENCE_KEY = "option_volatility_prepared_ref"
PRICE_COMPARISON = "option_volatility_printed_relation_and_weighted_table_differ"
TIME_SCOPE = "option_volatility_observation_period_not_proved"
KEEP_ROW_PROOF = True
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_ALL_REOPENED_FIELDS = True
DERIVED_NULL_FIELDS = ()


def plausible(row, *, fresh=False):
    return eligible_status(row, fresh=fresh) and is_state_scalar(row)


def eligible_status(row, *, fresh=False):
    status = row.get("review_status")
    pending = status == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
    ready = status == "ready_for_review" and not row.get("diagnostics")
    reopened = (status == "code_validated" and row.get("review_reason") == "single_pass_code_validated"
                and not row.get("diagnostics"))
    return ((pending or reopened or fresh and ready)
            and (row.get("evidence") or {}).get("source_kind") == "ocr_line"
            and not any(row.get(k) is not None for k in ("value_std", "unit_std", "series_candidate_key")))


def pin(prepared, path, pages):
    if prepared.get("parser_version") != "pymupdf-ocr-layout-4":
        return None
    for page in prepared["pages"]:
        if page["page_number"] not in pages or page.get("status") != "ocr_required":
            continue
        lines = (page.get("ocr") or {}).get("lines", [])
        if any("隐含波动率维持在均值" in _text(line.get("text")) for line in lines):
            return archive_scanned_basis_prepared(prepared, path)
    return None


def _agrees_with_statement(row, source):
    name, ticker = source["product"], source["symbol"]
    owners = {name + "期权", ticker + "期权", f"{name}({ticker})期权", f"{ticker}({name}期权)"}
    subject = _text(row.get("subject")).removesuffix("隐含波动率")
    statement = _text(row.get("statement")).rstrip("。")
    if subject not in owners:
        return False
    owner = "(?:" + "|".join(re.escape(text) for text in sorted(owners)) + ")?"
    number = re.escape(source["printed_benchmark_ratio"])
    side = source["narrative_side"]
    return re.fullmatch(owner + rf"隐含波动率(?:维持)?在(?:年)?均值{number}{side}方(?:水平)?波动", statement) is not None


def proof(row, page, physical, digest, prepared_ref, *, fresh=False):
    if not prepared_ref or not plausible(row, fresh=fresh):
        return None
    return prove_reference(row, page, physical, digest, prepared_ref, _agrees_with_statement, VERSION)


def prove_reference(row, page, physical, digest, prepared_ref, agrees, version):
    _, prepared = load_scanned_basis_prepared_ref(prepared_ref)
    dpi = prepared.get("parse_config", {}).get("dpi")
    number = row["page_number"]
    if (prepared.get("sha256") != digest or prepared.get("page_count") != len(physical.parent)
            or prepared["page_count"] != len(prepared["pages"]) or not 1 <= number <= len(physical.parent)
            or type(dpi) is not int or not 1 <= dpi <= 400):
        return None
    context = _line_context(page)
    if not context:
        return None
    source = source_cells(row, page, prepared["pages"][number - 1], physical, context[3], dpi)
    if not source or not agrees(row, source):
        return None
    basis = "均值" + source["printed_benchmark_ratio"]
    relation = basis + source["narrative_side"] + "方"
    if (row.get("comparison_kind") not in {None, "unknown", "explicit_reference"}
            or row.get("comparison_basis_text") not in {None, "均值", "年平均隐波率", basis, "在" + relation}):
        return None
    diagnostics = []
    if source["weighted_table_side"] != source["narrative_side"]:
        diagnostics.append(PRICE_COMPARISON)
    if row.get("asof") or row.get("period_text"):
        diagnostics.append(TIME_SCOPE)
    return {"rule_version": version, "rule": "printed_mean_is_comparison_not_state_magnitude",
            "option_reference": source, "prepared_ref": prepared_ref, "evidence": row["evidence"],
            "source_diagnostics": diagnostics,
            "fields": {"measure_type": "qualitative_state", "raw_value_text": relation, "value": None,
                       "comparison_kind": "explicit_reference", "comparison_basis_text": basis}}


def hold_unproved(facts):
    result = []
    for row in facts:
        if row.get("review_status") == "ready_for_review" and is_state_scalar(row):
            row = {**row, "review_status": "needs_code_repair", "review_reason": None,
                   "diagnostics": [*row["diagnostics"], UNPROVED]}
        result.append(row)
    return result
