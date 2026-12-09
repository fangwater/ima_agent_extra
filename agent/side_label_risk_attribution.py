"""Resolve documented report authorship for a printed side-label risk cell."""

import pymupdf

from . import side_label_risk_attribution_audit as byline, side_label_risk_scope as risk
from .numbered_risk_product_scope import candidate, _paper_lines
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING, price_evidence_hold
from .luna_digest_v2_labels import compute_view_score

VERSION = "side-label-risk-report-attribution-v1"
REVIEW_REASON = "side_label_risk_report_attribution_pending_review"
REPAIR_CODE = "bound_side_label_risk_report_attribution"
ATTRIBUTION_DIAGNOSTIC = "side_label_risk_attribution_name_not_bound"


def original_risk_row(row):
    """Recover the original scope candidate after a lineage-compatible v17 repair."""
    if row.get("section_byline_v1") or not row.get("attribution_name"):
        return None
    if candidate(row):
        return row
    if row.get("diagnostics") != [ATTRIBUTION_DIAGNOSTIC, PRODUCT_SENTIMENT_PENDING]:
        return None
    repairs = row.get("code_repairs") or ()
    if not repairs:
        return None
    previous = repairs[-1]
    if (
        previous.get("code") != risk.REVIEW_CODE or previous.get("rule_version") != risk.VERSION
        or previous.get("unproved_fields") != {"attribution_name": ATTRIBUTION_DIAGNOSTIC}
        or row.get("review_reason") != risk.REPAIR_REASON
    ):
        return None
    original = {
        **row, "diagnostics": previous["original_diagnostics"],
        "review_status": previous["original_review_status"], "review_reason": previous["original_review_reason"],
        "code_repairs": list(repairs[:-1]),
    }
    return original if candidate(original) else None


def _disjoint_credit(proof, source):
    risk_box = proof["printed_risk"]["bbox"]
    credit_box = source["bbox"]
    return credit_box[1] >= risk_box[3] or credit_box[0] >= risk_box[2] + .03


def supporting_pages(proof):
    pages = {proof["risk"]["page_number"], proof["report_byline"]["page_number"]}
    signature = proof["report_byline"]
    if signature["scope"] == "signed_report":
        pages.add(signature["declaration"]["page_number"])
    else:
        competing_heading = next(heading for heading in signature["product_headings"]
                                 if risk._product(heading["text"]) != proof["risk"]["target_product"])
        pages.add(competing_heading["page_number"])
    return pages


def supports_current_issue(proof, active, declaration_only):
    """A skipped legal page may support authorship via its exact native declaration."""
    required = supporting_pages(proof)
    declaration = proof["report_byline"].get("declaration")
    if declaration and declaration["page_number"] in declaration_only:
        required.remove(declaration["page_number"])
    return required <= active


def prove(row, routed, document, paper):
    original = original_risk_row(row)
    if not original:
        return None
    number = row["page_number"]
    if not 1 < number <= len(document) or len(paper) != len(document):
        return None
    risk_proof = risk.prove(original, routed, document[number - 1])
    if not risk_proof:
        return None
    corrected = risk.correct(original, risk_proof)
    if corrected["diagnostics"] != [ATTRIBUTION_DIAGNOSTIC, PRODUCT_SENTIMENT_PENDING]:
        return None
    if row is not original:
        if corrected["code_repairs"][-1] != row["code_repairs"][-1]:
            return None
    classification, signature = byline.classify(row["attribution_name"], row["target_product"], number, paper)
    credit = (signature or {}).get("matching_page_source_credit")
    if classification in {"matches_unique_report_signatory", "matches_collective_report_signature"}:
        name = row["attribution_name"]
    elif (
        classification == "signed_report_with_institutional_or_other_attribution" and credit
        and _disjoint_credit(risk_proof, credit)
    ):
        name = signature["analyst"]
    else:
        return None
    return {
        "rule_version": VERSION, "risk": risk_proof, "report_byline": signature,
        "attribution_before": row["attribution_name"], "attribution_after": name,
        "scope_classification": classification, "admission": False,
    }


def correct(row, proof, digest):
    result = {
        **row, "attribution_name": proof["attribution_after"], "review_status": "review_required",
        "review_reason": REVIEW_REASON, "diagnostics": [PRODUCT_SENTIMENT_PENDING],
        "code_repairs": [*(row.get("code_repairs") or ()), {
            "code": REPAIR_CODE, "rule_version": VERSION, "proof": proof, "pdf_sha256": digest,
            "original_status": row["review_status"], "original_diagnostics": row["diagnostics"],
            "original_reason": row.get("review_reason"), "admission": False,
        }],
    }
    if not price_evidence_hold(result) or compute_view_score(row)[0] != compute_view_score(result)[0]:
        raise ValueError("Report authorship changed the view's price admission")
    return result


def reconcile(rows, pages, pdf, digest, active, declaration_only):
    candidates = [row for row in rows if row["page_number"] in active and original_risk_row(row)]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Side-label risk report signature PDF differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        paper = [_paper_lines(page) if not page.rotation else [] for page in doc]
        for row in candidates:
            number = row["page_number"]
            if (number in pages and (source := prove(row, pages[number], doc, paper))
                    and supports_current_issue(source, active, declaration_only)):
                changes[row["item_id"]] = correct(row, source, digest)
    return [changes.get(row["item_id"], row) for row in rows]
