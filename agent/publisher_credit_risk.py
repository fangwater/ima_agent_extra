"""Separate an issuer's republication credit from the author of a product risk row."""

import re

import pymupdf

from . import repeated_product_risk_row as risk
from .historical_view_fields import _text
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "single-page-risk-publisher-credit-v1"
REVISION = "revision-projection-v1-single-page-risk-publisher-credit"
REVIEW_CODE = "separated_risk_publisher_credit"
REVIEW_REASON = "risk_publisher_credit_pending_review"
VISIBILITY_ISSUE = "repeated_product_risk_line_visibility_unproved"
REPAIR_REASON = "risk_publisher_separated_risk_line_visibility_unproved"
ISSUE = "repeated_product_risk_attribution_name_not_bound"
_SIGNER = re.compile(r"(?P<name>[\u4e00-\u9fff]{2,4})[（(](?P<f>F\d{7,8})[,，](?P<z>Z\d{7})[)）][,，]联系电话[:：]\d{3,4}-?\d{7,8}")
_EXPLICIT_ROLE = re.compile(r"(?:作者|执笔|撰写|分析师|研究员|联系人|助理|审核|复核)[:：]")
_CREDENTIAL = re.compile(r"(?<![A-Za-z0-9])[FZS][0-9]{6,13}(?![A-Za-z0-9])")


def original_row(row):
    """Restore the first extraction's product binding, leaving the historical receipt intact."""
    changes = row.get("code_repairs") or ()
    if (not changes or row.get("section_byline_v1") or row.get("review_reason") != risk.REPAIR_REASON
            or row.get("review_status") != "needs_code_repair" or row.get("attribution_kind") != "author"
            or row.get("diagnostics") != [ISSUE, PRODUCT_SENTIMENT_PENDING]):
        return None
    receipt = changes[-1]
    if (receipt.get("code") != risk.REVIEW_CODE or receipt.get("rule_version") != risk.VERSION
            or receipt.get("unproved_fields") != {"attribution_name": ISSUE}):
        return None
    proof = receipt["source_proof"]
    source = {**row, "review_status": receipt["original_review_status"], "review_reason": receipt["original_review_reason"],
              "diagnostics": receipt["original_diagnostics"], "evidence": proof["original_binding"],
              "code_repairs": list(changes[:-1])}
    if risk.correct(source, proof) != row:
        return None
    return source


def _footer(lines, issuer, rows):
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,12}期货", issuer or ""):
        return None
    bottom = max(section["risk_line"]["bbox"][3] for section in rows)
    headings = [line for line in lines if line["text"] in {"免责声明", "免责声明：", "免责声明:"}]
    if len(headings) != 1 or headings[0]["bbox"][1] < bottom:
        return None
    footer = [line for line in lines if line["bbox"][1] >= headings[0]["bbox"][1]]
    entirety = "".join(line["text"] for line in lines)
    legal = "".join(line["text"] for line in footer)
    credit = "需注明出处为" + issuer
    if (not re.search(r"如引用、刊发[，,]" + re.escape(credit) + r"(?=[，,。；;])", legal)
            or legal.count(credit) != 1 or "本报告版权仅为本公司所有" not in legal
            or issuer + "有限公司是经中国证监会批准设立的期货经营机构" not in legal
            or "本报告分析及建议所依据的信息均来源于公开资料" not in legal
            or entirety.count(issuer) != 2 or legal.count(issuer) != 2 or _EXPLICIT_ROLE.search(entirety)):
        return None
    signer = _SIGNER.fullmatch(footer[-1]["text"])
    if not signer or sorted(_CREDENTIAL.findall(entirety)) != sorted((signer["f"], signer["z"])):
        return None
    # The contract leaves an unnamed report-author claim linked through its report.
    # The footer identifies a credentialed person, without naming a writer for either specific product row.
    return {"issuer": issuer, "republication_credit": credit, "disclaimer_lines": footer[:-1],
            "signature": footer[-1], "signature_name": signer["name"], "signature_codes": [signer["f"], signer["z"]]}


def prove(row, page, physical):
    old = original_row(row)
    if not old or physical.rotation or len(physical.parent) != 1 or row["page_number"] != 1:
        return None
    first = row["code_repairs"][-1]["source_proof"]
    if risk.prove(old, page, physical) != first:
        return None
    footer = _footer(_paper_lines(physical), old.get("attribution_name"), first["source_rows"])
    if not footer or footer["issuer"] in _text(old.get("statement")) or footer["issuer"] in _text(old.get("quote")):
        return None
    rows = first["source_rows"]
    anchors = [*footer["disclaimer_lines"], footer["signature"],
               *(entry[key] for entry in rows for key in ("product_label", "strategy_line"))]
    visibility = native_line_visibility(physical, anchors + [entry["risk_line"] for entry in rows])
    risk_visible = visibility[len(anchors):]
    if not all(visibility[:len(anchors)]) or not any(risk_visible):
        return None
    return {"rule_version": VERSION, "page_number": 1, "risk_rows": first, "publisher": footer,
            "visible_risk_lines": risk_visible, "admission": False}


def correct(row, proof, *, queue_review=False):
    complete = all(proof["visible_risk_lines"])
    status = "needs_code_repair" if not complete else "ready_for_review" if queue_review else "review_required"
    return {**row, "attribution_name": None, "review_status": status,
            "review_reason": REVIEW_REASON if complete else REPAIR_REASON,
            "diagnostics": [PRODUCT_SENTIMENT_PENDING] if complete else [VISIBILITY_ISSUE, PRODUCT_SENTIMENT_PENDING],
            "code_repairs": [*row["code_repairs"], {"code": REVIEW_CODE, "rule_version": VERSION, "source_proof": proof,
                "original_review_status": row["review_status"], "original_review_reason": row["review_reason"],
                "original_diagnostics": row["diagnostics"], "original_attribution_name": row["attribution_name"]}]}


def reconcile(rows, pages, pdf, digest, active, *, run_review=False):
    if 1 not in active or 1 not in pages or not any(original_row(row) for row in rows):
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Publisher credit review source differs from the original report")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        if len(doc) != 1:
            return rows
        return [correct(row, proof, queue_review=run_review) if (proof := prove(row, pages[1], doc[0])) else row
                for row in rows]
