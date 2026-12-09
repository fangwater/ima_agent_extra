"""Locate one printed inventory item inside a single routed block containing several numbered items."""

from datetime import date
import re

from .historical_character_quote_binding import OriginalCharacterIndex
from .historical_view_fields import _text
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _inside, _paper_lines
from .report_byline import is_person_candidate

VERSION = "printed-inventory-verdict-v2-numbered-block"
_COVER_DATE = re.compile(r"(20\d\d-\d\d-\d\d)(投资咨询部|交易咨询部)")
_ANALYST = re.compile(r"分析师[:：]([\u4e00-\u9fff]{2,4})")


def analyst_cover(page, expected_day):
    """The analyst label, printed date and adjacent qualifications suffice for personal authorship."""
    lines = _paper_lines(page)
    labels = [i for i, line in enumerate(lines) if _ANALYST.fullmatch(line["text"])]
    if len(labels) != 1 or sum("分析师" in l["text"] for l in lines) != 1:
        return None
    i, = labels
    if i < 2 or i + 2 >= len(lines):
        return None
    title, day, signer, f_code, z_code = lines[i-2:i+3]
    issue = _COVER_DATE.fullmatch(day["text"])
    name = _ANALYST.fullmatch(signer["text"])[1]
    if (not issue or not is_person_candidate(name) or not re.fullmatch(r"[\u4e00-\u9fff]{1,16}(?:早报|日报)", title["text"])
            or not re.fullmatch(r"从业资格号[:：]F\d{6,9}", f_code["text"])
            or not re.fullmatch(r"投资咨询号[:：]Z\d{6,9}", z_code["text"])):
        return None
    try:
        reported_date = date.fromisoformat(issue[1]).isoformat()
    except ValueError:
        return None
    if expected_day and str(expected_day) != reported_date:
        return None
    if (not (signer["bbox"][3] <= f_code["bbox"][1] < z_code["bbox"][1])
            or max(s["bbox"][0] for s in (signer, f_code, z_code)) -
               min(s["bbox"][0] for s in (signer, f_code, z_code)) > .09
            or not all(native_line_visibility(page, [title, day, signer, f_code, z_code]))):
        return None
    return {"page_number": 1, "date": reported_date, "issue_title": title, "printed_date": day,
            "byline": signer, "credentials": [f_code, z_code], "name": name, "dept": issue[2], "publisher": None}


def bind(page, row, lines, headers, title, section):
    """Verify the enclosing block in native reading order, then locate the original quote at character precision."""
    evidence = row["evidence"]
    outer, = evidence["bboxes"]
    block = [line for line in lines if _inside(line["bbox"], outer)]
    headings = [lines[i] for i, _, _ in headers]
    if (len(headers) != 6 or [(n, label) for _, n, label in headers[4:]] != [("5", "主力持仓"), ("6", "预期")]
            or not block or block[0] != title or title["text"] != row["target_product"]
            or not all(l in block for l in (*headings, *section))
            or _text(evidence["matched_text"]) != "".join(l["text"] for l in block)
            or any(left["bbox"][3] > right["bbox"][1] + .001 for left, right in zip(block, block[1:]))
            or any(abs(l["bbox"][0] - title["bbox"][0]) > .02 for l in headings)
            or not all(native_line_visibility(page, headings))):
        return None
    located = OriginalCharacterIndex(page.parent).locate(row["quote"], {row["page_number"]})
    if located["outcome"] != "original_character_location":
        return None
    quote = located["evidence"]
    if (_text(quote["matched_text"]) != _text(row["quote"])
            or quote["printed_terminal_delimiter_differs"] or len(quote["bboxes"]) != len(section)
            or any(not _inside(inner, line["bbox"]) for inner, line in zip(quote["bboxes"], section))):
        return None
    return {"enclosing_block_ids": evidence["block_ids"], "numbered_headers": headings, "quote_binding": quote}
