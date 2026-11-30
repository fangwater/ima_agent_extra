"""Zero-call recovery for a saved scalar whose source characters wrap a line.

This adapter only restores an original-text carrier and proof references. It
does not make a semantic decision or grant review/admission.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re

from .luna_digest_runner import LunaDigestJob, _hash
from .luna_digest_wire import apply_patch, diagnose_candidate, make_patch_scope, validate_patched
from .paths import ROOT, local_path, read_json, sha256, write_json
from .report_digest import _native_mention_proof
from .report_digest_measure import LEGACY_VERSION, measure_rules

PROOF_VERSION = "native-mention-adjacent-line-v1"
RAW_NUMBER = re.compile(r"[+−-]?\d+(?:\.\d+)?")


def _one_number(value):
    if not isinstance(value, str) or len(RAW_NUMBER.findall(value)) != 1:
        raise ValueError("saved raw patch must contain exactly one numeric literal")
    try:
        number = Decimal(RAW_NUMBER.search(value).group(0).replace("−", "-").replace(",", ""))
    except (InvalidOperation, AttributeError):
        raise ValueError("saved raw patch has no finite Decimal value") from None
    if not number.is_finite():
        raise ValueError("saved raw patch has no finite Decimal value")
    return number


def _check_scalar_and_unit(value, claim):
    if _one_number(value) != Decimal(str(claim.get("value")).replace("−", "-").replace(",", "")):
        raise ValueError("saved raw patch Decimal differs from the original scalar")
    unit = claim.get("unit")
    if not unit or not value.endswith(unit):
        raise ValueError("saved raw patch unit differs from the original unit")


def _build(source_checkpoint):
    checkpoint_path = local_path(source_checkpoint, ROOT)
    checkpoint_file_sha = sha256(checkpoint_path)
    job = LunaDigestJob(checkpoint_path, ROOT)
    checkpoint = read_json(checkpoint_path)
    job._verify(checkpoint)
    if checkpoint.get("status") != "needs_review" or checkpoint.get("admission") is not False:
        raise ValueError("source checkpoint must be terminal needs_review and non-admitting")
    if checkpoint.get("scope_kind") != "patch_only" or checkpoint.get("patch") is not None:
        raise ValueError("source checkpoint is not an unapplied patch-only job")
    if checkpoint["events"][-1].get("kind") != "patch_rejected":
        raise ValueError("source checkpoint must end at a rejected saved patch")
    scope = checkpoint["scope"]
    diagnostics = diagnose_candidate(checkpoint["candidate"], checkpoint["document"])
    scope = checkpoint["scope"]
    # Recompute under current semantics first. Older checkpoints have no
    # diagnostic-rule marker, so allow only an exact whole-report match under
    # the frozen v1 rules; never merge old/new issue sets or edit their scopes.
    if checkpoint.get("diagnostics") != diagnostics:
        with measure_rules(LEGACY_VERSION):
            legacy_diagnostics = diagnose_candidate(checkpoint["candidate"], checkpoint["document"])
        if checkpoint.get("diagnostics") != legacy_diagnostics:
            raise ValueError("source diagnostics match neither current nor legacy measure rules")
        diagnostics = legacy_diagnostics
    if scope != make_patch_scope(checkpoint["candidate"], diagnostics):
        raise ValueError("source scope is not host-derived")
    raw_targets = [claim_id for claim_id, item in scope.get("claims", {}).items()
                   if "raw_value_text" in item.get("fields", [])]
    if len(raw_targets) != 1:
        raise ValueError("source diagnostics must authorize one raw_value_text claim")
    raw_claim_id = raw_targets[0]

    final_event_index = None
    final_response = None
    for index, event in enumerate(checkpoint["events"]):
        if event.get("kind") != "patch_response_saved":
            continue
        response = event.get("payload", {}).get("response", {})
        if response.get("action") == "final":
            final_event_index, final_response = index, response
    if final_response is None:
        raise ValueError("source has no saved final patch response")
    request_event = next((event for event in reversed(checkpoint["events"][:final_event_index])
                         if event.get("kind") == "patch_request_saved"), None)
    if request_event is None:
        raise ValueError("saved final response has no matching request")
    if request_event["payload"].get("model") != "gpt-6-luna":
        raise ValueError("saved final patch request was not made by the configured Luna runtime")
    audit = checkpoint["events"][final_event_index]["payload"].get("meta", {}).get("transport_diagnostic", {})
    if (checkpoint["events"][final_event_index]["payload"].get("meta", {}).get("requested_model") != "gpt-6-luna"
            or audit.get("category") != "success" or audit.get("tool_policy") != "forbid"
            or audit.get("tool_policy_violation") is not False or audit.get("tool_call_count") != 0
            or audit.get("tool_call_count_exact") is not True or audit.get("tool_audit_complete") is not True
            or audit.get("turn_completed") is not True):
        raise ValueError("saved final response lacks a complete zero-tool Luna transport audit")

    patches = final_response.get("patches")
    if not isinstance(patches, list) or len({(p.get("claim_id"), p.get("field")) for p in patches if isinstance(p, dict)}) != len(patches):
        raise ValueError("saved patch is malformed or has duplicate fields")
    if any(not isinstance(p, dict) or set(p) != {"claim_id", "field", "value", "evidence_ids"}
           or p.get("field") not in {"raw_value_text", "comparison_kind"} for p in patches):
        raise ValueError("saved patch contains an unsupported field")
    raw_patches = [p for p in patches if p["claim_id"] == raw_claim_id and p["field"] == "raw_value_text"]
    if len(raw_patches) != 1:
        raise ValueError("saved response must contain exactly one diagnostic-scoped raw_value_text patch")
    raw_patch = deepcopy(raw_patches[0])
    value = raw_patch.get("value")
    if not isinstance(value, str):
        raise ValueError("saved raw patch must preserve its original non-null text")

    candidate = deepcopy(checkpoint["candidate"])
    raw_claim = next((claim for claim in candidate.get("claims", []) if claim.get("id") == raw_claim_id), None)
    if raw_claim is None:
        raise ValueError("diagnostic-scoped claim is missing")
    _check_scalar_and_unit(value, raw_claim)

    pdf_path = local_path(checkpoint["inputs"]["pdf_path"], ROOT)
    pdf_before = sha256(pdf_path)
    if pdf_before != checkpoint["inputs"]["pdf_sha256"]:
        raise ValueError("source PDF changed before native proof")
    evidence_by_id = {item["id"]: item for item in candidate.get("evidence", [])}
    bound = [evidence_by_id[eid] for eid in raw_claim.get("evidence_ids", []) if eid in evidence_by_id]
    proof = _native_mention_proof(pdf_path, value, bound)
    proof_ids = proof.get("evidence_ids", [])
    allowed_ids = set(scope["claims"][raw_claim_id]["evidence_ids"])
    if not proof.get("strict_scope_and_codepoints_verified") or not proof.get("unique"):
        raise ValueError("native proof is not unique and strictly verified")
    if not proof_ids or not set(proof_ids) <= allowed_ids or not set(proof_ids) <= set(raw_claim.get("evidence_ids", [])):
        raise ValueError("native proof references evidence outside the original claim scope")
    if proof.get("pdf_sha256") != pdf_before:
        raise ValueError("native proof PDF hash differs from pinned source")

    # Let the frozen wire authority apply every originally returned field. Only
    # the raw carrier is temporarily null while its source-derived proof is made.
    temporary = deepcopy(patches)
    for patch in temporary:
        if patch["claim_id"] == raw_claim_id and patch["field"] == "raw_value_text":
            patch["value"] = None
    raw_candidate = apply_patch(candidate, temporary, scope)
    patched_raw_claim = next(item for item in raw_candidate["claims"] if item.get("id") == raw_claim_id)
    patched_raw_claim["raw_value_text"] = value
    patched_raw_claim.setdefault("field_evidence", {})["raw_value_text"] = proof_ids
    if sha256(pdf_path) != pdf_before:
        raise ValueError("source PDF changed while constructing native proof")
    normalized = validate_patched(raw_candidate, checkpoint["document"])
    pdf_after = sha256(pdf_path)
    if pdf_after != pdf_before:
        raise ValueError("source PDF changed during final validation")
    if sha256(checkpoint_path) != checkpoint_file_sha:
        raise ValueError("source checkpoint changed during native recovery")

    original_raw_claim = raw_claim
    normalized_raw_claim = next(item for item in normalized["claims"] if item.get("id") == raw_claim_id)
    diff = [{"claim_id": raw_claim_id, "field": "raw_value_text", "before": original_raw_claim.get("raw_value_text"),
             "after": patched_raw_claim["raw_value_text"], "before_evidence_ids": original_raw_claim.get("field_evidence", {}).get("raw_value_text", []),
             "after_evidence_ids": patched_raw_claim["field_evidence"]["raw_value_text"]}]
    for patch in patches:
        if patch["field"] == "comparison_kind":
            before_claim = next(item for item in candidate["claims"] if item.get("id") == patch["claim_id"])
            after_claim = next(item for item in raw_candidate["claims"] if item.get("id") == patch["claim_id"])
            diff.append({"claim_id": patch["claim_id"], "field": "comparison_kind",
                         "before": before_claim.get("comparison_kind"), "after": after_claim.get("comparison_kind"),
                         "before_evidence_ids": before_claim.get("field_evidence", {}).get("comparison_kind", []),
                         "after_evidence_ids": after_claim.get("field_evidence", {}).get("comparison_kind", [])})
    source_path_rel = checkpoint_path.relative_to(ROOT).as_posix()
    return {
        "status": "review_pending", "scope_kind": "patch_only", "admission": False,
        "model_calls": 0, "database_writes": 0, "proof_version": PROOF_VERSION,
        "source_checkpoint": source_path_rel, "source_checkpoint_sha256": checkpoint_file_sha,
        "source_candidate_sha256": checkpoint["inputs"]["candidate_sha256"],
        "source_pdf_path": checkpoint["inputs"]["pdf_path"], "source_pdf_sha256_before": pdf_before,
        "source_pdf_sha256_after": pdf_after,
        "source_response_event_index": final_event_index,
        "source_response_sha256": _hash(final_response), "source_request_sha256": _hash(request_event["payload"]),
        "transport_audit": deepcopy(audit),
        "before_candidate": deepcopy(candidate), "raw_response": deepcopy(final_response), "patches": deepcopy(patches),
        "native_proof": proof, "field_diff": diff,
        "raw_patched_candidate": raw_candidate, "normalized_candidate": normalized,
        "normalized_raw_claim_status": normalized_raw_claim.get("status"),
        "review_context": "Independent Luna semantic review remains required; structural validation is not admission.",
    }


def recover_native_patch(source_checkpoint, output_dir):
    """Recover exact source-given characters, validate, and save a review-pending receipt."""
    output_dir = local_path(output_dir, ROOT, must_exist=False)
    receipt = _build(source_checkpoint)
    if sha256(local_path(source_checkpoint, ROOT)) != receipt["source_checkpoint_sha256"]:
        raise ValueError("source checkpoint changed before artifacts were written")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=False)
    before_path = output_dir / "before-candidate.json"
    after_path = output_dir / "raw-patched-candidate.json"
    normalized_path = output_dir / "normalized-candidate.json"
    raw_response_path = output_dir / "raw-response.json"
    receipt_path = output_dir / "native-recovery.json"
    if any(path.exists() for path in (before_path, after_path, normalized_path, raw_response_path, receipt_path)):
        raise FileExistsError("native recovery output already exists; refusing to overwrite prior artifacts")
    write_json(before_path, receipt["before_candidate"])
    write_json(after_path, receipt["raw_patched_candidate"])
    write_json(normalized_path, receipt["normalized_candidate"])
    write_json(raw_response_path, receipt["raw_response"])
    receipt.update({"before_candidate_path": before_path.relative_to(ROOT).as_posix(),
                    "raw_patched_candidate_path": after_path.relative_to(ROOT).as_posix(),
                    "normalized_candidate_path": normalized_path.relative_to(ROOT).as_posix(),
                    "raw_response_path": raw_response_path.relative_to(ROOT).as_posix()})
    receipt["artifact_sha256"] = {"before_candidate": sha256(before_path), "raw_patched_candidate": sha256(after_path),
                                  "normalized_candidate": sha256(normalized_path), "raw_response": sha256(raw_response_path)}
    write_json(receipt_path, receipt)
    return {"status": receipt["status"], "scope_kind": receipt["scope_kind"], "admission": False,
            "receipt_path": receipt_path.relative_to(ROOT).as_posix(),
            "raw_patched_candidate_path": after_path.relative_to(ROOT).as_posix(),
            "normalized_candidate_path": normalized_path.relative_to(ROOT).as_posix(),
            "model_calls": 0}


def verify_native_recovery(source_checkpoint, receipt_path):
    """Pure-code receipt verifier for a later independent-review entry point."""
    path = local_path(receipt_path, ROOT)
    saved = read_json(path)
    rebuilt = _build(source_checkpoint)
    for key in ("source_checkpoint", "source_checkpoint_sha256", "source_candidate_sha256", "source_pdf_path",
                "source_pdf_sha256_before", "source_pdf_sha256_after", "source_response_event_index",
                "source_response_sha256", "source_request_sha256", "transport_audit", "raw_response", "patches", "native_proof",
                "field_diff", "before_candidate", "raw_patched_candidate", "normalized_candidate", "proof_version"):
        if saved.get(key) != rebuilt.get(key):
            raise ValueError("native recovery receipt mismatch: " + key)
    if saved.get("admission") is not False or saved.get("scope_kind") != "patch_only" or saved.get("status") != "review_pending":
        raise ValueError("native recovery receipt cannot assert admission")
    for key, field in (("before_candidate", "before_candidate_path"),
                       ("raw_patched_candidate", "raw_patched_candidate_path"),
                       ("normalized_candidate", "normalized_candidate_path"),
                       ("raw_response", "raw_response_path")):
        artifact = local_path(saved[field], ROOT)
        hash_key = key
        if sha256(artifact) != saved.get("artifact_sha256", {}).get(hash_key):
            raise ValueError("native recovery artifact hash mismatch: " + key)
        if read_json(artifact) != saved[key]:
            raise ValueError("native recovery artifact content mismatch: " + key)
    return {"valid": True, "status": "review_pending", "admission": False,
            "normalized_candidate": rebuilt["normalized_candidate"],
            "raw_patched_candidate": rebuilt["raw_patched_candidate"],
            "receipt_sha256": sha256(path)}
