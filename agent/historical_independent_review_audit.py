"""Replay scoped independent-review receipts without changing report decisions."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path

from .history_claim_batch import _db
from .history_claim_projection import _fingerprint, _lineage_meta
from .luna_digest_initial import _hash
from .luna_digest_v2_contract import page_extraction_schema
from .luna_digest_v2_store import _storage_version, compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json

VERSION = "historical-independent-review-audit-v2"
_FIELDS = {k: set(page_extraction_schema()["properties"][k]["items"]["properties"])
           for k in ("facts", "views")}
_VERSIONS = ("view_guard_version", "view_repair_version", "page_field_version", "report_edition_version",
             "view_output_schema_version")


def _read(path):
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def _same(field, a, b):
    if field != "value" or a is None or b is None:
        return a == b
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return False


def _sources(runs, digest, alternate_dirs):
    archive = {}
    ancestry = {}
    failures = []
    for run, bundle, runner, model, mode, pdf in runs:
        try:
            path = local_path(bundle)
            payload, checksum = _read(path)
            if (compute_run_id(payload), payload["pdf_sha256"], _storage_version(payload), payload["model"],
                payload["admission_mode"]) != (run, digest, runner, model, mode):
                raise ValueError("bundle_identity_mismatch")
            chain = set()
            while path not in chain:
                chain.add(path)
                archive[path] = (payload, checksum)
                link = _lineage_meta(payload)
                if not link:
                    break
                path = local_path(link["parent_bundle"])
                payload, checksum = _read(path)
                if (checksum, compute_run_id(payload), payload["pdf_sha256"]) != (
                    link["parent_sha256"], link["parent_run"], digest,
                ):
                    raise ValueError("bundle_ancestry_identity_mismatch")
            ancestry[run] = chain
        except (ValueError, OSError, KeyError, TypeError) as e:
            failures.append({"run_id": run, "category": str(e) if str(e).startswith("bundle_") else type(e).__name__})
    detached = []
    for directory in alternate_dirs:
        path = directory / digest / "bundle.json"
        if path in archive:
            continue
        if not path.is_file():
            if list(path.parent.glob("stages/review-batch-*")):
                detached.append({"path": relative(path.parent), "status": "review_stage_without_immutable_bundle"})
            continue
        try:
            payload, checksum = _read(path)
            if payload["pdf_sha256"] != digest:
                raise ValueError("Detached bundle PDF SHA-256 differs")
            archive[path] = (payload, checksum)
            detached.append({"path": relative(path), "status": "same_pdf_detached_bundle"})
        except (OSError, ValueError, KeyError, TypeError):
            detached.append({"path": relative(path), "status": "detached_bundle_unproved"})
    return archive, ancestry, failures, detached


def _receipt(stage, *, marker='{"pages":', response_key="decisions"):
    req_path = stage / "request.json"
    resp_path = stage / "receipt.json"
    metadata = {"stage": relative(stage)}
    if not req_path.is_file():
        return {**metadata, "stage_status": "request_missing"}, [], {}
    request, metadata["request_file_sha256"] = _read(req_path)
    prompt = request.pop("prompt")
    request_sha = request.pop("request_sha256")
    if _hash(request) != request_sha or _hash(prompt) != request.get("prompt_sha256"):
        return {**metadata, "stage_status": "request_hash_mismatch"}, [], {}
    start = prompt.find(marker)
    if start < 0:
        return {**metadata, "stage_status": "unsupported_request_format"}, [], {}
    try:
        payload = json.loads(prompt[start:])
        assert isinstance(payload["items"], list)
    except (ValueError, KeyError, AssertionError):
        return {**metadata, "stage_status": "unsupported_request_format"}, [], {}
    metadata.update(request_sha256=request_sha, request_version=request.get("version"),
                    reviewer_model=request.get("model"), schema_sha256=request.get("schema_sha256"),
                    prompt_sha256=request.get("prompt_sha256"), simulated=request.get("simulation"))
    if not resp_path.is_file():
        return {**metadata, "stage_status": "response_missing"}, payload["items"], {}
    receipt, metadata["receipt_file_sha256"] = _read(resp_path)
    if (receipt.get("request_sha256"), receipt.get("version"), receipt.get("stage")) != (
        request_sha, request.get("version"), request.get("stage"),
    ):
        return {**metadata, "stage_status": "receipt_identity_mismatch"}, payload["items"], {}
    if receipt.get("status") != "returned":
        return {**metadata, "stage_status": "transport_receipt_failed"}, payload["items"], {}
    decisions = defaultdict(list)
    for candidate in (receipt.get("response") or {}).get(response_key, []):
        if response_key == "patches":
            decisions[candidate.get("item_id")].append({
                "response_kind": "drop_suggestion" if "drop_reason" in candidate else "patched_view_proposal",
                "proposal_sha256": _fingerprint(candidate),
            })
        else:
            decisions[candidate.get("item_id")].append({key: candidate.get(key) for key in (
                "item_id", "decision", "reason", "revision_fields",
            )})
    return {**metadata, "stage_status": "returned"}, payload["items"], decisions


def compare_request(kind, current, request_record):
    expected = _FIELDS[kind] | {"item_id", "page_number"}
    absent = sorted(expected - request_record.keys())
    disagreements = sorted(field for field in expected & request_record.keys()
                           if not _same(field, request_record[field], current.get(field)))
    evidence = current.get("evidence") or {}
    requested_evidence = request_record.get("evidence")
    full_evidence = (isinstance(requested_evidence, dict) and bool(evidence.get("bboxes"))
                     and requested_evidence == evidence)
    matched = ("matched_text" in request_record and request_record["matched_text"] == evidence.get("matched_text"))
    return {"missing_fields": absent, "different_fields": disagreements,
            "matched_text_equal": matched, "complete_evidence_equal": full_evidence}


def _stage_candidates(ancestor, current, stage, requested, decision, kind, origin, bundle):
    compared = compare_request(kind, current, requested)
    status = decision[0]["decision"] if len(decision) == 1 else None
    version_match = (stage.get("request_version") == bundle["version"] and all(
        bundle.get(field) == origin.get(field) for field in _VERSIONS
    ))
    reasons = []
    if len(decision) > 1:
        reasons.append("duplicate_response_decisions")
    if compared["missing_fields"]:
        reasons.append("request_omits_claim_fields")
    if compared["different_fields"]:
        reasons.append("request_claim_fields_differ")
    if not compared["complete_evidence_equal"]:
        reasons.append("request_lacks_exact_evidence_manifest")
    if not version_match:
        reasons.append("review_policy_or_runner_version_differs")
    if stage.get("simulated") is not False:
        reasons.append("simulation_or_unknown_transport")
    # The archived batch format has no version-pinned record of a full-candidate
    # evidence review. Even an unexpected richer payload needs a tracked policy.
    reasons.append("legacy_batch_has_no_full_candidate_review_contract")
    return {"same_current_ancestry": ancestor, "stage": stage["stage"],
            "stage_status": stage["stage_status"], "decision": status, "decisions": decision,
            "version_equal": version_match, "origin_run": compute_run_id(origin),
            "origin_review_status": None, **compared, "reuse_blockers": reasons}


def _outcome(status, matches, scoped_pending=()):
    if any(m["same_current_ancestry"] and len(m["decisions"]) > 1 for m in matches):
        return "own_response_has_conflicting_decisions" if any(
            m["same_current_ancestry"] and len({d["decision"] for d in m["decisions"]}) > 1 for m in matches
        ) else "own_response_repeats_item_decision"
    if not matches:
        if scoped_pending:
            return "scoped_patch_pending_without_independent_batch_decision"
        return "no_archived_request_for_item"
    own = [m for m in matches if m["same_current_ancestry"]]
    if status == "needs_revision":
        if any(m["decision"] == "needs_revision" for m in own):
            return "own_revision_decision"
        if any(m["decision"] == "rejected" for m in own):
            return "own_reject_differs_from_current_revision"
        return "revision_without_matching_own_decision"
    if any(m["stage_status"] == "returned" and not m["decisions"] for m in own):
        return "own_returned_request_omits_item_decision"
    if any(m["stage_status"] != "returned" for m in own):
        return "own_review_transport_or_archive_gap"
    return "review_required_without_matching_own_omission"


def _jobs(path, completed, alternate_dirs):
    with closing(_db(path, readonly=True)) as conn:
        shas = conn.execute("SELECT DISTINCT sha FROM items WHERE excluded_r3=0 ORDER BY sha")
        for (digest,) in shas:
            if digest not in completed:
                yield digest, conn.execute("""
                    SELECT run_id,kind,item_id,status,row FROM items WHERE sha=? AND excluded_r3=0 ORDER BY run_id,kind,item_id
                """, (digest,)).fetchall(), conn.execute("""
                    SELECT run_id,bundle_path,runner_version,model,admission,pdf_path FROM runs WHERE sha=? ORDER BY run_id
                """, (digest,)).fetchall(), alternate_dirs


def _audit(job):
    digest, items, runs, alternate_dirs = job
    bundle_by_run = {run: local_path(path, must_exist=False) for run, path, *_ in runs}
    archive, ancestry, failures, detached = _sources(runs, digest, alternate_dirs)
    requested_items = defaultdict(list)
    stage_details = []
    scoped_patches = defaultdict(list)
    wanted = {iid for _, _, iid, _, _ in items}
    for path, (payload, checksum) in sorted(archive.items()):
        for stage in sorted(path.parent.glob("stages/review-batch-*")):
            try:
                details, records, decisions = _receipt(stage)
            except (OSError, ValueError, KeyError, TypeError) as e:
                details, records, decisions = {"stage": relative(stage), "stage_status": type(e).__name__}, [], {}
            details.update(bundle_sha256=checksum, bundle_path=relative(path))
            stage_details.append(details)
            for record in records:
                iid = record.get("item_id")
                if iid in wanted:
                    requested_items[iid].append((path, payload, details, record, decisions.get(iid, [])))
        scoped_outcomes = {o["item_id"]: o for o in payload.get("view_patch_outcomes", []) if o["item_id"] in wanted}
        patch_stage = path.parent / "stages" / "view-patch-0"
        if scoped_outcomes and patch_stage.is_dir():
            details, records, proposals = _receipt(patch_stage, marker='{"items":', response_key="patches")
            inputs = {record["item_id"] for record in records}
            for iid, outcome in scoped_outcomes.items():
                scoped_patches[iid].append({"bundle_path": relative(path), "archived_outcome": outcome,
                    "stage": details, "item_in_request": iid in inputs, "proposals": proposals.get(iid, [])})
    results = []
    for run, kind, iid, status, raw in items:
        row = json.loads(raw)
        path = bundle_by_run.get(run)
        origin = archive.get(path)
        matches = []
        if origin:
            current_bundle = origin[0]
            for review_path, source, stage, request, with_decisions in requested_items[iid]:
                if request.get("item_type") != kind.removesuffix("s"):
                    continue
                result = _stage_candidates(review_path in ancestry.get(run, ()), row, stage, request,
                                           with_decisions, kind, source, current_bundle)
                result["origin_review_status"] = next(
                    (item.get("review_status") for item in source.get(kind, []) if item["item_id"] == iid), None
                )
                matches.append(result)
        own_patch = [p for p in scoped_patches[iid]
                     if local_path(p["bundle_path"], must_exist=False) in ancestry.get(run, ())
                     and p["archived_outcome"].get("status") == "pending" and p["item_in_request"]
                     and p["stage"].get("stage_status") == "returned"]
        outcome = _outcome(status, matches, own_patch) if origin else "current_bundle_unproved"
        own_decisions = [m["decision"] for m in matches if m["same_current_ancestry"] and m["decision"]]
        another_verified = [m for m in matches if not m["same_current_ancestry"] and m["decision"] == "verified"]
        results.append({"version": VERSION, "pdf_sha256": digest, "run_id": run, "kind": kind, "item_id": iid,
                        "current_status": status, "current_reason": row.get("review_reason"),
                        "current_row_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                        "outcome": outcome, "matches": matches, "own_decisions": own_decisions,
                        "own_scoped_patches": own_patch, "other_archived_verified_decisions": len(another_verified),
                        "reusable_approval": False})
    return digest, {"archives": len(archive), "source_failures": failures, "detached": detached,
                    "stages": stage_details}, results


def audit(directory, workers):
    worklist = directory / "review-worklist.sqlite"
    snapshot = read_json(directory / "snapshot.json")
    pinned_sha = sha256(worklist)
    if pinned_sha != snapshot["worklist_sha256"]:
        raise ValueError("Pinned independent worklist changed")
    deps = {"version": VERSION, "worklist_sha256": pinned_sha, "rules": {
        name: sha256(Path(__file__).with_name(name)) for name in (
            "historical_independent_review_audit.py", "luna_digest_initial.py", "luna_digest_v2_contract.py",
            "history_claim_projection.py", "luna_digest_v2_store.py",
        )}}
    base = ROOT / "data" / "digest_v2"
    alternate_dirs = tuple(sorted(p for root in (base, base / "daily") for p in root.glob("luna-digest-v2*") if p.is_dir()))
    deps["candidate_archive_roots"] = [relative(path) for path in alternate_dirs]
    meta = directory / "dependencies-v2.json"
    if meta.is_file():
        if read_json(meta) != deps:
            raise ValueError("Review audit dependencies changed")
    else:
        write_json(meta, deps)
    with closing(_db(directory / "receipt-audit-v2.sqlite")) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS reports(sha TEXT PRIMARY KEY, archive TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS items(run_id TEXT NOT NULL,kind TEXT NOT NULL,item_id TEXT NOT NULL,
                outcome TEXT NOT NULL, receipt TEXT NOT NULL,receipt_sha256 TEXT NOT NULL,PRIMARY KEY(run_id,kind,item_id));
        """)
        completed = {r[0] for r in conn.execute("SELECT sha FROM reports")}
        with ProcessPoolExecutor(max_workers=workers) as workers_pool:
            for index,(digest, archive, records) in enumerate(workers_pool.map(
                _audit, _jobs(worklist, completed, alternate_dirs), buffersize=workers * 4,
            ), 1):
                with conn:
                    conn.execute("INSERT INTO reports VALUES(?,?)", (digest, json.dumps(archive)))
                    conn.executemany("INSERT INTO items VALUES(?,?,?,?,?,?)", (
                        (row["run_id"],row["kind"],row["item_id"],row["outcome"],
                         json.dumps(row, ensure_ascii=False),_fingerprint(row)) for row in records
                    ))
                if index % 500 == 0:
                    print(index + len(completed), "reports checked", flush=True)
        conn.execute("ATTACH DATABASE ? AS pinned", (f"file:{worklist}?mode=ro",))
        outcome_counts = Counter()
        stages = Counter()
        blockers = Counter()
        alternates = Counter()
        chain = hashlib.sha256()
        for expected in conn.execute("""
            SELECT p.run_id,p.kind,p.item_id,p.row,a.receipt,a.receipt_sha256
            FROM pinned.items p LEFT JOIN items a USING(run_id,kind,item_id)
            WHERE NOT p.excluded_r3 ORDER BY p.run_id,p.kind,p.item_id
        """):
            run, kind, item, raw, record, digest = expected
            stored = json.loads(record)
            if (_fingerprint(stored) != digest or hashlib.sha256(raw.encode()).hexdigest() != stored["current_row_sha256"]
                    or (run,kind,item) != (stored["run_id"],stored["kind"],stored["item_id"])):
                raise ValueError("Review receipt does not reproduce the worklist identity")
            outcome_counts[(kind, stored["current_status"], stored["outcome"])] += 1
            reasons = {b for m in stored["matches"] for b in m["reuse_blockers"]}
            blockers.update(reasons)
            if stored["other_archived_verified_decisions"]:
                alternates[(kind,stored["current_status"])] += 1
            chain.update(digest.encode("ascii"))
        expected_count = sum(r["items"] for r in snapshot["counts"] if not r["excluded_r3"])
        if expected_count != sum(outcome_counts.values()):
            raise ValueError("Review receipt coverage differs from the pinned membership")
        reports = 0
        source_failures = 0
        detached = Counter()
        for (raw,) in conn.execute("SELECT archive FROM reports"):
            archive = json.loads(raw)
            stages.update(s["stage_status"] for s in archive["stages"])
            source_failures += len(archive["source_failures"])
            detached.update(s["status"] for s in archive["detached"])
            reports += 1
        summary = {"version":VERSION,"items":expected_count,"reports":reports,
                   "r3_members_skipped":snapshot["items"]-expected_count,"source_failures":source_failures,
                   "outcomes":[{"kind":k,"status":s,"outcome":o,"items":n} for (k,s,o),n in sorted(outcome_counts.items())],
                   "stage_statuses":dict(stages),"reuse_blockers":dict(blockers),
                   "other_verified_by_kind_status":[{"kind":k,"status":s,"items":n} for (k,s),n in sorted(alternates.items())],
                   "detached_archive_statuses":dict(detached),
                   "reusable_approvals":0,"ordered_receipt_sha256":chain.hexdigest()}
        write_json(directory / "summary-v2.json", summary)
        print(summary, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--workers", type=int, default=24)
    args = parser.parse_args()
    audit(local_path(args.directory, must_exist=False), args.workers)
