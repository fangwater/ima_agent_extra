"""Strict native text and declared interval proof for the opt-in wire v2."""
from copy import deepcopy
from decimal import Decimal
import re

from .report_digest import _native_mention_proof
from .storage import digest_file, project_path

VERSION = "luna-digest-source-contract-v2"
NUMBER = r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"


def _native_proof(path, literal, evidence):
    proof = _native_mention_proof(path, literal, evidence)
    if re.match(r"\s*[+−-]?\d", literal):
        import pymupdf
        with pymupdf.open(path) as pdf:
            blocks = pdf[proof["page_number"]-1].get_text("rawdict", sort=True)["blocks"]
            for at_start, frag in ((True, proof["fragments"][0]), (False, proof["fragments"][-1])):
                if not at_start and not re.search(r"\d\s*$", literal):
                    continue  # A unit followed by punctuation is not a truncated number.
                line = blocks[frag["block_index"]]["lines"][frag["line_index"]]
                chars = [ch for span in line["spans"] for ch in span["chars"]]
                box = frag["character_bboxes"][0 if at_start else -1]
                hits = [i for i,ch in enumerate(chars) if all(abs(a-b)<0.02 for a,b in zip(ch["bbox"],box))]
                if len(hits) != 1:
                    raise ValueError("Numeric boundary geometry is ambiguous")
                pos = hits[0] + (-1 if at_start else 1)
                adjacent = chars[pos]["c"] if 0 <= pos < len(chars) else ""
                if adjacent in set("0123456789.,，．+−-"):
                    raise ValueError("Native numeric carrier truncates a number or its sign")
    return proof


def literal_proof(document, literal, evidence):
    """Prove a supplied string, never manufacture a quote or a missing unit."""
    path = project_path(document["pdf_path"])
    if digest_file(path) != document["sha256"]:
        raise ValueError("Source PDF hash changed")
    if not isinstance(literal, str) or not literal.strip() or not evidence:
        raise ValueError("Nonempty original literal and field evidence required")
    import pymupdf
    with pymupdf.open(path) as pdf:
        for e in evidence:
            page = e.get("page_number")
            if (not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= len(pdf)
                    or not isinstance(e.get("quote"), str) or not e["quote"]
                    or e["quote"] not in pdf[page-1].get_text("text", sort=True)):
                raise ValueError("Field evidence is not original physical-page text")
    exact = [e["id"] for e in evidence if literal in e["quote"]]
    if exact:
        if digest_file(path) != document["sha256"]:
            raise ValueError("Source PDF changed during literal proof")
        return {"kind": "verbatim_in_bound_quote", "literal": literal,
                "evidence_ids": exact, "pdf_sha256": document["sha256"]}
    proof = _native_proof(path, literal, evidence)
    if not proof.get("strict_scope_and_codepoints_verified") or not proof.get("unique"):
        raise ValueError("Strict unique native character proof required")
    if proof.get("pdf_sha256") != document["sha256"] or digest_file(path) != document["sha256"]:
        raise ValueError("Source PDF changed during native proof")
    return proof


