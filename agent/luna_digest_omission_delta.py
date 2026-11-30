"""Append-only, evidence-bounded adapter for semantic omission proposals.

This module does not call a model and never admits a digest. It translates a
small structured response into new digest records while retaining the original
candidate records byte-for-byte at the JSON-value level.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import uuid

from .report_digest import ENTITY_KINDS, digest_json_schema, validate_digest

VERSION = "luna-digest-omission-delta-v1"
NATIVE_VERSION = "luna-digest-omission-delta-v2-native"
PROMPT_GUIDE = """Return only the strict omission-delta schema. Decide every supplied omission exactly once. Use unresolved with no claim_keys whenever evidence/context is insufficient. Proposed claims must map to chosen omission IDs. Add only exact native-text evidence on the selected omission page, using the packet's omission quote, neighboring source lines, or bound evidence. Do not invent facts, source roles, relations, or repair existing fields. Existing source IDs may be referenced only as supplied. New mentions are literal, role-specific, and evidence-bound. Use empty subject_mention_ids when the source does not support an identified subject; do not infer a commodity from the report title or omission label. For each substantive claim, provide field_proofs for statement and every nonempty reference array (subject_mention_ids, metric_mention_ids, source_ids, attribution_mention_ids). Scalar fields are optional; every non-null value requires exact original field evidence. Enum values: direction/price_direction=up|down|flat|mixed|unknown|null; metric_category=price|inventory|supply|demand|production|operating_rate|cost_profit|policy|other|unknown; measure_type=level|absolute_change|relative_change|rate_change|range|qualitative_state|unknown|null; comparison_kind=yoy|mom|wow|dod|explicit_reference|unknown|null; valuation=high|low|fair|unknown|null; price_level=high|low|middle|unknown|null; attribution_kind=author|cited_source|model_derived|unknown. Leave unsupported fields absent; use null/unknown or empty reference arrays where the contract supports them, never fabricate defaults. Keep naked parenthetical numbers separate: do not inherit a unit or comparison basis. This is a proposal; independent review remains required."""

# Scalar / qualitative fields only. Relations, lineage, existing-field repairs,
# and source-role changes need separate contracts and remain pending.
SCALAR_FIELDS = {
    "direction", "value", "unit", "asof", "horizon", "condition",
    "metric_category", "price_direction", "valuation", "price_level",
    "attribution_kind", "valuation_benchmark", "period_text",
    "statistical_period_start", "statistical_period_end", "horizon_start",
    "horizon_end", "raw_value_text", "scope_text", "grade_text",
    "method_text", "measure_type", "comparison_kind", "comparison_basis_text",
}
_MENTION_ROLES = {"subject", "metric", "region", "exchange", "data_product",
                  "attributed_author", "analyst", "researcher", "other"}


def _obj(properties):
    return {"type": "object", "additionalProperties": False,
            "properties": properties, "required": sorted(properties)}


def _arr(items, *, min_items=None, max_items=None):
    result = {"type": "array", "items": items}
    if min_items is not None:
        result["minItems"] = min_items
    if max_items is not None:
        result["maxItems"] = max_items
    return result


def _task_rows(tasks):
    if isinstance(tasks, dict):
        tasks = tasks.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("tasks must be a task list or worklist object")
    return [x for x in tasks if isinstance(x, dict) and x.get("status") == "pending_semantics"]


