"""Bind a cited spot quotation to its printed pulp grade, brand and two prices."""

from decimal import Decimal
import re

import pymupdf

from .claim_review import FIELDS
from .historical_continuous_issue import prove_continuous_pages
from .historical_edition_identity_preflight import native_lines
from .historical_independent_level_fields import _physical_matches
from .luna_digest_v2_contract import project_page_extraction
from .page_field_evidence import V6_VERSION
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "printed-pulp-spot-range-v1"
GRADES = ("针叶浆", "阔叶浆", "本色浆", "化机浆")
_GRADE = "|".join(GRADES)
_PRICE = r"(?:[1-9]\d{2,5}(?:\.\d{1,2})?)"
_SEPARATOR = r"[-‑‐–—至]"
_BOUNDS = re.compile(rf"(?P<low>{_PRICE}){_SEPARATOR}(?P<high>{_PRICE})")
_ENTRY = re.compile(rf"(?P<brand>[\u4e00-\u9fff]{{1,10}}(?:、[\u4e00-\u9fff]{{1,10}})*)"
                    rf"(?P<price>{_PRICE}(?:{_SEPARATOR}{_PRICE})?)元/吨")
_SECTION = re.compile(rf"(?P<grade>{_GRADE})[:：](?P<list>[^。:：()（）]+)。")
_SOURCE = re.compile(r"援引(?P<name>[\u4e00-\u9fff]{2,10})[，,]")
DIAGNOSTIC = "range_requires_bound_endpoints"


def compact(value):
    return re.sub(r"\s+", "", value or "")


def eligible(row):
    return (row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
            and row.get("measure_type") == "range" and row.get("kind") == "observed"
            and row.get("value") is None and row.get("unit") == "元/吨"
            and row.get("source_role") == "cited_source" and bool(row.get("source_name"))
            and row.get("comparison_kind") in (None, "unknown") and not row.get("comparison_basis_text")
            and not row.get("asof") and not row.get("period_text")
            and row.get("metric_category") in {"price", "spot_price"}
            and row.get("canonical_product") in (None, "纸浆")
            and (row.get("evidence") or {}).get("source_kind", "").startswith("native_")
            and bool(_BOUNDS.fullmatch(compact(row.get("raw_value_text")).removesuffix("元/吨"))))


def _body_lines(doc, pages):
    """Use the body column in reading order, dropping the separately proved masthead and folio."""
    lines = []
    for number in sorted(pages):
        pg = doc[number - 1]
        if pg.rotation:
            return []
        w, h = pg.rect.width, pg.rect.height
        page_lines = []
        for block in pg.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
            for line in block.get("lines", ()):
                x0, y0, x1, y1 = line["bbox"]
                literal = "".join(span["text"] for span in line["spans"]).strip()
                if literal and y0 / h >= .085 and y1 / h < .915:
                    page_lines.append({"page_number": number, "text": literal,
                                       "bbox": [round(v, 6) for v in (x0/w, y0/h, x1/w, y1/h)]})
        lines.extend(sorted(page_lines, key=lambda ln: (ln["bbox"][1], ln["bbox"][0])))
    return lines


def price_list(doc, active, *, issue_hint=None):
    """Parse an entire quotation list between the named attribution and its closing credit."""
    issue = prove_continuous_pages([native_lines(pg) for pg in doc], issue_hint=issue_hint)
    if not issue or "造纸" not in issue["title"]:
        return None
    lines = _body_lines(doc, active)
    sources = [(i, match) for i, line in enumerate(lines) if (match := _SOURCE.match(compact(line["text"])))]
    lists = []
    for begin, source in sources:
        name = source["name"]
        tail = re.compile(r"[（(]" + re.escape(name) + r"[)）]$")
        end = next((j for j in range(begin, min(len(lines), begin + 32))
                    if tail.search(compact(lines[j]["text"]))), None)
        if end is None:
            continue
        block = lines[begin:end + 1]
        if len({ln["page_number"] for ln in block}) != block[-1]["page_number"] - block[0]["page_number"] + 1:
            continue
        strings = [compact(ln["text"]) for ln in block]
        starts = [i for i,s in enumerate(strings) if s.startswith(("针叶浆：", "针叶浆:"))]
        if len(starts) != 1:
            continue
        intro = "".join(strings[:starts[0]])
        if ("现货" not in intro or not intro.endswith("。") or intro.count("援引") != 1
                or re.search(r"预计|预测|若|如果|假设|【|[“「]", intro)):
            continue
        body = "".join(strings[starts[0]:])
        body = tail.sub("", body)
        entries = {}
        pos = 0
        for grade in GRADES:
            section = _SECTION.match(body, pos)
            if section is None or section["grade"] != grade:
                break
            pieces = re.split("[，,]", section["list"])
            parsed = [_ENTRY.fullmatch(piece) for piece in pieces]
            if not all(parsed):
                break
            match_offset = 0
            for match in parsed:
                key = grade, match["brand"]
                if key in entries:
                    return None
                start = sum(map(len, strings[:starts[0]])) + section.start("list") + match_offset
                finish = start + len(match.group())
                offset = 0
                bound_lines = []
                for line, string in zip(block, strings, strict=True):
                    if offset < finish and start < offset + len(string):
                        bound_lines.append(line)
                    offset += len(string)
                entries[key] = match, bound_lines
                match_offset += len(match.group()) + 1
            pos = section.end()
        if pos == len(body) and all(any(key[0] == grade for key in entries) for grade in GRADES):
            lists.append((name, entries, block))
    return lists[0] if len(lists) == 1 else None


