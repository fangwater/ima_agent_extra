"""Reconcile a signed daily report's inventory paragraph with its contemporaneous summary table."""

from datetime import date, timedelta
from decimal import Decimal
import re

import pymupdf

from . import inventory_summary_amounts, printed_inventory_verdict as inventory
from .historical_character_quote_binding import OriginalCharacterIndex
from .historical_view_fields import _text
from .luna_digest_v2_router import PRODUCT_SYNONYMS
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines, _inside
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .raster_masthead_date import read_cover
from .report_byline import is_person_candidate

VERSION = "printed-inventory-dated-summary-v1"
REVISION = "revision-projection-v1-printed-inventory-dated-summary"
FRIDAY_VERSION = "printed-inventory-dated-summary-v2-friday"
FRIDAY_REVISION = "revision-projection-v2-printed-inventory-dated-summary-friday"
VERSIONS = (VERSION, FRIDAY_VERSION)
NOTE = "分别检查封面刊期与署名、每日观点库存栏目和每日汇总表的库存总量、增减及现货中间价。"
_DATE = re.compile(r"(\d{1,2})月(\d{1,2})日")


def _cover(page, expected_day):
    issue = read_cover(page)
    if not issue or (expected_day and issue["date"] != str(expected_day)):
        return None
    lines = _paper_lines(page)
    authors = [(i, m) for i, line in enumerate(lines) if (m := inventory._BYLINE.fullmatch(line["text"]))]
    if len(authors) != 1:
        return None
    i, author = authors[0]
    name = author["name"]
    credentials = lines[i+1:i+3]
    if (not is_person_candidate(name) or not i or lines[i-1] != issue["title"] or len(credentials) != 2
            or not re.fullmatch(r"从业资格(?:证)?号[:：]F\d{6,9}", credentials[0]["text"])
            or not re.fullmatch(r"投资咨询(?:资格)?(?:证)?号[:：]Z\d{6,9}", credentials[1]["text"])
            or not all(native_line_visibility(page, [lines[i], *credentials]))):
        return None
    return {"page_number": 1, "date": issue["date"], "issue_title": issue["title"], "raster_issue": issue,
            "byline": lines[i], "credentials": credentials, **author.groupdict()}


def _summary_statement(statement, target, parsed):
    directions = {entry["direction"] for entry in parsed["comparisons"]}
    name = re.escape(target)
    rating = parsed["rating"]
    head = rf"(?:尽管)?(?:{name}库存|库存)(?:(?:及|和|与)上期所(?:{name})?库存)?(?:均|虽有|有所)?"
    tail = (rf"(?:但)?(?:报告)?(?:仍)?(?:对|将|给出的)?(?:整体|该项|此项)?(?:库存)?"
            rf"(?:项|因素|变化|情况|观点|基本面)?(?:的)?(?:判断|观点|评|评价|标注)?(?:为|仍)?{rating}。?")
    text = _text(statement)
    if re.fullmatch(tail, text) and "库存" in text:
        return True
    match = re.fullmatch(head + r"(下降|减少|增加|上升)[，,]" + tail, text)
    if not match:
        return False
    return directions == ({"down"} if match[1] in {"下降", "减少"} else {"up"})


def observation_date(printed, issue_date, *, allow_friday):
    """Match the explicit month and day in the inventory paragraph to the signed cover."""
    match = _DATE.fullmatch(printed or "")
    if not match:
        return None
    month_day = tuple(map(int, match.groups()))
    issue = date.fromisoformat(issue_date)
    previous = issue - timedelta(days=1)
    if month_day == (previous.month, previous.day):
        return VERSION, {}
    if allow_friday and issue.weekday() == 0:
        friday = issue - timedelta(days=3)
        if month_day == (friday.month, friday.day):
            return FRIDAY_VERSION, {"printed_observation_date": friday.isoformat(), "issue_date": issue_date}
    return None


