"""Deterministic-first, non-admitting Luna report-digest workflow.

This adapter repairs only an original numeric text carrier whose scalar and
unit are already fixed in the candidate. All model work is an optional single
bounded fresh review; it never writes to a database.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import json
import re
from pathlib import Path
import pymupdf

from . import models
from .luna_digest_tools import PdfEvidenceTools
from .luna_digest_wire import apply_patch, diagnose_candidate, make_patch_scope, validate_patched
from .paths import ROOT, local_path, read_json, sha256, write_json
from .report_digest import _native_mention_proof
from . import report_digest_measure

FLOW_VERSION = "luna-deterministic-first-v1"
MODEL = "gpt-6-luna"
MAX_INPUT_CHARS = 240_000
MAX_SOURCE_PAGES = 4
# Grouped thousands are one scalar. Boundaries prevent reading the leading
# digit of a phone, identifier, decimal, or comma-separated number.
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.,])[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9_.,])")
_IDENTIFIER_CONTEXT = re.compile(r"(?:电话|手机|联系电话|联络|编号|代码|证券代码|合约代码|\b(?:phone|telephone|tel|identifier|serial|code|id|no\.)\b)", re.I)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _code_hashes():
    from . import models
    from . import luna_digest_wire, luna_digest_tools, report_digest, report_digest_native_mentions
    from . import report_digest_assertion_role, report_digest_relation
    return {"flow": sha256(Path(__file__)), "wire": sha256(Path(luna_digest_wire.__file__)),
            "pdf_tools": sha256(Path(luna_digest_tools.__file__)),
            "report_digest": sha256(Path(report_digest.__file__)),
            "native_mentions": sha256(Path(report_digest_native_mentions.__file__)),
            "measure": sha256(Path(report_digest_measure.__file__)),
            "assertion": sha256(Path(report_digest_assertion_role.__file__)),
            "relation": sha256(Path(report_digest_relation.__file__)),
            "models": sha256(Path(models.__file__)),
            "taxonomy_v2": sha256(ROOT / "config/taxonomy/v2.json")}


def _pages(candidate, scope):
    emap = {e.get("id"): e for e in candidate.get("evidence", []) if isinstance(e, dict)}
    result = sorted({emap[eid].get("page_number") for item in scope.get("claims", {}).values()
                     for eid in item.get("evidence_ids", []) if eid in emap
                     and isinstance(emap[eid].get("page_number"), int)})
    return result


def _target_only(candidate, diagnostics, scope):
    """Return only raw-carrier scopes eligible for deterministic recovery."""
    claims = {c.get("id"): c for c in candidate.get("claims", []) if isinstance(c, dict)}
    issues = diagnostics.get("issues", [])
    eligible = {}
    for cid, item in scope.get("claims", {}).items():
        claim = claims.get(cid)
        if item.get("fields") != ["raw_value_text"] or not claim:
            continue
        if (claim.get("value") is None or not isinstance(claim.get("unit"), str)
                or not claim["unit"].strip() or _numeric_unit(claim["unit"])):
            continue
        own = [i for i in issues if i.get("claim_id") == cid]
        if own and all(i.get("category") == "measure" and "raw_value_text" in i.get("message", "")
                       for i in own):
            eligible[cid] = item
    # Any diagnostic beyond the specifically authorized raw carrier remains
    # semantic work and prevents a misleading partial-success label.
    all_raw = set(eligible)
    nonraw = [i for i in issues if not (i.get("category") == "measure"
              and i.get("claim_id") in all_raw and "raw_value_text" in i.get("message", ""))]
    return eligible, nonraw


def _numeric_equal(literal, scalar):
    try:
        n = Decimal(_NUMBER.search(literal).group(0).replace("−", "-").replace(",", ""))
        v = Decimal(str(scalar).replace("−", "-").replace(",", ""))
        return n.is_finite() and v.is_finite() and n == v
    except (InvalidOperation, AttributeError, TypeError, ValueError):
        return False


def _numeric_unit(unit):
    try:
        return Decimal(unit.strip()).is_finite()
    except (InvalidOperation, AttributeError, TypeError):
        return False


def _numeric_boundaries(pdf_path, proof):
    """Reject a proven substring when adjacent source glyphs continue a number."""
    fragments = proof.get("fragments", [])
    if not fragments:
        return False
    with pymupdf.open(pdf_path) as pdf:
        page = pdf[proof["page_number"] - 1]
        blocks = page.get_text("rawdict", sort=True).get("blocks", [])
        ranges = []
        for frag in fragments:
            try:
                line = blocks[frag["block_index"]]["lines"][frag["line_index"]]
                chars = [ch for span in line["spans"] for ch in span.get("chars", [])]
                boxes = frag["character_bboxes"]
                first_box, last_box = boxes[0], boxes[-1]
                starts = [i for i, ch in enumerate(chars) if all(abs(a-b) < 0.02 for a,b in zip(ch["bbox"], first_box))]
                ends = [i for i, ch in enumerate(chars) if all(abs(a-b) < 0.02 for a,b in zip(ch["bbox"], last_box))]
                if len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
                    return False
                ranges.append((chars, starts[0], ends[0]))
            except (IndexError, KeyError, TypeError):
                return False
        first_chars, first_start, _ = ranges[0]
        last_chars, _, last_end = ranges[-1]
        left = first_chars[first_start - 1]["c"] if first_start else ""
        right = last_chars[last_end + 1]["c"] if last_end + 1 < len(last_chars) else ""
        numeric_continuation = set("0123456789.,，．+−-")
        return left not in numeric_continuation and right not in numeric_continuation


def _recover_claim(cid, claim, candidate, scope, pdf_path, pdf_hash):
    evidence = {e.get("id"): e for e in candidate.get("evidence", []) if isinstance(e, dict)}
    bound = [evidence[eid] for eid in claim.get("evidence_ids", [])
             if eid in evidence and eid in scope["claims"][cid]["evidence_ids"]]
    unit = claim["unit"]
    literals = set()
    for item in bound:
        quote = item.get("quote", "")
        if not isinstance(quote, str):
            continue
        for match in _NUMBER.finditer(quote):
            # Keep a small exact source substring around the number. Unit is
            # required to match the existing structured unit; no unit is added.
            end = match.end()
            nearby = quote[max(0, match.start() - 24):min(len(quote), end + 24)]
            if _IDENTIFIER_CONTEXT.search(nearby):
                continue
            suffix = quote[end:end + max(16, len(unit) + 2)]
            unit_forms = {unit, unit.replace("%", "％"), unit.replace("％", "%")}
            unit_pattern = "|".join(re.escape(form) for form in sorted(unit_forms, key=len, reverse=True) if form)
            tail = re.match(r"\s*(?:" + unit_pattern + r")", suffix) if unit_pattern else None
            literal = quote[match.start():end + (tail.end() if tail else 0)]
            if _numeric_equal(literal, claim.get("value")):
                literal_unit = literal[match.end() - match.start():].strip()
                normalized_unit = {"％": "%"}.get(literal_unit, literal_unit)
                if normalized_unit == unit:
                    literals.add(literal)
    # The saved scalar and declared unit are search probes only. A probe can
    # yield a repair only after native glyph proof and source-boundary checks.
    scalar = claim.get("value")
    if isinstance(scalar, str) and scalar.strip() and not _numeric_unit(unit):
        try:
            number = Decimal(scalar.replace("−", "-").replace(",", ""))
            if number.is_finite():
                literals.add(scalar + unit)
        except (InvalidOperation, TypeError, ValueError):
            pass
    proofs = {}
    for literal in sorted(literals):
        try:
            proof = _native_mention_proof(pdf_path, literal, bound)
        except Exception:
            continue
        if (proof.get("strict_scope_and_codepoints_verified") and proof.get("unique")
                and proof.get("pdf_sha256") == pdf_hash
                and _numeric_boundaries(pdf_path, proof)
                and proof.get("evidence_ids")
                and not any(_IDENTIFIER_CONTEXT.search(evidence[eid].get("quote", ""))
                            for eid in proof["evidence_ids"] if eid in evidence)
                and set(proof["evidence_ids"]) <= set(scope["claims"][cid]["evidence_ids"])):
            carrier = _source_carrier(literal, bound) or "".join(
                fragment.get("original_text", "") for fragment in proof.get("fragments", []))
            if _numeric_equal(carrier, claim.get("value")) and carrier.rstrip().endswith(unit):
                location = (proof.get("page_number"), tuple(tuple(tuple(round(float(v), 3) for v in box)
                    for box in frag.get("character_bboxes", [])) for frag in proof.get("fragments", [])))
                proofs.setdefault(location, (carrier, proof))
    if len(proofs) != 1:
        return None
    literal, proof = next(iter(proofs.values()))
    return {"claim_id": cid, "field": "raw_value_text", "value": literal,
            "evidence_ids": proof["evidence_ids"], "proof": proof}


def _source_carrier(literal, bound):
    """Recover whitespace from an exact evidence quote matching this probe."""
    import unicodedata
    target = "".join(unicodedata.normalize("NFKC", ch) for ch in literal if not ch.isspace())
    found = set()
    for item in bound:
        quote = item.get("quote", "")
        normalized, offsets = [], []
        for index, char in enumerate(quote):
            for unit in unicodedata.normalize("NFKC", char):
                if not unit.isspace():
                    normalized.append(unit); offsets.append(index)
        text = "".join(normalized)
        start = text.find(target)
        while start >= 0:
            left, right = offsets[start], offsets[start + len(target) - 1] + 1
            found.add(quote[left:right])
            start = text.find(target, start + 1)
    return next(iter(found)) if len(found) == 1 else None


def prepare_flow(candidate_path, document_path, pdf_path, job_dir):
    """Pin inputs, run diagnostics/probes, deterministically repair and validate."""
    paths = [local_path(p, ROOT) for p in (candidate_path, document_path, pdf_path)]
    out = local_path(job_dir, ROOT, must_exist=False)
    out.mkdir(parents=True, exist_ok=True)
    with (out / ".flow.lock").open("a+") as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError("another flow operation holds this job lock") from None
        if (out / "prepared.json").exists():
            saved = read_json(out / "prepared.json")
            for key, path in zip(("candidate_path", "document_path", "pdf_path"), paths):
                if saved.get("inputs", {}).get(key) != path.relative_to(ROOT).as_posix():
                    raise ValueError("job directory is already bound to different inputs")
            _verify_prepared(saved)
            return {**inspect_flow(out), "reused": True}
        candidate_path, document_path, pdf_path = paths
        source_file_hashes = {"candidate_file_sha256": sha256(candidate_path),
            "document_file_sha256": sha256(document_path), "pdf_sha256": sha256(pdf_path)}
        dep_hashes = _code_hashes()
        candidate, document = read_json(candidate_path), read_json(document_path)
        if not isinstance(candidate, dict) or not isinstance(document, dict):
            raise ValueError("candidate and document must be JSON objects")
        pdf_hash = source_file_hashes["pdf_sha256"]
        if candidate.get("pdf_sha256") != pdf_hash or document.get("sha256") != pdf_hash:
            raise ValueError("candidate/document do not bind the exact source PDF")
        if len(json.dumps(candidate, ensure_ascii=False)) + len(json.dumps(document, ensure_ascii=False)) > MAX_INPUT_CHARS:
            raise ValueError("bounded flow input exceeds 240000 characters; no model call is allowed")
        with report_digest_measure.measure_rules(report_digest_measure.VERSION):
            diagnostics = diagnose_candidate(candidate, document)
        scope = make_patch_scope(candidate, diagnostics)
        eligible, remaining = _target_only(candidate, diagnostics, scope)
        page_numbers = _pages(candidate, scope)
        if len(page_numbers) > MAX_SOURCE_PAGES:
            raise ValueError("affected source pages exceed the four-page bound; no model call is allowed")
        inputs = {"candidate_path": candidate_path.relative_to(ROOT).as_posix(),
            "document_path": document_path.relative_to(ROOT).as_posix(),
            "pdf_path": pdf_path.relative_to(ROOT).as_posix(),
            "candidate_file_sha256": source_file_hashes["candidate_file_sha256"],
            "document_file_sha256": source_file_hashes["document_file_sha256"],
            "pdf_sha256": pdf_hash, "candidate_sha256": _hash(candidate),
            "document_sha256": _hash(document), "dependencies": dep_hashes}
        resources = out / "resources"
        tools = PdfEvidenceTools(pdf_path, pdf_hash, resources)
        manifest = tools.manifest()
        page_images = []
        for page in page_numbers:
            result = tools.get_region(page, [0.0, 0.0, 1.0, 1.0], context_blocks=3)
            image_path = local_path(resources / result["image"]["path"], ROOT)
            page_images.append({"page": page, "path": image_path.relative_to(ROOT).as_posix(),
                "sha256": sha256(image_path), "source_sha256": result["source_sha256"],
                "context_blocks": result.get("context_blocks_returned", []),
                "actual_context_bbox_pt": result.get("actual_context_bbox_pt")})
        probes = []
        for cid in sorted(eligible):
            claim = next(c for c in candidate["claims"] if c.get("id") == cid)
            probes.append({"claim_id": cid, "existing_value": claim.get("value"),
                           "existing_unit": claim.get("unit"), "evidence_ids": claim.get("evidence_ids", [])})
        repairs = []
        for probe in probes:
            claim = next(c for c in candidate["claims"] if c.get("id") == probe["claim_id"])
            repair = _recover_claim(probe["claim_id"], claim, candidate, scope, pdf_path, pdf_hash)
            if repair:
                repairs.append(repair)
        patches = [{k: repair[k] for k in ("claim_id", "field", "value", "evidence_ids")} for repair in repairs]
        patched = deepcopy(candidate)
        if patches:
            # apply_patch enforces exact-quote carriers; use its bounded field
            # authority with null, then install the independently proven literal.
            wire_patches = [{**p, "value": None} for p in patches]
            patched = apply_patch(candidate, wire_patches, scope)
            for repair in repairs:
                claim = next(c for c in patched["claims"] if c["id"] == repair["claim_id"])
                claim["raw_value_text"] = repair["value"]
                claim.setdefault("field_evidence", {})["raw_value_text"] = repair["evidence_ids"]
        validation = None
        validation_error = None
        try:
            with report_digest_measure.measure_rules(report_digest_measure.VERSION):
                validation = validate_patched(patched, document)
        except Exception as exc:
            validation_error = {"type": type(exc).__name__, "message": str(exc)}
        if ({"candidate_file_sha256": sha256(candidate_path),
             "document_file_sha256": sha256(document_path), "pdf_sha256": sha256(pdf_path)} != source_file_hashes
                or _code_hashes() != dep_hashes):
            raise ValueError("pinned inputs or dependencies changed during preparation")
        unresolved = bool(remaining or len(repairs) != len(eligible) or validation_error)
        status = "needs_semantic_work" if unresolved else ("structure_checked" if not repairs else "repaired_pending_document_review")
        record = {"flow_version": FLOW_VERSION, "status": status, "scope_kind": "patch_only",
            "admission": False, "model_calls": 0, "database_writes": 0,
            "inputs": inputs, "diagnostics": diagnostics, "scope": scope,
            "measure_rules_version": report_digest_measure.VERSION,
            "semantic_issues_remaining": remaining, "probe_results": probes,
            "tool_manifest": manifest, "page_numbers": page_numbers,
            "page_images": page_images,
            "repairs": repairs, "patched_candidate": patched,
            "validation": validation, "validation_error": validation_error,
            "full_semantic_status": "pending", "coverage_status": "pending",
            "pause_gate": "before_model_reservation", "model_call_reservations": 0}
        record["prepared_sha256"] = _hash(record)
        write_json(out / "prepared.json", record)
        return {**record, "job_dir": str(out.relative_to(ROOT))}


def _schema():
    s = {"type": "string"}
    return {"type": "object", "properties": {
        "verdict": {"type": "string", "enum": ["accept", "reject", "needs_review"]},
        "decisions": {"type": "array", "items": {"type": "object", "properties": {
            "claim_id": s, "field": s,
            "decision": {"type": "string", "enum": ["supported", "unsupported", "uncertain"]},
            "notes": s}, "required": ["claim_id", "field", "decision", "notes"], "additionalProperties": False}},
        "issues": {"type": "array", "items": s}, "reason": s},
        "required": ["verdict", "decisions", "issues", "reason"], "additionalProperties": False}


def _validate_response(response, repairs):
    expected = {(r["claim_id"], "raw_value_text") for r in repairs}
    if (not isinstance(response, dict) or set(response) != {"verdict", "decisions", "issues", "reason"}
            or response["verdict"] not in {"accept", "reject", "needs_review"}
            or not isinstance(response["issues"], list) or not isinstance(response["reason"], str)):
        raise ValueError("Luna response does not match the closed review schema")
    actual = []
    for d in response["decisions"]:
        if not isinstance(d, dict) or set(d) != {"claim_id", "field", "decision", "notes"} or d["decision"] not in {"supported", "unsupported", "uncertain"} or not isinstance(d["notes"], str):
            raise ValueError("Luna field decision is malformed")
        actual.append((d["claim_id"], d["field"]))
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise ValueError("Luna must decide exactly the repaired raw_value_text fields")


def _saved_review_status(response):
    if response["verdict"] == "accept" and not response["issues"] and all(
            d["decision"] == "supported" for d in response["decisions"]):
        return "reviewed"
    return "rejected" if response["verdict"] == "reject" else "needs_review"


def process_flow(job_dir, review=False, transport=None, stop_after=None):
    """Resume a prepared job; reserve at most one optional fresh Luna call."""
    out = local_path(job_dir, ROOT, must_exist=False)
    if not (out / "prepared.json").is_file():
        raise ValueError("job directory has no prepared flow artifact")
    with (out / ".flow.lock").open("a+") as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError("another flow operation holds this job lock") from None
        prepared = read_json(out / "prepared.json")
        body = {k: v for k, v in prepared.items() if k != "prepared_sha256"}
        if prepared.get("prepared_sha256") != _hash(body):
            raise ValueError("prepared artifact hash mismatch")
        _check_inputs(prepared)
        if prepared["status"] not in {"repaired_pending_document_review", "prepared_for_review"} or not review:
            return {**prepared, "job_dir": str(out.relative_to(ROOT))}
        if stop_after == "tools":
            return {**prepared, "paused": True, "pause_reason": "after_saved_tool_results"}
        response_file, request_file = out / "response.json", out / "request.json"
        reservation_file, failure_file = out / "reservation.json", out / "failure.json"
        if (out / "review.json").exists():
            saved = read_json(out / "review.json")
            request = read_json(out / "request.json")
            response_record = read_json(out / "response.json")
            req_body = {k: v for k, v in request.items() if k != "request_sha256"}
            response = response_record.get("response")
            req_hash = _hash(req_body)
            if (request.get("request_sha256") != req_hash or saved.get("request_sha256") != req_hash
                    or response_record.get("request_sha256") != req_hash
                    or response_record.get("response_sha256") != _hash(response)
                    or saved.get("response_sha256") != _hash(response)):
                raise ValueError("saved review request/response binding mismatch")
            expected_mode = "fake" if transport is not None else "structured_cli"
            if saved.get("transport_mode") != expected_mode or response_record.get("transport_mode") != expected_mode:
                raise RuntimeError("saved review uses another transport mode")
            _validate_response(response, prepared["repairs"])
            derived = _saved_review_status(response)
            expected_status = "simulation" if expected_mode == "fake" else derived
            expected_calls = 0 if expected_mode == "fake" else 1
            if (saved.get("status") != expected_status or saved.get("review_status") != derived
                    or saved.get("verdict") != response.get("verdict")
                    or saved.get("decisions") != response.get("decisions")
                    or saved.get("issues") != response.get("issues")
                    or saved.get("reason") != response.get("reason")
                    or saved.get("model_calls") != expected_calls or saved.get("admission") is not False):
                raise ValueError("saved review fields are not derived from the raw response")
            for image in request.get("image_inputs", []):
                if sha256(local_path(image["path"], ROOT)) != image.get("sha256"):
                    raise ValueError("saved source page image changed")
            return {**saved, "reused": True}
        if failure_file.exists() or (reservation_file.exists() and not response_file.exists()):
            raise RuntimeError("one-call reservation failed or incomplete; no retry is permitted")
        if not prepared.get("repairs"):
            return {**prepared, "status": "structure_checked", "model_calls": 0}
        candidate = prepared["patched_candidate"]
        evidence = {e["id"]: e for e in candidate.get("evidence", [])}
        affected_claims = {r["claim_id"] for r in prepared["repairs"]}
        images = prepared["page_images"]
        image_paths = []
        for image in images:
            path = local_path(image["path"], ROOT)
            if sha256(path) != image["sha256"] or image["source_sha256"] != prepared["inputs"]["pdf_sha256"]:
                raise ValueError("saved host page image is not bound to the pinned source")
            image_paths.append(str(path))
        claims = [c for c in candidate.get("claims", []) if c.get("id") in affected_claims]
        ev_ids = sorted({eid for c in claims for eid in c.get("evidence_ids", [])})
        context = {"source_pdf_sha256": prepared["inputs"]["pdf_sha256"], "claims": claims,
            "original_evidence": [evidence[eid] for eid in ev_ids if eid in evidence],
            "repairs": prepared["repairs"], "page_images": images,
            "scope": "Review only the listed raw carrier repairs. Keep all other fields immutable; this does not grant admission."}
        prompt = ("请在全新上下文中只复核代码已完成完整validate的局部原文数值载体恢复。逐字段查看原PDF页图、同claim原证据及native proof；"
                  "不得把多个quote拼成原文，不得改变已有数值/单位/其他字段，不得声称全文覆盖。证据不足选needs_review。\n"+
                  json.dumps(context, ensure_ascii=False, separators=(",", ":")))
        if len(prompt) > MAX_INPUT_CHARS:
            raise ValueError("bounded review prompt exceeds 240000 characters; no model call is allowed")
        if (out / "PAUSE").exists():
            return {**prepared, "paused": True, "pause_reason": "PAUSE file is present", "model_calls": 0}
        schema = _schema()
        models._strict_schema(schema)
        request = {"flow_version": FLOW_VERSION, "requested_model": MODEL, "reasoning_effort": "medium",
            "timeout_seconds": 300, "prompt": prompt, "prompt_sha256": _hash(prompt), "schema": schema,
            "schema_sha256": _hash(schema), "image_inputs": images, "input_sha256": prepared["inputs"],
            "host_tool_calls": [{"tool": "get_region", "page": p} for p in prepared["page_numbers"]]}
        req_hash = _hash(request)
        if response_file.exists():
            saved = read_json(response_file)
            if saved.get("request_sha256") != req_hash:
                raise ValueError("saved response is bound to another request")
            expected_mode = "fake" if transport is not None else "structured_cli"
            if saved.get("transport_mode") != expected_mode:
                raise RuntimeError("saved response uses another transport mode")
            response, meta = saved["response"], saved.get("meta", {})
            if saved.get("response_sha256") != _hash(response):
                raise ValueError("saved response hash mismatch")
        else:
            if request_file.exists() or reservation_file.exists():
                raise RuntimeError("ambiguous request state; one-call reservation is consumed")
            write_json(request_file, {**request, "request_sha256": req_hash})
            write_json(reservation_file, {"status": "awaiting_model", "model_calls_reserved": 1, "request_sha256": req_hash})
            try:
                if transport is None:
                    response, meta = models.structured_cli(prompt, schema, MODEL, root=ROOT,
                        forbid_tools=True, reasoning_effort="medium", timeout=300, image_paths=image_paths)
                    audit = (meta or {}).get("transport_diagnostic", {})
                    if (audit.get("tool_call_count") != 0 or audit.get("tool_call_count_exact") is not True
                            or audit.get("tool_audit_complete") is not True or audit.get("tool_policy") != "forbid"
                            or audit.get("tool_policy_violation") is not False or audit.get("turn_completed") is not True):
                        raise RuntimeError("CLI did not return a complete zero-tool-call audit")
                else:
                    response, meta = transport(prompt, schema, MODEL, root=ROOT, forbid_tools=True,
                        reasoning_effort="medium", timeout=300, image_paths=image_paths)
                write_json(response_file, {"response": response, "response_sha256": _hash(response),
                    "request_sha256": req_hash, "meta": meta or {}, "transport_mode": "fake" if transport else "structured_cli"})
            except Exception as exc:
                write_json(failure_file, {"status": "failed", "error_type": type(exc).__name__, "retry": False, "request_sha256": req_hash})
                raise
        try:
            _validate_response(response, prepared["repairs"])
        except Exception as exc:
            write_json(failure_file, {"status": "failed", "error_type": type(exc).__name__, "retry": False, "request_sha256": req_hash})
            raise
        _check_inputs(prepared)
        if sha256(ROOT / prepared["inputs"]["pdf_path"]) != prepared["inputs"]["pdf_sha256"]:
            raise ValueError("source PDF changed during Luna review")
        status = _saved_review_status(response)
        result = {"status": status, "scope_kind": "patch_only", "admission": False,
            "review_status": status, "transport_mode": "fake" if transport is not None else "structured_cli",
            "model_calls": 0 if transport is not None else 1, "database_writes": 0, "request_sha256": req_hash,
            "response_sha256": _hash(response), "verdict": response["verdict"],
            "decisions": response["decisions"], "issues": response["issues"], "reason": response["reason"]}
        if transport is not None:
            result["status"] = "simulation"
        write_json(out / "review.json", result)
        write_json(reservation_file, {"status": "complete", "model_calls_reserved": 1, "request_sha256": req_hash})
        return {**result, "job_dir": str(out.relative_to(ROOT))}


def _check_inputs(prepared):
    for key in ("candidate_path", "document_path", "pdf_path"):
        path = local_path(prepared["inputs"][key], ROOT)
        if sha256(path) != prepared["inputs"][{"candidate_path": "candidate_file_sha256", "document_path": "document_file_sha256", "pdf_path": "pdf_sha256"}[key]]:
            raise ValueError("pinned input changed: " + key)
    if _code_hashes() != prepared["inputs"]["dependencies"]:
        raise ValueError("flow dependency changed since preparation")


def _verify_prepared(prepared):
    body = {k: v for k, v in prepared.items() if k != "prepared_sha256"}
    if prepared.get("prepared_sha256") != _hash(body):
        raise ValueError("prepared artifact hash mismatch")
    _check_inputs(prepared)


def inspect_flow(job_dir):
    out = local_path(job_dir, ROOT, must_exist=False)
    record = read_json(out / "prepared.json")
    _verify_prepared(record)
    return {**record, "job_dir": str(out.relative_to(ROOT))}


def process(candidate_path, document_path, pdf_path, job_dir, *, review=False, transport=None, tools_only=False):
    """Single-command prepare/resume/reuse entry point."""
    out = local_path(job_dir, ROOT, must_exist=False)
    if (out / "prepared.json").exists():
        saved = read_json(out / "prepared.json")
        expected = [local_path(p, ROOT) for p in (candidate_path, document_path, pdf_path)]
        for key, path in zip(("candidate_path", "document_path", "pdf_path"), expected):
            if saved.get("inputs", {}).get(key) != path.relative_to(ROOT).as_posix():
                raise ValueError("job directory is already bound to different inputs")
        _verify_prepared(saved)
        reused = True
    else:
        prepare_flow(candidate_path, document_path, pdf_path, job_dir)
        reused = False
    result = process_flow(job_dir, review=review and not tools_only,
                          transport=transport, stop_after="tools" if tools_only else None)
    if reused and not result.get("reused"):
        result["reused"] = True
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    for key in ("candidate", "document", "pdf", "job-dir"):
        prep.add_argument("--" + key, required=True)
    run = sub.add_parser("run"); run.add_argument("--job-dir", required=True); run.add_argument("--review", action="store_true")
    proc = sub.add_parser("process", help="prepare, review once, or reuse a saved result")
    proc.add_argument("candidate"); proc.add_argument("document"); proc.add_argument("pdf"); proc.add_argument("job_dir")
    proc.add_argument("--tools-only", action="store_true", help="prepare/reuse deterministic results with zero model calls")
    proc.add_argument("--review", action="store_true", help="request one fresh Luna review of deterministic carrier repairs")
    inspect = sub.add_parser("inspect"); inspect.add_argument("--job-dir", required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        result = prepare_flow(args.candidate, args.document, args.pdf, args.job_dir)
    elif args.command == "run":
        result = process_flow(args.job_dir, review=args.review)
    elif args.command == "process":
        result = process(args.candidate, args.document, args.pdf, args.job_dir,
                         review=args.review, tools_only=args.tools_only)
    else:
        result = inspect_flow(args.job_dir)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
