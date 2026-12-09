"""Prove an independently dated daily subreport in a frozen full-page scan.

The receipt is local evidence for a requested page. It does not change the
archived route, edition policy, or claim admission.
"""

from __future__ import annotations

from datetime import date
import json
import re
import unicodedata

import pymupdf

from .cached_view_evidence import _artifact, _box
from .historical_same_issue_pages import _skip_rows
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK, _bounded_dpi, _encode_png_with_sha, _pixels
from .scanned_basis_prepared import prepared_path_matches

VERSION = "historical-scanned-daily-subreport-v1"
_UNPROVED = "historical_edition_unproved"
_TITLE = re.compile(r"[\u3400-\u9fff]{2,12}期现日报")
_DATE = re.compile(r"(20[0-9]{2})年([0-9]{1,2})月([0-9]{1,2})日")
_FULL_DATE = re.compile(r"20[0-9]{2}(?:年[0-9]{1,2}月[0-9]{1,2}日|[-./][0-9]{1,2}[-./][0-9]{1,2})")
_ISSUER = re.compile(r"[\u3400-\u9fff]{2,12}期货")
_LICENSE = re.compile(r"投资咨询业务资格:证监许可[【\[]?(20[0-9]{2})[】\]]?([0-9]{3,6})号")
_AUTHOR = re.compile(r"[\u3400-\u9fff]{2,4}")
_REGISTRATION = re.compile(r"Z[0-9]{7}")
_KNOWN_PARSE = "pymupdf-ocr-layout-4"


def _clean(line):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", line["text"]))



def has_scanned_masthead(prepared):
    """Cheap archive screen for scanned daily mastheads in a multipage parse."""
    pages = prepared.get("pages") or []
    if len(pages) < 2 or pages[0].get("status") != "ocr_required":
        return False
    ocr = pages[0].get("ocr") or {}
    return ocr.get("status") == "complete" and any(
        _box(line) and line["bbox"][1] < .145 and _TITLE.fullmatch(_clean(line))
        for line in ocr.get("lines", ())
    )

def _unit(line):
    return {"ocr_id": line["id"], "bbox": line["bbox"], "text": line["text"]}


def _aligned(left, right):
    return abs(left["bbox"][0] - right["bbox"][0]) <= .018


def _vertical(above, below, max_gap):
    gap = below["bbox"][1] - above["bbox"][3]
    return 0 <= gap <= max_gap


def _masthead(frozen, task):
    number = frozen["page_number"]
    ocr = frozen["ocr"]
    if (frozen["status"] != "ocr_required" or frozen["blocks"] or ocr["status"] != "complete"
            or ocr["region"] != [0, 0, 1, 1] or ocr.get("rois")):
        return None
    lines = ocr["lines"]
    if (len({line["id"] for line in lines}) != len(lines)
            or any(not re.fullmatch(rf"p{number}-ocr[0-9]+", line["id"]) or not _box(line)
                   or line.get("overlaps_native") or line.get("is_axis_tick") for line in lines)):
        return None
    header = [(line, _clean(line)) for line in lines if line["bbox"][1] < .20]

    def unique(pattern, predicate):
        matches = [(line, match) for line, text in header
                   if (match := pattern.fullmatch(text)) and predicate(line["bbox"])]
        return matches[0] if len(matches) == 1 else (None, None)

    title, title_text = unique(_TITLE, lambda box: box[0] < .35 and box[1] < .145 and box[3] - box[1] >= .018)
    issue, stamp = unique(_DATE, lambda box: box[0] < .36)
    # Conflicting or repeated full dates anywhere in the masthead veto the proof.
    if sum(len(_FULL_DATE.findall(text)) for _, text in header) != 1 or title is None or issue is None:
        return None
    license_line, license_no = unique(_LICENSE, lambda box: box[0] < .36)
    publisher, publisher_text = unique(_ISSUER, lambda box: box[0] > .55 and box[1] < .14)
    registration, _ = unique(_REGISTRATION, lambda box: box[0] > .55)
    if license_line is None or publisher is None or registration is None:
        return None
    if not (_aligned(title, license_line) and _aligned(title, issue)
            and _vertical(title, license_line, .025) and _vertical(license_line, issue, .028)
            and publisher["bbox"][0] - title["bbox"][2] >= .04
            and abs(publisher["bbox"][1] - title["bbox"][1]) < .03):
        return None
    rx, ry, _, rb = registration["bbox"]
    author, _ = unique(_AUTHOR, lambda box: (
        0 <= rx - box[2] < .055 and abs(ry - box[1]) < .006 and abs(rb - box[3]) < .006
    ))
    if author is None or abs(author["bbox"][1] - issue["bbox"][1]) > .03:
        return None
    try:
        issue_date = date(*(int(value) for value in stamp.groups())).isoformat()
    except ValueError:
        return None
    anchors = {"title": title, "issue": issue, "institution": publisher,
               "institution_license": license_line, "author": author, "author_registration": registration}
    routed = task["ocr_lines"]
    for unit in anchors.values():
        matches = [line for line in routed if line["ocr_id"] == unit["id"]]
        if len(matches) != 1 or any(matches[0].get(key) != value for key, value in _unit(unit).items()):
            return None
    return {"page_number": number, "report_date": issue_date,
            "ocr_title": title_text[0], "institution": publisher_text[0],
            "license_number": list(license_no.groups()),
            "anchors": {name: _unit(unit) for name, unit in anchors.items()}}


