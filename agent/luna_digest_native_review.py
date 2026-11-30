"""One-call, non-admitting fresh Luna review for a native-recovery receipt."""
from __future__ import annotations

import fcntl
import hashlib
import json
from pathlib import Path

from . import models
from .luna_digest_native_recovery import verify_native_recovery
from .luna_digest_tools import PdfEvidenceTools
from .paths import ROOT, local_path, read_json, sha256, write_json

MODEL = "gpt-6-luna"
REVIEW_VERSION = "luna_native_review_v1"
FIELDS = {"raw_value_text", "comparison_kind"}


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()


def _schema():
    string = {"type": "string"}
    return {"type": "object", "properties": {
        "verdict": {"type": "string", "enum": ["accept", "reject", "needs_review"]},
        "decisions": {"type": "array", "items": {"type": "object", "properties": {
            "claim_id": string, "field": string,
            "decision": {"type": "string", "enum": ["supported", "unsupported", "uncertain"]},
            "notes": string}, "required": ["claim_id", "field", "decision", "notes"],
            "additionalProperties": False}},
        "issues": {"type": "array", "items": string}, "reason": string},
        "required": ["verdict", "decisions", "issues", "reason"],
        "additionalProperties": False}


def _flatten(value, prefix=""):
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else key
            result.update(_flatten(child, path))
        return result
    return {prefix: value}


def _candidate_changes(before, after, field_diff, proof):
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("receipt candidates must be objects")
    before_top, after_top = dict(before), dict(after)
    before_claims, after_claims = before_top.pop("claims", None), after_top.pop("claims", None)
    if before_top != after_top or not isinstance(before_claims, list) or not isinstance(after_claims, list):
        raise ValueError("native recovery changed fields outside claims")
    before_by_id = {c.get("id"): c for c in before_claims if isinstance(c, dict)}
    after_by_id = {c.get("id"): c for c in after_claims if isinstance(c, dict)}
    if set(before_by_id) != set(after_by_id) or len(before_by_id) != len(before_claims) or len(after_by_id) != len(after_claims):
        raise ValueError("native recovery changed claim identities")
    actual = set()
    for claim_id in before_by_id:
        left, right = _flatten(before_by_id[claim_id]), _flatten(after_by_id[claim_id])
        for path in set(left) | set(right):
            if left.get(path) != right.get(path):
                actual.add((claim_id, path))
    diff_pairs = [(row.get("claim_id"), row.get("field")) for row in field_diff if isinstance(row, dict)]
    if not diff_pairs or len(set(diff_pairs)) != len(diff_pairs):
        raise ValueError("receipt field diff is empty or duplicated")
    raw_pairs = [pair for pair in diff_pairs if pair[1] == "raw_value_text"]
    comparison_pairs = [pair for pair in diff_pairs if pair[1] == "comparison_kind"]
    if len(raw_pairs) != 1 or len(raw_pairs) + len(comparison_pairs) != len(diff_pairs):
        raise ValueError("receipt diff must contain one raw carrier and only optional comparison-kind fields")
    raw_pair = raw_pairs[0]
    allowed = set(diff_pairs)
    allowed |= {(claim_id, "field_evidence." + field) for claim_id, field in diff_pairs}
    if not actual or not actual <= allowed:
        raise ValueError("normalized candidate contains an out-of-scope change")
    if any((claim_id, field) not in actual for claim_id, field in diff_pairs):
        raise ValueError("receipt lists a field that did not change")
    for row in field_diff:
        claim = before_by_id.get(row["claim_id"])
        updated = after_by_id.get(row["claim_id"])
        if claim is None or updated is None or claim.get(row["field"]) != row.get("before") or updated.get(row["field"]) != row.get("after"):
            raise ValueError("receipt field diff does not match its candidates")
        if (row.get("before_evidence_ids") != claim.get("field_evidence", {}).get(row["field"], []) or
                row.get("after_evidence_ids") != updated.get("field_evidence", {}).get(row["field"], [])):
            raise ValueError("receipt field evidence diff does not match its candidates")
    raw_claim = before_by_id[raw_pair[0]]
    permitted = set(raw_claim.get("evidence_ids", []))
    if not proof.get("strict_scope_and_codepoints_verified") or not proof.get("unique"):
        raise ValueError("native glyph proof is incomplete")
    proof_ids = proof.get("evidence_ids")
    if not isinstance(proof_ids, list) or not proof_ids or not set(proof_ids) <= permitted:
        raise ValueError("native proof references evidence outside the original claim")
    if proof.get("pdf_sha256") is None or not proof.get("literal") or after_by_id[raw_pair[0]].get("raw_value_text") != proof.get("literal"):
        raise ValueError("native proof lacks source binding or literal")
    return before_by_id, after_by_id, diff_pairs, raw_pair, comparison_pairs


