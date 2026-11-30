"""Lossless compact wire and bounded, evidence-scoped candidate patches.

This module is an adapter only. Its diagnostics are not an admission decision;
call ``validate_patched`` and the ordinary review/coverage gates before import.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re

WIRE_VERSION = "luna-digest-wire-v1"
_ALIASES = {
    key: alias for key, alias in {
        "schema_version":"sv", "report_publish_time":"rp", "publication_evidence_ids":"pei",
        "run_id":"ri", "pdf_sha256":"sha", "evidence":"ev", "mentions":"mn", "sources":"so",
        "claims":"cl", "provenance":"pv", "id":"i", "page_number":"pg", "quote":"q",
        "analysis_evidence_id":"ae", "literal":"l", "entity_kind":"ek", "role":"r",
        "evidence_ids":"ei", "normalization":"nm", "entity_id":"en", "canonical_name":"cn",
        "status":"st", "reason":"rs", "producer_mention_ids":"pmi", "intermediary_mention_ids":"imi",
        "cited_source_mention_ids":"cmi", "dataset_mention_ids":"dmi", "dataset_label":"dl",
        "kind":"k", "statement":"s", "subject_mention_ids":"smi", "metric_mention_ids":"mmi",
        "source_ids":"si", "attribution_mention_ids":"ami", "direction":"d", "value":"v",
        "unit":"u", "asof":"ao", "horizon":"h", "condition":"co", "field_evidence":"fe",
        "input_claim_ids":"ici", "metric_category":"mc", "price_direction":"pd", "valuation":"va",
        "valuation_benchmark":"vb", "period_text":"pt", "statistical_period_start":"sps",
        "statistical_period_end":"spe", "horizon_start":"hs", "horizon_end":"he",
        "raw_value_text":"rv", "value_relation":"vr", "attribution_kind":"ak", "scope_text":"sc",
        "grade_text":"gt", "method_text":"mt", "price_level":"pl", "derivation":"der",
        "method":"m", "assumptions":"as", "assertion_role":"ar", "measure_type":"qt",
        "comparison_kind":"ck", "comparison_basis_text":"cb", "relation":"rel", "actor_mention_ids":"xmi",
        "target_mention_ids":"tmi", "predicate_text":"pr", "relation_type":"rt", "modality":"mo",
        "modality_text":"mot", "qualifier_text":"qu", "reviewer":"rev", "scope":"scp",
        "reviewed_claim_ids":"rci", "notes":"nt", "extractor_identity":"xi", "method":"m",
    }.items()
}
_REVERSE_ALIASES = {value: key for key, value in _ALIASES.items()}


def _encode(value, *, in_field_evidence=False):
    if isinstance(value, dict):
        out = {}
        empty = []
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("wire object keys must be strings")
            encoded_key = "a" + _ALIASES[key] if key in _ALIASES else "k" + key
            if in_field_evidence and item == []:
                empty.append(encoded_key)
                continue
            out[encoded_key] = {"!n": True} if item is None else _encode(item, in_field_evidence=(key == "field_evidence"))
        if empty:
            out["!e"] = empty
        return out
    if isinstance(value, list):
        return [_encode(item) for item in value]
    return value


def _decode(value):
    if isinstance(value, dict):
        if value == {"!n": True}:
            return None
        empty = value.get("!e", [])
        result = {}
        for key, item in value.items():
            if key == "!e":
                continue
            if key.startswith("a"):
                original = _REVERSE_ALIASES.get(key[1:])
                if original is None:
                    raise ValueError("unknown wire key alias")
            elif key.startswith("k"):
                original = key[1:]
            else:
                raise ValueError("invalid wire object key")
            result[original] = _decode(item)
        for key in empty:
            if key.startswith("a"):
                original = _REVERSE_ALIASES.get(key[1:])
            elif key.startswith("k"):
                original = key[1:]
            else:
                original = None
            if original is None or original in result:
                raise ValueError("invalid empty-field evidence marker")
            result[original] = []
        return result
    if isinstance(value, list):
        return [_decode(item) for item in value]
    return value


def _fingerprint(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compact_candidate(payload):
    """Encode a sparse wire with abbreviated keys and explicit null/empty tags."""
    if not isinstance(payload, dict):
        raise TypeError("candidate must be an object")
    return {"wire_version": WIRE_VERSION, "data": _encode(payload)}


def expand_candidate(wire):
    if not isinstance(wire, dict) or wire.get("wire_version") != WIRE_VERSION or not isinstance(wire.get("data"), dict):
        raise ValueError("unsupported or malformed Luna digest wire")
    return _decode(wire["data"])


def _diagnostic(stage, claim_id, error):
    message = str(error)
    lower = message.lower()
    if "comparison" in lower or "measure" in lower or "numeric" in lower or "raw_value" in lower:
        category = "measure"
    elif "assertion" in lower:
        category = "assertion"
    elif "relation" in lower:
        category = "relation"
    else:
        category = "structural"
    return {"stage": stage, "category": category, "claim_id": claim_id, "message": message}


def diagnose_candidate(payload, document):
    """Collect independently checkable structural, measure, assertion, relation errors."""
    from .report_digest import _by_id
    from .report_digest_measure import validate_claim_measure
    from .report_digest_assertion_role import validate_assertion_role
    from .report_digest_relation import validate_relation

    issues = []
    if not isinstance(payload, dict):
        return {"wire_version": WIRE_VERSION, "status": "diagnostics_only",
                "issues": [_diagnostic("structural", None, "Candidate must be an object")],
                "issue_count": 1, "diagnostics_complete": False, "final_validate_digest_required": True,
                "document_binding_checked": False}
    for required in ("schema_version", "run_id", "pdf_sha256", "evidence", "mentions", "sources", "claims"):
        if required not in payload:
            issues.append(_diagnostic("structural", None, "Missing top-level field: " + required))
    for collection_name in ("evidence", "mentions", "sources", "claims"):
        if not isinstance(payload.get(collection_name), list):
            issues.append(_diagnostic("structural", None, collection_name + " must be a list"))
    evidence = payload.get("evidence", [])
    mentions = payload.get("mentions", []) if isinstance(payload, dict) else []
    sources = payload.get("sources", []) if isinstance(payload, dict) else []
    claims = payload.get("claims", []) if isinstance(payload, dict) else []
    collections = (("evidence", evidence), ("mention", mentions), ("source", sources), ("claim", claims))
    maps = {}
    for label, values in collections:
        try:
            maps[label] = _by_id(values, label)
        except Exception as exc:
            issues.append(_diagnostic("structural", None, exc))
            maps[label] = {x.get("id"): x for x in values if isinstance(x, dict) and isinstance(x.get("id"), str)}
    evmap, mentionmap, sourcemap = maps["evidence"], maps["mention"], maps["source"]
    for item in evidence if isinstance(evidence, list) else []:
        if not isinstance(item, dict):
            continue
        page, quote = item.get("page_number"), item.get("quote")
        if not isinstance(page, int) or isinstance(page, bool) or page < 1 or not isinstance(quote, str) or not quote.strip():
            issues.append(_diagnostic("structural", None, "Evidence requires a positive physical page and nonempty quote"))
    for mention in mentions if isinstance(mentions, list) else []:
        if not isinstance(mention, dict):
            continue
        ident = mention.get("id")
        refs = mention.get("evidence_ids", [])
        if not isinstance(refs, list) or any(ref not in evmap for ref in refs):
            issues.append(_diagnostic("structural", ident, "Mention has invalid evidence_ids"))
    for source in sources if isinstance(sources, list) else []:
        if not isinstance(source, dict):
            continue
        ident = source.get("id")
        refs = source.get("evidence_ids", [])
        if not isinstance(refs, list) or any(ref not in evmap for ref in refs):
            issues.append(_diagnostic("structural", ident, "Source has invalid evidence_ids"))
    for claim in claims if isinstance(claims, list) else []:
        if not isinstance(claim, dict):
            continue
        ident = claim.get("id")
        scope = claim.get("evidence_ids", [])
        fields = claim.get("field_evidence", {})
        if not isinstance(scope, list) or any(ref not in evmap for ref in scope):
            issues.append(_diagnostic("structural", ident, "Claim has invalid evidence_ids"))
            scope = []
        if not isinstance(fields, dict):
            issues.append(_diagnostic("structural", ident, "field_evidence must be an object"))
            fields = {}
        else:
            for field, refs in fields.items():
                if not isinstance(refs, list) or any(ref not in evmap or ref not in scope for ref in refs):
                    issues.append(_diagnostic("structural", ident, "Invalid same-claim field evidence: " + str(field)))
        for key in ("subject_mention_ids", "metric_mention_ids", "attribution_mention_ids"):
            refs = claim.get(key, [])
            if not isinstance(refs, list) or any(ref not in mentionmap for ref in refs):
                issues.append(_diagnostic("structural", ident, "Invalid mention references: " + key))
        refs = claim.get("source_ids", [])
        if not isinstance(refs, list) or any(ref not in sourcemap for ref in refs):
            issues.append(_diagnostic("structural", ident, "Invalid source_ids"))
        for key in ("input_claim_ids",):
            refs = claim.get(key, [])
            if not isinstance(refs, list) or any(ref not in maps["claim"] for ref in refs):
                issues.append(_diagnostic("structural", ident, "Invalid claim references: " + key))
        try:
            validate_claim_measure(claim, evmap, mentionmap)
        except Exception as exc:
            issues.append(_diagnostic("measure", ident, exc))
        try:
            validate_assertion_role(claim, evmap)
        except Exception as exc:
            issues.append(_diagnostic("assertion", ident, exc))
        try:
            validate_relation(claim, evmap, mentionmap)
        except Exception as exc:
            issues.append(_diagnostic("relation", ident, exc))
    return {"wire_version": WIRE_VERSION, "status": "diagnostics_only", "issues": issues,
            "issue_count": len(issues), "diagnostics_complete": False, "final_validate_digest_required": True,
            "document_binding_checked": bool(isinstance(document, dict) and document.get("sha256") == payload.get("pdf_sha256"))}


_PATCH_FIELDS = {"comparison_kind", "raw_value_text"}
_COMPARISONS = {"yoy", "mom", "wow", "dod", "explicit_reference", "unknown", None}
_NUMBER = re.compile(r"[+−-]?\d+(?:\.\d+)?")
_SINGLE_RAW = re.compile(r"^[+−-]?\d+(?:\.\d+)?\s*(?:%|％|元/吨|万元|亿元|万吨|吨|美元/吨)?$")


def make_patch_scope(payload, diagnostics):
    """Derive the smallest editable field set from reported measure failures."""
    claims = {c.get("id"): c for c in payload.get("claims", []) if isinstance(c, dict)}
    allowed = {}
    for issue in diagnostics.get("issues", []):
        if issue.get("category") != "measure":
            continue
        claim_id = issue.get("claim_id")
        claim = claims.get(claim_id)
        if not claim:
            continue
        message = issue.get("message", "").lower()
        fields = set()
        if "comparison frequency" in message:
            fields.add("comparison_kind")
        if "raw_value_text" in message or "multiple numeric" in message:
            fields.add("raw_value_text")
        if fields:
            allowed.setdefault(claim_id, set()).update(fields)
    evidence = {e.get("id"): e for e in payload.get("evidence", []) if isinstance(e, dict)}
    return {"wire_version": WIRE_VERSION, "candidate_sha256": _fingerprint(payload), "diagnostics": deepcopy(diagnostics), "claims": {
        claim_id: {"fields": sorted(fields & _PATCH_FIELDS), "evidence_ids": sorted(set(claims[claim_id].get("evidence_ids", [])) & evidence.keys())}
        for claim_id, fields in sorted(allowed.items()) if fields & _PATCH_FIELDS}}


def apply_patch(payload, patches, scope):
    """Apply only scoped fields and their same-claim proof references."""
    result = deepcopy(payload)
    if (not isinstance(scope, dict) or set(scope) != {"wire_version", "candidate_sha256", "diagnostics", "claims"}
            or scope.get("wire_version") != WIRE_VERSION or scope.get("candidate_sha256") != _fingerprint(payload)):
        raise ValueError("patch scope is not bound to this candidate/version")
    expected_scope = make_patch_scope(payload, scope.get("diagnostics", {}))
    if scope.get("claims") != expected_scope.get("claims"):
        raise ValueError("patch scope fields do not match the supplied diagnostics")
    claim_map = {c.get("id"): c for c in result.get("claims", []) if isinstance(c, dict)}
    evidence = {e.get("id"): e for e in result.get("evidence", []) if isinstance(e, dict)}
    if not isinstance(patches, list):
        raise TypeError("patches must be a list")
    seen = set()
    for patch in patches:
        if not isinstance(patch, dict) or set(patch) != {"claim_id", "field", "value", "evidence_ids"}:
            raise ValueError("patch must contain claim_id, field, value, evidence_ids only")
        claim_id, field, value, refs = patch["claim_id"], patch["field"], patch["value"], patch["evidence_ids"]
        if (claim_id, field) in seen:
            raise ValueError("duplicate claim-field patch")
        seen.add((claim_id, field))
        claim = claim_map.get(claim_id)
        authorized = scope.get("claims", {}).get(claim_id, {})
        if set(authorized) != {"fields", "evidence_ids"}:
            raise ValueError("patch claim scope has unknown fields")
        if claim is None or field not in authorized.get("fields", []) or field not in _PATCH_FIELDS:
            raise ValueError("patch field is not authorized")
        scope_ids = set(authorized.get("evidence_ids", []))
        if not isinstance(refs, list) or not refs or len(refs) != len(set(refs)) or any(ref not in evidence or ref not in claim.get("evidence_ids", []) or ref not in scope_ids for ref in refs):
            raise ValueError("patch evidence must be existing same-claim evidence")
        if len({evidence[ref].get("page_number") for ref in refs}) != 1:
            raise ValueError("patch evidence must be on one physical page")
        if field == "comparison_kind":
            if value not in _COMPARISONS:
                raise ValueError("comparison_kind is outside the contract enum")
            basis = claim.get("comparison_basis_text")
            proof_text = " ".join(evidence[ref].get("quote", "") for ref in refs)
            if value not in (None, "unknown"):
                if value == "explicit_reference":
                    explicit = isinstance(basis, str) and basis in proof_text
                else:
                    direct = {"yoy": ("同比",), "mom": ("月环比", "月度环比"), "wow": ("周环比", "周度环比", "环比上周"), "dod": ("日环比", "日度环比")}[value]
                    explicit = any(token in proof_text for token in direct) and isinstance(basis, str) and basis in proof_text
                if not explicit:
                    raise ValueError("comparison_kind requires explicit frequency and bound basis in cited evidence")
            claim[field] = value
            claim.setdefault("field_evidence", {})[field] = deepcopy(refs)
        elif field == "raw_value_text":
            if value is not None:
                if not isinstance(value, str) or not _SINGLE_RAW.fullmatch(value.strip()) or len(_NUMBER.findall(value)) != 1:
                    raise ValueError("raw_value_text must be null or one original numeric carrier")
                if not any(value in evidence[ref].get("quote", "") for ref in refs):
                    raise ValueError("raw_value_text must be an exact substring of cited original evidence")
                if claim.get("value") is not None:
                    try:
                        raw_number = Decimal(_NUMBER.search(value).group(0).replace("−", "-"))
                        scalar = Decimal(str(claim["value"]).replace("−", "-").replace(",", ""))
                    except (InvalidOperation, ValueError, TypeError):
                        raise ValueError("raw carrier cannot be checked against the original scalar") from None
                    if not raw_number.is_finite() or not scalar.is_finite() or raw_number != scalar:
                        raise ValueError("raw carrier numeric value must match the existing scalar")
                unit = claim.get("unit")
                suffix = re.sub(r"^[+−-]?\d+(?:\.\d+)?\s*", "", value.strip())
                if suffix and unit and suffix not in {unit, unit.replace("％", "%")} :
                    raise ValueError("raw carrier unit must match the existing unit")
            claim[field] = value
            claim.setdefault("field_evidence", {})[field] = deepcopy(refs) if value is not None else []
    return result


def validate_patched(payload, document):
    from .report_digest import validate_digest
    return validate_digest(payload, document)
