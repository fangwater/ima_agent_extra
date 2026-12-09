"""Independently replay archived response omissions and conflicting dispositions."""

import argparse
from collections import Counter
from contextlib import closing
from functools import cache
import hashlib
import json

import pymupdf

from .historical_independent_review_audit import _receipt
from .history_claim_batch import _db
from .history_claim_projection import _fingerprint
from .luna_digest_v2_router import normalize_binding_text
from .paths import local_path, read_json, relative, sha256, write_json
from .prepare import _bbox


@cache
def _replay_stage(path):
    return _receipt(local_path(path, must_exist=False))


def _physical_source(row, pdf, digest):
    if sha256(pdf) != digest:
        raise ValueError("Conflict PDF differs from the pinned source")
    binding = row.get("evidence") or {}
    normalized = normalize_binding_text(binding.get("matched_text") or "")
    if not normalized or binding.get("page_number") != row["page_number"]:
        return {"status": "no_exact_anchored_text"}
    with pymupdf.open(pdf) as document:
        page = document[row["page_number"] - 1]
        exact = [{"text": block[4], "bbox": _bbox(block[:4], page)}
                 for block in page.get_text("blocks", sort=False)
                 if block[6] == 0 and normalize_binding_text(block[4]) == normalized]
    verified = [match for match in exact if match["bbox"] in binding.get("bboxes", [])]
    return {"status": "source_text_and_coordinates_reproduced" if len(verified) == 1 else "source_geometry_unproved",
            "page": row["page_number"], "physical_matches": exact,
            "archived_evidence_sha256": _fingerprint(binding), "view_horizon_text": row.get("horizon_text"),
            "view_horizon_bucket": row.get("horizon_bucket")}


def replay(directory):
    counts = Counter()
    annotations = Counter()
    stream = hashlib.sha256()
    exceptions = []
    with closing(_db(directory / "receipt-audit-v2.sqlite", readonly=True)) as conn:
        conn.execute("ATTACH DATABASE ? AS w", (f"file:{directory / 'review-worklist.sqlite'}?mode=ro",))
        for packed, digest, raw, pdf in conn.execute("""
            SELECT a.receipt,a.receipt_sha256,i.row,r.pdf_path
            FROM items a JOIN w.items i USING(run_id,kind,item_id) JOIN w.runs r USING(run_id)
            WHERE a.outcome IN ('own_returned_request_omits_item_decision','own_response_has_conflicting_decisions')
            ORDER BY a.run_id,a.kind,a.item_id
        """):
            record, row = json.loads(packed), json.loads(raw)
            if _fingerprint(record) != digest or hashlib.sha256(raw.encode()).hexdigest() != record["current_row_sha256"]:
                raise ValueError("Original receipt finding differs from its audited row")
            markers = []
            for m in record["matches"]:
                if not m["same_current_ancestry"] or m["stage_status"] != "returned":
                    continue
                meta, candidates, decisions = _replay_stage(m["stage"])
                if meta["stage_status"] != "returned":
                    raise ValueError("Recorded independent batch no longer replays")
                requested = [c for c in candidates if c.get("item_id") == record["item_id"]]
                actual = decisions.get(record["item_id"], [])
                if not requested or actual != m["decisions"]:
                    raise ValueError("Archived item membership or exact decision changed")
                markers.append({"request_sha256": meta["request_sha256"], "receipt_file_sha256": meta["receipt_file_sha256"],
                                "requested_item_count": len(requested), "statuses": [a["decision"] for a in actual]})
            if not markers:
                raise ValueError("No own archived review stage reproduced")
            outcome = record["outcome"]
            counts[outcome] += 1
            entry = {"run_id":record["run_id"], "item_id":record["item_id"], "audit_sha256":digest, "stages":markers}
            if outcome == "own_returned_request_omits_item_decision":
                if not any(not m["statuses"] for m in markers):
                    raise ValueError("Recorded review omission no longer reproduces")
                annotations[(record["kind"], (row.get("evidence") or {}).get("source_kind"))] += 1
            else:
                if not any(len(set(m["statuses"])) >= 2 for m in markers):
                    raise ValueError("Recorded conflicting response no longer reproduces")
                entry["physical_source"] = _physical_source(row, local_path(pdf), record["pdf_sha256"])
                exceptions.append(entry)
            stream.update(_fingerprint(entry).encode("ascii"))
        detached = []
        for sha, raw in conn.execute("SELECT sha,archive FROM reports ORDER BY sha"):
            for archive in json.loads(raw)["detached"]:
                if archive["status"] != "review_stage_without_immutable_bundle":
                    continue
                path = local_path(archive["path"], must_exist=False)
                route = local_path(path / "route.json")
                if read_json(route)["pdf_sha256"] != sha:
                    raise ValueError("Detached request route source differs")
                expected = {iid for (iid,) in conn.execute("SELECT item_id FROM w.items WHERE sha=? AND NOT excluded_r3", (sha,))}
                stages = []
                for stage in sorted(path.glob("stages/review-batch-*")):
                    meta, records, decisions = _replay_stage(relative(stage))
                    matches = {r["item_id"] for r in records} & expected
                    stages.append({**meta, "requested_item_count":len(records), "matching_pending_ids":sorted(matches),
                                   "matching_decisions":{i:decisions.get(i, []) for i in sorted(matches)}})
                detached.append({"pdf_sha256":sha,"route_sha256":sha256(route),"stage_archive":relative(path),"stages":stages})
    summary = {"replayed":dict(counts),
               "omissions_by_evidence":[{"kind":k,"source_kind":s,"items":n} for (k,s),n in sorted(annotations.items())],
               "conflicts":exceptions, "detached":detached, "ordered_replay_sha256":stream.hexdigest()}
    write_json(directory / "findings-replay.json", summary)
    print(dict(counts), len(detached), [e["physical_source"]["status"] for e in exceptions], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    args = parser.parse_args()
    replay(local_path(args.directory, must_exist=False))