def _prepare_review(receipt_path):
    receipt_path = local_path(receipt_path, ROOT)
    receipt = read_json(receipt_path)
    if receipt.get("status") != "review_pending" or receipt.get("scope_kind") != "patch_only" or receipt.get("admission") is not False:
        raise ValueError("receipt is not pending a patch-only review")
    source_checkpoint = receipt.get("source_checkpoint")
    verified = verify_native_recovery(source_checkpoint, receipt_path)
    if not verified.get("valid") or verified.get("admission") is not False:
        raise ValueError("native recovery verifier did not confirm a non-admitting receipt")
    before = receipt.get("before_candidate")
    after = verified.get("normalized_candidate")
    raw_after = verified.get("raw_patched_candidate")
    if after != receipt.get("normalized_candidate") or raw_after != receipt.get("raw_patched_candidate"):
        raise ValueError("verified candidates differ from receipt")
    before_by_id, after_by_id, pairs, raw_pair, comparison_pairs = _candidate_changes(
        before, raw_after, receipt.get("field_diff", []), receipt.get("native_proof", {}))
    if _hash(before) != receipt.get("source_candidate_sha256"):
        raise ValueError("receipt source candidate hash mismatch")
    if receipt.get("source_pdf_sha256_before") != receipt.get("source_pdf_sha256_after") or receipt.get("source_pdf_sha256_before") != receipt["native_proof"].get("pdf_sha256"):
        raise ValueError("native proof PDF hash binding mismatch")
    if receipt.get("source_response_sha256") != _hash(receipt.get("raw_response")):
        raise ValueError("native receipt raw response hash mismatch")
    if receipt.get("status") != "review_pending":
        raise ValueError("native recovery is not review-pending")

    evidence = {e.get("id"): e for e in before.get("evidence", []) if isinstance(e, dict)}
    affected_ids = {claim_id for claim_id, _ in pairs}
    page_numbers = set()
    claims = []
    for claim_id in sorted(affected_ids):
        old, new = before_by_id[claim_id], after_by_id[claim_id]
        claims.append({"claim_id": claim_id, "before": old, "after": new})
        for evidence_id in set(old.get("evidence_ids", [])) | set(new.get("evidence_ids", [])):
            item = evidence.get(evidence_id)
            if item is not None and isinstance(item.get("page_number"), int):
                page_numbers.add(item["page_number"])
    page_numbers.add(receipt["native_proof"].get("page_number"))
    page_numbers = sorted(p for p in page_numbers if isinstance(p, int) and p > 0)
    if not page_numbers or len(page_numbers) > 4:
        raise ValueError("affected source pages are absent or exceed the bounded review")
    source_pdf = local_path(receipt["source_pdf_path"], ROOT)
    if sha256(source_pdf) != receipt["source_pdf_sha256_before"]:
        raise ValueError("source PDF changed before fresh review")
    checkpoint_path = local_path(source_checkpoint, ROOT)
    checkpoint = read_json(checkpoint_path)
    if sha256(checkpoint_path) != receipt["source_checkpoint_sha256"]:
        raise ValueError("source checkpoint changed after native recovery")
    if checkpoint["inputs"]["candidate_sha256"] != receipt["source_candidate_sha256"]:
        raise ValueError("source checkpoint candidate hash mismatch")
    expected_fields = {raw_pair, *comparison_pairs}
    return {"receipt_path": str(receipt_path.relative_to(ROOT)), "receipt_sha256": sha256(receipt_path),
        "receipt": receipt, "checkpoint": checkpoint, "pdf_path": source_pdf,
        "page_numbers": page_numbers, "claims": claims, "field_pairs": sorted(expected_fields),
        "before_by_id": before_by_id, "after_by_id": after_by_id,
        "evidence": [evidence[k] for k in sorted(evidence) if any(evidence[k].get("page_number") == p for p in page_numbers)]}