def schema(tasks=None, *, contract_version=VERSION):
    """Strict structured-output schema; task IDs/refs are narrowed when given."""
    if contract_version not in {VERSION, NATIVE_VERSION}:
        raise ValueError("Unknown wire contract version")
    scalar_fields = SCALAR_FIELDS | ({"value_relation"} if contract_version == NATIVE_VERSION else set())
    rows = _task_rows(tasks) if tasks is not None else []
    omission_ids = sorted({r.get("omission_id") for r in rows if isinstance(r.get("omission_id"), str)})
    source_ids = sorted({s.get("id") for r in rows for s in r.get("existing_sources", [])
                         if isinstance(s, dict) and isinstance(s.get("id"), str)})
    source_ref = {"type": "string", **({"enum": source_ids} if source_ids else {})}
    source_items = _arr(source_ref, max_items=0 if tasks is not None and not source_ids else None)
    task_props = {"omission_id": {"type": "string", **({"enum": omission_ids} if omission_ids else {})},
                  "status": {"enum": ["proposed", "unresolved"]},
                  "reason": {"type": "string", "minLength": 1, "maxLength": 1000},
                  "claim_keys": _arr({"type": "string"}, max_items=16)}
    # New local keys are response-defined, so reference membership is enforced
    # by the host adapter rather than an impossible circular schema enum.
    proof_ref = {"type": "string"}
    mention_ref = {"type": "string"}
    digest_claim = digest_json_schema()["properties"]["claims"]["items"]["properties"]
    enum_fields = {name: digest_claim[name].get("enum") for name in
                   ("direction", "price_direction", "metric_category", "measure_type", "comparison_kind",
                    "valuation", "price_level", "attribution_kind") if name in digest_claim}
    if contract_version == NATIVE_VERSION:
        enum_fields["value_relation"] = digest_claim["value_relation"]["enum"]
    field = _obj({"name": {"enum": sorted(scalar_fields)},
                  "value": {"type": ["string", "null"], "description": "For enum-valued fields use these exact vocabularies: " +
                             json.dumps(enum_fields, ensure_ascii=False, sort_keys=True) + ". Other scalar values are source-supported strings; null leaves the field unknown."},
                  "evidence_ids": _arr(proof_ref, min_items=1)})
    field_proof = _obj({"name": {"enum": ["statement", "subject_mention_ids", "metric_mention_ids", "source_ids", "attribution_mention_ids"]},
                        "evidence_ids": _arr(proof_ref, min_items=1)})
    return _obj({
        "decisions": _arr(_obj(task_props), min_items=len(omission_ids) if tasks is not None else 0,
                           max_items=len(omission_ids) if tasks is not None else None),
        "evidence": _arr(_obj({"key": {"type": "string", "minLength": 1},
                                "page_number": {"type": "integer", "minimum": 1},
                                "quote": {"type": "string", "minLength": 1}})),
        "mentions": _arr(_obj({"key": {"type": "string", "minLength": 1},
                                "literal": {"type": "string", "minLength": 1},
                                "entity_kind": {"enum": sorted(ENTITY_KINDS)},
                                "role": {"enum": sorted(_MENTION_ROLES)},
                                "evidence_ids": _arr(proof_ref, min_items=1)})),
        "claims": _arr(_obj({"key": {"type": "string", "minLength": 1},
                              "kind": {"enum": ["observed", "estimate", "forecast", "viewpoint"]},
                              "statement": {"type": "string", "minLength": 1},
                              "subject_mention_ids": _arr(mention_ref),
                              "metric_mention_ids": _arr(mention_ref),
                              "source_ids": source_items,
                              "attribution_mention_ids": _arr(mention_ref),
                              "evidence_ids": _arr(proof_ref, min_items=1),
                              "field_proofs": _arr(field_proof, min_items=1, max_items=5),
                              "fields": _arr(field)})),
    })


def _need(ok, message):
    if not ok:
        raise ValueError(message)


def _ids(rows, label):
    _need(isinstance(rows, list), label + " must be an array")
    out = {}
    for row in rows:
        _need(isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] not in out,
              "Invalid or duplicate " + label + " id")
        out[row["id"]] = row
    return out


def _key_ids(rows, label, namespace, existing):
    out = {}
    keys = set()
    for row in rows:
        key = row["key"]
        _need(isinstance(key, str) and key.strip() and key not in keys, "Invalid/duplicate " + label + " key")
        keys.add(key)
        ident = str(uuid.uuid5(namespace, label + ":" + key))
        _need(ident not in existing and ident not in out.values(), "Namespaced ID collision for " + label)
        out[key] = ident
    return out


def _semantic_claim_key(claim):
    projection = {"kind": claim.get("kind"), "statement": claim.get("statement")}
    for name in ("subject_mention_ids", "metric_mention_ids", "source_ids", "attribution_mention_ids"):
        projection[name] = sorted(claim.get(name, []))
    values = {name: claim.get(name) for name in SCALAR_FIELDS}
    values["metric_category"] = claim.get("metric_category", "unknown")
    values["attribution_kind"] = claim.get("attribution_kind", "model_derived" if claim.get("kind") == "derived" else "unknown")
    values["value_relation"] = claim.get("value_relation", "unknown")
    projection["fields"] = values
    return json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _task_context(tasks):
    rows = _task_rows(tasks)
    _need(rows and all(isinstance(r.get("omission_id"), str) for r in rows), "No pending omission task context")
    by_id = {}
    for row in rows:
        _need(row["omission_id"] not in by_id, "Duplicate omission task ID")
        by_id[row["omission_id"]] = row
    return by_id