def _bound_render(page, frozen, configured_dpi):
    if (page.rotation or frozen["rotation"] or page.rect.width != frozen["width"]
            or page.rect.height != frozen["height"] or page.get_text().strip()):
        return None
    dpi = _bounded_dpi(page, max(200, configured_dpi))
    _, digest, size = _encode_png_with_sha(_pixels(page, dpi), dpi)
    if digest != frozen["image_sha256"] or digest != frozen["ocr"]["render_sha256"]:
        return None
    return {"sha256": digest, "dpi": dpi, "pixels": list(size)}


def prove_scanned_subreport(bundle_path, prepared_path, page_number, *, pinned_prepared_sha256=None):
    """Return a scoped receipt from verified PDF, ancestral route and frozen OCR."""
    bundle_path = local_path(bundle_path)
    parent = json.loads(bundle_path.read_bytes())
    archived = _archived_route(bundle_path, parent)
    if archived is None:
        return None
    _, route, route_sha = archived
    return verify_scanned_subreport(parent, route, prepared_path, page_number,
                                    pinned_prepared_sha256=pinned_prepared_sha256,
                                    archived_route_sha256=route_sha)


def verify_scanned_subreport(
    parent, route, prepared_path, page_number, *, pinned_prepared_sha256=None,
    archived_route_sha256=None, allow_active=False,
):
    """Verify trusted host route and prepared artifact without changing either."""
    prepared_path = local_path(prepared_path)
    source_bytes = prepared_path.read_bytes()
    artifact = _artifact(prepared_path, "prepared", source_bytes)
    if pinned_prepared_sha256 and artifact["sha256"] != pinned_prepared_sha256:
        raise ValueError("Scanned subreport frozen OCR checksum differs")
    try:
        return _prove(parent, route, archived_route_sha256 or _fingerprint(route),
                      prepared_path, artifact, json.loads(source_bytes), page_number, allow_active)
    except (KeyError, TypeError, IndexError, AttributeError, ValueError):
        return None


def _prove(parent, route, route_sha, prepared_path, artifact, prepared, page_number, allow_active):
    count, expected_sha = parent["page_count"], parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    config = prepared["parse_config"]
    dpi = config["dpi"]
    if (type(page_number) is not int or not 2 <= page_number <= count
            or type(dpi) is not int or not 1 <= dpi <= 400
            or prepared["sha256"] != expected_sha or prepared["page_count"] != count
            or prepared["status"] != "prepared" or prepared["schema_version"] != "1.0"
            or prepared["parser_version"] != _KNOWN_PARSE or config["parser_version"] != _KNOWN_PARSE
            or not prepared_path_matches(prepared_path, prepared)
            or len(prepared["pages"]) != count or sha256(pdf) != expected_sha):
        return None
    effective, edition = adapt_route(route, pdf, parent)
    blocked = dict(edition["blocked_pages"])
    eligible = blocked.get(page_number) == _UNPROVED or (allow_active and page_number in edition["active_pages"])
    if not eligible or 1 not in edition["active_pages"]:
        return None
    for number, reason in _skip_rows(route, effective, edition, parent):
        if number <= page_number and reason != _UNPROVED:
            return None

    tasks = {task["page_number"]: task for task in route["page_tasks"]}
    proofs = []
    # Inspect every preceding masthead before the requested page. A date break,
    # missing page or repeated title does not prove a continuous daily compilation.
    with PYMUPDF_LOCK, pymupdf.open(pdf) as document:
        for number in range(1, page_number + 1):
            frozen = prepared["pages"][number - 1]
            if frozen["page_number"] != number:
                return None
            proof = _masthead(frozen, tasks[number])
            if proof is None:
                return None
            if proofs:
                cover = proofs[0]
                if any(proof[key] != cover[key] for key in ("institution", "license_number", "report_date")):
                    return None
                if proof["ocr_title"] in {prior["ocr_title"] for prior in proofs}:
                    return None
            elif parent.get("report_date") and parent["report_date"] != proof["report_date"]:
                return None
            render = _bound_render(document[number - 1], frozen, dpi)
            if render is None:
                return None
            proofs.append({**proof, "render": render, "ocr_page_sha256": _fingerprint(frozen["ocr"])})
    return {"rule_version": VERSION, "pdf_sha256": expected_sha, "route_sha256": route_sha,
            "edition_scope": edition, "ocr_artifact": artifact,
            "page_number": page_number, "cover": proofs[0], "subreport": proofs[-1],
            "preceding_subreports": proofs[1:-1]}