def _context(prepared, images):
    receipt = prepared["receipt"]
    return {"source": {"pdf_sha256": receipt["source_pdf_sha256_before"],
                       "page_numbers": prepared["page_numbers"]},
        "changed_fields": prepared["field_pairs"],
        "before_after_claims": prepared["claims"],
        "original_evidence": prepared["evidence"],
        "native_character_geometry_proof": receipt["native_proof"],
        "page_image_assets": images,
        "scope": "Two listed field changes only. All unchanged claims, source records, units, values, IDs and evidence text are immutable."}


def _prompt(context):
    return ("在全新上下文独立复核一份已通过代码完整validate的局部native恢复。只审changed_fields列出的字段，不能推断或声称全文覆盖。"
        "用原PDF页图、原候选原文证据和native_character_geometry_proof核对原始符号与字符几何关系，不能把多个原quote伪装成一条原始quote；"
        "逐字段核对比较口径或数值载体是否由原文支持。检查before/after及field级证据差异；任何不支持或字段外变更都拒绝。"
        "代码提供的native字符几何证明是可核验输入，不替代你查看原页image。只对两项局部变更给决定。accept也不授予数据库admission。"
        "返回恰好覆盖changed_fields的decisions；证据不足选uncertain并给needs_review。\n"+
        json.dumps(context, ensure_ascii=False, separators=(",", ":")))


def _validate_response(response, pairs):
    keys = {"verdict", "decisions", "issues", "reason"}
    if not isinstance(response, dict) or set(response) != keys:
        raise ValueError("review response must match the closed schema")
    if response.get("verdict") not in {"accept", "reject", "needs_review"}:
        raise ValueError("review verdict is invalid")
    if not isinstance(response.get("issues"), list) or any(not isinstance(x, str) for x in response["issues"]):
        raise ValueError("review issues must be strings")
    if not isinstance(response.get("reason"), str) or not isinstance(response.get("decisions"), list):
        raise ValueError("review reason or decisions is malformed")
    actual = []
    for decision in response["decisions"]:
        if not isinstance(decision, dict) or set(decision) != {"claim_id", "field", "decision", "notes"}:
            raise ValueError("review decision is not closed")
        if decision["decision"] not in {"supported", "unsupported", "uncertain"} or not isinstance(decision["notes"], str):
            raise ValueError("review decision is invalid")
        actual.append((decision["claim_id"], decision["field"]))
    if len(actual) != len(set(actual)) or set(actual) != set(map(tuple, pairs)):
        raise ValueError("review must decide exactly the two changed fields")


def _derived_status(response):
    decisions = response["decisions"]
    if response["verdict"] == "accept" and not response["issues"] and all(x["decision"] == "supported" for x in decisions):
        return "reviewed"
    if response["verdict"] == "reject":
        return "rejected"
    return "needs_review"


def _verify_saved_review(output_dir, prepared):
    result_path = output_dir / "review.json"
    request_path = output_dir / "request.json"
    response_path = output_dir / "response.json"
    saved, request, response_record = read_json(result_path), read_json(request_path), read_json(response_path)
    response = response_record.get("response")
    request_body = {k: v for k, v in request.items() if k != "request_sha256"}
    request_hash = _hash(request_body)
    if request.get("request_sha256") != request_hash:
        raise ValueError("saved review request hash mismatch")
    if (request.get("receipt_sha256") != prepared["receipt_sha256"] or
            response_record.get("request_sha256") != request_hash or
            response_record.get("response_sha256") != _hash(response) or
            saved.get("request_sha256") != request_hash or saved.get("response_sha256") != _hash(response)):
        raise ValueError("saved native review request/response binding mismatch")
    if request.get("requested_model") != MODEL or request.get("review_version") != REVIEW_VERSION:
        raise ValueError("saved review request model or version mismatch")
    if response_record.get("transport_mode") == "structured_cli":
        meta = response_record.get("meta", {})
        audit = meta.get("transport_diagnostic", {})
        if (meta.get("requested_model") != MODEL or audit.get("tool_call_count") != 0 or
                audit.get("tool_call_count_exact") is not True or audit.get("tool_audit_complete") is not True or
                audit.get("tool_policy") != "forbid" or audit.get("tool_policy_violation") is not False or
                audit.get("turn_completed") is not True):
            raise ValueError("saved CLI review lacks a complete zero-tool-call audit")
    status = _derived_status(response)
    for key, value in (("status", status), ("review_status", status), ("verdict", response.get("verdict")),
                       ("decisions", response.get("decisions")), ("issues", response.get("issues")),
                       ("reason", response.get("reason")), ("admission", False)):
        if saved.get(key) != value:
            raise ValueError("saved review field does not derive from raw response: " + key)
    images = request.get("image_inputs", [])
    for image in images:
        if sha256(local_path(image["path"], ROOT)) != image.get("sha256"):
            raise ValueError("saved source page image changed")
    return saved


