"""Extract and audit ITG strategy grids using only immutable, archived sources."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pymupdf

from .historical_view_fields import _text
from .history_claim_projection import _archived_route, build_pages_from_route
from .itg_daily_strategy_grid import open_page
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json

_VERSION = "itg-daily-strategy-source-audit-v1"


def _bound_view_cells(layout, views):
    cells = {
        line["ocr_id"]: (line["bbox"], row["target_product"], role, row[role]["text"])
        for row in layout["rows"] if row["status"] == "complete"
        for role in ("product", "rating", "logic")
        for line in row[role]["lines"]
    }
    reads = []
    for view in views:
        evidence = view.get("evidence") or {}
        if evidence.get("source_kind") != "ocr_line":
            continue
        ids, boxes = evidence.get("block_ids"), evidence.get("bboxes")
        if not ids or len(ids) != 1 or len(boxes or ()) != 1:
            continue
        cell = cells.get(ids[0])
        if not cell or boxes[0] != cell[0] or _text(view["quote"]) not in cell[3]:
            continue
        match = cell[1] == view.get("target_product")
        reads.append({"item_id": view["item_id"], "review_status": view["review_status"],
                      "cell": cell[2], "target_agrees": match,
                      "archived_target": view.get("target_product"), "printed_row_product": cell[1],
                      "evidence_line_id": ids[0]})
    return reads


def _scan(task):
    record, base = task
    identity = {key: record[key] for key in ("catalog_date", "pdf_sha256", "run_id", "bundle_path")}
    result = {"identity": identity, "status": "catalog_source_unavailable"}
    if not record["bundle_path"]:
        return result
    bundle = local_path(record["bundle_path"])
    parent = read_json(bundle)
    pdf = local_path(parent["pdf_path"])
    if compute_run_id(parent) != record["run_id"] or sha256(pdf) != record["pdf_sha256"]:
        raise ValueError("Archived run or original PDF identity changed")
    archived = _archived_route(bundle, parent)
    if not archived:
        return {**result, "status": "archived_route_unavailable"}
    route_path, route, route_sha = archived
    paths = list((ROOT / "artifacts" / record["pdf_sha256"] / "parse").glob("*/prepared.json"))
    routed, _ = build_pages_from_route(route)
    if len(paths) != 1 or 1 not in routed:
        return {**result, "status": "unique_archived_ocr_unproved"}
    prepared = read_json(paths[0])
    if len(prepared["pages"]) != 1:
        return {**result, "status": "unique_archived_page_unproved"}
    with pymupdf.open(pdf) as original:
        status, layout = open_page(routed[1], prepared["pages"][0], original[0], record["catalog_date"],
                                   prepared["parse_config"]["dpi"])
    result.update(status=status, pdf=relative(pdf), bundle_sha256=sha256(bundle),
                  route=relative(route_path), route_sha256=route_sha,
                  prepared=relative(paths[0]), prepared_sha256=sha256(paths[0]))
    if not layout:
        return result
    reads = _bound_view_cells(layout, parent["views"])
    output = base / "verified-layouts-v2" / record["pdf_sha256"] / "grid.json"
    write_json(output, {**result, "layout": layout, "existing_view_cells": reads})
    return {**result, "layout_path": relative(output), "layout_sha256": sha256(output),
            "row_statuses": dict(Counter(row["status"] for row in layout["rows"])),
            "ocr_view_cells": dict(Counter(f"{x['cell']}:{x['target_agrees']}:{x['review_status']}" for x in reads))}


def audit(catalog, base, workers):
    catalog_hash = sha256(catalog)
    records = read_json(catalog)["records"]
    if sha256(catalog) != catalog_hash:
        raise ValueError("ITG catalog changed while opening")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        entries = list(pool.map(_scan, ((record, base) for record in records), chunksize=1))
    report_statuses, row_statuses, view_cells = Counter(), Counter(), Counter()
    for entry in entries:
        report_statuses[entry["status"]] += 1
        row_statuses.update(entry.get("row_statuses", {}))
        view_cells.update(entry.get("ocr_view_cells", {}))
    output = base / "source-layout-audit-v2.json"
    write_json(output, {"version": _VERSION, "catalog": relative(catalog), "catalog_sha256": catalog_hash,
                       "reports": dict(report_statuses), "rows": dict(row_statuses),
                       "existing_view_cells": dict(view_cells), "entries": entries,
                       "model_calls": 0, "ocr_calls": 0})
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if not 1 <= args.workers <= 8:
        parser.error("--workers must be between 1 and 8")
    catalog = local_path(args.catalog)
    output = audit(catalog, catalog.parent, args.workers)
    print(relative(output), sha256(output))


if __name__ == "__main__":
    main()
