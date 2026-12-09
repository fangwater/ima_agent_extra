"""Replay region-bound rating definition exclusions using the original extraction inputs."""

from .cached_view_evidence import _read_prepared
from .historical_issue_date_facts import fact_exclusion_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_v2_router import build_table_payload
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256
from .rating_legend_facts import VERSION, VERSION_KEY, exclude_legends

PROJECTION_VERSION = "revision-projection-v1-rating-legends"


def screen(path, parent, ids):
    targets = [r for r in parent["facts"] if r["item_id"] in ids and r["review_status"] == "needs_code_repair"]
    archive = _archived_route(path, parent)
    if not archive:
        return [], {}
    route_path, route, checksum = archive
    pdf = local_path(parent["pdf_path"])
    _, edition = adapt_route(route, pdf, parent)
    pages, _ = build_pages_from_route(route)
    skipped = {r["page_number"] for r in (*route.get("skipped_pages", []), *parent.get("skipped_pages", []))}
    numbers = {r["page_number"] for r in targets} & set(edition["active_pages"]) - skipped
    pages = {n: pages[n] for n in numbers if n in pages}
    digest = parent["pdf_sha256"]
    sources = {}
    for task in route["page_tasks"]:
        n = task["page_number"]
        if n not in pages or not pages[n].get("tables") or not task.get("image_path"):
            continue
        image = local_path(task["image_path"], must_exist=False)
        prepared = image.parent.parent / "prepared.json"
        if (not prepared.is_file() or image.parent.name != "pages"
                or prepared.parent.parent != ROOT / "artifacts" / digest / "parse"):
            continue
        cached = _read_prepared(prepared, digest, parent["page_count"])
        if not cached:
            continue
        saved_pages, source = cached
        saved = saved_pages[n]
        tables = []
        # Restored cell geometry must come from the table actually sent for mapping.
        for routed in route.get("table_tasks", []):
            if routed["page_number"] != n:
                continue
            for table in saved.get("tables", ()):
                if (table["id"] == routed["table_id"]
                        and build_table_payload(saved, table)["rows"] == routed["payload"].get("rows")):
                    tables.append(table)
        pages[n]["tables"] = tables
        if tables:
            sources[str(n)] = source
    _, exclusions = exclude_legends(targets, pages, pdf, digest, initial=False)
    return exclusions, {"route_path": relative(route_path), "route_sha256": checksum,
                        "edition_scope": edition, "geometry_sources": sources}


def project(path, parent_run, products, ids):
    path = local_path(path)
    parent = read_json(path)
    if compute_run_id(parent) != parent_run or not ids or len(set(ids)) != len(ids):
        raise ValueError("Rating legend parent or selected item IDs differ")
    exclusions, sources = screen(path, parent, set(ids))
    if {entry["item"]["item_id"] for entry in exclusions} != set(ids):
        raise ValueError("Rating legend exclusions differ from their original evidence")
    meta = {**sources, "rule_version": PROJECTION_VERSION, VERSION_KEY: VERSION, "parent_run": parent_run,
            "parent_bundle": relative(path), "parent_sha256": sha256(path), "pdf_sha256": parent["pdf_sha256"],
            "proofs_sha256": _fingerprint(sorted(exclusions, key=lambda e: e["item"]["item_id"])),
            "products": sorted(set(products or ())), "excluded_ids": sorted(ids), "fact_ids": [], "item_ids": []}
    return fact_exclusion_successor(parent, meta, exclusions)


def replay(bundle):
    meta = bundle["revision_projection"]
    result = project(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["excluded_ids"])
    if result != bundle:
        raise ValueError("Rating legend successor differs from its immutable replay")
    return result