def review_native_recovery(receipt_path, output_dir, transport=None):
    """Review one verified receipt with one Luna call; never grants admission."""
    receipt_path = local_path(receipt_path, ROOT)
    output_dir = local_path(output_dir, ROOT, must_exist=False)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / ".review.lock"
    with lock_path.open("a+") as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError("another native reviewer holds this job lock") from None
        prepared = _prepare_review(receipt_path)
        result_path = output_dir / "review.json"
        request_path = output_dir / "request.json"
        reservation_path = output_dir / "reservation.json"
        response_path = output_dir / "response.json"
        failure_path = output_dir / "failure.json"
        allowed_files = {".review.lock", "review.json", "request.json", "reservation.json", "response.json", "failure.json", "resources"}
        if any(path.name not in allowed_files for path in output_dir.iterdir()):
            raise FileExistsError("review output directory contains unrelated artifacts")

        if result_path.exists():
            saved = _verify_saved_review(output_dir, prepared)
            if saved.get("source_receipt_sha256") != prepared["receipt_sha256"]:
                raise ValueError("saved review references a different native receipt")
            expected_mode = "fake" if transport is not None else "structured_cli"
            if saved.get("transport_mode") != expected_mode:
                raise RuntimeError("saved review uses a different transport mode; use a new output directory")
            return {**saved, "reused": True}
        if failure_path.exists() or (reservation_path.exists() and not response_path.exists()):
            raise RuntimeError("review job has a terminal or incomplete reservation; no retry is permitted")
        if request_path.exists() and not reservation_path.exists():
            raise RuntimeError("request exists without a reservation; refusing ambiguous state")

        resources = output_dir / "resources"
        tools = PdfEvidenceTools(prepared["pdf_path"], prepared["receipt"]["source_pdf_sha256_before"], resources)
        manifest = tools.manifest()
        if manifest.get("source_sha256") != prepared["receipt"]["source_pdf_sha256_before"]:
            raise ValueError("PDF manifest does not match native receipt")
        images = []
        image_paths = []
        for page in prepared["page_numbers"]:
            result = tools.get_region(page, [0.0, 0.0, 1.0, 1.0], context_blocks=3)
            image_file = local_path(resources / result["image"]["path"], ROOT)
            if result.get("source_sha256") != manifest["source_sha256"] or not image_file.is_file():
                raise ValueError("host page image is not bound to the source PDF")
            asset = {"page": page, "path": str(image_file.relative_to(ROOT)), "sha256": sha256(image_file),
                     "source_sha256": result["source_sha256"],
                     "context_blocks": result.get("context_blocks_returned", []),
                     "actual_context_bbox_pt": result.get("actual_context_bbox_pt")}
            images.append(asset); image_paths.append(str(image_file))
        if sha256(prepared["pdf_path"]) != manifest["source_sha256"]:
            raise ValueError("source PDF changed during image preparation")
        context = _context(prepared, images)
        prompt, schema = _prompt(context), _schema()
        models._strict_schema(schema)
        request = {"review_version": REVIEW_VERSION, "receipt_path": prepared["receipt_path"],
            "receipt_sha256": prepared["receipt_sha256"], "source_checkpoint_sha256": prepared["receipt"]["source_checkpoint_sha256"],
            "source_pdf_sha256": manifest["source_sha256"], "requested_model": MODEL,
            "reasoning_effort": "medium", "timeout_seconds": 300,
            "prompt": prompt, "prompt_sha256": _hash(prompt), "schema": schema,
            "schema_sha256": _hash(schema), "image_inputs": images,
            "host_tool_calls": [{"tool": "get_region", "arguments": {"page": page,
                "bbox": [0.0, 0.0, 1.0, 1.0], "context_blocks": 3}} for page in prepared["page_numbers"]]}
        request_hash = _hash(request)
        if response_path.exists():
            old = read_json(request_path)
            saved_response = read_json(response_path)
            if old.get("request_sha256") != request_hash or saved_response.get("request_sha256") != request_hash:
                raise ValueError("saved response is bound to a different review request")
            expected_mode = "fake" if transport is not None else "structured_cli"
            if saved_response.get("transport_mode") != expected_mode:
                raise RuntimeError("saved response uses a different transport mode; use a new output directory")
            response, meta = saved_response["response"], saved_response.get("meta", {})
        else:
            if request_path.exists() or reservation_path.exists():
                raise RuntimeError("review job already consumed its one-call reservation")
            write_json(request_path, {**request, "request_sha256": request_hash})
            write_json(reservation_path, {"status": "awaiting_model", "model_calls_reserved": 1,
                "request_sha256": request_hash, "receipt_sha256": prepared["receipt_sha256"]})
            try:
                if transport is None:
                    response, meta = models.structured_cli(prompt, schema, MODEL, root=ROOT,
                        forbid_tools=True, reasoning_effort="medium", timeout=300, image_paths=image_paths)
                    audit = (meta or {}).get("transport_diagnostic", {})
                    if (audit.get("tool_call_count") != 0 or audit.get("tool_call_count_exact") is not True or
                            audit.get("tool_audit_complete") is not True or audit.get("tool_policy") != "forbid" or
                            audit.get("tool_policy_violation") is not False or audit.get("turn_completed") is not True):
                        raise RuntimeError("CLI did not return a complete zero-tool-call audit")
                else:
                    response, meta = transport(prompt, schema, MODEL, root=ROOT, forbid_tools=True,
                        reasoning_effort="medium", timeout=300, image_paths=image_paths)
                write_json(response_path, {"response": response, "response_sha256": _hash(response),
                    "request_sha256": request_hash, "meta": meta or {},
                    "transport_mode": "fake" if transport is not None else "structured_cli"})
            except Exception as exc:
                failure = {"status": "failed", "error_type": type(exc).__name__,
                    "request_sha256": request_hash, "retry": False}
                if hasattr(exc, "diagnostic"): failure["transport_diagnostic"] = exc.diagnostic
                if hasattr(exc, "diagnostic_path"): failure["transport_diagnostic_path"] = exc.diagnostic_path
                write_json(failure_path, failure)
                raise
        try:
            _validate_response(response, prepared["field_pairs"])
        except Exception as exc:
            write_json(failure_path, {"status": "failed", "error_type": type(exc).__name__,
                "request_sha256": request_hash, "retry": False})
            raise
        refreshed = _prepare_review(receipt_path)
        if (sha256(prepared["pdf_path"]) != manifest["source_sha256"] or
                sha256(receipt_path) != prepared["receipt_sha256"] or
                refreshed["receipt_sha256"] != prepared["receipt_sha256"] or
                refreshed["field_pairs"] != prepared["field_pairs"]):
            write_json(failure_path, {"status": "failed", "error_type": "input_changed_after_review", "retry": False})
            raise ValueError("review inputs changed while the model was running")
        response_hash = _hash(response)
        review_status = _derived_status(response)
        saved = {"review_version": REVIEW_VERSION, "status": review_status,
            "review_status": review_status, "verdict": response["verdict"],
            "issues": response["issues"], "reason": response["reason"],
            "decisions": response["decisions"], "admission": False,
            "scope_kind": "patch_only", "source_receipt_path": prepared["receipt_path"],
            "source_receipt_sha256": prepared["receipt_sha256"],
            "source_checkpoint_sha256": prepared["receipt"]["source_checkpoint_sha256"],
            "source_pdf_sha256": manifest["source_sha256"], "request_sha256": request_hash,
            "response_sha256": response_hash, "transport_mode": "fake" if transport is not None else "structured_cli",
            "host_tool_calls": request["host_tool_calls"],
            "requested_model": (meta or {}).get("requested_model", MODEL),
            "returned_model": (meta or {}).get("returned_model"),
            "usage": (meta or {}).get("usage"),
            "transport_diagnostic": (meta or {}).get("transport_diagnostic"),
            "transport_diagnostic_path": (meta or {}).get("transport_diagnostic_path"),
            "tool_policy": "forbid_and_audit" if transport is None else "fake_transport",
            "request_path": str(request_path.relative_to(ROOT)),
            "response_path": str(response_path.relative_to(ROOT)), "model_calls": 1}
        write_json(result_path, saved)
        verified_saved = _verify_saved_review(output_dir, prepared)
        return {**verified_saved, "reused": False}

