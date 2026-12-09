"""Recheck a frozen footnote worklist against native paragraphs and original receipts."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import gzip
import json

from .historical_caption_prose_revision import VERSION, replay, screen
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, relative, sha256, write_json


def _screen(job):
    path, run, items = job
    outcomes, child = screen(path,run,list(items),snapshots=items)
    if outcomes.keys() != items.keys():
        raise ValueError("Caption-body preview did not classify every frozen row")
    if child:
        replay(child)
    return outcomes, child


def prepare(snapshot, destination, workers=8):
    destination.mkdir(parents=True,exist_ok=False)
    groups = defaultdict(dict)
    with gzip.open(snapshot,"rt") as rows:
        for line in rows:
            row = json.loads(line)
            group = groups[row["bundle_path"],row["run_id"]]
            item = row["item_id"]
            if item in group:
                raise ValueError("Frozen caption-body worklist repeats a row")
            group[item] = row
    counts, entries, checks = Counter(), [], []
    jobs = [(path,run,group) for (path,run),group in sorted(groups.items())]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for (_,run,group),(outcomes,child) in zip(jobs,pool.map(_screen,jobs,chunksize=2),strict=True):
            counts.update(outcomes.values())
            if child:
                output = destination/"previews"/compute_run_id(child)/"bundle.json"
                write_json(output,child)
                meta = child["revision_projection"]
                entries.append({
                    "parent_run":run,"child_run":compute_run_id(child),"pdf_sha256":child["pdf_sha256"],
                    "bundle_path":relative(output),"bundle_sha256":sha256(output),
                    "item_ids":meta["item_ids"],"fact_ids":[],
                    "report_date":next(iter(group.values()))["report_date"],
                })
            for iid,status in sorted(outcomes.items()):
                row = group[iid]
                checks.append({"run_id":run,"item_id":iid,"pdf_sha256":row["pdf_sha256"],
                               "target_product":row["target_product"],"report_date":row["report_date"],
                               "source_check":status})
    result = {
        "rule_version":VERSION,"source_worklist":relative(snapshot),"source_worklist_sha256":sha256(snapshot),
        "reports":len(groups),"items":sum(counts.values()),"outcomes":dict(sorted(counts.items())),
        "proved_reports":len(entries),"proved_items":sum(len(e["item_ids"]) for e in entries),
        "publication":"preview_only","model_calls":0,"new_ocr":0,"checks":checks,"previews":entries,
    }
    write_json(destination/"screening.json",result)
    write_json(destination/"preview-manifest.json",{
        "pending_only":True,"publication":"preview_only",
        "screening_sha256":sha256(destination/"screening.json"),"runs":entries,
    })
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot",help="Frozen JSON Lines gzip with original run and item identity")
    cli.add_argument("directory",help="New output directory under the project root")
    cli.add_argument("--workers",type=int,default=8)
    cmd = cli.parse_args()
    result = prepare(local_path(cmd.snapshot),local_path(cmd.directory,must_exist=False),cmd.workers)
    print({k: v for k,v in result.items() if k not in {"checks","previews"}},flush=True)
