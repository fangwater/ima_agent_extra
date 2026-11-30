"""Deterministic, zero-model worklist packets for independently registered omissions.

This module prepares immutable, bounded review context. It never repairs a
candidate, resolves an omission, or grants admission.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

import pymupdf

from .report_digest_coverage import quote_locations, verify_coverage_summary
from .report_digest_review import validate_semantic_review
from .luna_digest_tools import PdfEvidenceTools, MAX_MANIFEST_PAGES, MAX_TEXT_CHARS_PER_PAGE

VERSION = "luna-digest-omission-worklist-v1"
ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra").resolve()
DEPENDENCIES = ("agent/luna_digest_omissions.py", "agent/report_digest_review.py",
                "agent/report_digest_coverage.py", "agent/luna_digest_tools.py",
                "agent/report_digest_measure.py", "agent/report_digest_raw_state.py",
                "agent/report_digest_relation.py", "agent/report_digest_assertion_role.py",
                "agent/report_digest_native_mentions.py", "agent/storage.py", "config/taxonomy/v2.json")
MAX_NATIVE_CHARS = 1_500_000
DEFAULT_PACKET_CHARS = 30_000


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _dump(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _inside(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(ROOT):
        raise ValueError("All worklist inputs and outputs must stay on the project NVMe root")
    return resolved


def _dependency_hashes():
    return {**{name: _sha(ROOT / name) for name in DEPENDENCIES},
            "runtime:pymupdf": str(getattr(pymupdf, "VersionBind", getattr(pymupdf, "__version__", "unknown")))}


def _line_context(text: str, start: int, end: int):
    rows = []
    offset = 0
    raw_lines = text.splitlines(keepends=True)
    for index, raw in enumerate(raw_lines, 1):
        content = raw.rstrip("\r\n")
        line_end = offset + len(content)
        if content.strip():
            rows.append({"line_number": index, "text": content,
                         "overlaps_match": offset < end and line_end > start})
        offset += len(raw)
    matched = [i for i, row in enumerate(rows) if row["overlaps_match"]]
    selected = {i for hit in matched for i in (hit - 1, hit, hit + 1) if 0 <= i < len(rows)}
    return [row for i, row in enumerate(rows) if i in selected]


def _match_quotes(text: str, quotes: list[str]):
    out = []
    for quote_index, quote in enumerate(quotes):
        locations = quote_locations(text, quote)
        out.append({"quote_index": quote_index, "quote": quote,
                    "matches": [{**loc, "native_source_lines": _line_context(text, loc["original_start"], loc["original_end"])}
                                for loc in locations]})
    return out


def _page_overlap(a, b):
    return a["normalized_start"] < b["normalized_end"] and a["normalized_end"] > b["normalized_start"]


def _related(candidate, native, coverage, omission):
    page = omission["page_number"]
    text = native[page - 1]["text"]
    omission_spans = [loc for quote in omission["quotes"] for loc in quote_locations(text, quote)]
    unit_rows = [row for row in coverage["record"]["units"] if row["unit_id"] in {
        unit["unit_id"] for unit in coverage["source_units"] if unit["page_number"] == page and
        any(_page_overlap(loc, unit) for loc in omission_spans)}]
    related_claim_ids = {ident for row in unit_rows for ident in row["claim_ids"]}
    evidence_by_id = {e["id"]: e for e in candidate["evidence"]}
    claims = {c["id"]: c for c in candidate["claims"]}
    # Also bind claims whose own evidence overlaps an omission quote, even if
    # its source unit was explicitly marked omitted.
    for claim in candidate["claims"]:
        if any(evidence_by_id.get(ref, {}).get("page_number") == page and
               any(_page_overlap(span, match) for span in quote_locations(text, evidence_by_id[ref].get("quote", ""))
                   for match in omission_spans) for ref in claim.get("evidence_ids", [])):
            related_claim_ids.add(claim["id"])
    claim_rows = [claims[key] for key in sorted(related_claim_ids)]
    evidence_ids = {ref for claim in claim_rows for ref in claim.get("evidence_ids", [])}
    evidence_ids |= {ref for row in unit_rows for ident in row["claim_ids"] if ident in claims
                     for ref in claims[ident].get("evidence_ids", [])}
    evidence = [evidence_by_id[key] for key in sorted(evidence_ids) if key in evidence_by_id]
    mention_ids = {ref for claim in claim_rows for ref in claim.get("subject_mention_ids", []) + claim.get("metric_mention_ids", []) + claim.get("attribution_mention_ids", [])}
    mentions = [m for m in candidate.get("mentions", []) if m["id"] in mention_ids]
    sources_by_id = {s["id"]: s for s in candidate.get("sources", [])}
    source_ids = {ref for claim in claim_rows for ref in claim.get("source_ids", [])}
    # Overlapping source evidence is contextual source-role material too.
    for source in candidate.get("sources", []):
        if any(evidence_by_id.get(ref, {}).get("page_number") == page and
               any(_page_overlap(span, match) for span in quote_locations(text, evidence_by_id[ref].get("quote", ""))
                   for match in omission_spans) for ref in source.get("evidence_ids", [])):
            source_ids.add(source["id"])
    sources = [sources_by_id[key] for key in sorted(source_ids) if key in sources_by_id]
    for source in sources:
        evidence_ids.update(source.get("evidence_ids", []))
        for key in ("producer_mention_ids", "intermediary_mention_ids", "cited_source_mention_ids", "dataset_mention_ids"):
            mention_ids.update(source.get(key, []))
    mentions = [m for m in candidate.get("mentions", []) if m["id"] in mention_ids]
    for mention in mentions:
        evidence_ids.update(mention.get("evidence_ids", []))
    evidence = [evidence_by_id[key] for key in sorted(evidence_ids) if key in evidence_by_id]
    return {"source_coverage_units": unit_rows, "existing_claims": claim_rows,
            "existing_mentions": mentions, "existing_sources": sources,
            "bound_evidence": evidence,
            "relationship_note": "Related items are contextual overlap/same-source-unit references. They are not proof that the omission is duplicate or resolved."}


def _blocker_backlog(review_validation, coverage):
    review_rows = []
    review = review_validation["_review"]
    for item in review.get("claims", []):
        if item["decision"] != "accept":
            review_rows.append({"kind": "claim_review", "claim_id": item["claim_id"],
                                "decision": item["decision"], "severity": "blocking",
                                "reason": "Independent semantic review did not accept this claim."})
        for issue in item.get("issues", []):
            if issue["severity"] == "blocking": review_rows.append({"kind": "claim_review", "claim_id": item["claim_id"], **issue})
    for item in review.get("sources", []):
        if item["decision"] != "accept":
            review_rows.append({"kind": "source_role_review", "source_id": item["source_id"],
                                "decision": item["decision"], "severity": "blocking",
                                "reason": "Independent source-role review did not accept this source."})
        for issue in item.get("issues", []):
            if issue["severity"] == "blocking": review_rows.append({"kind": "source_role_review", "source_id": item["source_id"], **issue})
    for issue in review.get("document_issues", []):
        if issue["severity"] == "blocking": review_rows.append({"kind": "document_review", **issue})
    coverage_rows = [row for row in coverage.get("blocking_issues", []) if row.get("kind") != "document_omission"]
    return {"semantic_review_blockers": review_rows, "coverage_and_structure_blockers": coverage_rows,
            "notice": "Non-omission blockers remain separately pending; this worklist does not clear or downgrade them."}


def _existing_job(job: Path, inputs: dict, dependencies: dict, options: dict):
    manifest_path = job / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("Job directory contains artifacts without a committed manifest; refusing to rewrite")
    integrity_path = job / "manifest.sha256"
    if not integrity_path.is_file() or integrity_path.read_text(encoding="ascii").strip() != _sha(manifest_path):
        raise ValueError("Existing worklist manifest changed")
    manifest = _json(manifest_path)
    if manifest.get("inputs") != inputs or manifest.get("dependencies") != dependencies or manifest.get("options") != options:
        raise ValueError("Existing job is bound to changed inputs, options, or code/rules dependencies")
    for rel, digest in manifest.get("artifacts", {}).items():
        path = job / rel
        if Path(rel).is_absolute() or ".." in Path(rel).parts or path.is_symlink() or not path.resolve(strict=False).is_relative_to(job):
            raise ValueError("Existing worklist artifact path escaped the job: " + rel)
        if not path.is_file() or _sha(path) != digest:
            raise ValueError("Existing worklist artifact changed: " + rel)
    if any(p.is_symlink() for p in job.rglob("*")):
        raise ValueError("Existing worklist contains a symlink artifact")
    actual = {p.relative_to(job).as_posix() for p in job.rglob("*") if p.is_file() and p.name not in {".prepare.lock", "manifest.json", "manifest.sha256"}}
    if actual != set(manifest.get("artifacts", {})):
        raise ValueError("Existing worklist artifact set changed")
    return {"version": VERSION, "task_count": manifest["task_count"],
            "pending_task_count": manifest["pending_task_count"], "model_calls": 0,
            "reused": True, "manifest": str(manifest_path)}


def prepare(candidate_path, document_path, pdf_path, review_path, coverage_path, job_dir,
            *, max_packet_chars=DEFAULT_PACKET_CHARS):
    """Prepare deterministic omission packets and pending blocker backlog."""
    paths = [_inside(Path(p)) for p in (candidate_path, document_path, pdf_path, review_path, coverage_path)]
    candidate_path, document_path, pdf_path, review_path, coverage_path = paths
    requested_job = Path(job_dir).absolute()
    resolved_parent = requested_job.parent.resolve(strict=False)
    if not resolved_parent.is_relative_to(ROOT):
        raise ValueError("Job output must stay on the project NVMe root")
    resolved_parent.mkdir(parents=True, exist_ok=True)
    if requested_job.exists() or requested_job.is_symlink():
        job = requested_job.resolve(strict=True)
        if not job.is_relative_to(ROOT) or not job.is_dir():
            raise ValueError("Existing job output must be a directory inside the project NVMe root")
    else:
        job = resolved_parent / requested_job.name
        job.mkdir(parents=True, exist_ok=True)
        job = job.resolve(strict=True)
    if not job.is_relative_to(ROOT):
        raise ValueError("Job output must stay on the project NVMe root")
    if isinstance(max_packet_chars, bool) or not isinstance(max_packet_chars, int) or max_packet_chars < 100:
        raise ValueError("max_packet_chars must be an integer >= 100")
    inputs = {name: _sha(path) for name, path in zip(("candidate", "document", "pdf", "review", "coverage"), paths)}
    dependencies = _dependency_hashes()
    options = {"max_packet_chars": max_packet_chars}
    lock_path = job / ".prepare.lock"
    if lock_path.is_symlink():
        raise ValueError("Job lock must not be a symlink")
    with lock_path.open("a+") as lock:
        try: fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc: raise ValueError("Another worklist preparation holds the job lock") from exc
        if (job / "manifest.json").exists(): return _existing_job(job, inputs, dependencies, options)
        if any(p.name != ".prepare.lock" for p in job.iterdir()):
            raise ValueError("Job directory is not empty and has no committed manifest; refusing to rewrite")
        stage = job / (".building-" + uuid.uuid4().hex)
        stage.mkdir()
        try:
            candidate, document, review, summary = map(_json, (candidate_path, document_path, review_path, coverage_path))
            with pymupdf.open(pdf_path) as source_pdf:
                page_count = len(source_pdf)
            review_result = validate_semantic_review(candidate, review, page_count=page_count)
            review_id = review_result["review_id"]
            with pymupdf.open(pdf_path) as pdf:
                if len(pdf) > MAX_MANIFEST_PAGES: raise ValueError("PDF exceeds bounded physical page count")
                native = [{"page_number": i + 1, "text": page.get_text("text", sort=True)} for i, page in enumerate(pdf)]
            if document.get("page_count") is not None and document["page_count"] != len(native):
                raise ValueError("Document JSON physical page count differs from source PDF")
            if sum(len(p["text"]) for p in native) > MAX_NATIVE_CHARS or any(len(p["text"]) > MAX_TEXT_CHARS_PER_PAGE for p in native):
                raise ValueError("PDF native text exceeds bounded document/page size")
            coverage = verify_coverage_summary(candidate, native, summary, review_id=review_id,
                                               reviewer=review["reviewer"], pdf_path=pdf_path)
            document_hashes = [document[key] for key in ("pdf_sha256", "sha256") if key in document]
            if not document_hashes or any(value != inputs["pdf"] for value in document_hashes):
                raise ValueError("Document JSON identifies a different PDF")
            if document.get("run_id") is not None and str(document["run_id"]) != str(candidate["run_id"]):
                raise ValueError("Document JSON run identity differs from candidate")
            omissions = coverage["record"]["omissions"]
            ids = [o["omission_id"] for o in omissions]
            if len(ids) != len(set(ids)): raise ValueError("Unknown/duplicate omission references")
            referenced_pages = sorted({o["page_number"] for o in omissions})
            resources = stage / "resources"
            tools = PdfEvidenceTools(pdf_path, inputs["pdf"], resources)
            tools.manifest()  # Applies the evidence tool's per-page block/text limits across the full PDF.
            page_images = {}
            for page in referenced_pages:
                image = tools.get_region(page, [0, 0, 1, 1], context_blocks=0)["image"]
                page_images[str(page)] = {**image, "path": "resources/" + image["path"]}
            tasks = []
            for omission in omissions:
                page_text = native[omission["page_number"] - 1]["text"]
                quote_matches = _match_quotes(page_text, omission["quotes"])
                page_unit_ids = {u["unit_id"] for u in coverage["source_units"] if u["page_number"] == omission["page_number"]}
                task_identity = json.dumps({"version": VERSION, "inputs": inputs, "dependencies": dependencies,
                                            "omission_id": omission["omission_id"]}, sort_keys=True, separators=(",", ":"))
                task = {"task_id": "omit-" + hashlib.sha256(task_identity.encode()).hexdigest()[:20],
                        "omission_id": omission["omission_id"], "status": "pending_semantics", "resolved": False,
                        "admission_allowed": False, "page_number": omission["page_number"],
                        "kind": omission["kind"], "subject": omission["subject"], "metric": omission["metric"],
                        "issue": omission["issue"], "quotes": omission["quotes"],
                        "quote_matches": quote_matches,
                        "page_image": page_images[str(omission["page_number"])],
                        **_related(candidate, native, coverage, omission),
                        "chart_context_rule": "Review visual evidence from the shared full-page screenshot; do not infer precise chart values from pixels or this packet.",
                        "ambiguity_flags": {"quote_has_repeated_locations": any(len(q["matches"]) > 1 for q in quote_matches),
                                            "quote_match_missing": any(not q["matches"] for q in quote_matches),
                                            "page_has_unreadable_coverage_blocker": any(row.get("kind") in {"source_unit", "visual_page"} and row.get("disposition") == "unreadable" and (row.get("page_number") == omission["page_number"] or row.get("unit_id") in page_unit_ids) for row in coverage.get("blocking_issues", [])),
                                            "visual_coverage_blocker_present": any(row.get("kind") == "visual_page" and row.get("page_number") == omission["page_number"] for row in coverage.get("blocking_issues", []))},
                        "decision": None, "completion": None}
                task["packet_budget"] = max_packet_chars
                task["packet_chars"] = 0
                encoded_len = len(json.dumps(task, ensure_ascii=False, separators=(",", ":")))
                if encoded_len > max_packet_chars:
                    task.update(status="blocked_context_budget", block_reason="context_budget", context_budget_blocked=True,
                                full_context_retained_in_host_artifacts=True)
                for _ in range(4):
                    actual_len = len(json.dumps(task, ensure_ascii=False, separators=(",", ":")))
                    if task["packet_chars"] == actual_len: break
                    task["packet_chars"] = actual_len
                    if actual_len > max_packet_chars and task["status"] == "pending_semantics":
                        task.update(status="blocked_context_budget", block_reason="context_budget", context_budget_blocked=True,
                                    full_context_retained_in_host_artifacts=True)
                task["packet_chars"] = len(json.dumps(task, ensure_ascii=False, separators=(",", ":")))
                tasks.append(task)
            backlog = _blocker_backlog({**review_result, "_review": review}, coverage)
            # Host-held input copies keep over-budget contexts available without
            # putting oversized content into a future model packet.
            (stage / "inputs").mkdir(parents=True, exist_ok=True)
            for name, path in zip(("candidate.json", "document.json", "source.pdf", "review.json", "coverage-summary.json"), paths):
                shutil.copyfile(path, stage / "inputs" / name)
            _dump(stage / "tasks.json", {"version": VERSION, "tasks": tasks})
            _dump(stage / "native-pages.json", {"pdf_sha256": inputs["pdf"], "pages": native,
                                                  "text_extraction": "pymupdf page.get_text('text', sort=True)"})
            _dump(stage / "blocker-backlog.json", backlog)
            artifact_hashes = {}
            for path in sorted(p for p in stage.rglob("*") if p.is_file()):
                artifact_hashes[path.relative_to(stage).as_posix()] = _sha(path)
            if inputs != {name: _sha(path) for name, path in zip(("candidate", "document", "pdf", "review", "coverage"), paths)}:
                raise ValueError("An input changed while preparing the omission worklist")
            if dependencies != _dependency_hashes(): raise ValueError("A code/rules dependency changed during preparation")
            manifest = {"version": VERSION, "inputs": inputs, "dependencies": dependencies,
                        "options": options, "task_count": len(tasks), "pending_task_count": sum(t["status"] == "pending_semantics" for t in tasks),
                        "blocked_context_budget_count": sum(t["status"] == "blocked_context_budget" for t in tasks),
                        "model_calls": 0, "admission_allowed": False, "omissions_resolved": False,
                        "artifacts": artifact_hashes}
            _dump(stage / "manifest.json", manifest)
            (stage / "manifest.sha256").write_text(_sha(stage / "manifest.json") + "\n", encoding="ascii")
            for path in sorted(stage.iterdir(), key=lambda p: p.name in {"manifest.json", "manifest.sha256"}):
                if path.name not in {"manifest.json", "manifest.sha256"}: os.replace(path, job / path.name)
            os.replace(stage / "manifest.sha256", job / "manifest.sha256")
            os.replace(stage / "manifest.json", job / "manifest.json")
            stage.rmdir()
            return {"version": VERSION, "task_count": len(tasks), "model_calls": 0,
                    "reused": False, "manifest": str(job / "manifest.json")}
        except Exception:
            shutil.rmtree(stage, ignore_errors=True)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate_json"); parser.add_argument("document_json"); parser.add_argument("source_pdf")
    parser.add_argument("independent_review_json"); parser.add_argument("coverage_summary_json"); parser.add_argument("job_dir")
    parser.add_argument("--max-packet-chars", type=int, default=DEFAULT_PACKET_CHARS)
    args = parser.parse_args(argv)
    result = prepare(args.candidate_json, args.document_json, args.source_pdf,
                     args.independent_review_json, args.coverage_summary_json, args.job_dir,
                     max_packet_chars=args.max_packet_chars)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
