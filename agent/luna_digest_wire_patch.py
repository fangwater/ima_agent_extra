"""Evidence-bounded field patches for the raw initial Luna digest wire."""
from __future__ import annotations
from copy import deepcopy
import hashlib, json

VERSION = "luna-digest-wire-patch-v2"
VALIDATION_VERSION = 'luna-digest-wire-patch-validation-v2.1'
SCALAR_FIELDS = frozenset({
    "direction", "value", "unit", "asof", "horizon", "condition", "metric_category",
    "price_direction", "valuation", "price_level", "attribution_kind", "valuation_benchmark",
    "period_text", "statistical_period_start", "statistical_period_end", "horizon_start",
    "horizon_end", "raw_value_text", "scope_text", "grade_text", "method_text",
    "measure_type", "comparison_kind", "comparison_basis_text",
})
REF_FIELDS = ("subject_mention_ids", "metric_mention_ids", "attribution_mention_ids", "evidence_ids")
PROOF_NAMES = ("statement", "subject_mention_ids", "metric_mention_ids", "attribution_mention_ids")
ACTIONS = ("preserve", "replace", "split", "pending")


def _hash(x):
    return hashlib.sha256(json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

def _need(ok, message):
    if not ok: raise ValueError(message)

def _obj(props):
    return {"type":"object", "additionalProperties":False, "properties":props, "required":list(props)}
def _arr(items, **kw): return {"type":"array", "items":items, **kw}
def _text(**kw): return {"type":"string", **kw}

def _keyed(rows, label):
    _need(isinstance(rows,list), label+" must be an array")
    result={}
    for row in rows:
        _need(isinstance(row,dict) and isinstance(row.get("key"),str) and row["key"] and row["key"] not in result,
              "invalid or duplicate "+label+" key")
        result[row["key"]]=row
    return result

def make_scope(payload, document, task, selected_claim_keys, *, atomicity_claim_keys=(), max_claims=16):
    _need(isinstance(payload,dict) and all(isinstance(payload.get(x),list) for x in ("claims","evidence","mentions")), "payload requires claims/evidence/mentions arrays")
    claims=_keyed(payload["claims"],"claim")
    ev=_keyed(payload["evidence"],"evidence"); men=_keyed(payload["mentions"],"mention")
    _need(isinstance(selected_claim_keys,list) and len(selected_claim_keys)==len(set(selected_claim_keys)), "selected claim keys must be unique")
    _need(len(selected_claim_keys)<=min(16,max_claims) and set(selected_claim_keys)<=claims.keys(), "selected claims exceed scope")
    atomic=set(atomicity_claim_keys)
    _need(atomic<=set(selected_claim_keys), "atomicity scope exceeds selected claims")
    _need(isinstance(task.get("quotes"),list), "task quotes required")
    source_ids=set(task.get("source_ids",[]))
    source_ids.update(x.get("id") for x in task.get("existing_sources",[]) if isinstance(x,dict) and isinstance(x.get("id"),str))
    return {"version":VERSION,"payload_sha256":_hash(payload),"document_sha256":document.get("sha256"),
            "task_sha256":_hash(task),"selected_claim_keys":list(selected_claim_keys),
            "atomicity_claim_keys":sorted(atomic),"claim_keys":sorted(claims),
            "evidence_keys":sorted(ev),"mention_keys":sorted(men),"source_ids":sorted(source_ids),
            "quotes":sorted(set(x for x in task["quotes"] if isinstance(x,str) and x)),"page_number":task.get("page_number")}

def patch_schema(scope):
    """Strict provider schema. Check it with the project's real provider guard."""
    from .luna_digest_omission_delta import schema as delta_schema
    from .models import _strict_schema
    delta=delta_schema()
    claim_schema=delta["properties"]["claims"]["items"]
    mention_schema=delta["properties"]["mentions"]["items"]
    evidence_schema=delta["properties"]["evidence"]["items"]
    # Reuse delta claim fields while narrowing source IDs to the host scope.
    claim_schema=deepcopy(claim_schema)
    src=claim_schema["properties"]["source_ids"]["items"]
    if scope["source_ids"]: src["enum"]=scope["source_ids"]
    claim_schema["properties"]["source_ids"]["maxItems"]=len(scope["source_ids"])
    if not scope["source_ids"]: claim_schema["properties"]["source_ids"]["maxItems"]=0
    selected=scope["selected_claim_keys"]
    proof_ref={"type":"string"} # references to response-local additions are checked by the host
    scalar=deepcopy(delta["properties"]["claims"]["items"]["properties"]["fields"]["items"])
    scalar["properties"]["name"]["enum"]=sorted(SCALAR_FIELDS)
    scalar["properties"]["evidence_ids"]["items"]=proof_ref
    field_enum={"name":{"enum":list(PROOF_NAMES)},"evidence_ids":_arr(proof_ref,minItems=1)}
    claim_key_schema={"type":"string", **({"enum":selected} if selected else {})}
    patch=_obj({"claim_key":claim_key_schema,"scalars":_arr(scalar),
        "kind":{"type":["string","null"]},"statement":{"type":["string","null"]},
        "ref_updates":_arr(_obj({"name":{"enum":list(REF_FIELDS)},"ids":_arr({"type":"string"})})),
        "proof_updates":_arr(_obj(field_enum))})
    decision=_obj({"claim_key":claim_key_schema,"action":{"enum":list(ACTIONS)},"reason":_text(minLength=1),"successor_keys":_arr(_text(),maxItems=8)})
    # Bind page and quote to the task packet. Local keys and cross-row refs are
    # checked by apply_wire_patch, since strict JSON Schema cannot express them.
    evidence_schema=deepcopy(evidence_schema)
    if scope["quotes"]: evidence_schema["properties"]["quote"]["enum"]=scope["quotes"]
    else: evidence_schema["maxItems"]=0
    if scope["page_number"] is not None: evidence_schema["properties"]["page_number"]["enum"]=[scope["page_number"]]
    predecessor_schema={"type":"string", **({"enum":scope["atomicity_claim_keys"]} if scope["atomicity_claim_keys"] else {})}
    repl=_obj({"predecessor_key":predecessor_schema,"successors":_arr(claim_schema,minItems=2,maxItems=8)})
    schema=_obj({"decisions":_arr(decision,minItems=len(selected),maxItems=len(selected)),
        "patches":_arr(patch),"mentions":_arr(mention_schema),"evidence":_arr(evidence_schema),"replacements":_arr(repl)})
    if not scope["atomicity_claim_keys"]: schema["properties"]["replacements"]["maxItems"]=0
    if not selected: schema["properties"]["patches"]["maxItems"]=0
    _strict_schema(schema)
    return schema

def _claim_proof_refs(claim, name):
    return next((p.get("evidence_ids",[]) for p in claim.get("field_proofs",[]) if p.get("name")==name),[])

def apply_wire_patch(payload, document, task, selected_claim_keys, scope, patch):
    _need(scope.get("version")==VERSION and scope.get("payload_sha256")==_hash(payload) and
          scope.get("document_sha256")==document.get("sha256") and scope.get("task_sha256")==_hash(task), "scope binding mismatch")
    _need(selected_claim_keys==scope["selected_claim_keys"], "selected claims differ from scope")
    _need(isinstance(patch,dict) and set(patch)=={"decisions","patches","mentions","evidence","replacements"}, "patch sections must match strict contract")
    result=deepcopy(payload); claims=_keyed(result["claims"],"claim"); ev=_keyed(result["evidence"],"evidence"); men=_keyed(result["mentions"],"mention")
    original_nonselected={k:deepcopy(v) for k,v in claims.items() if k not in selected_claim_keys}
    original_selected={k:deepcopy(v) for k,v in claims.items() if k in selected_claim_keys}
    original_mentions=deepcopy(result["mentions"]); original_evidence=deepcopy(result["evidence"])
    decisions={}
    for d in patch["decisions"]:
        _need(set(d)=={"claim_key","action","reason","successor_keys"} and d["claim_key"] in selected_claim_keys and d["claim_key"] not in decisions and d["action"] in ACTIONS, "invalid decision")
        _need(isinstance(d["reason"],str) and d["reason"].strip() and isinstance(d["successor_keys"],list), "invalid decision reason/successors")
        _need((d["action"]=="split") == bool(d["successor_keys"]), "only split has successor keys")
        _need(d["action"]!="split" or d["claim_key"] in scope["atomicity_claim_keys"], "split not authorized")
        decisions[d["claim_key"]]=d
    _need(set(decisions)==set(selected_claim_keys), "every selected claim requires disposition")
    patch_by={}
    for p in patch["patches"]:
        _need(set(p)=={"claim_key","scalars","kind","statement","ref_updates","proof_updates"} and p["claim_key"] in selected_claim_keys and p["claim_key"] not in patch_by, "invalid patch row")
        _need(decisions[p["claim_key"]]["action"]=="replace", "only replace decisions accept field patches")
        patch_by[p["claim_key"]]=p
    for key,d in decisions.items():
        _need((d["action"]=="replace") == (key in patch_by), "replace must have exactly one patch; other actions must have none")
    # New exact evidence must come from quotes supplied by the host task.
    for row in patch["evidence"]:
        _need(set(row)=={"key","page_number","quote"} and row["key"] not in ev and row["quote"] in scope["quotes"] and isinstance(row["page_number"],int) and not isinstance(row["page_number"],bool) and row["page_number"]==scope["page_number"], "evidence must be a new exact task quote on its page")
        ev[row["key"]]=deepcopy(row)
    all_e=set(ev); all_m=set(men)
    for row in patch["mentions"]:
        _need(set(row)=={"key","literal","entity_kind","role","evidence_ids"} and row["key"] not in men, "invalid or duplicate mention")
        from .luna_digest_omission_delta import _MENTION_ROLES
        from .report_digest import ENTITY_KINDS
        _need(row["entity_kind"] in ENTITY_KINDS and row["role"] in _MENTION_ROLES, "unsupported mention kind/role")
        _need(row["evidence_ids"] and set(row["evidence_ids"])<=all_e and any(row["literal"] in ev[x]["quote"] for x in row["evidence_ids"]), "mention evidence/literal invalid")
        men[row["key"]]=deepcopy(row)
    all_m=set(men)
    used_new_e=set(); used_new_m=set()
    for key,p in patch_by.items():
        c=claims[key]
        _need(p["kind"] is None or p["kind"] in {"observed","estimate","forecast","viewpoint"}, "invalid kind")
        _need(p["statement"] is None or isinstance(p["statement"],str), "invalid statement patch")
        _need(p["scalars"] or p["kind"] is not None or p["statement"] is not None or p["ref_updates"] or p["proof_updates"], "replace patch contains no changes")
        scalar_names=[x.get("name") for x in p["scalars"]]
        _need(len(scalar_names)==len(set(scalar_names)), "duplicate scalar field patch")
        ref_names=[x.get("name") for x in p["ref_updates"]]
        proof_names=[x.get("name") for x in p["proof_updates"]]
        _need(len(ref_names)==len(set(ref_names)) and len(proof_names)==len(set(proof_names)), "duplicate ref/proof update")
        for item in p["ref_updates"]:
            _need(isinstance(item,dict) and set(item)=={"name","ids"} and item["name"] in REF_FIELDS and
                  isinstance(item["ids"],list) and len(item["ids"])==len(set(item["ids"])), "invalid ref update")
        for item in p["proof_updates"]:
            _need(isinstance(item,dict) and set(item)=={"name","evidence_ids"} and item["name"] in PROOF_NAMES and
                  isinstance(item["evidence_ids"],list), "invalid proof update")
        proof_map={x.get("name"):x.get("evidence_ids",[]) for x in p["proof_updates"]}
        if p['statement'] is not None and p['statement']!=c.get('statement'):
            _need('statement' in proof_map,'statement patch requires statement proof')
        for ref in p["ref_updates"]:
            if ref["ids"] and ref["name"] in PROOF_NAMES:
                _need(ref["name"] in proof_map, "nonempty mention ref update requires field proof")
        for scalar in p["scalars"]:
            _need(set(scalar)=={"name","value","evidence_ids"} and scalar["name"] in SCALAR_FIELDS, "invalid scalar patch")
            refs=scalar["evidence_ids"]
            announced_e={ref for update in p["ref_updates"] if update["name"]=="evidence_ids" for ref in update["ids"]}
            _need(refs and len(refs)==len(set(refs)) and set(refs)<=all_e and set(refs)<=set(c.get("evidence_ids",[]))|announced_e, "scalar evidence ref invalid or not bound to this claim")
            _need(scalar["value"] is None or isinstance(scalar["value"],str), "scalar value must be string or null; numeric values use wire strings")
            used_new_e.update(set(refs)-set(scope["evidence_keys"]))
            c["fields"]=[f for f in c.get("fields",[]) if f.get("name")!=scalar["name"]]
            c["fields"].append({"name":scalar["name"],"value":deepcopy(scalar["value"]),"evidence_ids":deepcopy(refs)})
        if p["kind"] is not None: c["kind"]=p["kind"]
        if p["statement"] is not None: c["statement"]=p["statement"]
        for item in p["ref_updates"]:
            _need(set(item)=={"name","ids"} and item["name"] in REF_FIELDS and isinstance(item["ids"],list) and len(item["ids"])==len(set(item["ids"])), "invalid ref update")
            allowed=all_m if item["name"]!="evidence_ids" else all_e
            _need(set(item["ids"])<=allowed, "ref update escapes mention/evidence scope")
            if item["name"]=="evidence_ids": used_new_e.update(set(item["ids"])-set(scope["evidence_keys"]))
            else: used_new_m.update(set(item["ids"])-set(scope["mention_keys"]))
            c[item["name"]]=deepcopy(item["ids"])
        for item in p["proof_updates"]:
            _need(set(item)=={"name","evidence_ids"} and item["name"] in PROOF_NAMES and item["evidence_ids"] and set(item["evidence_ids"])<=all_e, "invalid proof update")
            announced_e={ref for update in p["ref_updates"] if update["name"]=="evidence_ids" for ref in update["ids"]}
            _need(set(item["evidence_ids"])<=set(c.get("evidence_ids",[]))|announced_e, "proof evidence must be bound to this claim")
            used_new_e.update(set(item["evidence_ids"])-set(scope["evidence_keys"]))
            c["field_proofs"]=[x for x in c.get("field_proofs",[]) if x.get("name")!=item["name"]]
            c["field_proofs"].append({"name":item["name"],"evidence_ids":deepcopy(item["evidence_ids"])})
    retained=[]; added=[]; added_keys=set(); replacement_keys=set(); seen_predecessors=set()
    for rep in patch["replacements"]:
        _need(isinstance(rep,dict) and set(rep)=={"predecessor_key","successors"}, "invalid split replacement row")
        pred=rep["predecessor_key"]
        _need(pred in scope["atomicity_claim_keys"] and pred in selected_claim_keys and decisions[pred]["action"]=="split" and pred not in seen_predecessors, "invalid/repeated split predecessor")
        seen_predecessors.add(pred)
        succ=rep["successors"]
        _need(len(succ)>=2 and {x["key"] for x in succ}==set(decisions[pred]["successor_keys"]), "split requires exact >=2 successor keys")
        _need(len({x.get("key") for x in succ})==len(succ) and not ({x.get("key") for x in succ}&added_keys), "successor keys must be globally unique")
        for c in succ:
            _need(c["key"] not in claims and c["key"] not in added_keys, "successor key is not new")
            _validate_delta_claim(c,all_m,all_e,set(scope["source_ids"]))
            used_new_e.update(set(c.get("evidence_ids",[]))-set(scope["evidence_keys"]))
            for f in c.get("fields",[]): used_new_e.update(set(f.get("evidence_ids",[]))-set(scope["evidence_keys"]))
            for f in c.get("field_proofs",[]): used_new_e.update(set(f.get("evidence_ids",[]))-set(scope["evidence_keys"]))
            for n in ("subject_mention_ids","metric_mention_ids","attribution_mention_ids"):
                used_new_m.update(set(c.get(n,[]))-set(scope["mention_keys"]))
            added.append(deepcopy(c)); added_keys.add(c["key"]); replacement_keys.add(c["key"])
        retained.append(deepcopy(claims[pred])); claims.pop(pred)
    _need(replacement_keys=={s for d in decisions.values() if d["action"]=="split" for s in d["successor_keys"]}, "missing or extra split replacement")
    _need(used_new_e==set(patch["evidence"][i]["key"] for i in range(len(patch["evidence"]))), "unused newly supplied evidence")
    _need(used_new_m==set(m["key"] for m in patch["mentions"]), "unused newly supplied mentions")
    result["claims"]=[claims[k] for k in [x["key"] for x in result["claims"]] if k in claims]+added
    result["mentions"]=[men[k] for k in [x["key"] for x in original_mentions]]+[men[k] for k in sorted(set(men)-set(scope["mention_keys"]))]
    result["evidence"]=[ev[k] for k in [x["key"] for x in original_evidence]]+[ev[k] for k in sorted(set(ev)-set(scope["evidence_keys"]))]
    out_claims=_keyed(result["claims"],"claim")
    _need(all(out_claims.get(k)==v for k,v in original_nonselected.items()), "nonselected claim changed")
    _need([m for m in result["mentions"] if m["key"] in scope["mention_keys"]]==original_mentions, "existing mentions changed")
    _need([e for e in result["evidence"] if e["key"] in scope["evidence_keys"]]==original_evidence, "existing evidence changed")
    changes=[]
    for key in selected_claim_keys:
        if decisions[key]["action"] in {"replace","split"}:
            changes.append({"claim_key":key,"before":deepcopy(original_selected[key]), "after":deepcopy(out_claims.get(key)),
                            "successors":[deepcopy(out_claims[s]) for s in decisions[key]["successor_keys"]]})
    return {"response":result,"decisions":deepcopy(patch["decisions"]),"retained_predecessors":retained,"field_changes":changes,
            "pending_claim_keys":[k for k,d in decisions.items() if d["action"]=="pending"]}

def _validate_delta_claim(c, mention_keys, evidence_keys, source_ids):
    _need(set(c)<=set(("key","kind","statement","subject_mention_ids","metric_mention_ids","source_ids","attribution_mention_ids","evidence_ids","field_proofs","fields")), "successor has unknown fields")
    _need(isinstance(c.get("key"),str) and c.get("kind") in {"observed","estimate","forecast","viewpoint"} and isinstance(c.get("statement"),str), "successor missing standard delta claim fields")
    _need(set(c.get("subject_mention_ids",[]))<=mention_keys and set(c.get("metric_mention_ids",[]))<=mention_keys and set(c.get("attribution_mention_ids",[]))<=mention_keys, "successor mention ref escapes scope")
    _need(set(c.get("source_ids",[]))<=source_ids and set(c.get("evidence_ids",[]))<=evidence_keys, "successor source/evidence ref escapes scope")
    _need(all(set(p.get("evidence_ids",[]))<=evidence_keys for p in c.get("field_proofs",[])) and all(set(f.get("evidence_ids",[]))<=evidence_keys for f in c.get("fields",[])), "successor proof ref escapes scope")
