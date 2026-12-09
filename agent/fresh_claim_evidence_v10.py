"""First-projection evidence checks for the tenth claim-review policy."""

from collections import defaultdict
from math import isfinite
import re

from .historical_exact_claim_duplicates import decision as duplicate_decision
from .historical_layout_comparison import decision as layout_comparison, _route_cell_text
from .historical_fact_fields import _matches_scalar
from .historical_printed_comparison import _BREAK, _MOVE, _signed
from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction
from .fact_claim_recovery import _text
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "fresh-claim-evidence-v10"
_FREQUENCY = "comparison_frequency_not_explicit"
_COORDINATES = "table_row_coordinates_unproven"
_TARGET_COMPARISONS = {"dod", "wow", "mom"}
_FIELDS = tuple(page_extraction_schema()["properties"]["facts"]["items"]["properties"])


def _scoped_explicit_frequency(row, quote, cell, amount):
    # Compare the attached relation only. A weekly observation/report or a
    # neighboring measure's explicit weekly comparison does not set this basis.
    label, previous = {
        "dod": (r"日度?|工作日|交易日", r"昨日|前一日|上一交易日|前一交易日|上一工作日|前一工作日"),
        "wow": (r"周度?", r"上周|前一周"),
        "mom": (r"月度?", r"上月|前一月"),
    }[row["comparison_kind"]]
    qualified = rf"(?<![本上当前每同\d])(?:{label})$"
    lead = _BREAK.split(quote[:amount.start()])[-1]
    if re.search(qualified, lead):
        return True
    local = _text(cell.get("text"))
    offset = local.find(quote)
    if offset < 0 or local.find(quote, offset + 1) >= 0:
        return False
    start = offset + amount.start()
    lead = _BREAK.split(local[:start])[-1]
    return bool(re.search(qualified, lead)
                or re.search(rf"(?:与|同)(?:{previous})相比[，,、]$", lead))


def _candidate_diagnostics(row, page):
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") != "table_row":
        return set()
    diagnostics = set()
    boxes = evidence.get("bboxes") or []
    if evidence.get("page_number") != row.get("page_number") or not boxes or any(
        not isinstance(box, (list, tuple)) or len(box) != 4
        or not all(type(v) in (int, float) and isfinite(v) and 0 <= v <= 1 for v in box)
        or not (box[0] < box[2] and box[1] < box[3]) for box in boxes
    ):
        diagnostics.add(_COORDINATES)
    if row.get("comparison_kind") not in _TARGET_COMPARISONS:
        return diagnostics
    quote = _text(row.get("quote")).rstrip("。！？")
    amounts = [m for m in _MOVE.finditer(quote) if _signed(m) is not None
               and _matches_scalar(row, m["amount"], m["unit"], sign=-1 if _signed(m) < 0 else 1)]
    if not amounts:
        return diagnostics
    ids = evidence.get("block_ids") or []
    match = _route_cell_text(page, ids[0], quote) if len(ids) == 1 else None
    if len(amounts) != 1 or not _scoped_explicit_frequency(row, quote, match[1] if match else {}, amounts[0]):
        diagnostics.add(_FREQUENCY)
    return diagnostics


def _layout_page(page, source_cell=None):
    """Adapt prepared `column` to the archived `col` without mutating either page."""
    tables = []
    for table in page.get("tables", ()):
        if source_cell and table.get("id") != source_cell["table_id"]:
            tables.append(table)
            continue
        rows = []
        for index, row in enumerate(table.get("rows", ())):
            cells = [{**cell, "col": cell.get("col", cell.get("column", col))}
                     for col, cell in enumerate(row)]
            if source_cell and index == source_cell["row"]:
                # Keep row text and header cells. Only the physically proved
                # comment cell contributes geometry to this claim.
                cells = [{**cell, "bbox": (
                    source_cell["bbox"] if cell["col"] == source_cell["column"] else None
                )} for cell in cells]
            rows.append(cells)
        tables.append({**table, "rows": rows})
    return {**page, "tables": tables}


