"""Read the issue date and verify dated quotations against the original PDF."""

from datetime import date
import re

import pymupdf

from .prepare import PYMUPDF_LOCK

_DATE = re.compile(r"(20\d{2})\s*(?:年|[-/.])\s*(\d{1,2})\s*(?:月|[-/.])\s*(\d{1,2})\s*日?")
_NOT_ISSUE = re.compile(r"数据截至|截至|统计|会议|公布|发布会|调查|同比|环比|收盘|行情回顾|上周|昨日")
_LABEL = re.compile(r"报告日期|发布日期|研报日期|期货研究报告|研究报告|专题报告")


def matching_page_quote_ids(pdf_path, items, *, require_unique=True):
    """Match native text on each cited physical page, reading that page only once."""
    matches = []
    with PYMUPDF_LOCK, pymupdf.open(pdf_path) as document:
        pages = {}
        for item in items:
            page = item.get("page_number")
            quote = "".join((item.get("quote") or "").split())
            if type(page) is not int or not 1 <= page <= len(document) or not quote:
                continue
            if page not in pages:
                pages[page] = "".join(document[page - 1].get_text().split())
            occurrences = pages[page].count(quote)
            if occurrences == 1 or (occurrences > 1 and not require_unique):
                matches.append(item["item_id"])
    return matches


def first_page_issue_date(pdf_path):
    """Return (date, evidence) only for a unique geometric header date."""
    with PYMUPDF_LOCK, pymupdf.open(pdf_path) as doc:
        if not doc:
            return None, None
        page = doc[0]
        candidates = []
        for block in page.get_text("blocks"):
            x0, y0, x1, y1, text = block[:5]
            if y0 / page.rect.height > 0.32:
                continue
            compact = "".join(text.split())
            if _NOT_ISSUE.search(compact):
                continue
            for match in _DATE.finditer(compact):
                try:
                    candidate = date(int(match[1]), int(match[2]), int(match[3]))
                except ValueError:
                    continue
                # Require a terse printed date, a named date field, or a report
                # heading. A date inside a narrative paragraph is not an issue date.
                if len(compact) > 28 and not (_LABEL.search(compact) and len(compact) <= 100):
                    continue
                if len(compact) > 28 and compact.count(match[0]) != 1:
                    continue
                candidates.append((candidate, {
                    "page": 1,
                    "bbox": [round(x0 / page.rect.width, 6), round(y0 / page.rect.height, 6),
                             round(x1 / page.rect.width, 6), round(y1 / page.rect.height, 6)],
                    "text": text.strip(),
                }))
        unique = {d for d, _ in candidates}
        if len(unique) != 1:
            return None, None
        day = next(iter(unique))
        return day, next(proof for candidate, proof in candidates if candidate == day)
