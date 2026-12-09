"""Replay a normalization-only correction for source-proven non-billet inventory."""

import argparse
from collections import defaultdict
from copy import deepcopy

import psycopg

from . import aluminum_inventory_series_scope as scope
from .audit_aluminum_inventory_series_scope import read_report
from .history_claim_projection import _fingerprint, _lineage_meta
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

VERSION = "revision-projection-v1-aluminum-inventory-series"
NON_BILLET = {scope.INGOT, scope.PRIMARY, scope.OTHER, scope.MIXED}
FIELDS = (
    "review_status",
    "subject",
    "metric",
    "statement",
    "quote",
    "evidence",
    "canonical_product",
    "canonical_metric",
    "scope_kind",
    "norm_rule_version",
    "series_candidate_key",
)
ANCESTORS = (
    "revision_projection",
    "history_claim_projection",
    "page_field_projection",
    "report_edition_projection",
    "view_recovery_projection",
    "non_price_projection",
)


def eligible(record):
    return (
        record["physical_form"] in NON_BILLET
        and bool(record["physical_source"])
        and bool(record["original_extraction"])
        and record["active_edition_page"]
        and record["evidence_matches_archive"]
    )


def _endpoint_markers(parent, wanted):
    """Protect a v20 endpoint correction that already cleared the mistaken series."""
    if not wanted:
        return {}
    from . import regional_inventory_delta
    from .historical_native_fact_revision import replay as replay_endpoints

    lineage = _lineage_meta(parent)
    if not lineage or lineage["rule_version"] != regional_inventory_delta.REVISION:
        raise ValueError("An endpoint marker requires the exact v20 historical child")
    replay_endpoints(regional_inventory_delta, parent)
    ancestor = read_json(local_path(lineage["parent_bundle"]))
    original = {row["item_id"]: row for row in ancestor["facts"]}
    current = {row["item_id"]: row for row in parent["facts"]}
    receipts = {}
    for iid in sorted(wanted):
        proof = lineage["proofs"].get(iid)
        if (
            not proof
            or original[iid].get("series_candidate_key") != scope.BILLET_SERIES
            or current[iid].get("series_candidate_key") is not None
            or proof.get("source_proof", {})
            .get("normalization", {})
            .get("series_candidate_key", "missing")
            is not None
            or not proof.get("original_extraction")
        ):
            raise ValueError(
                "Endpoint marker lacks the pinned clearing of an old billet key"
            )
        receipts[iid] = {
            "mode": "prior_v20_endpoint_series_clearing",
            "v20_parent_sha256": lineage["parent_sha256"],
            "v20_proof_sha256": _fingerprint(proof),
            "source_proof": proof["source_proof"],
            "original_extraction": proof["original_extraction"],
            "previous_series_candidate_key": None,
            "previous_norm_rule_version": current[iid]["norm_rule_version"],
            "original_review": {
                k: current[iid].get(k)
                for k in ("review_status", "review_reason", "diagnostics")
            },
        }
    return receipts


def project(parent_path, parent_run, item_ids, *, endpoint_marker_ids=()):
    path = local_path(parent_path)
    parent = read_json(path)
    digest = parent["pdf_sha256"]
    wanted = set(item_ids)
    marker_ids = set(endpoint_marker_ids)
    if (
        not wanted | marker_ids
        or wanted & marker_ids
        or len(wanted) != len(item_ids)
        or len(marker_ids) != len(endpoint_marker_ids)
        or compute_run_id(parent) != parent_run
    ):
        raise ValueError(
            "Aluminum inventory revision requires exact parent and distinct fact IDs"
        )
    facts = {r["item_id"]: r for r in parent["facts"]}
    if not wanted | marker_ids <= facts.keys() or any(
        facts[i].get("series_candidate_key") != scope.BILLET_SERIES for i in wanted
    ):
        raise ValueError(
            "Aluminum inventory revision cannot find the pinned old billet candidates"
        )
    audit_input = [
        {
            **{k: facts[i].get(k) for k in FIELDS},
            "run_id": parent_run,
            "pdf_sha256": digest,
            "item_id": i,
        }
        for i in sorted(wanted)
    ]
    physical = read_report((relative(path), audit_input)) if audit_input else []
    markers = _endpoint_markers(parent, marker_ids)
    if any(not eligible(record) for record in physical):
        raise ValueError(
            "Aluminum inventory revision lacks original non-billet or first-extraction evidence"
        )
    replacement = {
        i: {
            **facts[i],
            "series_candidate_key": None,
            "norm_rule_version": scope.NORM_MARKER,
        }
        for i in wanted | marker_ids
    }
    if physical:
        route = physical[0]["original_route"]
    else:
        lineage = _lineage_meta(parent)
        route = {"path": lineage["route_path"], "sha256": lineage["route_sha256"]}
    if any(record["original_route"] != route for record in physical):
        raise ValueError("Aluminum inventory revision has conflicting parent routes")
    proofs = {
        r["item_id"]: {
            **r,
            "previous_series_candidate_key": facts[r["item_id"]][
                "series_candidate_key"
            ],
            "previous_norm_rule_version": facts[r["item_id"]]["norm_rule_version"],
            "original_review": {
                key: facts[r["item_id"]].get(key)
                for key in ("review_status", "review_reason", "diagnostics")
            },
        }
        for r in physical
    }
    link = {
        "rule_version": VERSION,
        "source_rule_version": scope.VERSION,
        "parent_run": parent_run,
        "parent_bundle": relative(path),
        "parent_sha256": sha256(path),
        "pdf_sha256": digest,
        "fact_ids": sorted(wanted | marker_ids),
        "endpoint_marker_ids": sorted(marker_ids),
        "item_ids": [],
        "route_path": route["path"],
        "route_sha256": route["sha256"],
        "proofs": {**proofs, **markers},
        "selected_facts_sha256": _fingerprint(replacement),
        "admission": False,
    }
    child = deepcopy(parent)
    for key in ANCESTORS:
        child.pop(key, None)
    child.update(
        revision_projection=link,
        version=f"{parent['version']}+{VERSION}.{_fingerprint(link)[:16]}",
        facts=[replacement.get(row["item_id"], row) for row in parent["facts"]],
        repair_needed=[
            replacement.get(row["item_id"], row)
            for row in parent.get("repair_needed", [])
        ],
        usage={
            **{
                key: 0
                for key, value in parent.get("usage", {}).items()
                if type(value) is int
            },
            "source_extraction_usage": parent.get("usage", {}),
        },
    )
    return child


