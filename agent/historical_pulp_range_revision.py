"""Freeze and replay the native price list supporting each selected range."""
from .cached_view_evidence import load_cached_view_pages
from .historical_continuous_issue import restore_continuous_issue
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .printed_pulp_quotes import VERSION as FIELD_RULE, reconcile

VERSION = "revision-projection-v1-printed-pulp-range"
_PROJECTIONS = {"revision_projection", "history_claim_projection", "page_field_projection",
                "report_edition_projection", "view_recovery_projection", "non_price_projection"}


def project_ranges(path, parent_run, products, fact_ids, *, pinned_sources=None, issue_hint=None):
    path = local_path(path)
    parent = read_json(path)
    selected = set(fact_ids)
    if not selected or len(selected) != len(fact_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Printed range revision requires unique facts on its pinned parent")
    digest = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    archived = _archived_route(path, parent)
    if not archived or sha256(pdf) != digest:
        raise ValueError("Printed range source is missing or its checksum differs")
    route_path, route, route_sha = archived
    effective, edition = adapt_route(route, pdf, parent)
    _, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    pages = load_cached_view_pages(route_path, digest, page_numbers=set(edition["active_pages"]),
                                   pinned_sources=pinned_sources)
    rows = [row for row in parent["facts"] if row["item_id"] in selected]
    products = sorted(set(products or ()))
    revised = reconcile(rows, pages, pdf, digest, products, issue_hint=issue_hint)
    changed = {row["item_id"]: row for before, row in zip(rows, revised, strict=True)
               if row is not before and row["review_status"] == "review_required"}
    if changed.keys() != selected or len(rows) != len(selected):
        raise ValueError("Printed range or its source context cannot be reproduced")
    meta = {"rule_version": VERSION, "range_rule_version": FIELD_RULE, "pdf_sha256": digest,
            "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
            "cached_sources": {str(n):page["cached_source"] for n,page in pages.items()},
            "products": products, "fact_ids": sorted(selected), "item_ids":[]}
    pending = [v for v in parent.get("repair_needed", ()) if v["item_id"] not in selected]
    return {**{k:v for k,v in parent.items() if k not in _PROJECTIONS},
            "version": f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
            "revision_projection": meta, "facts":[changed.get(row["item_id"], row) for row in parent["facts"]],
            "repair_needed":pending, "counts":{**parent["counts"], "repair_needed":len(pending)},
            "usage":{**{k:0 for k,v in parent.get("usage", {}).items() if type(v) is int},
                     "source_extraction_usage":parent.get("usage",{})}}


def replay_ranges(bundle):
    meta = bundle["revision_projection"]
    child = project_ranges(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["fact_ids"],
                           pinned_sources=meta["cached_sources"])
    if child != bundle:
        raise ValueError("Printed range differs from frozen replay")
    return child
