"""Restore a printed forecast changed by a scoped patch, preserving both original responses."""

from collections import defaultdict

from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _fingerprint
from .limited_price_projection import project_bound_outlook
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .prepare_limited_price_outlooks import preview

LEGACY_VERSION = "revision-projection-v1-scoped-patch-price-outlook"
VERSION = "revision-projection-v2-scoped-patch-price-outlook"
_PRICE = ("direction", "price_direction", "price_implication")


def _restored_fields(row, source, trace):
    direction = source["printed_direction"]
    expected = {"direction": direction, "price_direction": direction,
                "price_implication": {"up": "bullish", "down": "bearish"}[direction]}
    changes = trace["patch_field_changes"]
    if (row["price_direction"] == direction or any(trace["original_fields"].get(k) != v for k, v in expected.items())
            or any(changes.get(k) != {"from": v, "to": row[k]} for k, v in expected.items() if row[k] != v)):
        raise ValueError("The original extraction and the scoped patch do not prove the printed price correction")
    return expected


def project(path, parent_run, item_ids, *, version=VERSION):
    if version not in (LEGACY_VERSION, VERSION):
        raise ValueError("Unknown historical price outlook projection version")
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Qualified price repair requires unique items on a pinned parent")
    digest = parent["pdf_sha256"]
    rows = {r["item_id"]: r for r in parent["views"]}
    if len(rows) != len(parent["views"]) or not set(item_ids) <= rows.keys():
        raise ValueError("Parent outlook item membership differs")
    changes, proofs = {}, {}
    route = None
    for iid in sorted(item_ids):
        row = rows[iid]
        entry = {"bundle_path": relative(path), "pdf_sha256": digest, "run_id": parent_run, "item_id": iid}
        reopen = row["review_status"] == "code_validated"
        if not reopen and row["review_status"] != "needs_code_repair":
            raise ValueError("Historical outlook is outside the source comparison population")
        state, receipt = preview(entry, admitted_conflicts=reopen, scoped_pending=not reopen)
        if not receipt or (reopen and (state != "printed_direction_differs_from_admitted_fields"
                                      or not receipt.get("scoped_patch"))):
            raise ValueError("Historical correction requires the corresponding original responses")
        current_route = receipt["route_path"], receipt["route_sha256"]
        if route and current_route != route:
            raise ValueError("Selected price items have different source routes")
        route = current_route
        trace, source = receipt.get("scoped_patch"), receipt["source_proof"]
        expected = {}
        if reopen:
            expected = _restored_fields(row, source, trace)
        elif state != "printed_direction_and_magnitude_bound":
            raise ValueError("The pending forecast lacks its printed direction")
        repaired = project_bound_outlook({**row, **expected}, source)
        if repaired["review_status"] not in {"needs_code_repair", "review_required"}:
            raise ValueError("A corrected historical outlook requires an independent decision")
        changes[iid] = {**repaired, "template_statement": build_template_statement(repaired)}
        proofs[iid] = {"source_proof": source, "original_extraction": receipt["extraction_receipt"],
                       **({"scoped_patch": trace} if trace else {}), "original_diagnostics": row["diagnostics"],
                       "original_review": {k: v for k, v in row.items() if k.startswith("review_")},
                       "previous_fields": {k: row[k] for k in _PRICE}, "restored_fields": expected,
                       "edition_scope": receipt["edition_scope"], "admission": False}
    meta = {"rule_version": version, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "route_path": route[0], "route_sha256": route[1],
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs,
            "pending_only": all(p["original_review"]["review_status"] == "needs_code_repair" for p in proofs.values())}
    if version == VERSION:
        meta["selected_views_sha256"] = _fingerprint(changes)
        meta["views_code_validated"] = sum(
            changes.get(iid, row)["review_status"] == "code_validated" for iid, row in rows.items()
        )
    child = complete_view_successor(parent, meta, changes)
    child["repair_needed"].extend(row for row in changes.values() if row["review_status"] == "needs_code_repair")
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    if version == VERSION:
        child["counts"]["views_code_validated"] = meta["views_code_validated"]
    return child


def replay(bundle):
    meta = bundle["revision_projection"]
    if project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], version=meta["rule_version"]) != bundle:
        raise ValueError("Historical scoped price correction differs from the immutable sources")
    return bundle


def stage(screening, destination):
    import psycopg

    destination.mkdir(parents=True, exist_ok=False)
    source = read_json(screening)
    grouped = defaultdict(list)
    for entry in source["checked"]:
        if (entry["status"] == "printed_direction_and_magnitude_bound" or
                entry["status"] == "printed_direction_differs_from_admitted_fields" and entry["proof"].get("scoped_patch")):
            proof = entry["proof"]
            group = proof["pdf_sha256"], entry["run_id"], proof["parent_bundle"], proof["parent_sha256"]
            grouped[group].append(entry["item_id"])
    manifest = []
    with psycopg.connect("") as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if db.execute("SELECT current_database(),current_setting('port'),inet_server_addr()").fetchone() != ("ima_reports","5435",None):
            raise ValueError("Expected the project database")
        for (digest, parent, path, checksum), ids in sorted(grouped.items()):
            latest = db.execute("SELECT run_id,report_date::text FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s",
                                (digest,)).fetchone()
            if not latest or latest[0] != parent or sha256(local_path(path)) != checksum:
                raise ValueError("The screened historical source is no longer current")
            child = project(path, parent, ids)
            run = compute_run_id(child)
            bundle_path = destination / "bundles" / run / "bundle.json"
            write_json(bundle_path, child)
            replay(read_json(bundle_path))
            manifest.append({"child_run": run, "parent_run": parent, "pdf_sha256": digest, "report_date": latest[1],
                             "fact_ids": [], "item_ids": sorted(ids), "bundle_path": relative(bundle_path),
                             "bundle_sha256": sha256(bundle_path)})
    write_json(destination/"manifest.json", {"runs": manifest, "screening_sha256": sha256(screening)})
    return len(manifest)


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("screening")
    cli.add_argument("destination")
    args = cli.parse_args()
    print(stage(local_path(args.screening), local_path(args.destination, must_exist=False)))