def replay(child):
    link = _lineage_meta(child)
    marker_ids = set(link["endpoint_marker_ids"])
    projected = project(
        link["parent_bundle"],
        link["parent_run"],
        sorted(set(link["fact_ids"]) - marker_ids),
        endpoint_marker_ids=sorted(marker_ids),
    )
    if projected != child:
        raise ValueError(
            "Aluminum inventory historical correction differs from source replay"
        )
    return projected


def prepare(baseline, audit_path, output):
    if output.exists():
        raise ValueError("An aluminum inventory preview already exists")
    snapshot = read_json(baseline)
    frozen = snapshot["rows"]
    audit = read_json(audit_path)
    if audit["source_sha256"] != sha256(baseline):
        raise ValueError("Aluminum inventory audit is from a different frozen cohort")
    audited = {(r["pdf_sha256"], r["item_id"]): r for r in audit["items"]}
    groups = defaultdict(list)
    for row in frozen:
        proof = audited[row["pdf_sha256"], row["item_id"]]
        if eligible(proof):
            groups[
                row["bundle_path"], row["run_id"], row["pdf_sha256"], row["report_day"]
            ].append(row["item_id"])
    marker_ids = defaultdict(list)
    by_sha = {r["pdf_sha256"]: r for r in frozen}
    for pdf, iid in snapshot.get("changes_to_membership", {}).get("old_only", ()):
        r = by_sha[pdf]
        key = (r["bundle_path"], r["run_id"], pdf, r["report_day"])
        marker_ids[key].append(iid)
        groups[key]
    runs = []
    with psycopg.connect("") as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if db.execute(
            "select current_database(),current_setting('port'),inet_server_addr()"
        ).fetchone() != ("ima_reports", "5435", None):
            raise ValueError("Expected the project PostgreSQL Unix socket")
        latest = dict(
            db.execute(
                "select pdf_sha256,run_id from ima_reports.digest_v2_latest_runs where pdf_sha256=any(%s)",
                ([h for _, _, h, _ in groups],),
            )
        )
    for (path, before, pdf, day), ids in sorted(groups.items()):
        if before != latest[pdf]:
            raise ValueError(
                "Aluminum inventory parent pointer moved after the cohort was frozen"
            )
        annotations = marker_ids[path, before, pdf, day]
        child = project(path, before, ids, endpoint_marker_ids=annotations)
        run = compute_run_id(child)
        dest = output / "bundles" / run / "bundle.json"
        write_json(dest, child)
        replay(read_json(dest))
        runs.append(
            {
                "pdf_sha256": pdf,
                "parent_run": before,
                "child_run": run,
                "report_date": day,
                "bundle_path": relative(dest),
                "bundle_sha256": sha256(dest),
                "fact_ids": sorted(ids + annotations),
                "endpoint_marker_ids": sorted(annotations),
                "item_ids": [],
            }
        )
    write_json(
        output / "manifest.json",
        {
            "baseline_sha256": sha256(baseline),
            "audit_sha256": sha256(audit_path),
            "runs": runs,
            "production_writes": 0,
            "model_calls": 0,
            "new_ocr": 0,
        },
    )
    print(len(runs), sum(len(row["fact_ids"]) for row in runs), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("baseline", type=local_path)
    cli.add_argument("audit", type=local_path)
    cli.add_argument("output", type=lambda path: local_path(path, must_exist=False))
    args = cli.parse_args()
    prepare(args.baseline, args.audit, args.output)
