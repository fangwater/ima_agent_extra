"""Retain the audited review archive when a display-only update leaves the SQL worklist identical."""

import argparse
from contextlib import closing
import os
import sqlite3

from .historical_review_packets import capture
from .history_release_review_readback import _archive
from .paths import local_path, read_json, relative, sha256, write_json


def reuse(previous, release):
    manifest = read_json(release / "combined-manifest.json")
    if manifest["runs"] or not manifest.get("display_only_reports"):
        raise ValueError("Review archive reuse requires unchanged report heads and a display-only scope")
    prior_folder = previous / "review-final"
    prior_index_path = previous / "final-review-index.json"
    prior_index = read_json(prior_index_path)
    items, versions, old_snapshot, prior_summary = _archive(prior_folder)
    if prior_index["packets_sha256"] != prior_summary["sha256"] or prior_index["items"] != len(items):
        raise ValueError("Previous review archive differs from canonical proof")

    folder = release / "review-final"
    folder.mkdir(exist_ok=True)
    capture(folder)
    snapshot = read_json(folder / "snapshot.json")
    if old_snapshot["statuses"] != snapshot["statuses"]:
        raise ValueError("Display correction changed review dispositions")
    old_sqlite = prior_folder / "worklist.sqlite"
    new_sqlite = folder / "worklist.sqlite"
    columns = "run,kind,iid,pdf_sha,bundle_path,payload"
    with closing(sqlite3.connect(f"file:{new_sqlite}?mode=ro", uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS prior", (f"file:{old_sqlite}?mode=ro",))
        for first, second in (("main", "prior"), ("prior", "main")):
            if db.execute(f"SELECT {columns} FROM {first}.items EXCEPT SELECT {columns} FROM {second}.items").fetchone():
                raise ValueError("Display correction changed the frozen review worklist payload")

    for name in ("packets.sqlite", "summary.json"):
        source, target = prior_folder / name, folder / name
        if target.exists():
            if sha256(source) != sha256(target):
                raise ValueError(f"Different review artifact already exists at {target}")
        else:
            os.link(source, target)
    result = {"archive": relative(folder), "packets_sha256": prior_summary["sha256"],
              "source_worklist_sha256": snapshot["sha256"], "snapshot": snapshot["transaction_at"],
              "items": len(items), "packets": prior_summary["packets"], "request_versions": dict(versions),
              "original_page_images": prior_summary["original_page_images"], "blocked": prior_summary["blocked"],
              "previous_packets_sha256": prior_summary["sha256"], "previous_items": len(items),
              "reused_review_archive": relative(prior_folder),
              "reused_review_index_sha256": sha256(prior_index_path), "previous_worklist_sha256": old_snapshot["sha256"],
              "selected_items_by_type": {}, "selected_original_page_images": 0,
              "model_calls": 0, "production_writes": 0, "independent_decisions": 0}
    write_json(release / "final-review-index.json", result)
    print(f"Reused the original review requests for {len(items)} unchanged SQL worklist rows", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=lambda path: local_path(path, must_exist=False))
    parser.add_argument("release", type=lambda path: local_path(path, must_exist=False))
    args = parser.parse_args()
    reuse(args.previous, args.release)
