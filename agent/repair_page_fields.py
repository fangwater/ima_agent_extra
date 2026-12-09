"""Replay failed item fields using the normal page projector and an immutable parent."""

import argparse
from pathlib import Path

from . import page_field_evidence
from .digest_sha_lock import try_sha_lock
from .fact_page_reconciliation import reconcile_facts
from .horizon_source_date import matching_page_quote_ids
from .luna_digest_v2_contract import (
    VIEW_GUARD_V10,
    page_extraction_schema,
    project_page_extraction,
)
from .luna_digest_v2_reproject import _leaf_extraction_stages, build_pages_from_route
from .luna_digest_v2_router import (
    REPORT_EDITION_VERSION,
    active_report_edition_pages,
    stable_item_id,
)
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .recover_pending_views import _route_for

DIAGNOSTICS = {
    "facts": {
        "range_requires_bound_endpoints",
        "rate_change_requires_percentage_points_or_bp",
        "comparison_frequency_not_explicit",
    },
    "views": {"price_label_without_view_context"},
}
FIELDS = {
    key: tuple(page_extraction_schema()["properties"][key]["items"]["properties"]) for key in DIAGNOSTICS
}


def project_parent(path, parent_run, products, *, version=page_field_evidence.VERSION):
    if version not in page_field_evidence.VERSIONS:
        raise ValueError("Unknown page field rule version")
    if version in page_field_evidence.CLAIM_REVIEW_VERSIONS:
        from .review_pending_claims import project_parent as review_parent

        return review_parent(path, parent_run, products, version=version)[0]
    is_v2 = version == page_field_evidence.V2_VERSION
    path = local_path(path)
    parent = read_json(path)
    if (
        compute_run_id(parent) != parent_run
        or not parent["admission_mode"].endswith("_no_review")
        or (
            parent.get("page_field_version")
            and not (is_v2 and parent["page_field_version"] == page_field_evidence.VERSION)
        )
        or any(
            key in parent
            for key in ("report_edition_projection", "view_recovery_projection", "non_price_projection")
        )
        or parent.get("view_guard_version") != VIEW_GUARD_V10
        or parent.get("report_edition_version") != REPORT_EDITION_VERSION
    ):
        return None
    diagnostics = (
        {"facts": {"rate_change_requires_percentage_points_or_bp"}, "views": set()} if is_v2 else DIAGNOSTICS
    )
    candidates = {
        key: [
            item
            for item in parent[key]
            if item["review_status"] == "needs_code_repair"
            and item["diagnostics"]
            and set(item["diagnostics"]) <= ds
        ]
        for key, ds in diagnostics.items()
    }
    numbers = {item["page_number"] for items in candidates.values() for item in items}
    has_wrong_page = is_v2 and any(
        f["review_status"] == "needs_code_repair" and f.get("diagnostics") == ["quote_not_found_on_page"]
        for f in parent["facts"]
    )
    if not numbers and not has_wrong_page:
        return None
    sha = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != sha:
        raise ValueError("Source PDF checksum differs")
    route_path = _route_for(path, parent) if is_v2 else local_path(path.with_name("route.json"))
    prior = parent.get("page_field_projection")
    if prior and sha256(route_path) != prior["route_sha256"]:
        raise ValueError("Route differs from published parent")
    route = read_json(route_path)
    if (
        route["pdf_sha256"] != sha
        or route["page_count"] != parent["page_count"]
        or route.get("report_edition_version") != REPORT_EDITION_VERSION
    ):
        raise ValueError("Page route differs from parent")
    pages, _ = build_pages_from_route(route)
    pages = active_report_edition_pages(pages, route, REPORT_EDITION_VERSION)
    active_pages = pages
    baseline = {n: p for n, p in pages.items() if n in numbers}
    pages = page_field_evidence.attach_field_pages(baseline, pdf, version)
    if is_v2 and parent.get("page_field_version"):
        baseline = page_field_evidence.attach_field_pages(baseline, pdf, parent["page_field_version"])
    wanted = {item["item_id"] for items in candidates.values() for item in items}
    raw_items = {}
    for _, receipt in _leaf_extraction_stages(route_path.parent / "stages"):
        for response in receipt["response"].get("pages", []):
            number = response.get("page_number")
            if number not in numbers:
                continue
            for key in FIELDS:
                for raw in response.get(key, []):
                    item_id = stable_item_id("v2-" + key[:-1], sha, number, raw)
                    if item_id in wanted:
                        raw_items[item_id] = raw
    matched = set(matching_page_quote_ids(pdf, candidates["facts"]))
    changes = {}
    for key, items in candidates.items():
        for old in items:
            page = pages.get(old["page_number"])
            if not page or (key == "facts" and old["item_id"] not in matched):
                continue
            payload = raw_items.get(old["item_id"])
            if not payload:
                continue
            options = {
                "report_products": products,
                "view_repair_version": parent["view_repair_version"],
                "view_guard_version": parent["view_guard_version"],
            }
            (original,) = project_page_extraction(
                {key: [payload]}, baseline[old["page_number"]], sha, **options
            )[key]
            if original["diagnostics"] != old["diagnostics"] or any(
                original.get(f) != old.get(f) for f in FIELDS[key]
            ):
                continue
            (new,) = project_page_extraction({key: [payload]}, page, sha, **options)[key]
            if (
                new["item_id"] != old["item_id"]
                or new["diagnostics"]
                or not new.get("evidence")
                or not any(repair.get("rule_version") == version for repair in new.get("code_repairs", []))
            ):
                continue
            new.update(review_status="code_validated", review_reason=version)
            changes[new["item_id"]] = new
    projected_facts = [changes.get(f["item_id"], f) for f in parent["facts"]]
    native_hits = {}
    facts, duplicates = reconcile_facts(
        projected_facts, active_pages, version, pdf=pdf, native_hits=native_hits, expected_sha=sha
    )
    if not changes and not duplicates:
        return None
    result = {**parent, "counts": dict(parent["counts"])}
    for key in DIAGNOSTICS:
        result[key] = [changes.get(item["item_id"], item) for item in parent[key]]
        result["counts"][key + "_code_validated"] = sum(
            item["review_status"] == "code_validated" for item in result[key]
        )
    resolved = set(changes)
    if is_v2:
        result["facts"] = facts
        result["counts"]["facts_total"] = len(facts)
        result["duplicate_facts"] = duplicates
        result["duplicate_quote_pages"] = native_hits
        resolved.update(d["item"]["item_id"] for d in duplicates)
    result["repair_needed"] = [item for item in parent["repair_needed"] if item["item_id"] not in resolved]
    result["counts"]["repair_needed"] = len(result["repair_needed"])
    parent_hash = sha256(path)
    result["version"] += (
        "+page-field-projection-v2." if is_v2 else "+page-field-projection-v1."
    ) + parent_hash[:16]
    result["page_field_version"] = version
    result["page_field_projection"] = {
        "parent_run": parent_run,
        "parent_bundle": relative(path),
        "parent_sha256": parent_hash,
        "route_sha256": sha256(route_path),
        "products": products,
        "item_ids": sorted(k for k, v in changes.items() if v["item_type"] == "view"),
        "fact_ids": sorted(k for k, v in changes.items() if v["item_type"] == "fact"),
    }
    result["usage"] = {k: 0 for k, v in parent["usage"].items() if type(v) is int}
    result["usage"]["source_extraction_usage"] = parent["usage"]
    return result


