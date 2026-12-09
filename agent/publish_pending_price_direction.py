"""Archive and publish a source-bound, pending-only historical field projection.

This route preserves the original run and every other view field. It never
turns a pending view into an admitted view.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path

import pymupdf

from .digest_sha_lock import try_sha_lock
from .luna_digest_v2_contract import (
    NON_PRICE_DIRECTION_REPAIR_V2, VIEW_GUARD_V10, project_page_extraction,
)
from .luna_digest_v2_router import compact_text
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json
from .repair_non_price_directions import VIEW_FIELDS

DIAGNOSTIC = "non_price_direction_cleared_pending_semantic_review"
OUTPUT = ROOT / "data/agent_improvements/non_price_backlog/history"


def project_parent(parent_path: Path, parent_run: str, item_ids: set[str],
                   products: list[str], prepared_path: Path) -> dict:
    parent_path = local_path(parent_path)
    prepared_path = local_path(prepared_path)
    parent = read_json(parent_path)
    if (compute_run_id(parent) != parent_run or parent.get("view_recovery_projection")
            or parent.get("report_edition_projection") or parent.get("non_price_projection")
            or parent.get("admission_mode") != "partial_item_level_text_views_only_no_review"
            or parent.get("facts")):
        raise ValueError("Expected an original, views-only parent run")
    pdf = local_path(parent["pdf_path"])
    sha = parent["pdf_sha256"]
    if sha256(pdf) != sha:
        raise ValueError("Original PDF checksum differs")
    prepared = read_json(prepared_path)
    if prepared.get("sha256") != sha or prepared.get("page_count") != parent["page_count"]:
        raise ValueError("Prepared page identity differs")
    pages = {page["page_number"]: page for page in prepared["pages"]}
    old_by_id = {view["item_id"]: view for view in parent["views"]}
    if not item_ids or item_ids - old_by_id.keys():
        raise ValueError("Selected original item is absent")
    projected = {}
    with pymupdf.open(pdf) as document:
        for item_id in sorted(item_ids):
            old = old_by_id[item_id]
            if (old["review_status"] != "needs_code_repair"
                    or old["diagnostics"] != ["non_price_topic_cannot_assert_price_direction"]):
                raise ValueError("Original item is not the expected pending diagnostic")
            number = old["page_number"]
            page = pages.get(number)
            if page is None or compact_text(document[number - 1].get_text()).count(compact_text(old["quote"])) != 1:
                raise ValueError("Original PDF page does not uniquely contain the quote")
            inputs = {field: old.get(field) for field in VIEW_FIELDS}
            checked, = project_page_extraction(
                {"views": [inputs]}, page, sha, report_products=products,
                view_repair_version=NON_PRICE_DIRECTION_REPAIR_V2,
                view_guard_version=VIEW_GUARD_V10,
            )["views"]
            proof = checked.get("evidence") or {}
            old_proof = old.get("evidence") or {}
            if (checked["item_id"] != item_id or checked["review_status"] != "needs_code_repair"
                    or checked["diagnostics"] != [DIAGNOSTIC]
                    or checked["price_direction"] is not None
                    or checked["price_implication"] != old["price_implication"]
                    or any(checked.get(field) != value for field, value in inputs.items()
                           if field != "price_direction")
                    or any(proof.get(field) != old_proof.get(field) for field in
                           ("page_number", "source_kind", "block_ids", "bboxes", "matched_text"))
                    or len(checked.get("code_repairs") or []) != 1
                    or checked["code_repairs"][0].get("rule_version") != NON_PRICE_DIRECTION_REPAIR_V2):
                raise ValueError("Current projection changes an unsupported field or source binding")
            successor = deepcopy(old)
            successor["price_direction"] = None
            successor["diagnostics"] = [DIAGNOSTIC]
            successor["code_repairs"] = checked["code_repairs"]
            successor["evidence"] = {**old_proof, "code_repairs": checked["code_repairs"]}
            projected[item_id] = successor
    route = local_path(parent_path.with_name("route.json"))
    meta = {"parent_run": parent_run, "parent_bundle": relative(parent_path),
            "parent_sha256": sha256(parent_path), "route_sha256": sha256(route),
            "prepared_path": relative(prepared_path), "prepared_sha256": sha256(prepared_path),
            "products": products, "item_ids": sorted(projected),
            "pending_field_only": True, "rule_version": NON_PRICE_DIRECTION_REPAIR_V2}
    views = [projected.get(view["item_id"], view) for view in parent["views"]]
    pending = [projected.get(view["item_id"], view) for view in parent.get("repair_needed", [])]
    usage = {key: 0 for key, value in parent["usage"].items() if type(value) is int}
    usage["source_extraction_usage"] = parent["usage"].get("source_extraction_usage", parent["usage"])
    return {**parent,
            "version": f"{parent['version']}+pending-price-field-v2.{meta['parent_sha256'][:16]}",
            "view_guard_version": VIEW_GUARD_V10,
            "view_repair_version": NON_PRICE_DIRECTION_REPAIR_V2,
            "view_recovery_projection": meta,
            "views": views, "repair_needed": pending, "usage": usage,
            "counts": {**parent["counts"], "repair_needed": len(pending),
                       "views_code_validated": sum(v["review_status"] == "code_validated" for v in views)}}


def replay_projection(bundle: dict) -> dict:
    meta = bundle["view_recovery_projection"]
    parent_path = local_path(meta["parent_bundle"])
    prepared_path = local_path(meta["prepared_path"])
    route_path = local_path(parent_path.with_name("route.json"))
    if (meta.get("rule_version") != NON_PRICE_DIRECTION_REPAIR_V2
            or sha256(parent_path) != meta["parent_sha256"]
            or sha256(prepared_path) != meta["prepared_sha256"]
            or sha256(route_path) != meta["route_sha256"]):
        raise ValueError("Pending field projection dependencies differ")
    rebuilt = project_parent(parent_path, meta["parent_run"], set(meta["item_ids"]),
                             meta["products"], prepared_path)
    if rebuilt != bundle:
        raise ValueError("Pending field projection does not reproduce its archive")
    return rebuilt


def preview(sha: str, item_id: str) -> Path:
    store = DigestV2Store()
    with store.session() as conn:
        row = conn.execute("""
            SELECT r.run_id,r.products,b.bundle_path
              FROM ima_reports.digest_v2_latest_runs r
              JOIN ima_reports.digest_v2_runs b USING(run_id)
             WHERE r.pdf_sha256=%s
        """, (sha,)).fetchone()
    if row is None:
        raise ValueError("No latest source run")
    prepared = sorted((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json"))
    if len(prepared) != 1:
        raise ValueError("Expected one cached original page source")
    successor = project_parent(local_path(row["bundle_path"]), row["run_id"], {item_id},
                               list(row["products"] or []), prepared[0])
    destination = OUTPUT / compute_run_id(successor) / "bundle.json"
    if destination.exists():
        if read_json(destination) != successor:
            raise ValueError("Archived projection differs")
    else:
        write_json(destination, successor)
    replay_projection(successor)
    return destination


def apply(path: Path) -> dict:
    path = local_path(path)
    bundle = read_json(path)
    replay_projection(bundle)
    with try_sha_lock(bundle["pdf_sha256"]) as locked:
        if not locked:
            return {"status": "busy"}
        store = DigestV2Store()
        dry = store.import_bundle(path, dry_run=True)
        if dry.get("projection_status"):
            return dry
        return store.import_bundle(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", nargs=2, metavar=("PDF_SHA256", "ITEM_ID"))
    mode.add_argument("--apply", type=Path)
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    if args.preview:
        path = preview(*args.preview)
        print(json.dumps({"bundle": relative(path), "sha256": sha256(path),
                          "run_id": compute_run_id(read_json(path))}, ensure_ascii=False))
    else:
        print(json.dumps(apply(args.apply), ensure_ascii=False, default=str))