def range_proof(document, claim, evidence):
    """Prove the two bounds of an ALREADY declared range; infer no scalar."""
    if claim.get("measure_type") != "range" or claim.get("value") is not None:
        raise ValueError("Range requires declared measure_type=range and no scalar value")
    raw = claim.get("raw_value_text")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 128:
        raise ValueError("Range needs a bounded original two-endpoint carrier")
    # Both patterns preserve original order and all original text. The second
    # supports report wording such as '23230 元/吨，最高为23715 元/吨'.
    # A printed noun after a declared unit is part of the original carrier,
    # not a different unit. Keep the full carrier/proof; do not strip bounds,
    # approximation or threshold words such as 附近/以上/左右.
    parsed_raw = raw
    annotation = None
    declared_unit = claim.get("unit")
    compact = lambda s: re.sub(r"\s+", "", s)
    if isinstance(declared_unit, str) and declared_unit.strip():
        for suffix in ("区域", "区间"):
            if compact(raw).endswith(compact(declared_unit) + suffix):
                parsed_raw = re.sub(re.escape(suffix) + r"\s*$", "", raw)
                annotation = suffix
                break
    unit = r"[^\d+−–—~～至到,，;；:：。()（）\n-]*?"
    patterns = [
        rf"\s*(?:约|大约)?\s*(?P<lower>{NUMBER})\s*(?P<unit1>{unit})\s*(?:[-–—~～]|至|到)\s*(?P<upper>{NUMBER})\s*(?P<unit2>{unit})\s*",
        rf"\s*(?:最低(?:为)?\s*)?(?P<lower>{NUMBER})\s*(?P<unit1>{unit})\s*[，,]\s*最高(?:为)?\s*(?P<upper>{NUMBER})\s*(?P<unit2>{unit})\s*",
    ]
    match = next((m for p in patterns if (m := re.fullmatch(p, parsed_raw))), None)
    if match is None:
        raise ValueError("Range carrier must retain exactly two ordered original bounds")
    bounds = [match.group("lower"), match.group("upper")]
    decimals = [Decimal(v.replace(",", "").replace("−", "-")) for v in bounds]
    if not all(v.is_finite() for v in decimals) or decimals[0] > decimals[1]:
        raise ValueError("Range bounds cannot be reordered or nonfinite")
    refs = claim.get("field_evidence", {}).get("raw_value_text", [])
    scope = claim.get("evidence_ids", [])
    if not refs or len(set(refs)) != len(refs) or not set(refs) <= set(scope) or not set(refs) <= set(evidence):
        raise ValueError("Range needs same-claim original raw proof")
    bound = [evidence[i] for i in refs]
    if len({e["page_number"] for e in bound}) != 1:
        raise ValueError("Range field must belong to one physical page")
    native = literal_proof(document, raw, bound)
    units = [compact(match.group(k)) for k in ("unit1", "unit2")]
    unit_proof = None
    if declared_unit:
        if any(u and u != compact(declared_unit) for u in units):
            raise ValueError("Range mixes a different unit or another measure")
        unit_refs = claim.get("field_evidence", {}).get("unit", [])
        if not unit_refs or not set(unit_refs) <= set(scope) or not set(unit_refs) <= set(evidence):
            raise ValueError("Range unit has no same-claim original proof")
        if {evidence[i]["page_number"] for i in unit_refs} != {e["page_number"] for e in bound}:
            raise ValueError("Range and its unit must belong to the same physical page")
        unit_proof = literal_proof(document, declared_unit, [evidence[i] for i in unit_refs])
    elif any(units):
        raise ValueError("Range contains unit text that has not been structurally identified")
    return {"version": VERSION, "raw_value_text": raw, "reported_bounds": bounds,
        "numeric_bounds": [str(v) for v in decimals], "native_proof": native, "unit_proof": unit_proof,
        "scalar_inferred": False, "semantic_review_required": True, "comparability_granted": False,
        **({"surface_annotation": annotation, "original_carrier_preserved": True} if annotation else {})}


def materialize_declared_ranges(wire, document):
    """Copy existing range semantics into the required redundant relation field.

    Only a model-declared range with complete original bounds qualifies. No
    label is inferred from numbers, no midpoint/value is invented, and an
    existing conflicting/unknown relation is never overwritten.
    """
    result = deepcopy(wire); changes = []; pending = []
    evidence = {e["key"]: {**e, "id":e["key"]} for e in wire["evidence"]}
    for c in result["claims"]:
        fields = c["fields"]; names = [f["name"] for f in fields]
        if len(names) != len(set(names)):
            continue
        values = {f["name"]: f["value"] for f in fields}
        if values.get("measure_type") != "range" or "value_relation" in values:
            continue
        scalar = {**values, "evidence_ids": c["evidence_ids"],
            "field_evidence": {f["name"]: f["evidence_ids"] for f in fields}}
        try:
            proof = range_proof(document, scalar, evidence)
            refs = list(dict.fromkeys(scalar["field_evidence"]["measure_type"] + scalar["field_evidence"]["raw_value_text"]))
            if not set(refs) <= set(c["evidence_ids"]):
                raise ValueError("Declared range proof escapes the claim")
            added = {"name": "value_relation", "value": "range", "evidence_ids": refs}
            fields.append(added)
            changes.append({"claim_key": c["key"], "added_field": added, "proof": proof,
                "reason": "Materialize the already declared range in the compatible wire; no new semantic choice."})
        except (ValueError, KeyError) as exc:
            pending.append({"claim_key": c["key"], "reason": str(exc)})
    return {"response":result, "changes":changes, "pending":pending, "model_calls":0,
            "admission_allowed":False, "version":VERSION}