def replay_projection(bundle):
    if bundle.get("history_claim_projection"):
        from .history_claim_projection import replay_projection as replay_historical
        return replay_historical(bundle)
    meta = bundle["page_field_projection"]
    restored = project_parent(
        meta["parent_bundle"], meta["parent_run"], meta["products"], version=bundle["page_field_version"]
    )
    if restored != bundle:
        raise ValueError("Page field projection no longer reproduces the archived result")
    return restored


def preview(store, run_ids, directory, version=page_field_evidence.VERSION):
    with store.session() as conn:
        rows = conn.execute(
            """
            SELECT r.run_id,r.bundle_path,l.products FROM ima_reports.digest_v2_runs r
            JOIN ima_reports.digest_v2_latest_runs l USING(run_id) WHERE r.run_id=ANY(%s)
        """,
            (run_ids,),
        ).fetchall()
    entries = []
    for row in rows:
        bundle = project_parent(row["bundle_path"], row["run_id"], row["products"] or [], version=version)
        if bundle is None:
            continue
        path = directory / compute_run_id(bundle) / "bundle.json"
        if path.exists() and read_json(path) != bundle:
            raise ValueError("Existing successor differs")
        if not path.exists():
            write_json(path, bundle)
        result = store.import_bundle(path, dry_run=True)
        if result.get("projection_status") not in (None, "already_published"):
            raise ValueError(f"Parent changed during preview: {result}")
        entries.append({"path": relative(path), "sha256": sha256(path), "run_id": compute_run_id(bundle)})
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["preview", "apply"])
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--runs", type=Path, help="JSON array of original run IDs for preview")
    parser.add_argument(
        "--rule-version", choices=page_field_evidence.VERSIONS, default=page_field_evidence.CURRENT_VERSION
    )
    args = parser.parse_args()
    manifest = local_path(args.manifest, must_exist=False)
    store = DigestV2Store()
    if args.command == "preview":
        if not args.runs or manifest.exists():
            parser.error("Preview requires --runs and a new manifest")
        entries = preview(store, read_json(local_path(args.runs)), manifest.parent, args.rule_version)
        write_json(manifest, entries)
        print("Prepared", len(entries), "successors")
    else:
        for entry in read_json(manifest):
            path = local_path(entry["path"])
            bundle = read_json(path)
            if sha256(path) != entry["sha256"] or compute_run_id(bundle) != entry["run_id"]:
                raise ValueError("Successor differs from preview")
            with try_sha_lock(bundle["pdf_sha256"]) as held:
                if not held:
                    raise RuntimeError("This PDF is being processed")
                result = store.import_bundle(path, defer_scale_sync=True)
                if (
                    result.get("projection_status") not in (None, "already_published")
                    or result["run_id"] != entry["run_id"]
                ):
                    raise RuntimeError(f"Parent changed during publication: {result}")
                print(result["run_id"], flush=True)


if __name__ == "__main__":
    main()
