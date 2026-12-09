"""Preview and publish current-edition projections for a pinned set of report runs."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from .digest_sha_lock import try_sha_lock
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .recover_pending_views import _apply
from .report_edition_projection import project_edition


def preview(directory: Path, parent_list: Path, store: DigestV2Store) -> dict:
    parents = read_json(parent_list)["parents"]
    wanted = {p["parent_run"]: p["pdf_sha256"] for p in parents}
    if not wanted or len(wanted) != len(parents) or len(set(wanted.values())) != len(parents):
        raise ValueError("Select one distinct parent run per PDF")
    manifest = directory / "check.json"
    if manifest.exists():
        recorded = read_json(manifest)
        if recorded["parents_sha256"] != sha256(parent_list):
            raise ValueError("This directory already contains a different report selection")
        return recorded
    with store.session() as conn:
        rows = conn.execute("""
            SELECT run_id,pdf_sha256,bundle_path FROM ima_reports.digest_v2_runs
            WHERE run_id=ANY(%s) ORDER BY run_id
        """, (list(wanted),)).fetchall()
    if {r["run_id"]: r["pdf_sha256"] for r in rows} != wanted:
        raise ValueError("Archived parent runs differ from the selected PDF checksums")
    entries = []
    for row in rows:
        path = local_path(row["bundle_path"])
        parent = read_json(path)
        if compute_run_id(parent) != row["run_id"]:
            raise ValueError("Parent archive identity differs from its database run")
        child = project_edition(path, expected_sha=row["pdf_sha256"])
        entry = {"parent_run": row["run_id"], "pdf_sha256": row["pdf_sha256"]}
        if child is None:
            entries.append({**entry, "status": "no_projection"})
            continue
        retained = {v["item_id"] for v in child["views"]}
        excluded = [v for v in parent["views"] if v["item_id"] not in retained]
        destination = directory / "bundles" / compute_run_id(child) / "bundle.json"
        if destination.is_file():
            if read_json(destination) != child:
                raise ValueError("Conflicting report-edition archive")
        else:
            write_json(destination, child)
        check = store.import_bundle(destination, dry_run=True)
        entries.append({**entry, "run_id": check["run_id"], "status": check.get("projection_status", "proposed"),
                        "bundle": relative(destination), "sha256": sha256(destination), "kept": len(retained),
                        "excluded": len(excluded), "excluded_by_status": dict(Counter(v["review_status"] for v in excluded))})
    result = {"parents": relative(parent_list), "parents_sha256": sha256(parent_list), "entries": entries}
    write_json(manifest, result)
    return result


def apply(directory: Path) -> dict:
    manifest = directory / "check.json"
    checked = read_json(manifest)
    if sha256(local_path(checked["parents"])) != checked["parents_sha256"]:
        raise ValueError("Parent selection changed since preview")
    manifest_sha = sha256(manifest)
    log = directory / "apply.json"
    prior = read_json(log) if log.exists() else None
    if prior and prior["check_sha256"] != manifest_sha:
        raise ValueError("Recorded release belongs to a different preview")
    entries = []
    for entry in checked["entries"]:
        if entry["status"] in ("proposed", "already_published"):
            path = local_path(entry["bundle"])
            bundle = read_json(path)
            if (compute_run_id(bundle) != entry["run_id"] or bundle["pdf_sha256"] != entry["pdf_sha256"]
                    or bundle["report_edition_projection"]["parent_run"] != entry["parent_run"]):
                raise ValueError("Selected bundle differs from its preview")
            entry = _apply(entry)
        entries.append(entry)
    result = {"check_sha256": manifest_sha, "entries": entries}
    if prior:
        published = {r["parent_run"] for r in prior["entries"] if r["status"] == "published"}
        entries = [{**r, "status": "published"} if r["status"] == "already_published"
                   and r["parent_run"] in published else r for r in entries]
    write_json(log, {**result, "entries": entries})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("check")
    check.add_argument("directory")
    check.add_argument("--parents", required=True, help="JSON with parents pinned by parent_run and pdf_sha256")
    commands.add_parser("apply").add_argument("directory")
    args = parser.parse_args()
    directory = local_path(args.directory, must_exist=False)
    with try_sha_lock("edition-manifest", directory) as acquired:
        if not acquired:
            parser.exit(1, "Another operation holds the report-edition directory lock\n")
        if args.action == "check":
            result = preview(directory, local_path(args.parents), DigestV2Store())
        else:
            result = apply(directory)
    print(json.dumps(Counter(r["status"] for r in result["entries"]), sort_keys=True))
    if any(r["status"] not in {"proposed", "no_projection", "published", "already_published"}
           for r in result["entries"]):
        parser.exit(1)


if __name__ == "__main__":
    main()
