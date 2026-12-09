"""Conservative source-role checks for unproven legacy analyst values."""

import re


_PRODUCT_HEADING = re.compile(r"^[\u4e00-\u9fff]{2,8}[（(][A-Z]{1,5}[）)]$")
_REVIEW_HEADING = re.compile(r"^(?:初审|复审|审核|复核|审校|校对|责任编辑)[\u4e00-\u9fff]{0,4}$")
_DISCLOSURE_HEADING = re.compile(r"^(?:免责|风险)[\u4e00-\u9fff]{0,6}(?:条款|声明|提示|揭示)$")
_CLOSING_HEADING = re.compile(r"^感谢[\u4e00-\u9fff]{1,4}$")
_CERTIFICATE = re.compile(r"(?<![A-Za-z0-9])(?:[FZ]\d{6,9}|S\d{13})(?![A-Za-z0-9])")
_PERSON_ROLE = re.compile(r"(?:作者|研究员|分析师|撰写人|姓名)\s*[:：]\s*[\u4e00-\u9fff]{2,4}")


def non_author_source_role(name, title, pages, page_numbers):
    """Return page/line proof only for an explicit non-author layout role.

    A name-like legacy value alone is insufficient. This check requires the
    exact source text and a document role; ambiguous standalone names remain.
    """
    if not name or not pages or not page_numbers:
        return None
    for page, pno in zip(pages, page_numbers):
        lines = page.splitlines()
        nonempty = [s.strip() for s in lines if s.strip()]
        for line_number, raw in enumerate(lines, 1):
            line = raw.strip()
            role = None
            if line == name and len(name) >= 4 and name in (title or ""):
                role = "report_title"
            elif line.startswith(name) and _PRODUCT_HEADING.fullmatch(line):
                role = "product_heading"
            elif line == name and _REVIEW_HEADING.fullmatch(line):
                role = "review_heading"
            elif line == name and _DISCLOSURE_HEADING.fullmatch(line):
                role = "disclosure_heading"
            elif line == name and _CLOSING_HEADING.fullmatch(line) and pno == page_numbers[-1] and len(nonempty) <= 5:
                role = "closing_page"
            if role:
                return {"page": pno, "line_number": line_number,
                        "source_text": line, "role": role}
    return None


def possible_author_evidence(page_texts):
    """Hold a legacy cleanup when another page may identify a real author."""
    if any(_CERTIFICATE.search(text) for text in page_texts):
        return "personal_certificate_elsewhere"
    if any(_PERSON_ROLE.search(text) for text in page_texts):
        return "person_role_elsewhere"
    return None


def legacy_role_clearable(name, proof, page_texts):
    """Do not show a proven heading as a person, even if old codes are unlinked."""
    if not proof:
        return False
    named_person = re.compile(
        r"(?:作者|研究员|分析师|撰写人|姓名)\s*[:：]\s*" + re.escape(name) + r"(?![\u4e00-\u9fff])"
    )
    if any(named_person.search(text) for text in page_texts):
        return False
    if proof["role"] in {"review_heading", "disclosure_heading", "closing_page"}:
        return True
    return possible_author_evidence(page_texts) is None