def prove(row, page, document, cover, *, allow_friday=False):
    if (not cover or not inventory.candidate(row) or row["page_number"] != 2 or not 4 <= len(document) <= 32
            or any(document[i].rotation for i in range(4))):
        return None
    title = cover["issue_title"]["text"]
    product_name = re.sub(r"(早报|日报)[-－—]$", "", title)
    if PRODUCT_SYNONYMS.get(product_name, product_name) != row["target_product"]:
        return None
    physical = document[1]
    lines = _paper_lines(physical)
    headers = [(i, m[1], m[2]) for i, line in enumerate(lines) if (m := inventory._SECTION.match(line["text"]))]
    if (len(headers) != 6 or [(n, label) for _, n, label in headers] != [
            ("1", "基本面"), ("2", "基差"), ("3", "库存"), ("4", "盘面"), ("5", "主力持仓"), ("6", "预期")]
            or headers[0][0] != 2 or lines[0]["text"] != "每日观点"
            or lines[1]["text"].rstrip("：:") != row["target_product"]):
        return None
    section = lines[headers[2][0]:headers[3][0]]
    body = inventory._SECTION.sub("", "".join(line["text"] for line in section), count=1)
    parsed = inventory.parse_comparisons(body, row["target_product"])
    if not parsed or len(parsed["comparisons"]) != 2 or not all("series" in c for c in parsed["comparisons"]):
        return None
    dated = observation_date(parsed["as_of"], cover["date"], allow_friday=allow_friday)
    if dated is None:
        return None
    version, date_fields = dated
    proof = inventory.prove(row, page, physical, cover)
    if not proof and _summary_statement(row["statement"], row["target_product"], parsed):
        proof = inventory.prove({**row, "statement": body}, page, physical, cover)
    if not proof:
        return None
    basis = lines[headers[1][0]:headers[2][0]]
    basis_text = "".join(l["text"] for l in basis)
    spot = re.fullmatch(r"2[、.．]基差[:：]现货(\d+(?:\.\d+)?)[，,]基差[-+－＋]?\d+(?:\.\d+)?[，,]"
                        r"(?:升水|贴水|平水)期货[；;，,](?:中性|偏多|偏空)[。]?", basis_text)
    if not spot or not all(native_line_visibility(physical, [lines[0], *basis, *(lines[i] for i, _, _ in headers)])):
        return None
    # This route applies to the opening opinion page of a single daily issue. A
    # second cover or opinions/summary section anywhere in the PDF is ambiguous.
    texts = [[_text(line) for line in p.get_text("text").splitlines() if line.strip()] for p in document]
    if (sum(t.count("每日观点") for t in texts) != 1 or sum(t.count("每日汇总") for t in texts) != 1
            or any(any(re.search(r"(?:[早日周月]报|晨会纪要)(?:[-－—]|$)|(?:分析师|投资咨询证号|业务资格)[:：]", s)
                       for s in t[:10]) for t in texts[1:])):
        return None
    quoted = OriginalCharacterIndex(document).locate(row["quote"], {2})
    if quoted["outcome"] != "original_character_location":
        return None
    located = quoted["evidence"]
    if (_text(located["matched_text"]) != _text(row["quote"]) or located["printed_terminal_delimiter_differs"]
            or len(located["bboxes"]) != len(section)
            or any(not _inside(box, l["bbox"]) for box, l in zip(located["bboxes"], section, strict=True))):
        return None
    summary = inventory_summary_amounts.check_summary(document[3], parsed["comparisons"], Decimal(spot[1]))
    if not summary:
        return None
    return {**proof, **date_fields, "rule_version": version, "original_statement": row["statement"], "dated_observation": parsed["as_of"],
            "basis_lines": basis, "summary": summary, "character_binding": located}


def eligible_route(route, parent=None):
    tasks = {t["page_number"] for t in route.get("page_tasks", ())}
    skipped = [s for data in (route, parent or {}) for s in data.get("skipped_pages", ())]
    return {1, 2, 4} <= tasks and not any(s["page_number"] <= 4 for s in skipped)


def reconcile(rows, pages, pdf, digest, route, *, allow_friday=False):
    if 2 not in pages or not eligible_route(route) or not any(inventory.candidate(v) and v["page_number"] == 2 for v in rows):
        return rows
    path = local_path(pdf)
    if route.get("pdf_sha256") != digest or sha256(path) != digest:
        raise ValueError("Inventory summary source PDF differs from its route")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        if len(doc) != route["page_count"]:
            raise ValueError("Inventory summary page count differs from its route")
        cover = _cover(doc[0], None)
        if not cover:
            return rows
        return [inventory.correct(v, proof) if (proof := prove(v, pages[2], doc, cover, allow_friday=allow_friday)) else v for v in rows]


def receipt(row):
    return inventory._one(r for r in row.get("code_repairs", ()) if r.get("code") == inventory.CODE and r.get("rule_version") in VERSIONS)