def _supports_row(row, grade, brand, price, literal):
    subject, metric, statement = [compact(row.get(k)) for k in ("subject","metric","statement")]
    if subject not in {"纸浆", grade, brand, brand + grade}:
        return False
    if not re.fullmatch(rf"(?:{re.escape(brand)})?(?:{grade})?现货(?:报价|价格|价)", metric):
        return False
    if brand not in subject + metric or not (grade in subject + metric or grade in statement):
        return False
    prefix = rf"(?:{grade}{re.escape(brand)}|{re.escape(brand)}(?:{grade})?)现货(?:报价|价格|价)(?:为|在)?"
    stated = re.fullmatch(prefix + rf"(?P<value>{_PRICE}{_SEPARATOR}{_PRICE})元/吨[。]?", statement)
    if not stated:
        return False
    raw = _BOUNDS.fullmatch(compact(row["raw_value_text"]).removesuffix("元/吨"))
    shown = _BOUNDS.fullmatch(stated["value"])
    if not raw or any(shown[k] != price[k] or raw[k] != price[k] for k in ("low", "high")):
        return False
    # Keep only full brand/quantity/units, or the same entry with its printed category or credit.
    quote = compact(row["quote"]).rstrip("。")
    value = re.escape(literal)
    return bool(re.fullmatch(rf"(?:{grade}[:：])?{value}(?:。[（(]{re.escape(row['source_name'])}[）)])?", quote))


def prove(row, listing, page, physical, digest, products):
    if not eligible(row) or not listing or row["page_number"] != page.get("page_number"):
        return None
    name, entries, lines = listing
    if row["source_name"] != name or not _physical_matches(physical, row["evidence"], row["quote"]):
        return None
    matches = []
    boxes = row["evidence"]["bboxes"]
    for (grade, brand), (entry, entry_lines) in entries.items():
        if not entry_lines or any(line["page_number"] != row["page_number"] or not any(
                box[0] <= (line["bbox"][0] + line["bbox"][2]) / 2 <= box[2]
                and box[1] <= (line["bbox"][1] + line["bbox"][3]) / 2 <= box[3] for box in boxes
        ) for line in entry_lines):
            continue
        prices = _BOUNDS.fullmatch(entry["price"])
        if prices and Decimal(prices["low"]) < Decimal(prices["high"]) and _supports_row(
                row, grade, brand, prices, entry.group()):
            matches.append((grade, brand, prices))
    if len(matches) != 1:
        return None
    grade, brand, prices = matches[0]
    interval = {"lower": prices["low"], "upper": prices["high"], "unit": "元/吨",
                "lower_inclusive": None, "upper_inclusive": None}
    raw = {key:row.get(key) for key in FIELDS["facts"]}
    check_page = {**page, "extended_claim_version": V6_VERSION,
                  "reviewed_interval": interval, "reviewed_interval_fields": raw}
    checked, = project_page_extraction({"facts":[raw]}, check_page, digest, report_products=products)["facts"]
    if (checked["diagnostics"] or any(checked.get(k) != v for k,v in raw.items())
            or any(checked["evidence"].get(k) != row["evidence"].get(k)
                   for k in ("source_kind","page_number","block_ids","bboxes","matched_text"))):
        return None
    proof = {"rule_version":VERSION, "grade":grade, "brand":brand, "source":name, "interval":interval,
             "lines":lines}
    return {**row, "evidence":{**row["evidence"], "printed_quote_list":proof},
            "diagnostics":[], "review_status":"review_required",
            "review_reason":"printed_spot_quotation_awaiting_independent_review"}


def reconcile(facts, pages, pdf, digest, products, *, issue_hint=None):
    candidates = [(i,row) for i,row in enumerate(facts) if eligible(row) and row["page_number"] in pages]
    if not candidates:
        return facts
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Printed spot quotation PDF checksum differs")
    result = list(facts)
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        listing = price_list(doc, pages, issue_hint=issue_hint)
        if listing:
            for i,row in candidates:
                n = row["page_number"]
                result[i] = prove(row, listing, pages[n], doc[n-1], digest, products) or row
    return result


def support_pages(evidence):
    proof = evidence["printed_quote_list"]
    lines = proof.get("lines")
    if (proof.get("rule_version") != VERSION or not isinstance(lines, list) or not lines
            or any(type(line.get("page_number")) is not int or line["page_number"] < 1 for line in lines)):
        raise ValueError("Printed quotation lacks its source pages")
    numbers = {line["page_number"] for line in lines}
    if evidence["page_number"] not in numbers or len(numbers) != max(numbers) - min(numbers) + 1:
        raise ValueError("Printed quotation spans discontinuous pages")
    return numbers