def reconcile_initial_table_fact(row, page, pages, source_page, pdf_sha256, projection_options):
    """Validate a fresh table binding before any review or code admission.

    Pass the trusted original PyMuPDF page when a source-bound generic comparison
    can be reprojected. Without it the diagnostic survives into normal review.
    """
    if row.get("review_status") not in {"ready_for_review", "needs_code_repair"}:
        return row
    detected = _candidate_diagnostics(row, page)
    if not detected:
        return row
    reasons = list(dict.fromkeys([*row.get("diagnostics", []), *sorted(detected)]))
    pending = {**row, "diagnostics": reasons, "review_status": "needs_code_repair"}
    if source_page is None or set(reasons) != {_FREQUENCY}:
        return pending
    proof = layout_comparison(pending, _layout_page(page), pages, source_page)
    if not proof:
        return pending
    checked_page = _layout_page(page, proof["source_cell"])
    fields = {**{k: row.get(k) for k in _FIELDS}, **proof["fields"]}
    anchored = bind_quote_to_page(fields["quote"], checked_page)
    if (not anchored or anchored.get("source_kind") != "table_row"
            or anchored.get("bboxes") != [proof["source_cell"]["bbox"]]):
        return pending
    checked, = project_page_extraction(
        {"facts": [fields]}, checked_page, pdf_sha256, **projection_options,
    )["facts"]
    rebound = checked.get("evidence") or {}
    if (checked["diagnostics"] or not rebound.get("bboxes")
            or any(checked.get(k) != v for k, v in fields.items())
            or any(rebound.get(k) != anchored.get(k)
                   for k in ("source_kind", "page_number", "block_ids", "bboxes", "matched_text"))):
        return pending
    source_proof = {k: v for k, v in proof.items() if k != "validation_page"}
    source_proof["evidence"] = anchored
    trace = {"code": "fresh_source_bound_table_comparison", "rule_version": VERSION,
             "from": {k: row.get(k) for k in proof["fields"]}, "to": proof["fields"], "source_proof": source_proof}
    history = [*(row.get("code_repairs") or ()), trace]
    return {**checked, "item_id": row["item_id"], "code_repairs": history,
            "evidence": {**rebound, "code_repairs": history}}


def reconcile_initial_facts(facts, pages, pdf, digest, options):
    """Open the authenticated source only for rows that require its table geometry."""
    from contextlib import ExitStack
    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    checked = []
    with ExitStack() as opened:
        doc = None
        for row in facts:
            page = pages.get(row["page_number"])
            if (not page or row.get("review_status") not in {"ready_for_review", "needs_code_repair"}
                    or (row.get("evidence") or {}).get("source_kind") != "table_row"):
                checked.append(row)
                continue
            reasons = _candidate_diagnostics(row, page)
            if not reasons:
                checked.append(row)
                continue
            source = None
            if reasons | set(row.get("diagnostics") or []) == {_FREQUENCY} and pdf:
                if doc is None:
                    import pymupdf
                    path = local_path(pdf)
                    if sha256(path) != digest:
                        raise ValueError("First-projection source PDF checksum differs")
                    opened.enter_context(PYMUPDF_LOCK)
                    doc = opened.enter_context(pymupdf.open(path))
                source = doc[row["page_number"] - 1]
            checked.append(reconcile_initial_table_fact(row, page, pages, source, digest, options))
    return checked


def merge_fresh_view_copies(views, active_pages):
    """Return retained rows and proved duplicates among the same fresh run's views."""
    groups = defaultdict(list)
    for view in views:
        evidence = view.get("evidence") or {}
        if (view.get("review_status") in {"ready_for_review", "code_validated"}
                and not view.get("diagnostics") and evidence.get("bboxes")
                and view.get("item_id") and view.get("subject") in {"关注上破", "关注下破"}):
            groups[view.get("page_number"), view.get("statement"), view.get("target_product")].append(view)
    removed = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        for view in group:
            peers = [{**other, "review_status": "code_validated"} for other in group if other["item_id"] != view["item_id"]]
            target = duplicate_decision(
                {**view, "review_status": "needs_code_repair", "diagnostics": ["quote_not_found_on_page"]},
                peers, "views", active_pages,
            )
            if (target and set(target["canonical_evidence"]["block_ids"]) < set(target["pending_evidence"]["block_ids"])):
                removed[view["item_id"]] = {"item": view, "reason": "same_page_duplicate_view", "rule_version": VERSION,
                                            "canonical_item_id": target["canonical_item_id"], "proof": target,
                                            "evidence": target["pending_evidence"]}
    removed = {item: proof for item, proof in removed.items() if proof["canonical_item_id"] not in removed}
    return [view for view in views if view["item_id"] not in removed], list(removed.values())
