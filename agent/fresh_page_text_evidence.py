"""Require original-page coordinates and field proof before admitting text-only facts."""

from contextlib import ExitStack
from math import isfinite
import re

from .cached_view_evidence import bind_unique_cached_view_quote
from .fact_projection_policy import PAGE_TEXT_EVIDENCE as VERSION
from .historical_admitted_fact_geometry import _NUMBER, _parallel_month_level, _text
from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction

VERSION_KEY = "page_text_evidence_version"
COORDINATES = "page_text_coordinates_unproven"
FIELDS = "page_text_fields_unproven"
_RAW_FIELDS = tuple(page_extraction_schema()["properties"]["facts"]["items"]["properties"])
_ACTIVE = {"ready_for_review", "needs_code_repair", "code_validated", "verified"}


def _boxes_valid(evidence):
    boxes = evidence.get("bboxes")
    return bool(boxes) and all(
        isinstance(box, (list, tuple)) and len(box) == 4
        and all(type(v) in (int, float) and isfinite(v) and 0 <= v <= 1 for v in box)
        and box[0] < box[2] and box[1] < box[3]
        for box in boxes
    )


def _target(row):
    evidence = row.get("evidence") or {}
    return (row.get("review_status") in _ACTIVE and evidence.get("source_kind") == "page_text_match"
            and (evidence.get("page_number") != row.get("page_number") or not _boxes_valid(evidence)))


def _native_page(source, page_number):
    blocks = []
    if source.rotation:
        return {"page_number": page_number, "blocks": blocks}
    import pymupdf

    width, height = source.rect.width, source.rect.height
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for bi, block in enumerate(source.get_text("dict", flags=flags)["blocks"]):
        for li, line in enumerate(block.get("lines", ())):
            if line.get("dir") != (1.0, 0.0) or line.get("wmode") != 0:
                continue
            bbox = [round(v / (width if i % 2 == 0 else height), 8)
                    for i, v in enumerate(line["bbox"])]
            text = "".join(span["text"] for span in line["spans"])
            if text.strip() and _boxes_valid({"bboxes": [bbox]}):
                blocks.append({"id": f"p{page_number}-bpdf{bi}-l{li}", "bbox": bbox, "text": text})
    return {"page_number": page_number, "blocks": blocks}


def _complete_native_fields(row, candidate):
    # Whole clauses protect against a truncated scalar and suppressed qualifiers.
    text, quote = _text(candidate["matched_text"]), _text(row["quote"])
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return False
    before, after = text[:start], text[start + len(quote):]
    if not before or before[-1] not in "。;!?":
        return False
    if quote[-1] not in "。;!?" and (not after or after[0] not in "。;!?"):
        unit = re.escape(_text(row.get("unit")))
        if not re.match(rf",出口约{_NUMBER}{unit}、{_NUMBER}{unit}[。;!?]", after):
            return False
    # Only the explicit producer and ordered month template proves the full
    # fact. A source name used as a label does not prove producer attribution.
    return bool(re.fullmatch(r"(?:0?[1-9]|1[0-2])月", _text(row.get("period_text")))
                and _parallel_month_level(row))


def _cached_prose(row, page):
    if not page or page.get("page_number") != row["page_number"]:
        return None
    hit = bind_unique_cached_view_quote(row["quote"], page)
    if not hit or not hit["source_kind"].startswith("ocr") or not _boxes_valid(hit):
        return None
    lines = {unit.get("ocr_id") or unit.get("id"): unit for unit in page.get("ocr", {}).get("lines", ())}
    if any(key not in lines or lines[key].get("roi_kind") not in {None, "text", "paragraph"}
           or (lines[key].get("roi_id") and not lines[key].get("roi_kind"))
           for key in hit["block_ids"]):
        return None
    return hit


def reconcile_initial_fact(row, page, source, digest, options):
    """Check a first-projection fact against an already authenticated PDF page."""
    if not _target(row):
        return row
    number = row["page_number"]
    native_page = _native_page(source, number) if source is not None and source.number == number - 1 else None
    native = bind_unique_cached_view_quote(row["quote"], native_page) if native_page else None
    if native:
        native = {**native, "physical_pdf_verified": True}
    candidate = native or (_cached_prose(row, page) if native_page else None)
    reasons = list(row.get("diagnostics") or ())
    if native and not reasons and _complete_native_fields(row, native):
        fields = {key: row.get(key) for key in _RAW_FIELDS}
        selected = set(native["block_ids"])
        projection_page = {**native_page, "blocks": [
            unit for unit in native_page["blocks"] if unit["id"] in selected
        ]}
        checked, = project_page_extraction({"facts": [fields]}, projection_page, digest, **options)["facts"]
        rebound = checked.get("evidence") or {}
        if (checked["review_status"] == "ready_for_review" and not checked["diagnostics"]
                and all(checked.get(k) == v for k, v in fields.items())
                and all(rebound.get(key) == native[key] for key in ("page_number", "block_ids", "bboxes"))):
            trace = {"code": "fresh_page_text_native_evidence", "rule_version": VERSION,
                     "source_proof": native}
            history = [*(row.get("code_repairs") or ()), trace]
            return {**row, "evidence": {**rebound, "code_repairs": history}, "code_repairs": history}
    reason = FIELDS if candidate else COORDINATES
    evidence = row["evidence"]
    if candidate:
        evidence = {**evidence, "coordinate_candidate": candidate}
    pending = {**row, "review_status": "needs_code_repair", "evidence": evidence,
               "diagnostics": list(dict.fromkeys([*reasons, reason]))}
    if row.get("review_reason"):
        pending["review_reason"] = reason
    return pending


def reconcile_initial_facts(facts, pages, pdf, digest, options):
    """Apply the gate before review routing and code admission, with one PDF open."""
    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    checked = []
    with ExitStack() as opened:
        doc = None
        for row in facts:
            if not _target(row):
                checked.append(row)
                continue
            if doc is None and pdf:
                import pymupdf
                path = local_path(pdf)
                if sha256(path) != digest:
                    raise ValueError("First-projection source PDF checksum differs")
                opened.enter_context(PYMUPDF_LOCK)
                doc = opened.enter_context(pymupdf.open(path))
            number = row["page_number"]
            source = doc[number - 1] if doc is not None and 1 <= number <= len(doc) else None
            checked.append(reconcile_initial_fact(row, pages.get(number), source, digest, options))
    return checked
