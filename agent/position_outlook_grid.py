"""Repair printed position ratings without converting them into price targets."""

import re

import pymupdf

from .historical_view_fields import _text
from .numbered_risk_product_scope import _paper_lines
from .paths import local_path, sha256
from .position_outlook_grid_audit import has_position_diagnostic, prove
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING, UNPROVEN, price_evidence_hold
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref

VERSION = "position-outlook-grid-v1"
REFERENCE_KEY = "position_outlook_grid_prepared_ref"
REVIEW_CODE = "bound_printed_position_outlook_grid"
REVIEW_REASON = "position_outlook_grid_awaiting_independent_review"
REPAIR_REASON = "position_outlook_grid_other_fields_unproved"
_BYLINE = re.compile(r"本刊由(?P<institute>[^。，：:]{2,20}期货研究院)撰写")
_ROLE_FIELDS = {
    "summary_role_or_rating_unproved": "position_outlook_grid_summary_unproved",
    "individual_attribution_unproved": "position_outlook_grid_attribution_unproved",
    "level_or_condition_not_printed": "position_outlook_grid_level_or_condition_unproved",
    "price_rating_conflicts": "position_outlook_grid_price_rating_conflicts",
}


def _one(items):
    values = list(items)
    return values[0] if len(values) == 1 else None


def report_byline(document, number, proof):
    """Use a signed research-team byline and report opinion column together."""
    cover, source = _paper_lines(document[0]), _paper_lines(document[number - 1])
    byline = _one((line, match) for line in cover if (match := _BYLINE.fullmatch(line["text"])))
    if not byline:
        return None
    line, match = byline
    institute = match["institute"]
    company = institute.removesuffix("研究院")
    title = _one(head for head in cover if head["text"] == company + "日刊"
                 and head["bbox"][3] < line["bbox"][1])
    section = _one(head for head in source if head["text"] == "主力动向")
    opinion = proof["geometry"]["opinion_header"]
    # Logo is on the chart page. The footer credits source data and never
    # establishes the authorship of the rating.
    source_text = _text(document[number - 1].get_text())
    if (not title or not section or section["bbox"][3] >= opinion["bbox"][1]
            or "GOLDTRUSTFUTURES" not in source_text or opinion["text"] != "观点"
            or re.search(r"情景假设|受访者观点|交易员观点|转载自|机构转述", source_text)):
        return None
    return {"scope": "report_research_team_opinion", "institution": company, "byline": institute,
            "cover_page": 1, "title": title, "signature": line,
            "section_page": number, "section": section, "opinion_header": opinion}


def candidate(row):
    return (has_position_diagnostic(row) and row.get("review_status") in {"needs_code_repair", "ready_for_review"}
            and row.get("topic_slot") == "other" and row.get("stance_type") == "fundamental_driver"
            and row.get("assertion_role") == "monitoring"
            and (row.get("evidence") or {}).get("source_kind") == "ocr_line"
            and row.get("strategy_action") in {None, "none"}
            and not any(row.get(k) for k in ("contract", "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone")))


def correct(row, source, ownership):
    unresolved = set(source["unproved_fields"])
    fields = {"evidence": source["target_binding"]}
    expected_metric = source["position"]["metric_direction"]
    if row.get("metric_direction") != expected_metric:
        fields["metric_direction"] = expected_metric
        unresolved.discard("position_metric_direction_conflicts")
    if ownership and row.get("attribution_kind") == "unknown" and not row.get("attribution_name"):
        fields.update(attribution_kind="author", attribution_name=ownership["byline"])
        unresolved.discard("individual_attribution_unproved")
    if ownership and row.get("attribution_kind") == "author" and row.get("attribution_name") == ownership["byline"]:
        unresolved.discard("individual_attribution_unproved")
    diagnostics = [name for issue, name in _ROLE_FIELDS.items() if issue in unresolved]
    if "price_rating_conflicts" in unresolved:
        diagnostics.insert(0, UNPROVEN)
    diagnostics.append(PRODUCT_SENTIMENT_PENDING)
    changes = {field: value for field, value in fields.items() if row.get(field) != value}
    revised = {**row, **changes, "diagnostics": diagnostics,
               "review_status": "needs_code_repair" if unresolved else "review_required",
               "review_reason": REPAIR_REASON if unresolved else REVIEW_REASON,
               "code_repairs": [*(row.get("code_repairs") or ()), {
                   "code": REVIEW_CODE, "rule_version": VERSION, "source_proof": source, "report_byline": ownership,
                   "unproved_fields": sorted(unresolved), "from": {field: row.get(field) for field in changes},
                   "to": changes, "original_diagnostics": row["diagnostics"], "original_review_status": row["review_status"],
                   "original_review_reason": row.get("review_reason"), "admission": False,
               }]}
    if not price_evidence_hold(revised) or any(revised[k] != row[k] for k in ("price_implication", "price_direction")):
        raise ValueError("Printed position rating changed price fields or escaped pending review")
    return revised


def pin(prepared, prepared_path):
    pages = prepared.get("pages", ())
    if not pages or not any("主力动向" in page.get("text", "") and len((page.get("ocr") or {}).get("rois", ())) == 1
                            for page in pages):
        return None
    return archive_scanned_basis_prepared(prepared, prepared_path)


def reconcile(rows, pages, pdf, digest, route):
    ref = route.get(REFERENCE_KEY)
    selected = [row for row in rows if candidate(row) and row["page_number"] in pages]
    if not selected or not ref or ref.get("pdf_sha256") != digest:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Position opinion source hash differs")
    _, prepared = load_scanned_basis_prepared_ref(ref)
    changes, page_cache = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        if len(document) != prepared["page_count"] or len(document) != len(prepared["pages"]):
            raise ValueError("Position opinion prepared page count differs")
        for row in selected:
            number = row["page_number"]
            _, source = prove(row, pages[number], document[number - 1], prepared, page_cache=page_cache)
            if source:
                changes[row["item_id"]] = correct(row, source, report_byline(document, number, source))
    return [changes.get(row["item_id"], row) for row in rows]
