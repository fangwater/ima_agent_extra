"""Independent review of an attributed risk cell and its report signature."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import side_label_risk_attribution as rule
from .historical_view_fields import _text
from .numbered_risk_product_scope import _paper_lines
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "independent-review-v10.19"
SOURCE_KEY = "side_label_risk_report_attribution_source"
NOTE = (
    "核对风险栏、封面署名以及声明或团队作者栏。报告级署名与品种章节署名是不同范围。"
    "完整团队署名归团队，分析师或联系人不自动取得该章节署名。"
    "资料来源页脚归资料提供方，核对它是否与报告署名为两处原文。"
    "风险栏和署名不提供价格方向。\n"
)


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON


def _receipt(row):
    repairs = row.get("code_repairs") or ()
    repair = repairs[-1] if repairs else {}
    proof = repair.get("proof") or {}
    if (
        not applies(row) or row.get("review_status") != "review_required"
        or row.get("diagnostics") != [PRODUCT_SENTIMENT_PENDING] or row.get("attribution_kind") != "author"
        or row.get("section_byline_v1") or row.get("price_direction") is not None
        or row.get("price_implication") != "unknown" or repair.get("code") != rule.REPAIR_CODE
        or repair.get("rule_version") != rule.VERSION or proof.get("admission") is not False
        or proof.get("attribution_after") != row.get("attribution_name")
        or proof.get("risk", {}).get("target_product") != row.get("target_product")
    ):
        raise ValueError("Side-label risk does not have a complete report authorship receipt")
    return repair, proof


def support_pages(row):
    _, proof = _receipt(row)
    return rule.supporting_pages(proof)


def support_in_edition(row, active, declaration_only):
    _, proof = _receipt(row)
    return rule.supports_current_issue(proof, active, declaration_only)


def _anchors(proof):
    risk = proof["risk"]
    byline = proof["report_byline"]
    anchors = {
        risk["page_number"]: [risk["product_heading"], *risk["section_labels"], risk["printed_risk"]],
        byline["page_number"]: [byline["signature"]],
    }
    if byline["scope"] == "signed_report":
        anchors[byline["page_number"]].append(byline["credential"])
        declaration = byline["declaration"]
        clauses = declaration.get("author_and_institution_lines") or [declaration["author_clause"]]
        anchors.setdefault(declaration["page_number"], []).extend([declaration["heading"], *clauses])
        if credit := byline.get("matching_page_source_credit"):
            anchors.setdefault(credit["page_number"], []).append(credit)
    else:
        anchors[byline["page_number"]].append(byline["date_anchor"])
        for role in ("analyst", "contact"):
            anchors[byline["page_number"]].extend(byline[role].values())
        pages = rule.supporting_pages(proof)
        for heading in byline["product_headings"]:
            if heading["page_number"] in pages:
                anchors.setdefault(heading["page_number"], []).append(heading)
    return anchors


def review_source(row, contexts):
    repair, proof = _receipt(row)
    anchors = _anchors(proof)
    for number, material in anchors.items():
        context = contexts.get(number)
        if not context or context.get("page_number") != number or not context.get("image_sha256"):
            raise ValueError("Report authorship requires all original support images")
        source = _text(context.get("text"))
        if not all(_text(line["text"]) in source for line in material):
            raise ValueError("Report authorship anchors differ from the original page text")
    byline = proof["report_byline"]
    return {
        "page_number": row["page_number"], "support_pages": sorted(anchors),
        "target_product": proof["risk"]["target_product"],
        "scope": byline["scope"], "attribution_before": proof["attribution_before"],
        "attribution_after": proof["attribution_after"], "section_byline": None,
        "anchors": [{"page_number": n, "lines": anchors[n]} for n in sorted(anchors)],
        "separate_data_credit": byline.get("matching_page_source_credit"),
        "original_pdf_sha256": repair["pdf_sha256"],
    }


def verify_original(row, route_page, document, paper, digest):
    repair, proof = _receipt(row)
    original = {
        **row, "attribution_name": proof["attribution_before"], "review_status": repair["original_status"],
        "diagnostics": repair["original_diagnostics"], "review_reason": repair["original_reason"],
        "code_repairs": row["code_repairs"][:-1],
    }
    if repair["pdf_sha256"] != digest or rule.prove(original, route_page, document, paper) != proof:
        raise ValueError("Report signature and risk row do not reproduce their original PDF evidence")


def ordinary_review_inputs(rows, pages, pdf, digest, cache):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Risk report authorship source PDF differs")
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        paper = [_paper_lines(page) if not page.rotation else [] for page in document]
        for row in rows:
            iid = row["item_id"]
            try:
                verify_original(row, pages[row["page_number"]], document, paper, digest)
                for number in sorted(support_pages(row)):
                    if number in images:
                        continue
                    physical = document[number - 1]
                    raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                    checksum = hash_bytes(raw).hexdigest()
                    image = cache / f"{number}-{checksum}.png"
                    if not image.exists():
                        write_bytes_atomic(image, raw)
                    if sha256(image) != checksum:
                        raise ValueError("Risk report signature original image checksum differs")
                    contexts[number] = {"page_number": number, "text": physical.get_text(), "image_sha256": checksum}
                    images[number] = str(image)
                sources[iid] = review_source(row, contexts)
            except (ValueError, OSError, TypeError, KeyError, IndexError) as error:
                blockers[iid] = str(error)
    return sources, contexts, images, blockers
