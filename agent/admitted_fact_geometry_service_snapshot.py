"""Emit a one-time fully replayed sidecar snapshot for the Rust report gateway."""

import argparse
import json
from pathlib import Path

from .admitted_fact_geometry_sidecar import GeometrySupplements, VERSION, _ORIGINAL
from .paths import ROOT, local_path, read_json, sha256


def _stamp(path):
    info = path.stat()
    return {"path": str(path), "device": info.st_dev, "inode": info.st_ino, "size": info.st_size,
            "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns}


def _lineage_paths(parent_path):
    paths = []
    seen = set()
    while True:
        if parent_path in seen:
            raise ValueError("Supplement lineage repeats an archive")
        seen.add(parent_path)
        paths.append(parent_path)
        parent = read_json(parent_path)
        if parent_path.with_name("route.json").is_file():
            paths.append(parent_path.with_name("route.json"))
            return paths
        meta = (parent.get("history_claim_projection") or parent.get("page_field_projection")
                or parent.get("view_recovery_projection") or parent.get("non_price_projection")
                or parent.get("report_edition_projection"))
        if not meta:
            raise ValueError("Supplement lineage has no source route")
        parent_path = local_path(meta["parent_bundle"])


def service_snapshot(index_path, expected_sha256):
    configured = ROOT / index_path
    index_path = local_path(configured)
    if sha256(index_path) != expected_sha256:
        raise ValueError("Configured supplement index checksum differs")
    index = read_json(index_path)
    hashed = {configured: expected_sha256, index_path: expected_sha256}
    paths = {configured, index_path, local_path(index["source_audit"]["path"]),
             local_path(__file__), *(local_path(ROOT / "agent" / name)
                                    for name in index["dependencies"]["code_sha256"])}
    parents = {}
    for ref in index["children"]:
        child_path = local_path(ref["path"], root=index_path.parent)
        paths.add(child_path)
        hashed[child_path] = ref["sha256"]
        child = read_json(child_path)
        parent_path = local_path(child["parent"]["bundle_path"])
        parent = read_json(parent_path)
        paths.update(_lineage_paths(parent_path))
        paths.add(local_path(parent["pdf_path"]))
        paths.add(local_path(child["parent"]["route_path"]))
        parents[ref["run_id"]] = {f["item_id"]: f for f in parent["facts"]}
        paths.update(local_path(entry["supplement"]["source_page"]["path"]) for entry in child["corrections"])
    before = [_stamp(path) for path in sorted(paths)]
    catalog = GeometrySupplements(index_path, expected_sha256=expected_sha256)
    entries = []
    for (run_id, pdf_sha256, item_id), result in catalog.items():
        row = {"run_id": run_id, "pdf_sha256": pdf_sha256, **parents[run_id][item_id]}
        if catalog.for_fact(row) != result:
            raise ValueError("Supplement no longer matches its original claim")
        supplement = result["supplement"]
        source = supplement["source_page"]
        entries.append({
            "run_id": run_id, "pdf_sha256": pdf_sha256, "item_id": item_id,
            "original_claim": {key: row[key] for key in _ORIGINAL},
            "response": {
                "sidecar_version": VERSION, "run_id": run_id, "pdf_sha256": pdf_sha256, "item_id": item_id,
                "original_review": result["original_review"],
                "supplement": {**supplement, "source_page": {key: source[key] for key in
                               ("kind", "sha256", "coordinate_space", "version")}},
                "production_admission": False,
            },
        })
    if before != [_stamp(path) for path in sorted(paths)]:
        raise ValueError("Supplement source changed during snapshot replay")
    return {
        "files": [{**stamp, "sha256": hashed.get(Path(stamp["path"]))} for stamp in before],
        "entries": entries,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("index")
    cli.add_argument("sha256")
    args = cli.parse_args()
    print(json.dumps(service_snapshot(args.index, args.sha256), ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
