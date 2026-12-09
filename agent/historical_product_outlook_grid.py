"""Reproduce the product, rating and horizon from their cells on an active source page."""

import pymupdf

from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_contract import VIEW_GUARD_V10
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .product_outlook_grid import VERSION as GRID_VERSION, project_candidate, read_grid

VERSION = "revision-projection-v1-product-outlook-grid"


def project_grid(path, parent_run, products, item_ids, *, screening=False):
    path = local_path(path)
    parent = read_json(path)
    ids = set(item_ids)
    if not ids or len(ids) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Outlook grid source item or run identity differs")
    selected = [r for r in parent["views"] if r["item_id"] in ids]
    if len(selected) != len(ids) or any(r["review_status"] != "needs_code_repair" for r in selected):
        raise ValueError("Outlook grid revision requires exact pending items")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Outlook grid PDF checksum differs")
    archived = _archived_route(path, parent)
    if not archived and screening:
        return None
    if not archived:
        raise ValueError("Outlook grid source route unavailable")
    route_path, route, route_sha = archived
    effective, edition = adapt_route(route, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    numbers = {r["page_number"] for r in selected}
    skips = {s["page_number"] for s in (*route.get("skipped_pages", ()), *parent.get("skipped_pages", ()))}
    active = (set(edition["active_pages"]) & pages.keys()) - skips
    if not screening and not numbers <= active:
        raise ValueError("Outlook grid item is outside the archived edition")
    products = sorted(set(products or ()))
    options = {"view_guard_version": VIEW_GUARD_V10, "report_products": products}
    proofs, changes = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        grids = {n: read_grid(source[n - 1]) for n in numbers & active}
        for row in selected:
            n, iid = row["page_number"], row["item_id"]
            recovery = (project_candidate(row, pages[n], grids[n], digest, options, physical=source[n - 1])
                        if n in grids else None)
            if recovery is None:
                if screening:
                    continue
                raise ValueError(f"Outlook grid cannot reproduce the complete source fields for {iid}")
            corrected, proof = recovery
            proofs[iid] = {**proof, "original_diagnostics": row["diagnostics"], "admission": False}
            changes[iid] = {**corrected, "review_status": "review_required",
                            "review_reason": "product_outlook_grid_awaiting_independent_review"}
    if not changes:
        return None
    meta = {"rule_version": VERSION, "view_rule_version": GRID_VERSION,
            "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_sha,
            "edition_scope": edition, "products": products, "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs}
    return complete_view_successor(parent, meta, changes)


def replay_grid(bundle):
    meta = bundle["revision_projection"]
    expected = project_grid(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["item_ids"])
    if bundle != expected:
        raise ValueError("Outlook grid revision differs from its immutable source")
    return expected


def prepare_pending(directory):
    """Screen current pending source rows and pin replayable children for the standard importer."""
    from collections import defaultdict

    import psycopg
    from psycopg.rows import dict_row

    from .paths import write_json
    from .product_outlook_grid import _LABEL_DIAGNOSTICS, _RATING, eligible

    if (directory / "manifest.json").exists():
        raise FileExistsError("Outlook grid screening already has a manifest")
    groups = defaultdict(list)
    with psycopg.connect("", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for row in conn.execute("""
            SELECT to_jsonb(v) AS claim, l.products, r.bundle_path
            FROM ima_reports.digest_v2_views v JOIN ima_reports.digest_v2_latest_runs l USING (run_id,pdf_sha256)
            JOIN ima_reports.digest_v2_runs r USING (run_id,pdf_sha256)
            WHERE v.review_status='needs_code_repair' AND v.quote=ANY(%s) AND v.diagnostics ?| %s
            ORDER BY v.run_id,v.item_id
        """, (list(_RATING), sorted(_LABEL_DIAGNOSTICS))):
            if eligible(row["claim"]):
                groups[row["claim"]["run_id"]].append(row)
    runs, dispositions = [], []
    for run, rows in groups.items():
        parent = local_path(rows[0]["bundle_path"])
        ids = [row["claim"]["item_id"] for row in rows]
        bundle = project_grid(parent, run, rows[0]["products"], ids, screening=True)
        accepted = []
        if bundle:
            rid = compute_run_id(bundle)
            accepted = bundle["revision_projection"]["item_ids"]
            dest = directory / "bundles" / rid / "bundle.json"
            if dest.exists() and read_json(dest) != bundle:
                raise ValueError("Existing outlook grid bundle differs from physical replay")
            if not dest.exists():
                write_json(dest, bundle)
            runs.append({"parent_run":run, "child_run":rid, "pdf_sha256":bundle["pdf_sha256"],
                         "item_ids":accepted, "bundle_path":relative(dest), "bundle_sha256":sha256(dest)})
        dispositions.append({"parent_run":run, "checked":ids, "supported":accepted})
    write_json(directory / "screening.json", dispositions)
    write_json(directory / "manifest.json", {"source":sha256(directory / "screening.json"), "runs":runs})
    print(f"Checked {sum(len(group) for group in groups.values())} candidate items, prepared {len(runs)} successors")


if __name__ == "__main__":
    import argparse

    from .historical_revision_publish import apply

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "dry-run", "publish"))
    parser.add_argument("directory")
    args = parser.parse_args()
    directory = local_path(args.directory, must_exist=False)
    if args.action == "prepare":
        prepare_pending(directory)
    else:
        if args.action == "publish" and not (directory / "dry-run.json").is_file():
            parser.error("publish requires a completed dry-run")
        apply(directory, args.action == "dry-run")
