"""Freeze and replay original-PDF spread claim corrections without model calls."""

from copy import deepcopy
from datetime import date
import re

import pymupdf

from .basis_forecast_fields import _header_dates
from .historical_continuous_issue import restore_continuous_issue
from .historical_issue_date_facts import _cover_report_date, native_lines
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .spread_evidence_projection import eligible, project_candidate
from .spread_evidence_recovery import VERSION as RULE_VERSION

VERSION = "revision-projection-v1-spread-evidence"
_STANDALONE_DATE = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_TITLE = re.compile(r"周报|月报|日报|交易指引|研究报告")


def _masthead_issue(cover):
    lines = native_lines(cover)
    candidates = []
    for line in lines:
        match = _STANDALONE_DATE.fullmatch(line["text"].strip())
        x0, y, x1, _ = line["box"]
        if not match or y > .18:
            continue
        titles = [item for item in lines if _TITLE.search(item["text"])
                  and abs((x0 + x1) - (item["box"][0] + item["box"][2])) <= .06
                  and 0 < y - item["box"][1] < .06 and abs(y - item["box"][3]) <= .03]
        if len(titles) != 1:
            continue
        try:
            issue = date(*(int(part) for part in match.groups()))
        except ValueError:
            continue
        candidates.append((issue, {"date": line, "title": titles[0]}))
    return candidates


def _edition_date(cover, physical, expected):
    issue = _cover_report_date(cover)
    cover_pairs = _masthead_issue(cover)
    cover_dates = {stamp for stamp, _ in cover_pairs} | ({issue} if issue else set())
    if len(cover_dates) > 1:
        return None
    issue = next(iter(cover_dates), None)
    hints = _header_dates(physical) or ()
    page_date = hints[0][0] if hints else None
    if expected and issue and issue.isoformat() != expected:
        return None
    if page_date and page_date != issue:
        return None
    return {"cover_issue_date": issue.isoformat() if issue else None,
            "cover_masthead": [pair for _, pair in cover_pairs],
            "physical_page_issue_date": page_date.isoformat() if page_date else None,
            "page_header_lines": [line for _, line in hints]}


def project_spread_revisions(path, parent_run, products, item_ids, *, report_date=None):
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Spread revision requires unique items on the pinned parent")
    by_id = {row["item_id"]: row for row in parent["views"]}
    if len(by_id) != len(parent["views"]) or not set(item_ids) <= by_id.keys():
        raise ValueError("Spread revision requires the archived item IDs")
    selected = [by_id[item_id] for item_id in sorted(item_ids)]
    if not all(row.get("review_status") == "needs_code_repair" and eligible(row) for row in selected):
        raise ValueError("Spread revision requires a pending spread evidence diagnostic")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Spread revision original PDF hash differs")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("Spread revision original route is missing")
    route_path, route, route_sha = archived
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    active = set(edition["active_pages"]) & pages.keys()
    products = sorted(set(products or ()))
    options = {"report_products": products, "view_guard_version": parent.get("view_guard_version"),
               "view_repair_version": parent.get("view_repair_version")}
    proofs, changes = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Spread revision original page count differs")
        for row in selected:
            item_id, number = row["item_id"], row["page_number"]
            if number not in active:
                raise ValueError(f"Spread revision source is outside the proved report edition: {item_id}")
            proof = _edition_date(source[0], source[number - 1], report_date or parent.get("report_date"))
            if proof is None:
                raise ValueError(f"Spread revision PDF issue date conflicts: {item_id}")
            pending = () if proof["cover_issue_date"] else ("issue_date",)
            result = project_candidate(row, pages[number], source[number - 1], digest, options,
                                       additional_unproved=pending)
            if result is None:
                raise ValueError(f"Spread revision lacks complete physical or claim support: {item_id}")
            candidate, trace = result
            changes[item_id] = candidate
            proofs[item_id] = {"source_proof": trace, "page_edition_proof": proof,
                               "original_review": {key: deepcopy(value) for key, value in row.items() if key.startswith("review_")},
                               "original_diagnostics": row["diagnostics"], "admission": False}
    meta = {"rule_version": VERSION, "spread_field_rule_version": RULE_VERSION,
            "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_sha,
            "edition_scope": edition, "report_date": report_date, "products": products,
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs, "pending_only": True}
    successor = complete_view_successor(parent, meta, changes)
    waiting = {key: value for key, value in changes.items() if value["review_status"] == "needs_code_repair"}
    old_repair = parent.get("repair_needed") or []
    successor["repair_needed"] = [waiting.get(row["item_id"], row) for row in old_repair
                                  if row["item_id"] not in changes or row["item_id"] in waiting]
    present = {row["item_id"] for row in successor["repair_needed"]}
    successor["repair_needed"].extend(waiting[key] for key in sorted(waiting.keys() - present))
    successor["counts"]["repair_needed"] = len(successor["repair_needed"])
    return successor


def replay_spread_revisions(bundle):
    meta = bundle["revision_projection"]
    expected = project_spread_revisions(
        meta["parent_bundle"], meta["parent_run"], meta["products"], meta["item_ids"], report_date=meta["report_date"],
    )
    if expected != bundle:
        raise ValueError("Spread revision does not reproduce the archived child")
    return expected