def bind_existing_proofs(wire, document, selected_claim_keys):
    """Complete only already chosen mention or literal proof, inside this page.

    Raw scalar carriers may use a missing adjacent-line reference that was
    already in the claim scope. This never searches arbitrary document text
    for a convenient value or assigns new entities/metrics.
    """
    result = deepcopy(wire); changes = []; pending = []
    evidence = {e["key"]: {**e, "id": e["key"]} for e in wire["evidence"]}
    mentions = {m["key"]: m for m in wire["mentions"]}
    for c in result["claims"]:
        if c["key"] not in selected_claim_keys:
            continue
        for row in c["field_proofs"]:
            if row["name"] not in {"subject_mention_ids", "metric_mention_ids", "attribution_mention_ids"}:
                continue
            for mid in c[row["name"]]:
                mention = mentions.get(mid)
                if not mention or set(mention["evidence_ids"]) & set(row["evidence_ids"]):
                    continue
                # Only the existing mention's original reference may close this
                # gap. Do not reassign a same-spelled entity to another quote.
                for eid in mention["evidence_ids"]:
                    e = evidence.get(eid)
                    claim_pages = {evidence[k]["page_number"] for k in c["evidence_ids"] if k in evidence}
                    if not e or claim_pages != {e["page_number"]} or mention["literal"] not in e["quote"]:
                        continue
                    try:
                        proof = literal_proof(document, mention["literal"], [e])
                    except ValueError:
                        continue
                    before = list(row["evidence_ids"])
                    row["evidence_ids"].append(eid)
                    if eid not in c["evidence_ids"]:
                        c["evidence_ids"].append(eid)
                    changes.append({"claim_key":c["key"], "field":row["name"], "before":before,
                        "after":list(row["evidence_ids"]), "proof":proof, "mention_key":mid,
                        "quote_occurrence_count":e["quote"].count(mention["literal"]),
                        "unique_occurrence_claimed":False})
                    break
        for f in c["fields"]:
            if f["name"] not in {"raw_value_text", "unit"} or not isinstance(f["value"], str):
                continue
            try:
                literal_proof(document, f["value"], [evidence[eid] for eid in f["evidence_ids"]])
                continue
            except ValueError:
                pass
            try:
                scope = [evidence[eid] for eid in c["evidence_ids"]]
                # A unique native character proof is required for expansion,
                # even when a different quote contains an exact occurrence.
                proof = _native_proof(project_path(document["pdf_path"]), f["value"], scope)
                used = set(proof["evidence_ids"])
                if not used & set(f["evidence_ids"]) or not used <= set(c["evidence_ids"]):
                    raise ValueError("Native field expansion must retain an originally selected reference")
                if digest_file(project_path(document["pdf_path"])) != document["sha256"]:
                    raise ValueError("Source PDF changed")
                before = list(f["evidence_ids"])
                f["evidence_ids"] = list(dict.fromkeys(before + sorted(used)))
                if f["evidence_ids"] != before:
                    changes.append({"claim_key":c["key"], "field":f["name"], "before":before,
                        "after":list(f["evidence_ids"]), "proof":proof})
            except ValueError as exc:
                pending.append({"claim_key":c["key"], "field":f["name"], "reason":str(exc)})
    return {"version":VERSION, "response":result, "changes":changes, "pending":pending,
            "model_calls":0, "admission_allowed":False}
