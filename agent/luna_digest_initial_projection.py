"""Host projection and isolated validation for initial-page raw claims.

This code turns the omission-shaped wire decision into a candidate-existence
control row per claim. It preserves the original response elsewhere and makes
no semantic support, completeness, or admission judgment.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import uuid

from .luna_digest_omission_delta import VERSION as DELTA_VERSION, NATIVE_VERSION, merge

VERSION = "luna-digest-initial-projection-v2"


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _namespace(value):
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return uuid.uuid5(uuid.NAMESPACE_URL, str(value))


def _claim_references(claim):
    mentions = set()
    for name in ("subject_mention_ids", "metric_mention_ids", "attribution_mention_ids"):
        mentions.update(x for x in claim.get(name, []) if isinstance(x, str))
    evidence = set(x for x in claim.get("evidence_ids", []) if isinstance(x, str))
    for proof in claim.get("field_proofs", []):
        evidence.update(x for x in proof.get("evidence_ids", []) if isinstance(x, str))
    for field in claim.get("fields", []):
        evidence.update(x for x in field.get("evidence_ids", []) if isinstance(x, str))
    return mentions, evidence


def _map_claim(candidate, task, claim, raw_mentions, raw_evidence, namespace, *, alias_audit=None):
    """Build one minimal response subgraph, reusing prior projected IDs."""
    ns = _namespace(namespace)
    old_e = {x["id"]: x for x in candidate.get("evidence", [])}
    old_m = {x["id"]: x for x in candidate.get("mentions", [])}
    mention_keys, evidence_keys = _claim_references(claim)
    evidence_by_key = {x.get("key"): x for x in raw_evidence if isinstance(x, dict)}
    mention_by_key = {x.get("key"): x for x in raw_mentions if isinstance(x, dict)}
    evidence_rows, evidence_ref_map, evidence_shapes = [], {}, {}

    def mapped_refs(values, mapping, location):
        mapped=[mapping.get(x,x) for x in values]
        # Raw duplicate references remain invalid. Only aliases proven equal
        # by the existing page/quote or complete mention-shape maps collapse.
        if alias_audit is not None and len(values)==len(set(values)) and len(mapped)!=len(set(mapped)):
            unique=list(dict.fromkeys(mapped))
            alias_audit.append({'claim_key':claim['key'],'location':location,'before':values,
                'mapped_before_deduplication':mapped,'after':unique,
                'reason':'Distinct local keys resolved to identical existing evidence/mention shape'})
            return unique
        return mapped

    # Resolve every referenced quote to either a prior accepted evidence ID or
    # one stable new evidence ID. Identical page/quote rows are one structure.
    needed_evidence = set(evidence_keys)
    for key in mention_keys:
        mention = mention_by_key.get(key)
        if mention:
            needed_evidence.update(x for x in mention.get("evidence_ids", []) if isinstance(x, str))
    old_shapes = {(x.get("page_number"), x.get("quote")): x["id"] for x in old_e.values()}
    for key in sorted(needed_evidence):
        row = evidence_by_key.get(key)
        if row is None:
            if key in old_e:
                evidence_ref_map[key] = key
                continue
            raise ValueError("missing evidence row/reference: " + str(key))
        shape = (row.get("page_number"), row.get("quote"))
        if shape in old_shapes:
            evidence_ref_map[key] = old_shapes[shape]
            continue
        if shape in evidence_shapes:
            evidence_ref_map[key] = evidence_shapes[shape]
            continue
        stable_id = str(uuid.uuid5(ns, "evidence:" + key))
        if stable_id in old_e:
            existing = old_e[stable_id]
            if (existing.get("page_number"), existing.get("quote")) != shape:
                raise ValueError("stable evidence ID conflicts with prior accepted structure")
            evidence_ref_map[key] = stable_id
            old_shapes[shape] = stable_id
            continue
        evidence_ref_map[key] = key
        evidence_shapes[shape] = key
        evidence_rows.append(deepcopy(row))

    old_mention_shapes = {(x.get("literal"), x.get("entity_kind"), x.get("role"),
                           tuple(x.get("evidence_ids", []))): x["id"] for x in old_m.values()}
    mention_rows, mention_ref_map, mention_shapes = [], {}, {}
    for key in sorted(mention_keys):
        row = mention_by_key.get(key)
        if row is None:
            if key in old_m:
                mention_ref_map[key] = key
                continue
            raise ValueError("missing mention row/reference: " + str(key))
        mapped_evidence = mapped_refs(row.get('evidence_ids',[]),evidence_ref_map,'mention:'+key+':evidence_ids')
        resolved_ids = []
        for ref in mapped_evidence:
            resolved_ids.append(ref if ref in old_e else str(uuid.uuid5(ns, "evidence:" + ref)))
        shape = (row.get("literal"), row.get("entity_kind"), row.get("role"), tuple(resolved_ids))
        if shape in old_mention_shapes:
            mention_ref_map[key] = old_mention_shapes[shape]
            continue
        if shape in mention_shapes:
            mention_ref_map[key] = mention_shapes[shape]
            continue
        stable_id = str(uuid.uuid5(ns, "mention:" + key))
        if stable_id in old_m:
            existing = old_m[stable_id]
            existing_shape = (existing.get("literal"), existing.get("entity_kind"), existing.get("role"),
                              tuple(existing.get("evidence_ids", [])))
            if existing_shape != shape:
                raise ValueError("stable mention ID conflicts with prior accepted structure")
            mention_ref_map[key] = stable_id
            old_mention_shapes[shape] = stable_id
            continue
        mention_ref_map[key] = key
        mention_shapes[shape] = key
        mention_rows.append({**deepcopy(row), "evidence_ids": mapped_evidence})

    projected_claim = deepcopy(claim)
    for name in ("subject_mention_ids", "metric_mention_ids", "attribution_mention_ids"):
        projected_claim[name] = mapped_refs(claim.get(name,[]),mention_ref_map,name)
    projected_claim["evidence_ids"] = mapped_refs(claim.get('evidence_ids',[]),evidence_ref_map,'evidence_ids')
    for proof in projected_claim.get("field_proofs", []):
        proof["evidence_ids"] = mapped_refs(proof.get('evidence_ids',[]),evidence_ref_map,'proof:'+proof['name'])
    for field in projected_claim.get("fields", []):
        field["evidence_ids"] = mapped_refs(field.get('evidence_ids',[]),evidence_ref_map,'field:'+field['name'])

    local_task = deepcopy(task)
    local_task["existing_mentions"] = [deepcopy(x) for x in candidate.get("mentions", [])]
    local_task["existing_sources"] = [deepcopy(x) for x in candidate.get("sources", [])]
    local_task["existing_claims"] = [deepcopy(x) for x in candidate.get("claims", [])]
    local_task["bound_evidence"] = [deepcopy(x) for x in candidate.get("evidence", [])]
    response = {"decisions": [{"omission_id": task["omission_id"], "status": "proposed",
                "reason": "Host control mapping: this initial_page claim exists; original decision retained in detached_context.",
                "claim_keys": [claim["key"]]}], "evidence": evidence_rows, "mentions": mention_rows,
               "claims": [projected_claim]}
    return local_task, response


def project(candidate, document, task, response, namespace=None, *, contract_version=DELTA_VERSION):
    """Validate each raw claim independently and return an exact partition.

    ``proposal`` is the cumulative, validated candidate/delta for accepted
    subgraphs, or ``None`` if no claim passed. Validation means structural and
    evidence-contract validity only; semantic support and admission stay false.
    """
    if contract_version not in {DELTA_VERSION, NATIVE_VERSION}:
        raise ValueError("Unknown wire contract version")
    source_proofs = []
    alias_changes = []
    if not isinstance(candidate, dict) or not isinstance(document, dict) or not isinstance(task, dict):
        raise ValueError("candidate, document, and task must be objects")
    if not isinstance(response, dict) or set(response) != {"decisions", "evidence", "mentions", "claims"}:
        raise ValueError("response must contain exactly decisions/evidence/mentions/claims")
    if task.get("scope") != "initial_page" or task.get("task_origin") != "initial_page":
        raise ValueError("initial-page scope/task origin required")
    claims = response.get("claims")
    if (not isinstance(claims, list) or not isinstance(response.get("evidence"), list) or
            not isinstance(response.get("mentions"), list) or not isinstance(response.get("decisions"), list)):
        raise ValueError("response claims/evidence/mentions/decisions must be arrays")
    if any(not isinstance(c, dict) for c in claims):
        raise ValueError("claim rows must be objects")
    if len({c.get("key") for c in claims}) != len(claims):
        raise ValueError("claims need unique local keys")
    ns = _namespace(namespace if namespace is not None else task.get("task_id", task.get("omission_id")))
    response_sha = _hash(response)
    original_decisions = deepcopy(response.get("decisions", []))
    source_decision = next((d for d in original_decisions if d.get("omission_id") == task.get("omission_id")), None)
    raw_mentions = response["mentions"]
    raw_evidence = response["evidence"]
    def duplicate_keys(rows):
        seen, duplicates = set(), set()
        for row in rows:
            key = row.get("key") if isinstance(row, dict) else None
            if not isinstance(key, str) or not key:
                continue
            if key in seen:
                duplicates.add(key)
            seen.add(key)
        return duplicates
    duplicate_mention_keys = duplicate_keys(raw_mentions)
    duplicate_evidence_keys = duplicate_keys(raw_evidence)
    duplicate_key_rows = {"mentions": [deepcopy(m) for m in raw_mentions if isinstance(m, dict) and m.get("key") in duplicate_mention_keys],
                          "evidence": [deepcopy(e) for e in raw_evidence if isinstance(e, dict) and e.get("key") in duplicate_evidence_keys]}
    mentions_used = set()
    evidence_used = set()
    partitions = []
    accepted = []
    current = deepcopy(candidate)
    last_proposal = None

    for claim in claims:
        key = claim.get("key") if isinstance(claim, dict) else None
        if not isinstance(key, str) or not key:
            partitions.append({"claim_key": key, "status": "validation_pending", "error": "claim has no stable wire key"})
            continue
        refs_m, refs_e = _claim_references(claim)
        mentions_used.update(refs_m)
        evidence_used.update(refs_e)
        try:
            ambiguous_mentions = sorted(refs_m & duplicate_mention_keys)
            ambiguous_evidence = sorted(refs_e & duplicate_evidence_keys)
            for mention in raw_mentions:
                if isinstance(mention, dict) and mention.get("key") in refs_m:
                    ambiguous_evidence.extend(x for x in mention.get("evidence_ids", []) if x in duplicate_evidence_keys)
            if ambiguous_mentions or ambiguous_evidence:
                raise ValueError("duplicate raw local key(s): mentions=" + repr(ambiguous_mentions) +
                                 ", evidence=" + repr(sorted(set(ambiguous_evidence))))
            local_task, local_response = _map_claim(current, task, claim, raw_mentions, raw_evidence, ns,
                alias_audit=alias_changes if contract_version==NATIVE_VERSION else None)
            for mention_key in refs_m:
                mention = next((m for m in raw_mentions if m.get("key") == mention_key), None)
                if mention:
                    evidence_used.update(mention.get("evidence_ids", []))
            result = merge(current, document, [local_task], local_response, namespace=ns, contract_version=contract_version)
            source_proofs.extend(result.get("source_proofs", []))
            current = result["candidate"]
            last_proposal = result
            accepted.append(key)
            partitions.append({"claim_key": key, "status": "accepted_for_review", "structural_valid": True,
                               "semantic_support": "not_assessed", "error": None})
        except Exception as exc:
            partitions.append({"claim_key": key, "status": "validation_pending", "structural_valid": False,
                               "semantic_support": "not_assessed",
                               "error": type(exc).__name__ + ": " + str(exc),
                               "raw_claim": deepcopy(claim)})

    # Add all successful projected additions to the final wire delta while
    # retaining exact IDs from the cumulative validator-produced candidate.
    if last_proposal is not None:
        old_ids = {name: {x["id"] for x in candidate.get(name, [])}
                   for name in ("evidence", "mentions", "claims")}
        additions = {name: [deepcopy(x) for x in current.get(name, []) if x["id"] not in old_ids[name]]
                     for name in ("evidence", "mentions", "claims")}
        projected_decisions = [{"omission_id": task["omission_id"], "status": "proposed",
            "reason": "Host control mapping for initial_page; does not assert completeness.",
            "claim_keys": list(accepted)}] if accepted else []
        last_proposal["additions"] = {"version": contract_version,
            "provenance": {"namespace": str(ns), "response_sha256": response_sha},
            "decisions": projected_decisions, **additions,
            "admission_allowed": False, "omissions_resolved": False}
        last_proposal["projected_candidate"] = current
        last_proposal["decisions"] = deepcopy(projected_decisions)
        last_proposal["scope"] = "initial_page"
        last_proposal["task_origin"] = "initial_page"
        last_proposal["semantic_support"] = "not_assessed"
        last_proposal["admission_allowed"] = False
        last_proposal["omissions_resolved"] = False

    # Exact partition assertion prevents an accidental accepted/pending gap.
    if len(partitions) != len(claims) or {p.get("claim_key") for p in partitions} != {c.get("key") for c in claims}:
        raise RuntimeError("projection did not partition every source claim exactly once")
    referenced_mention_keys = mentions_used
    referenced_evidence_keys = evidence_used
    detached = {"scope": "initial_page", "task_origin": "initial_page",
        "source_response_sha256": response_sha, "original_decisions": original_decisions,
        "decision_control_mapping": {"raw_status": source_decision.get("status") if source_decision else None,
            "mapped_status": "candidate-exists-per-claim", "status_reason_preserved": source_decision.get("reason") if source_decision else None},
        "partitions": deepcopy(partitions), "unreferenced_mentions": [deepcopy(m) for m in raw_mentions
            if m.get("key") not in referenced_mention_keys],
        "unreferenced_evidence": [deepcopy(e) for e in raw_evidence if e.get("key") not in referenced_evidence_keys],
        "duplicate_key_rows": duplicate_key_rows,
        "source_graph_status": "pending_where_unrepresented",
        "semantic_support": "not_assessed", "full_document_coverage": False,
        "admission_allowed": False}
    return {**({"contract_version":contract_version, "source_proofs":source_proofs,
                "projection_version":VERSION,"reference_alias_changes":alias_changes} if contract_version == NATIVE_VERSION else {}),
            "proposal": last_proposal, "partitions": partitions, "detached_context": detached,
            "source_response_sha256": response_sha, "original_decisions": original_decisions,
            "admission_allowed": False, "semantic_support": "not_assessed",
            "full_document_coverage": False, "accepted_claim_keys": accepted,
            "wire_claim_id_map": ({key: str(uuid.uuid5(ns, "claim:" + key)) for key in accepted}),
            "validation_pending_claim_keys": [p["claim_key"] for p in partitions if p["status"] == "validation_pending"]}
