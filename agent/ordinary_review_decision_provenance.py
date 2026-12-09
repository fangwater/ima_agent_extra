"""Trace a verified item back to its unique original ordinary review decision."""

import json
import re

from .history_claim_projection import _archived_route, _lineage_meta
from .luna_digest_initial import _hash
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256

VERSION = "ordinary-review-decision-provenance-v1"
_STAGE = re.compile(r"review-batch-(\d+)")


def _row(bundle, kind, item_id):
    matches = [row for row in bundle[kind] if row["item_id"] == item_id]
    if len(matches) != 1:
        raise ValueError("Review item identity does not reproduce in the bundle")
    return matches[0]


def _lineage(path, bundle, kind, item_id):
    """Follow exact parent hashes and exclude a later decision about the selected item."""
    original = _row(bundle, kind, item_id)
    digest = bundle["pdf_sha256"]
    seen = set()
    lineage = []
    while path not in seen:
        seen.add(path)
        receipt = {"path": relative(path), "sha256": sha256(path), "run_id": compute_run_id(bundle)}
        prior = _lineage_meta(bundle)
        lineage.append(receipt)
        if not prior:
            return path, bundle, lineage
        if any(item_id in (prior.get(key) or ()) for key in ("fact_ids", "item_ids", "proofs")):
            raise ValueError("A later projection addressed the selected review item")
        path = local_path(prior["parent_bundle"])
        bundle = read_json(path)
        if (
            sha256(path) != prior["parent_sha256"] or compute_run_id(bundle) != prior["parent_run"]
            or bundle["pdf_sha256"] != digest
            or _row(bundle, kind, item_id) != original
        ):
            raise ValueError("The review item or parent bundle changed along its lineage")
    raise ValueError("Review bundle ancestry contains a cycle")


def _verified_request(path):
    request_path = path / "request.json"
    request = read_json(request_path)
    prompt = request.pop("prompt")
    request_hash = request.pop("request_sha256")
    if request.get("simulation") or request.get("prompt_sha256") != _hash(prompt) or _hash(request) != request_hash:
        raise ValueError("Ordinary request differs from its recorded envelope")
    marker = prompt.rpartition("Input JSON follows:")
    if not marker[1]:
        raise ValueError("Missing ordinary review request context")
    context = json.loads(marker[2])
    return request, request_hash, request_path, context


def _review_request(row, directory, base_bundle):
    addressed, other = [], []
    for stage in sorted(directory.glob("stages/*")):
        req = stage / "request.json"
        if not req.is_file():
            continue
        request_data = read_json(req)
        prompt = request_data.get("prompt") or ""
        # A later patch, separate independent review, or another receipt
        # mentioning this exact item is a reason to leave the state unchanged.
        if row["item_id"] not in prompt:
            continue
        stage_number = _STAGE.fullmatch(stage.name)
        if not stage_number:
            other.append(relative(req))
            continue
        request, request_hash, request_path, context = _verified_request(stage)
        if request.get("stage") != f"review_batch_{stage_number[1]}" or request.get("version") != base_bundle["version"]:
            raise ValueError("Review request stage differs from the original run")
        items = [item for item in context.get("items", ()) if item.get("item_id") == row["item_id"]]
        if len(items) != 1:
            raise ValueError("The original review request did not address this item exactly once")
        item, = items
        if not {"item_id", "item_type", "page_number", "quote", "matched_text"} <= item.keys() or any(
            item[key] != row.get(key) for key in item.keys() & row.keys() if key != "matched_text"
        ):
            raise ValueError("The reviewed fields differ from the preserved extracted fields")
        evidence = row["evidence"]
        if item["matched_text"] != evidence["matched_text"] or evidence["page_number"] != row["page_number"]:
            raise ValueError("The review source differs from the preserved page evidence")
        matching_context = [page for page in context.get("pages", ()) if page.get("page_number") == row["page_number"]]
        if len(matching_context) != 1:
            raise ValueError("The ordinary review context does not contain the original page")
        receipt_path = stage / "receipt.json"
        receipt = read_json(receipt_path)
        if receipt.get("status") != "returned" or receipt.get("request_sha256") != request_hash:
            raise ValueError("The ordinary review receipt is not bound to the unique request")
        decisions = [decision for decision in (receipt.get("response") or {}).get("decisions", ())
                     if decision.get("item_id") == row["item_id"]]
        if not decisions:
            raise ValueError("No decision for the originally reviewed item")
        addressed.append({
            "stage": request["stage"], "request": relative(request_path), "request_sha256": request_hash,
            "request_file_sha256": sha256(request_path), "receipt": relative(receipt_path),
            "receipt_file_sha256": sha256(receipt_path), "decisions": decisions,
        })
    if len(addressed) != 1 or other:
        raise ValueError("The original ordinary review does not have exclusive decision provenance")
    stage, = addressed
    last = stage["decisions"][-1]
    if (
        last.get("decision") != "verified" or last.get("reason") != row.get("review_reason")
        or (last.get("revision_fields") or []) != (row.get("review_revision_fields") or [])
    ):
        raise ValueError("The ordinary review decision was not the preserved accepted response")
    if len(stage["decisions"]) == 1 and not last.get("revision_fields"):
        raise ValueError("The unique verified decision had no revision-field conflict")
    return stage


def prove(path, bundle, kind, item_id):
    path = local_path(path)
    row = _row(bundle, kind, item_id)
    if row.get("review_status") != "verified" or row.get("diagnostics") != []:
        raise ValueError("Only a current verified item with preserved evidence can be challenged")
    digest = bundle["pdf_sha256"]
    original = local_path(bundle["pdf_path"])
    if sha256(original) != digest:
        raise ValueError("The original review PDF differs from its archived identity")
    base_path, base_bundle, lineage = _lineage(path, bundle, kind, item_id)
    if base_bundle["pdf_sha256"] != digest or base_bundle.get("admission_mode", "").endswith("_no_review"):
        raise ValueError("The reviewed item does not trace to an ordinary reviewed run")
    route = _archived_route(base_path, base_bundle)
    if not route or route[1]["pdf_sha256"] != digest:
        raise ValueError("Missing the original review route and PDF identity")
    stage = _review_request(row, route[0].parent, base_bundle)
    issue = "duplicate_decisions" if len(stage["decisions"]) > 1 else "verified_with_revision_fields"
    return {
        "rule_version": VERSION, "source_pdf_sha256": digest, "route_path": relative(route[0]), "route_sha256": route[2],
        "lineage": lineage, "accepted_stage": stage, "issue": issue, "original_status": "verified",
        "original_reason": row.get("review_reason"), "original_revision_fields": row.get("review_revision_fields"),
    }
