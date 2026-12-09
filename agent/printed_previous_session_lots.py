"""Distinguish an option morning report's issue date from its previous-session lot counts."""

import re
from collections import Counter

from . import printed_daily_lot_comparison as lots
from .aluminum_inventory_series_scope import compact, prepared_sources
from .historical_option_comparison import _line_context, _one
from .historical_scanned_subreport import _bound_render
from .luna_digest_v2_fact_norm import complete_fact_date
from .luna_digest_v2_router import _page_ocr_lines
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref
from .scanned_futures_return import _same_line

VERSION = "printed-previous-session-lots-v1"
REVISION = "revision-projection-v1-printed-previous-session-lots"
REOPENED_REVISION = "revision-projection-v1-reopened-printed-previous-session-lots"
PROOF_KEY = "printed_previous_session_lots_proof"
REVIEW_REASON = "printed_previous_session_lots_awaiting_independent_review"
DIAGNOSTIC = lots.DIAGNOSTIC
REPROJECTION_DIAGNOSTIC = "previous_session_lots_reprojection_differs"
UNPROVED = "previous_session_lot_or_issue_date_unproved"
OVERLAP = "previous_session_lot_same_report_overlap"
DERIVED_NULL_FIELDS = ()
KEEP_ROW_PROOF = REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_ALL_REOPENED_FIELDS = True
NEEDS_REPORT_PAGES = REQUIRE_DIAGNOSTIC_FREE = True

_COVER_DATE = re.compile(r"20\d{2}/\d{1,2}/\d{1,2}")
_DATE_IN_BODY = re.compile(r"\d{1,2}月\d{1,2}日|20\d\d[-./年]\d{1,2}")


def _relative_claim(row):
    # Reuse the lot grammar only. The caller proves the removed date independently.
    return {**row, "asof": None, "review_status": "needs_code_repair", "diagnostics": [DIAGNOSTIC]}


def plausible(row, *, fresh=False):
    status = row.get("review_status")
    eligible = (status == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
                or status == "code_validated" and not row.get("diagnostics")
                and row.get("review_reason") == "single_pass_code_validated"
                or fresh and status == "ready_for_review" and not row.get("diagnostics"))
    return bool(eligible and row.get("asof") and row.get("period_text") == "昨日"
                and row.get("page_number", 0) > 1
                and lots.plausible(_relative_claim(row)))


def _cover(page):
    if not page or page.get("page_number") != 1 or page.get("blocks"):
        return None
    lines = _page_ocr_lines(page)
    title = _one(l for l in lines if .20 < l["bbox"][1] < .45 and
                 re.fullmatch(r"[\u3400-\u9fff、]{2,24}期权早报", compact(l["text"])))
    dates = [l for l in lines if complete_fact_date(compact(l["text"]))]
    if not title or len(dates) != 1:
        return None
    stamp = dates[0]
    if not (stamp["bbox"][0] > .74 and stamp["bbox"][3] < .20
            and _COVER_DATE.fullmatch(compact(stamp["text"]))):
        return None
    return title, stamp, complete_fact_date(compact(stamp["text"]))


def pin(prepared, path, pages):
    if prepared.get("parser_version") == "pymupdf-ocr-layout-4" and _cover(pages.get(1)):
        return archive_scanned_basis_prepared(prepared, path)
    return None


def discover(parent, pages):
    if not _cover(pages.get(1)):
        return None
    matches = [p for p in prepared_sources(parent["pdf_sha256"], parent["page_count"])
               if _cover(p[1]["pages"][0]) == _cover(pages[1])]
    return pin(matches[0][1], matches[0][0], pages) if len(matches) == 1 else None


def _anchors(routed, frozen):
    ocr = frozen.get("ocr") or {}
    if (frozen.get("status") != "ocr_required" or frozen.get("blocks")
            or ocr.get("status") != "complete" or ocr.get("region") != [0, 0, 1, 1] or ocr.get("rois")):
        return None
    result = {}
    for role, line in routed.items():
        raw = _one(r for r in ocr["lines"] if _same_line(line, r))
        if not raw or raw.get("is_axis_tick") or raw.get("overlaps_native"):
            return None
        result[role] = {k: raw[k] for k in ("id", "bbox", "text", "confidence")}
    return result


def proof(row, page, physical, digest, prepared_ref, *, pages, fresh=False):
    number = row["page_number"]
    if (not plausible(row, fresh=fresh) or not prepared_ref or prepared_ref.get("pdf_sha256") != digest
            or number != physical.number + 1 or pages.get(number) != page):
        return None
    cover, header = _cover(pages.get(1)), _line_context(page)
    if not cover or not header or cover[2] != header[3] or header[3] != str(row["asof"]):
        return None
    snapshot = load_scanned_basis_prepared_ref(prepared_ref)
    prepared = snapshot[1]
    if prepared.get("page_count") != len(physical.parent) or len(prepared["pages"]) != len(physical.parent):
        return None
    relative = _relative_claim(row)
    bound = lots.verify_claim(relative, physical, page, [snapshot])
    if not bound:
        return None
    # A dated observation in the surrounding market commentary needs a separate decision.
    lines, title, stamp, issue, _, symbol = header
    section = _one(l for l in lines if compact(l["text"]) == "标的行情解析及期权因子研究")
    claim_top = row["evidence"]["bboxes"][0][1]
    if (not section or not 0 < claim_top - section["bbox"][3] < .085
            or any(_DATE_IN_BODY.search(compact(l["text"])) for l in lines
                   if section["bbox"][1] <= l["bbox"][1] <= claim_top + .015)):
        return None
    owner = re.search(r"[A-Za-z]+", bound["printed_owner"])
    if not owner or owner[0].upper() != symbol.upper():
        return None
    frozen_cover, frozen_page = prepared["pages"][0], prepared["pages"][number - 1]
    cover_anchors = _anchors({"title": cover[0], "issue_date": cover[1]}, frozen_cover)
    page_anchors = _anchors({"title": title, "issue_date": stamp, "section": section}, frozen_page)
    if not cover_anchors or not page_anchors:
        return None
    render = _bound_render(physical.parent[0], frozen_cover, prepared["parse_config"]["dpi"])
    if not render:
        return None
    return {"rule_version": VERSION, "issue_date": issue, "lot_claim": bound,
            "cover_anchors": cover_anchors, "cover_render": render, "page_anchors": page_anchors,
            "fields": {"asof": None}, "prepared_ref": prepared_ref}


def overlaps(facts):
    def key(row):
        return (row.get("page_number"), tuple((row.get("evidence") or {}).get("block_ids") or ()),
                compact(row.get("subject")).upper(), compact(row.get("statement")).upper())
    counts = Counter(map(key, facts))
    return {r["item_id"]: True for r in facts if counts[key(r)] > 1}


def hold_overlap(row, peers):
    return {**row, "diagnostics": list(dict.fromkeys([*row["diagnostics"], OVERLAP])),
            "review_status": "needs_code_repair", "review_reason": None}
