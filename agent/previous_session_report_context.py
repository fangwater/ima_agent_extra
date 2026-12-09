"""Bind a frozen options morning report's issue date to its original cover and market page."""

from dataclasses import dataclass
from pathlib import Path

from . import printed_previous_session_lots as archived_session
from .aluminum_inventory_series_scope import compact
from .scanned_basis_prepared import load_scanned_basis_prepared_ref


@dataclass(frozen=True)
class IssueContext:
    symbol: str
    issue_date: str
    cover_anchors: dict
    cover_render: dict
    page_anchors: dict
    snapshot: tuple[Path, dict]


def verify_issue_context(row, page, physical, digest, prepared_ref, *, pages):
    """Prove that the recorded date belongs to the issue, leaving market values to the caller."""
    number = row["page_number"]
    if (
        not prepared_ref or prepared_ref.get("pdf_sha256") != digest
        or number != physical.number + 1 or pages.get(number) != page
        or not (row.get("evidence") or {}).get("bboxes")
    ):
        return None
    cover = archived_session._cover(pages.get(1))
    header = archived_session._line_context(page)
    if not cover or not header or cover[2] != header[3] or header[3] != str(row.get("asof")):
        return None
    snapshot = load_scanned_basis_prepared_ref(prepared_ref)
    _, prepared = snapshot
    if prepared.get("page_count") != len(physical.parent) or len(prepared["pages"]) != len(physical.parent):
        return None
    lines, title, stamp, issue, _, symbol = header
    section = archived_session._one(
        line for line in lines if compact(line["text"]) == "标的行情解析及期权因子研究"
    )
    claim_top = row["evidence"]["bboxes"][0][1]
    if (
        not section or not 0 < claim_top - section["bbox"][3] < .085
        or any(archived_session._DATE_IN_BODY.search(compact(line["text"])) for line in lines
               if section["bbox"][1] <= line["bbox"][1] <= claim_top + .015)
    ):
        return None
    cover_anchors = archived_session._anchors({"title": cover[0], "issue_date": cover[1]}, prepared["pages"][0])
    page_anchors = archived_session._anchors({"title": title, "issue_date": stamp, "section": section}, prepared["pages"][number-1])
    if not cover_anchors or not page_anchors:
        return None
    cover_render = archived_session._bound_render(physical.parent[0], prepared["pages"][0], prepared["parse_config"]["dpi"])
    if not cover_render:
        return None
    return IssueContext(symbol, issue, cover_anchors, cover_render, page_anchors, snapshot)
