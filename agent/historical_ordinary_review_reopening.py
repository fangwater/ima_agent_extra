"""Reopen a verified review supported only by a malformed ordinary decision."""

from collections import defaultdict
from copy import deepcopy
from pathlib import Path

from . import ordinary_review_decision_provenance as evidence
from .history_claim_projection import _META_KEYS, _fingerprint
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

VERSION = "revision-projection-v1-invalid-ordinary-review"
REASON = "invalid_ordinary_review_awaiting_independent_review"


def project(parent_path, parent_run, audit_path, audit_sha, selections):
    path = local_path(parent_path)
    parent = read_json(path)
    audit_path = local_path(audit_path)
    if compute_run_id(parent) != parent_run or sha256(audit_path) != audit_sha:
        raise ValueError("The review's archived parent or operator audit has changed")
    audit = read_json(audit_path)
    expected = {(r["kind"], r["item_id"]): r for r in audit["records"]
                if r["decision"] == "independent_review_required" and r["run_id"] == parent_run}
    requested = set(map(tuple, selections))
    if not requested or len(requested) != len(selections) or requested - expected.keys():
        raise ValueError("Review revision exceeds the matched ordinary receipt and operator audit")
    changes, proofs = {}, {}
    for kind, iid in sorted(requested):
        envelope = expected[kind, iid]
        if envelope["bundle_path"] != relative(path) or envelope["pdf_sha256"] != parent["pdf_sha256"]:
            raise ValueError("The verified item does not belong to the frozen source")
        proof = evidence.prove(path, parent, kind, iid)
        if (
            proof != envelope["source_proof"] or envelope["operator_review_rows"]
            or {p["run_id"] for p in proof["lineage"]} != {r["run_id"] for r in envelope["stored_run_lineage"]}
        ):
            raise ValueError("Malformed decision provenance does not reproduce")
        original = next(row for row in parent[kind] if row["item_id"] == iid)
        changes[kind, iid] = {**original, "review_status": "review_required", "review_reason": REASON}
        proofs[iid] = {"kind": kind, "source_proof": proof, "admission": False}
    metadata = {
        "rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
        "parent_sha256": sha256(path), "pdf_sha256": parent["pdf_sha256"],
        "audit_path": relative(audit_path), "audit_sha256": audit_sha, "proofs": proofs,
        "item_ids": sorted(iid for kind, iid in requested if kind == "views"),
        "fact_ids": sorted(iid for kind, iid in requested if kind == "facts"),
    }
    result = deepcopy(parent)
    for key in _META_KEYS:
        result.pop(key, None)
    result.update(
        revision_projection=metadata,
        version=f"{parent['version']}+{VERSION}.{_fingerprint(metadata)[:16]}",
        usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    for kind in ("facts", "views"):
        result[kind] = [changes.get((kind, row["item_id"]), row) for row in result[kind]]
        result["counts"][f"{kind}_verified"] = sum(row["review_status"] == "verified" for row in result[kind])
    return result


def replay(child):
    meta = child["revision_projection"]
    selections = [("facts", key) for key in meta["fact_ids"]] + [("views", key) for key in meta["item_ids"]]
    result = project(meta["parent_bundle"], meta["parent_run"], meta["audit_path"], meta["audit_sha256"], selections)
    if result != child:
        raise ValueError("The historical ordinary review correction does not reproduce")
    return result


def freeze(folder, audit_path):
    audit_path = local_path(audit_path)
    audit_sha = sha256(audit_path)
    reports = defaultdict(list)
    for record in read_json(audit_path)["records"]:
        if record["decision"] == "independent_review_required":
            reports[record["bundle_path"], record["run_id"]].append((record["kind"], record["item_id"]))
    runs = []
    for (path, run), selections in sorted(reports.items()):
        child = project(path, run, audit_path, audit_sha, selections)
        child_run = compute_run_id(child)
        artifact = folder / "bundles" / child_run / "bundle.json"
        write_json(artifact, child)
        replay(read_json(artifact))
        meta = child["revision_projection"]
        runs.append({"parent_run": run, "child_run": child_run, "pdf_sha256": child["pdf_sha256"],
                     "bundle_path": relative(artifact), "bundle_sha256": sha256(artifact),
                     "fact_ids": meta["fact_ids"], "item_ids": meta["item_ids"]})
    write_json(folder / "manifest.json", {"runs": runs, "audit_sha256": audit_sha})
    return runs


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("audit", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    staged = freeze(local_path(args.output, must_exist=False), args.audit)
    print(len(staged), sum(len(entry["fact_ids"]) + len(entry["item_ids"]) for entry in staged))
