"""Preview and publish source-checked, zero-call projections of historical driver views."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import pymupdf

from .digest_sha_lock import try_sha_lock
from .luna_digest_v2_contract import (
    VERSION as CONTRACT_VERSION, NON_PRICE_DIRECTION_REPAIR_VERSION as RULE,
    non_price_direction_repair, page_extraction_schema, project_page_extraction,
)
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import compact_text
from .luna_digest_v2_store import DigestV2Store, _parse_date, _parse_decimal, compute_run_id
from .luna_digest_v2_fact_norm import NORM_FIELDS, resolve_fact_asof
from .paths import ROOT, local_path, read_json, relative, sanitize_pg_value, sha256, write_json

DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
OUTPUT = ROOT / "data/agent_improvements" / RULE
VIEW_FIELDS = tuple(page_extraction_schema()["properties"]["views"]["items"]["properties"])
PARENT_FACT_FIELDS = (
    "page_number", "kind", "subject", "metric", "metric_category", "raw_value_text", "value",
    "unit", "measure_type", "comparison_kind", "comparison_basis_text", "period_text", "asof",
    "source_name", "source_role", "statement", "quote", "evidence", "diagnostics",
    "review_status", "review_reason", *NORM_FIELDS,
)


def _check_parent_fact_rows(rows, archived):
    originals = {fact["item_id"]: fact for fact in archived}
    if len(originals) != len(archived) or {row["item_id"] for row in rows} != set(originals):
        raise ValueError("Stored parent fact item set differs from its bundle")
    for row in rows:
        old = originals[row["item_id"]]
        for key in PARENT_FACT_FIELDS:
            actual, expected = row[key], old.get(key)
            if isinstance(actual, date):
                actual = actual.isoformat()
            if key == "asof":
                parsed = _parse_date(expected)
                if parsed is None and any(field not in old for field in NORM_FIELDS):
                    parsed = _parse_date(resolve_fact_asof(old.get("period_text"), old.get("quote"),
                                                          raw_value_text=old.get("raw_value_text")))
                expected = parsed.isoformat() if parsed else None
            elif key in {"value", "value_std"}:
                expected = _parse_decimal(expected)
            if key == "evidence" and expected is None:
                expected = {}
            if key == "diagnostics" and expected is None:
                expected = []
            if actual != expected:
                raise ValueError(f"Stored parent fact {row['item_id']} differs on {key}")


def project_parent(path, parent_run, item_ids, products, stats):
    parent = read_json(path)
    if compute_run_id(parent) != parent_run or not parent["admission_mode"].endswith("_no_review"):
        raise ValueError("Parent run or admission mode differs")
    if parent.get("non_price_projection"):
        raise ValueError("Expected an original extraction bundle")
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != parent["pdf_sha256"]:
        raise ValueError("Parent PDF checksum differs")
    route_path = local_path(path.with_name("route.json"))
    pages, _ = build_pages_from_route(read_json(route_path))
    views = []
    fixed = []
    with pymupdf.open(pdf) as doc:
        for old in parent["views"]:
            if old["item_id"] not in item_ids:
                views.append(old)
                continue
            if (old["review_status"] != "needs_code_repair" or old["diagnostics"] != [DIAGNOSTIC]
                    or not non_price_direction_repair(old, old.get("evidence"))):
                raise ValueError("Parent view no longer agrees with the selected evidence")
            number = old["page_number"]
            if compact_text(old["quote"]) not in compact_text(doc[number - 1].get_text()):
                stats["requires_source_page_review"] += 1
                views.append(old)
                continue
            inputs = {key: old.get(key) for key in VIEW_FIELDS}
            checked, = project_page_extraction({"views": [inputs]}, pages[number], parent["pdf_sha256"],
                report_products=products, view_repair_version=RULE)["views"]
            proof = checked.get("evidence") or {}
            if (checked["diagnostics"] or checked.get("price_direction") is not None
                    or checked["item_id"] != old["item_id"]
                    or any(checked.get(key) != value for key, value in inputs.items() if key != "price_direction")
                    or any(proof.get(key) != old["evidence"].get(key)
                           for key in ("source_kind", "page_number", "block_ids", "bboxes", "matched_text"))
                    or not any(r.get("rule_version") == RULE for r in checked.get("code_repairs", []))):
                stats["requires_reprojection_review"] += 1
                views.append(old)
                continue
            checked["review_status"] = "code_validated"
            checked["review_reason"] = RULE
            views.append(checked)
            fixed.append(old["item_id"])
    if not fixed:
        return None
    pending = [v for v in parent.get("repair_needed", []) if v["item_id"] not in fixed]
    source_hash = sha256(path)
    usage = {key: 0 for key, value in parent["usage"].items() if isinstance(value, int)}
    usage["source_extraction_usage"] = parent["usage"]
    return {
        **parent, "version": f"{parent['version']}+{RULE}.{source_hash[:16]}", "view_repair_version": RULE,
        "non_price_projection": {"parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": source_hash, "route_sha256": sha256(route_path), "contract_version": CONTRACT_VERSION,
            "products": products, "item_ids": sorted(fixed)},
        "usage": usage, "views": views, "repair_needed": pending,
        "counts": {**parent["counts"], "views_code_validated": sum(v["review_status"] == "code_validated" for v in views),
                   "repair_needed": len(pending)},
    }


def replay_projection(bundle):
    meta = bundle["non_price_projection"]
    path = local_path(meta["parent_bundle"])
    route = local_path(path.with_name("route.json"))
    if (bundle.get("view_repair_version") != RULE or meta["contract_version"] != CONTRACT_VERSION
            or sha256(path) != meta["parent_sha256"] or sha256(route) != meta["route_sha256"]):
        raise ValueError("Historical projection dependencies differ")
    replayed = project_parent(path, meta["parent_run"], set(meta["item_ids"]), meta["products"], Counter())
    if replayed != bundle:
        raise ValueError("Historical projection did not reproduce its archived payload")
    return replayed


def projection_state(conn, bundle, run_id, *, lock):
    """Check parent and source decisions in the import transaction before creating a successor."""
    sha = bundle["pdf_sha256"]
    if lock:
        conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('ima_reports.digest_v2.scale_rebuild'))")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.sha:' || %s))", (sha,))
    current = conn.execute("SELECT run_id,products FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s",
                           (sha,)).fetchone()
    if current and current["run_id"] == run_id:
        return "already_published"
    meta = bundle.get("view_recovery_projection") or bundle["non_price_projection"]
    if not current or current["run_id"] != meta["parent_run"]:
        return "parent_superseded"
    if set(current["products"] or ()) != set(meta["products"] or ()):
        return "parent_products_changed"
    parent = sanitize_pg_value(read_json(local_path(meta["parent_bundle"])))
    if meta.get("source_guards_only"):
        if not parent["admission_mode"].endswith("_no_review"):
            raise ValueError("Source-guard withdrawal requires a machine-admitted parent")
        if set(meta.get("item_ids", ())) - set(meta.get("source_guard_ids", ())):
            raise ValueError("Source-guard scope does not cover changed items")
    elif parent.get("facts") or parent["admission_mode"] != "partial_item_level_text_views_only_no_review":
        raise ValueError("Historical repair supports views-only, single-pass extractions")
    originals = {v["item_id"]: v for v in parent["views"]}
    rows = conn.execute("SELECT * FROM ima_reports.digest_v2_views WHERE run_id=%s", (meta["parent_run"],)).fetchall()
    if len(rows) != len(originals):
        raise ValueError("Stored parent item count differs from its bundle")
    for row in rows:
        old = originals[row["item_id"]]
        for key in (*VIEW_FIELDS, "review_status", "review_reason", "diagnostics", "evidence"):
            value = row[key]
            if isinstance(value, date):
                value = value.isoformat()
            original = old.get(key)
            if key == "evidence" and original is None:
                original = {}  # import_bundle stores missing evidence as an empty JSON object.
            if original != value:
                raise ValueError(f"Stored parent item {row['item_id']} differs on {key}")
    if meta.get("source_guards_only") and parent.get("facts"):
        fact_rows = conn.execute("SELECT * FROM ima_reports.digest_v2_facts WHERE run_id=%s",
                                 (meta["parent_run"],)).fetchall()
        _check_parent_fact_rows(fact_rows, parent["facts"])
    return None


def preview(store, year, manifest):
    stats = Counter()
    candidates = defaultdict(set)
    with store.session() as conn, conn.cursor("pending_directions") as cur:
        cur.execute("""
            SELECT v.*, b.bundle_path, r.products
            FROM ima_reports.digest_v2_latest_runs r JOIN ima_reports.digest_v2_views v USING(run_id)
            JOIN ima_reports.digest_v2_runs b USING(run_id)
            WHERE r.report_date >= %s AND r.report_date < %s
            AND b.admission_mode='partial_item_level_text_views_only_no_review'
            AND v.review_status='needs_code_repair' AND v.diagnostics=jsonb_build_array(%s::text)
            AND strpos(b.runner_version,%s)=0
            """, (date(year, 1, 1), date(year+1, 1, 1), DIAGNOSTIC, RULE))
        for row in cur:
            stats["examined"] += 1
            if non_price_direction_repair(row, row["evidence"]):
                candidates[(row["bundle_path"], row["run_id"], tuple(row["products"] or []))].add(row["item_id"])
                stats["rule_matches"] += 1
    manifest.parent.mkdir(parents=True, exist_ok=True)
    if manifest.exists():
        raise FileExistsError(manifest)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=manifest.parent, prefix=manifest.name + ".") as out:
        for (path, run, products), ids in sorted(candidates.items()):
            bundle = project_parent(local_path(path), run, ids, list(products), stats)
            if not bundle:
                continue
            dest = OUTPUT / compute_run_id(bundle) / "bundle.json"
            if dest.exists():
                if read_json(dest) != bundle:
                    raise ValueError(f"Archived projection differs: {dest}")
            else:
                write_json(dest, bundle)
            record = {"bundle": relative(dest), "sha256": sha256(dest)}
            out.write(json.dumps(record) + "\n")
            stats["reports"] += 1
            stats["proposed"] += len(bundle["non_price_projection"]["item_ids"])
        out.flush()
        os.link(out.name, manifest)
    return dict(stats)


def apply(store, manifest):
    stats = Counter()
    with manifest.open(encoding="utf-8") as src:
        for line in src:
            record = json.loads(line)
            path = local_path(record["bundle"])
            if sha256(path) != record["sha256"]:
                raise ValueError("Preview bundle checksum differs")
            bundle = read_json(path)
            with try_sha_lock(bundle["pdf_sha256"]) as locked:
                if not locked:
                    stats["busy"] += 1
                    continue
                result = store.import_bundle(path, defer_scale_sync=True)
                if result.get("projection_status") == "already_published":
                    stats["already_published"] += 1
                elif result.get("projection_status") == "parent_superseded":
                    stats["parent_superseded"] += 1
                else:
                    stats["reports"] += 1
                    stats["repaired"] += len(bundle["non_price_projection"]["item_ids"])
    return dict(stats)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--apply", type=Path)
    cli.add_argument("--year", type=int, default=2025)
    args = cli.parse_args()
    store = DigestV2Store()
    if args.preview:
        counts = preview(store, args.year, local_path(args.preview, must_exist=False))
    else:
        counts = apply(store, local_path(args.apply))
    print(json.dumps(counts, sort_keys=True))


if __name__ == "__main__":
    main()