def _allowed_text(task):
    """Exact strings included in the omission packet; no arbitrary page fetch."""
    text = set(task.get("quotes", []))
    for quote in task.get("quote_matches", []):
        text.add(quote.get("quote", ""))
        for match in quote.get("matches", []):
            for line in match.get("native_source_lines", []):
                text.add(line.get("text", ""))
    for item in task.get("bound_evidence", []):
        text.add(item.get("quote", ""))
    return {x for x in text if isinstance(x, str) and x.strip()}


def merge(candidate, document, tasks, response, *, namespace, contract_version=VERSION):
    """Validate and append a bounded proposal. Admission is always false.

    Invalid independent subgraphs are accumulated into ``errors``. Any error
    prevents a successful merged result, avoiding a partial/ambiguous proposal.
    """
    _need(contract_version in {VERSION, NATIVE_VERSION}, "Unknown wire contract version")
    native = contract_version == NATIVE_VERSION
    scalar_fields = SCALAR_FIELDS | ({"value_relation"} if native else set())
    source_proofs = []
    _need(isinstance(candidate, dict) and isinstance(document, dict), "candidate/document must be objects")
    _need(isinstance(response, dict) and set(response) == {"decisions", "evidence", "mentions", "claims"},
          "Response must contain exactly decisions/evidence/mentions/claims")
    try:
        ns = namespace if isinstance(namespace, uuid.UUID) else uuid.UUID(str(namespace))
    except (ValueError, TypeError, AttributeError):
        ns = uuid.uuid5(uuid.NAMESPACE_URL, str(namespace))
    task_by_omission = _task_context(tasks)
    decisions = response["decisions"]
    _need(isinstance(decisions, list), "decisions must be an array")
    decision_by_id = {}
    for row in decisions:
        _need(isinstance(row, dict) and set(row) == {"omission_id", "status", "reason", "claim_keys"}, "Malformed decision")
        ident = row["omission_id"]
        _need(ident in task_by_omission and ident not in decision_by_id, "Unknown or duplicate omission decision")
        _need(row["status"] in {"proposed", "unresolved"} and isinstance(row["reason"], str) and row["reason"].strip(), "Invalid decision status/reason")
        _need(isinstance(row["claim_keys"], list) and len(set(row["claim_keys"])) == len(row["claim_keys"]), "Invalid decision claim keys")
        decision_by_id[ident] = row
    _need(set(decision_by_id) == set(task_by_omission), "Every selected omission needs exactly one decision")

    old_e = _ids(candidate.get("evidence", []), "candidate evidence")
    old_m = _ids(candidate.get("mentions", []), "candidate mention")
    old_s = _ids(candidate.get("sources", []), "candidate source")
    old_c = _ids(candidate.get("claims", []), "candidate claim")
    for section in ("evidence", "mentions", "claims"):
        _need(isinstance(response[section], list), section + " must be an array")
    reserved_ids = set(old_e) | set(old_m) | set(old_s) | set(old_c) | set(task_by_omission)
    for task in task_by_omission.values():
        for section in ("bound_evidence", "existing_mentions", "existing_sources", "existing_claims"):
            reserved_ids.update(x["id"] for x in task.get(section, []) if isinstance(x, dict) and isinstance(x.get("id"), str))
    local_keys = []
    for section in ("evidence", "mentions", "claims"):
        for row in response[section]:
            _need(isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"].strip(),
                  "Every addition needs a nonempty local key")
            local_keys.append(row["key"])
    _need(len(local_keys) == len(set(local_keys)), "Local keys must be unique across evidence, mentions, and claims")
    _need(not (set(local_keys) & reserved_ids), "Local key collides with an existing/task identifier")
    errors = []
    for row in response["evidence"]:
        try:
            _need(isinstance(row, dict) and set(row) == {"key", "page_number", "quote"}, "Malformed evidence row")
            _need(isinstance(row["page_number"], int) and not isinstance(row["page_number"], bool), "Evidence page must be integer")
            tasks_for_evidence = [t for t in task_by_omission.values() if t["page_number"] == row["page_number"]]
            _need(tasks_for_evidence and any(row["quote"] in _allowed_text(t) for t in tasks_for_evidence),
                  "New evidence must be an exact quote or exact context line supplied for that page")
        except Exception as exc:
            errors.append("evidence: " + str(exc))
    _need(not errors, "; ".join(errors))
    e_ids = _key_ids(response["evidence"], "evidence", ns, set(old_e))
    evidence_shapes = {(e.get("page_number"), e.get("quote")) for e in old_e.values()}
    for row in response["evidence"]:
        shape = (row["page_number"], row["quote"])
        _need(shape not in evidence_shapes, "Duplicate exact evidence structure; reuse existing evidence")
        evidence_shapes.add(shape)
    evidence = [{"id": e_ids[r["key"]], "page_number": r["page_number"], "quote": r["quote"]} for r in response["evidence"]]
    e_lookup = {**old_e, **{x["id"]: x for x in evidence}}
    allowed_evidence = set()
    for t in task_by_omission.values():
        allowed_evidence.update(e.get("id") for e in t.get("bound_evidence", [])
                                if isinstance(e, dict) and e.get("id") in old_e)
    allowed_evidence.update(e_ids.values())
    evidence_key_to_id = {**{key: key for key in allowed_evidence}, **e_ids}

    mentions = response["mentions"]
    mention_ids = _key_ids(mentions, "mention", ns, set(old_m))
    mention_shapes = {(m.get("literal"), m.get("entity_kind"), m.get("role"), tuple(m.get("evidence_ids", []))) for m in old_m.values()}
    for row in mentions:
        shape = (row.get("literal"), row.get("entity_kind"), row.get("role"), tuple(row.get("evidence_ids", [])))
        _need(shape not in mention_shapes, "Duplicate exact mention structure; reuse existing mention")
        mention_shapes.add(shape)
    mention_key_to_id = {**{key: key for key in old_m}, **mention_ids}
    added_mentions = []
    for row in mentions:
        try:
            _need(set(row) == {"key", "literal", "entity_kind", "role", "evidence_ids"}, "Malformed mention")
            _need(row["entity_kind"] in ENTITY_KINDS and row["role"] in _MENTION_ROLES,
                  "Unsupported new mention kind/role")
            refs = [evidence_key_to_id.get(x) for x in row["evidence_ids"]]
            _need(refs and None not in refs and set(refs) <= allowed_evidence, "Mention references out-of-scope evidence")
            if not any(row["literal"] in e_lookup[x]["quote"] for x in refs):
                _need(native, "Mention literal must appear in bound quote")
                from .luna_digest_source_contract import literal_proof
                proof = literal_proof(document, row["literal"], [e_lookup[x] for x in refs])
                source_proofs.append({"mention_key":row["key"], "field":"literal", "proof":proof})
            added_mentions.append({"id": mention_ids[row["key"]], "literal": row["literal"],
                                   "entity_kind": row["entity_kind"], "role": row["role"], "evidence_ids": refs})
        except Exception as exc:
            errors.append("mention " + str(row.get("key")) + ": " + str(exc))

    claims = response["claims"]
    claim_ids = _key_ids(claims, "claim", ns, set(old_c))
    claim_shapes = {json.dumps({k: v for k, v in c.items() if k != "id"}, ensure_ascii=False, sort_keys=True)
                    for c in old_c.values()}
    for row in claims:
        shape = json.dumps({k: v for k, v in row.items() if k != "key"}, ensure_ascii=False, sort_keys=True)
        _need(shape not in claim_shapes, "Duplicate exact claim proposal; do not infer/duplicate claims")
        claim_shapes.add(shape)
    claim_omissions = {}
    for oid, decision in decision_by_id.items():
        for key in decision["claim_keys"]:
            _need(isinstance(key, str) and key not in claim_omissions, "Unknown/duplicate claim key in decisions")
            claim_omissions[key] = oid
    _need(set(claim_omissions) == set(claim_ids), "Every new claim must map to a chosen omission; no orphan claim keys")
    added_claims = []
    for row in claims:
        try:
            required = {"key", "kind", "statement", "subject_mention_ids", "metric_mention_ids", "source_ids", "attribution_mention_ids", "evidence_ids", "fields"}
            required.add("field_proofs")
            _need(set(row) == required, "Malformed claim row")
            _need(row["kind"] in {"observed", "estimate", "forecast", "viewpoint"},
                  "Unsupported new claim kind")
            oid = claim_omissions[row["key"]]
            task = task_by_omission[oid]
            existing_task_mentions = {m.get("id") for m in task.get("existing_mentions", []) if isinstance(m, dict)}
            valid_mentions = set(old_m) & existing_task_mentions | set(mention_ids.values())
            conv = lambda refs: [mention_key_to_id.get(x) for x in refs]
            subject, metric, attribution = map(conv, (row["subject_mention_ids"], row["metric_mention_ids"], row["attribution_mention_ids"]))
            _need(all(x is not None and x in valid_mentions for x in subject + metric + attribution), "Claim references mention outside selected task context")
            src = row["source_ids"]
            task_sources = {s.get("id") for s in task.get("existing_sources", []) if isinstance(s, dict)}
            _need(isinstance(src, list) and len(set(src)) == len(src) and set(src) <= task_sources, "Only task-context existing sources may be referenced")
            ev = [evidence_key_to_id.get(x) for x in row["evidence_ids"]]
            _need(ev and None not in ev and set(ev) <= allowed_evidence, "Claim references evidence outside selected task context")
            _need(any(e_lookup[x]["page_number"] == task["page_number"] for x in ev), "Claim must cite selected omission page")
            task_evidence = {e.get("id") for e in task.get("bound_evidence", []) if isinstance(e, dict)}
            task_evidence.update(e_ids[r["key"]] for r in response["evidence"]
                                 if r["page_number"] == task["page_number"] and r["quote"] in _allowed_text(task))
            _need(set(ev) <= task_evidence, "Claim cites evidence outside its mapped omission packet")
            field_proof = {}
            proof_rows = row["field_proofs"]
            _need(isinstance(proof_rows, list), "Claim field_proofs must be an array")
            for proof_row in proof_rows:
                _need(isinstance(proof_row, dict) and set(proof_row) == {"name", "evidence_ids"} and
                      proof_row["name"] in {"statement", "subject_mention_ids", "metric_mention_ids", "source_ids", "attribution_mention_ids"},
                      "Malformed or unsupported claim field proof")
                field_name = proof_row["name"]
                _need(field_name not in field_proof, "Duplicate claim field proof")
                refs = [evidence_key_to_id.get(x) for x in proof_row["evidence_ids"]]
                _need(refs and None not in refs and set(refs) <= set(ev), "Claim field proof must be a subset of claim evidence")
                field_proof[field_name] = refs
            _need(set(field_proof) == {"statement"} | {name for name, values in
                  (("subject_mention_ids", subject), ("metric_mention_ids", metric),
                   ("source_ids", src), ("attribution_mention_ids", attribution)) if values},
                  "Every substantive claim statement/reference array needs explicit field proof")
            for field_name, refs in field_proof.items():
                if field_name.endswith("mention_ids"):
                    mids = {"subject_mention_ids": subject, "metric_mention_ids": metric,
                            "attribution_mention_ids": attribution}[field_name]
                    for mid in mids:
                        bound = (old_m.get(mid) or next((m for m in added_mentions if m["id"] == mid), {})).get("evidence_ids", [])
                        _need(set(bound) & set(refs), "Mention reference proof must overlap its literal evidence")
                if field_name == "source_ids":
                    for sid in src:
                        source = next(s for s in task["existing_sources"] if s["id"] == sid)
                        _need(set(source.get("evidence_ids", [])) & set(refs), "Source reference proof must overlap existing source evidence")
            field_values = {}
            for f in row["fields"]:
                _need(isinstance(f, dict) and set(f) == {"name", "value", "evidence_ids"} and f["name"] in scalar_fields, "Unsupported or malformed field proposal")
                _need(f["name"] not in field_values and isinstance(f["value"], (str, type(None))), "Duplicate field or invalid scalar value")
                refs = [evidence_key_to_id.get(x) for x in f["evidence_ids"]]
                _need(refs and None not in refs and set(refs) <= set(ev), "Field proof must be a subset of claim evidence")
                if f["name"] in {"unit", "asof", "horizon", "condition", "valuation_benchmark", "period_text",
                                  "statistical_period_start", "statistical_period_end", "horizon_start", "horizon_end",
                                  "raw_value_text", "comparison_basis_text", "scope_text", "grade_text", "method_text"}:
                    if f["value"] is not None and not any(f["value"] in e_lookup[x]["quote"] for x in refs):
                        _need(native, "Original-text field value must be verbatim in its proof quote")
                        from .luna_digest_source_contract import literal_proof
                        proof = literal_proof(document, f["value"], [e_lookup[x] for x in refs])
                        source_proofs.append({"claim_key":row["key"], "field":f["name"], "proof":proof})
                field_values[f["name"]] = f["value"]
                if f["value"] is not None:
                    field_proof[f["name"]] = refs
            claim = {"id": claim_ids[row["key"]], "kind": row["kind"], "statement": row["statement"],
                     "subject_mention_ids": subject, "metric_mention_ids": metric, "source_ids": src,
                     "attribution_mention_ids": attribution, "evidence_ids": ev,
                     "field_evidence": field_proof, "input_claim_ids": [], "metric_category": "unknown",
                     "value_relation": "unknown", "derivation": None}
            claim.update(field_values)
            if native and claim.get("measure_type") == "range":
                from .luna_digest_source_contract import range_proof
                source_proofs.append({"claim_key":row["key"], "field":"range", "proof":range_proof(document, claim, e_lookup)})
            added_claims.append(claim)
        except Exception as exc:
            errors.append("claim " + str(row.get("key")) + ": " + str(exc))
    semantic_keys = {_semantic_claim_key(c) for c in old_c.values()}
    for claim in added_claims:
        key = _semantic_claim_key(claim)
        _need(key not in semantic_keys, "Exact semantic duplicate claim; reject the duplicate proposal")
        semantic_keys.add(key)
    for oid, decision in decision_by_id.items():
        if decision["status"] == "proposed":
            _need(any(claim_omissions.get(key) == oid for key in decision["claim_keys"]), "Proposed decision has no mapped claim")
        else:
            _need(not decision["claim_keys"], "Unresolved decision cannot carry proposed claims")
    _need(not errors, "; ".join(errors))
    referenced_mentions = {mid for c in added_claims for mid in c["subject_mention_ids"] + c["metric_mention_ids"] + c["attribution_mention_ids"]}
    _need(set(mention_ids.values()) <= referenced_mentions, "Orphan new mention addition")
    referenced_evidence = {eid for c in added_claims for eid in c["evidence_ids"]}
    referenced_evidence.update(eid for m in added_mentions for eid in m["evidence_ids"] if m["id"] in referenced_mentions)
    _need(set(e_ids.values()) <= referenced_evidence, "Orphan new evidence addition")

    merged = deepcopy(candidate)
    for name, additions in (("evidence", evidence), ("mentions", added_mentions), ("claims", added_claims)):
        merged.setdefault(name, []).extend(deepcopy(additions))
    # Validate each independent proposal subgraph and collect all failures
    # before the final whole-candidate check.
    subgraph_errors = []
    for claim in added_claims:
        partial = deepcopy(candidate)
        partial.setdefault("evidence", []).extend(deepcopy(evidence))
        partial.setdefault("mentions", []).extend(deepcopy(added_mentions))
        partial.setdefault("claims", []).append(deepcopy(claim))
        try:
            validate_digest(partial, document)
        except Exception as exc:
            subgraph_errors.append("claim " + claim["id"] + " validation: " + str(exc))
    _need(not subgraph_errors, "; ".join(subgraph_errors))
    normalized = validate_digest(merged, document)
    # Host-created IDs and defaults are excluded from the model's authority;
    # both full candidate and delta remain clearly pending independent review.
    delta = {"version": contract_version, "provenance": {"namespace": str(ns), "response_sha256": hashlib.sha256(json.dumps(response, ensure_ascii=False, sort_keys=True).encode()).hexdigest()},
             "decisions": deepcopy(decisions), "evidence": evidence, "mentions": added_mentions,
             "claims": added_claims, "admission_allowed": False, "omissions_resolved": False}
    return {**({"source_proofs":source_proofs, "contract_version":contract_version} if native else {}),
            "candidate": merged, "normalized_candidate": normalized, "additions": delta,
            "decisions": deepcopy(decisions), "errors": [], "admission_allowed": False,
            "omissions_resolved": False, "semantic_review_required": True}
