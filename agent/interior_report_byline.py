"""Recover the author of a dated daily report from its printed interior declaration."""
from datetime import date
from functools import lru_cache
import re

import pymupdf

from .byline_credentials import checked_certificate, current_index, identity_cache_versions
from .luna_digest_v2_router import normalize_binding_text as compact
from .numbered_risk_product_scope import _paper_lines
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .printed_outlook_logic import _PaintedPage
from .report_byline import resolve_byline

VERSION = "printed-interior-author-v1"
PUBLISHER = "银河期货"
_SIGNER = re.compile(r"(?:研究员|分析师)[：:]([\u4e00-\u9fff]{2,4})$")
_DATE = re.compile(r"20\d{2}-\d{2}-\d{2}")
_DECLARATION = "本人具有中国期货业协会授予的期货从业资格证书，本人承诺以勤勉的职业态度，独立、客观地出具本报告。"
_OTHER_ROLE = re.compile(r"^(?:(?:本报告)?(?:分析师|研究员|作者|撰写人|报告执笔)[：:]|联合撰写|联合署名)")
_CODES = re.compile(r"(?<![A-Za-z0-9])[FZ]\d{6,9}(?![A-Za-z0-9])")


def _only(values):
    return values[0] if len(values) == 1 else None


def _visible(page, anchors):
    lines = _paper_lines(page)
    picked = [_only([line for line in lines if compact(line["text"]) == compact(label)]) for label in anchors]
    if not all(picked):
        return None
    painted = _PaintedPage(page).lines(picked)
    return [{**line, "page_number": page.number + 1} for line in painted] if painted else None


def prove(doc, clean_name):
    if len(doc) < 4:
        return None
    texts = [page.get_text("text") for page in doc]
    rows = [[line.strip() for line in text.splitlines() if line.strip()] for text in texts]
    if len(rows[0]) < 3 or rows[0][0] != "日报" or not re.fullmatch(r"[\u3400-\u9fff]{1,12}日报", rows[0][2]):
        return None
    issue = rows[0][1]
    if not _DATE.fullmatch(issue):
        return None
    try:
        date.fromisoformat(issue)
    except ValueError:
        return None
    if any(len(lines) < 2 or set(lines[:2]) != {"日报", issue} for lines in rows):
        return None
    signed = _only([n for n, lines in enumerate(rows) if "作者承诺" in lines])
    if signed is None or signed < 2 or signed + 1 >= len(doc):
        return None
    issuer = _only([line for line in rows[signed+1] if compact(line).startswith("本报告由银河期货有限公司")])
    if not issuer or "免责声明" not in rows[signed+1] or _DECLARATION not in [compact(x) for x in rows[signed]]:
        return None
    evidence, decision = [], {}
    name, cert, team = resolve_byline(texts, [], clean_name, evidence=evidence, decision=decision)
    if not name or not cert or team or decision.get("status") != "resolved":
        return None
    signature = _only([s for s in evidence if s.get("rule") == "commitment_dual_credentials" and s["source_index"] == signed])
    if (not signature or _SIGNER.fullmatch(compact(signature["signature_text"])) is None
            or signature["name"] != name or cert.split("/") != signature["codes"]):
        return None
    roles = [compact(line) for lines in rows for line in lines if _OTHER_ROLE.match(compact(line))]
    if roles != [compact(signature["signature_text"])] or set(_CODES.findall("\n".join(texts))) != set(signature["codes"]):
        return None
    labels = [signature["signature_text"], *[line for line in rows[signed] if _CODES.search(line)], "作者承诺", _DECLARATION]
    if len(labels) != 5:
        return None
    cover = _visible(doc[0], ["日报", issue, rows[0][2]])
    declaration = _visible(doc[signed], [issue, *labels])
    publisher = _visible(doc[signed+1], [issue, "免责声明", issuer])
    if not (cover and declaration and publisher):
        return None
    signature = {k: v for k, v in signature.items() if k != "source_index"}
    signature.update(page=signed + 1, declaration_rule=VERSION, issue=issue, printed_title=rows[0][2],
                     cover=cover, declaration=declaration, publisher=publisher)
    return {"status": "resolved", "rule_version": VERSION, "pages": [1, signed + 1, signed + 2],
            "signatures": [signature]}


@lru_cache(maxsize=512)
def _source(path, digest, size, mtime):
    from .luna_digest_v2_labels import _clean_person_name

    if sha256(path) != digest:
        return None
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        return prove(doc, _clean_person_name)


def enrich(base, pdf_path, digest, products, title):
    if (not pdf_path or not digest or base.get("institution") != PUBLISHER or not title or "日报" not in title
            or base.get("analyst_name") or base.get("analyst_cert")
            or base.get("author_display") != PUBLISHER
            or (base.get("byline_evidence") or {}).get("status") not in {None, "unresolved"}
            or (base.get("byline_evidence") or {}).get("signatures")):
        return base
    path = local_path(pdf_path)
    stamp = path.stat()
    proof = _source(path, digest, stamp.st_size, stamp.st_mtime_ns)
    if not proof:
        return base
    signer = proof["signatures"][0]
    if signer["printed_title"] not in compact(title) or (base.get("doc_report_date") and str(base["doc_report_date"]) != signer["issue"]):
        return base
    proof = {**proof, "pdf_sha256": digest}
    name = signer["name"]
    index = current_index()
    cert = checked_certificate(name, "/".join(signer["codes"]), proof, index)
    if cert != "/".join(signer["codes"]):
        return base
    return {**base, "analyst_name": name, "analyst_cert": cert, "author_display": PUBLISHER + " · " + name,
            "byline_status": "resolved", "byline_evidence": proof,
            "identity_version": VERSION + "/" + identity_cache_versions(products, index)[0]}
