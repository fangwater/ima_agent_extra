"""Collect verified per-report SQL/gRPC transfers and their original-page review requests."""

import argparse
from pathlib import Path

from agent.history_release_review_readback import _items
from agent.paths import local_path, read_json, sha256, write_json


def collect(manifest, summary_path, checkpoints, packets, output, *, production, reference=None):
    summary = read_json(summary_path)
    runs = read_json(manifest)["runs"]
    digest = sha256(manifest)
    count = sum(len(run["item_ids"]) for run in runs)
    if (summary["manifest_sha256"] != digest or summary["failures"]
            or summary["reports"] != len(runs) or summary["successful_items"] != count
            or summary["production_writes"] is not production):
        raise ValueError("Incomplete transfer or incorrect database scope")
    requests, records, seen_runs = [], [], set()
    for edge in runs:
        run, pdf = edge["child_run"], edge["pdf_sha256"]
        ids = set(edge["item_ids"])
        if run in seen_runs or not ids or len(ids) != len(edge["item_ids"]) or edge.get("fact_ids"):
            raise ValueError(f"Unexpected view membership in {run}")
        seen_runs.add(run)
        record = read_json(checkpoints / (run + ".json"))
        if reference is not None and record != read_json(reference / (run + ".json")):
            raise ValueError(f"Production readback differs from the isolated transfer for {run}")
        packet_record = read_json(packets / "packet-receipts" / (run + ".json"))
        if (not record["idempotent"] or record["needs_evidence"] or packet_record["blocked"]
                or record["items"] != len(ids) or record["packet_ready"] != len(ids)
                or {c["iid"] for c in record["changes"]} != ids or len(record["changes"]) != len(ids)
                or sha256(local_path(edge["bundle_path"])) != edge["bundle_sha256"]
                or not record["bundle_sha256"] == edge["bundle_sha256"] == packet_record["bundle_sha256"]
                or packet_record["pdf_sha256"] != pdf):
            raise ValueError(f"Transfer and packet evidence differ for {run}")
        covered = set()
        for key, ref in packet_record["requests"].items():
            path = local_path(ref["path"])
            packet = read_json(path)
            request = packet["request"]
            keys = _items(request)
            items = {iid for _, _, iid in keys}
            if (request["request_sha256"] != key or sha256(path) != ref["sha256"]
                    or packet["bundle"] != edge["bundle_path"] or covered & items
                    or set(keys) != {(pdf, "views", iid) for iid in items}
                    or len(ref["items"]) != len(items) or set(ref["items"]) != items):
                raise ValueError(f"Review request differs for {run}")
            for page in request["context"]["pages"]:
                if sha256(local_path(packet["images"][str(page["page_number"])])) != page["image_sha256"]:
                    raise ValueError(f"Original page image differs for {run}")
            covered.update(items)
            requests.append({"run_id": run, "request_sha256": key, **ref})
        if covered != ids:
            raise ValueError(f"Incomplete review requests for {run}")
        records.append({"pdf_sha256": pdf, "child_run": run, **record})
    if len({r["request_sha256"] for r in requests}) != len(requests):
        raise ValueError("Duplicate review request")
    prefix = "production" if production else "isolated"
    index = output / (prefix + "-review-packet-index.json")
    write_json(index, {"reports": len(records), "review_items": count, "requests": requests,
                       "errors": [], "model_calls": summary["model_calls"]})
    write_json(output / (prefix + "-readback.json"),
               {"reports": len(records), "review_required": count, "manifest_sha256": digest,
                "records": records, "packet_index_sha256": sha256(index),
                "model_calls": summary["model_calls"], "new_ocr": summary["new_ocr"],
                "production_writes": len(records) if production else 0})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "summary", "checkpoints", "packets", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--production", action="store_true")
    parser.add_argument("--compare-checkpoints", type=Path)
    args = parser.parse_args()
    collect(args.manifest, args.summary, args.checkpoints, args.packets, args.output,
            production=args.production, reference=args.compare_checkpoints)
