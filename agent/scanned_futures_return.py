"""Prove an observed futures return on the original pixels behind frozen OCR."""

from datetime import date
import re

from . import quoted_futures_return as quoted
from .cached_view_evidence import _box
from .historical_percentage_change import text
from .historical_scanned_subreport import _bound_render
from .luna_digest_v2_router import bind_quote_to_page
from .paths import PHYSICAL_ROOT, read_json
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref

VERSION = "scanned-futures-return-v1"
REVISION = "revision-projection-v1-scanned-futures-return"
REFERENCE_KEY = "scanned_futures_return_prepared_ref"
PROOF_KEY = "scanned_futures_return_proof"
DIAGNOSTIC = quoted.DIAGNOSTIC
REVIEW_REASON = "scanned_futures_percentage_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "scanned_futures_percentage_reprojection_required"
UNPROVED = "futures_contract_percentage_not_bound_to_frozen_original_scan"
DERIVED_NULL_FIELDS = ()

_REVIEW = re.compile(r"^(?:\(\d+\))?行情回顾:(?P<period>(?P<month>\d{1,2})月(?P<day>\d{1,2})日),")
_ISSUE = re.compile(r"(20\d\d)(?:[./-](\d{1,2})[./-](\d{1,2})|年(\d{1,2})月(\d{1,2})日)")
_MONTH_DAY = re.compile(r"\d{1,2}月\d{1,2}日")


def plausible(row):
    return (
        row.get("page_number") == 1 and bool(row.get("asof"))
        and (row.get("evidence") or {}).get("source_kind") == "ocr_line" and quoted.plausible(row)
    )


def _ocr(document):
    pages = document.get("pages") or []
    if not pages or document.get("page_count") != len(pages):
        return None
    page = pages[0]
    ocr = page.get("ocr") or {}
    parser = document.get("parser_version")
    if (parser != "pymupdf-ocr-layout-4" or document.get("parse_config", {}).get("parser_version") != parser
            or document.get("status") != "prepared" or document.get("schema_version") != "1.0"
            or page.get("page_number") != 1 or page.get("status") != "ocr_required" or page.get("blocks")
            or ocr.get("status") != "complete" or ocr.get("region") != [0, 0, 1, 1] or ocr.get("rois")
            or ocr.get("lines") is None or len({line["id"] for line in ocr["lines"]}) != len(ocr["lines"])):
        return None
    return page


def _eligible(line):
    confidence = line.get("confidence")
    return (type(confidence) in (float, int) and .98 <= confidence <= 1
            and _box(line) and not line.get("overlaps_native") and not line.get("is_axis_tick"))


def pin(prepared, path=None):
    page = _ocr(prepared)
    if page and any(_eligible(line) and _REVIEW.match(text(line["text"])) for line in page["ocr"]["lines"]):
        return archive_scanned_basis_prepared(prepared, path)
    return None


def _same_line(routed, frozen):
    return ((routed.get("id") or routed.get("ocr_id")) == frozen["id"]
            and routed.get("bbox") == frozen["bbox"]
            and routed.get("text", "").strip() == frozen["text"].strip())


def _match_frozen(page, routed):
    if not page or not routed or routed.get("blocks"):
        return False
    review_lines = [line for line in page["ocr"]["lines"]
                    if _eligible(line) and _REVIEW.match(text(line["text"]))]
    route_lines = (routed.get("ocr") or {}).get("lines", ())
    return len(review_lines) == 1 and sum(_same_line(line, review_lines[0]) for line in route_lines) == 1


def discover(parent, pages):
    digest = parent["pdf_sha256"]
    matches = []
    for path in sorted((PHYSICAL_ROOT / "artifacts" / digest / "parse").glob("*/prepared.json")):
        prepared = read_json(path)
        if (prepared.get("sha256") == digest and prepared.get("page_count") == parent["page_count"]
                and _match_frozen(_ocr(prepared), pages.get(1))):
            matches.append((prepared, path))
    return pin(*matches[0]) if len(matches) == 1 else None


def proof(row, page, pdf_page, digest, prepared_reference):
    if not plausible(row) or not prepared_reference:
        return None
    _, prepared = load_scanned_basis_prepared_ref(prepared_reference)
    frozen = _ocr(prepared)
    dpi = prepared.get("parse_config", {}).get("dpi")
    if (prepared.get("sha256") != digest or pdf_page.number != 0
            or prepared.get("page_count") != pdf_page.parent.page_count
            or not _match_frozen(frozen, page) or type(dpi) is not int or not 1 <= dpi <= 400):
        return None
    lines = frozen["ocr"]["lines"]
    evidence = row["evidence"]
    if bind_quote_to_page(row["quote"], page) != evidence:
        return None
    quote = text(row["quote"]).rstrip("。")
    matches = [line for line in lines if quote in text(line["text"])]
    if len(matches) != 1:
        return None
    line = matches[0]
    raw = text(line["text"])
    lead = _REVIEW.match(raw)
    if (not lead or not _eligible(line) or raw.count(quote) != 1
            or _MONTH_DAY.findall(raw) != [lead["period"]]
            or evidence["block_ids"] != [line["id"]] or evidence["bboxes"] != [line["bbox"]]
            or evidence["matched_text"].strip() != line["text"].strip()):
        return None
    route_lines = page["ocr"]["lines"]
    header = [item for item in lines if _box(item) and item["bbox"][1] < .115 and _ISSUE.search(text(item["text"]))]
    if len(header) != 1 or not _eligible(header[0]) or sum(_same_line(item, header[0]) for item in route_lines) != 1:
        return None
    stamp = _ISSUE.fullmatch(text(header[0]["text"]))
    if not stamp:
        return None
    year, month, day = [int(value) for value in stamp.groups() if value is not None]
    try:
        issued = date(year, month, day)
        observed = date.fromisoformat(str(row["asof"]))
    except ValueError:
        return None
    if (not 0 < (issued - observed).days <= 7 or observed.weekday() >= 5
            or (observed.month, observed.day) != (int(lead["month"]), int(lead["day"]))
            or text(row.get("period_text")) not in ("", lead["period"])
            or _MONTH_DAY.findall(text(row.get("statement"))) not in ([], [lead["period"]])):
        return None
    # Validate all clauses so a hypothetical or mixed-period line cannot lend its date to a return.
    clauses = raw[lead.end():].rstrip("。").split(";")
    if any(not quoted._parsed(clause) for clause in clauses):
        return None
    before, _, after = raw.partition(quote)
    heading = lead[0].removesuffix(lead["period"] + ",")
    if before in (lead[0], heading):
        before = ""
    elif not before.endswith(";"):
        return None
    result = quoted._decision(row, evidence, (quote, before, after))
    render = _bound_render(pdf_page, frozen, dpi) if result else None
    if not render:
        return None
    result.pop("require_verbatim_crop")
    return {
        **result, "rule_version": VERSION, "rule": "printed_futures_return_on_frozen_scan",
        "prepared_ref": prepared_reference, "original_render": render,
        "observed_date": observed.isoformat(), "issue_date": issued.isoformat(),
        "issue_line": {key: header[0][key] for key in ("id", "text", "bbox", "confidence")},
        "market_review_line": {key: line[key] for key in ("id", "text", "bbox", "confidence")},
    }
