"""Opt-in native/range wire recovery: deterministic tools, one local review."""
from __future__ import annotations

import argparse
from collections import Counter
import fcntl
import json

from .luna_digest_initial import ROOT, _rooted, _read, _write, _sha, _hash, _dependencies
from .luna_digest_initial_projection import project
from .luna_digest_omission_delta import NATIVE_VERSION
from .luna_digest_page_repair import source_page, review_schema, normalize_review
from .luna_digest_patch_followup import REVIEW_GUIDE
from .luna_digest_source_contract import bind_existing_proofs, materialize_declared_ranges
from .luna_digest_stage import run_stage
from .luna_digest_scalar_carrier import materialize_point_scalars, numeric_coverage

VERSION = "luna-digest-native-wire-runner-v2"
DEPENDENCIES = sorted(set([p for p in _dependencies() if not p.startswith("runtime:")] +
    ["agent/"+p+".py" for p in ("luna_digest_native_wire", "luna_digest_source_contract", "luna_digest_scalar_carrier", "luna_digest_stage",
    "luna_digest_page_repair", "luna_digest_initial_recover", "luna_digest_patch_followup")]))


def verified_run(folder, *, lock_name):
    saved = _read(folder / "run.json")
    if (folder / "run.sha256").read_text().strip() != _sha(folder / "run.json"):
        raise ValueError("Run receipt checksum mismatch")
    actual = {str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file() and
              str(p.relative_to(folder)) not in {"run.json", "run.sha256", lock_name}}
    if actual != set(saved["artifacts"]):
        raise ValueError("Run artifact set changed")
    for rel, h in saved["artifacts"].items():
        path = folder / rel
        if not path.resolve().is_relative_to(folder) or _sha(path) != h:
            raise ValueError("Run artifact checksum mismatch")
    return saved


def process(source_dir, output_dir, *, review=False, point_scalars=False, transport=None):
    source = _rooted(source_dir)
    # Existing source receipts use either of these scoped locks.
    lock = next((name for name in (".native-wire.lock", ".followup.lock", ".repair.lock") if (source/name).exists()), ".repair.lock")
    prior = verified_run(source, lock_name=lock)
    if prior["identity"].get("simulation"):
        raise ValueError("Production source cannot be a simulated repair")
    page_dir = _rooted(ROOT / prior["result"]["source"])
    page_number = _read(page_dir / "task.json")["page_number"]
    page_dir, _, doc, task, candidate = source_page(page_dir.parent.parent, page_number)
    wire = _read(source / "wire-final.json")
    previous_projection = _read(source / "projection-final.json")
    namespace = (previous_projection["proposal"]["additions"]["provenance"]["namespace"]
                 if previous_projection["proposal"] else _hash(prior["identity"]))
    out = _rooted(output_dir, exists=False); out.mkdir(parents=True, exist_ok=True)
    identity = {"version":VERSION, "source_dir":str(source.relative_to(ROOT)), "source_run_sha256":_sha(source/"run.json"),
        "contract_version":NATIVE_VERSION, "review":bool(review), "point_scalars":bool(point_scalars), "simulation":transport is not None,
        "namespace":namespace, "dependencies":{p:_sha(ROOT/p) for p in DEPENDENCIES},
        "runtime":{k:v for k,v in _dependencies().items() if k.startswith("runtime:")}}
    with (out/".native-wire.lock").open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (out/"run.json").exists():
            saved = verified_run(out, lock_name=".native-wire.lock")
            if saved["identity"] != identity:
                raise ValueError("Recovery source/options/dependencies changed")
            return {**saved["result"], "reused":True, "new_model_calls":0}
        if any(p.name != ".native-wire.lock" for p in out.iterdir()):
            raise RuntimeError("Interrupted recovery reserved; no automatic retry")
        _write(out/"input-binding.json",identity)
        old_valid = set(previous_projection["accepted_claim_keys"])
        selected = previous_projection["validation_pending_claim_keys"]
        binding = bind_existing_proofs(wire, doc, selected)
        ranges = materialize_declared_ranges(binding["response"],doc)
        final_wire = ranges["response"]
        scalar_changes=[]
        if point_scalars:
            scalar=materialize_point_scalars(final_wire,doc)
            _write(out/"point-scalars.json",scalar)
            final_wire=scalar['response'];scalar_changes=[c['claim_key'] for c in scalar['changes']]
        coverage=numeric_coverage(final_wire)
        _write(out/"quantity-coverage.json",coverage)
        projection = project(candidate,doc,task,final_wire,namespace=namespace,contract_version=NATIVE_VERSION)
        new_keys = [k for k in projection["accepted_claim_keys"] if k not in old_valid]
        review_keys=[k for k in projection["accepted_claim_keys"] if k in new_keys or k in scalar_changes]
        lost_keys = sorted(old_valid-set(projection["accepted_claim_keys"]))
        _write(out/"bindings.json",binding); _write(out/"ranges.json",ranges)
        _write(out/"wire-final.json",final_wire); _write(out/"projection-final.json",projection)
        result = {"source":str(page_dir.relative_to(ROOT)), "prior_run":str(source.relative_to(ROOT)), "page":page_number,
            "original_claim_count":len(wire["claims"]), "final_wire_claim_count":len(final_wire["claims"]),
            "new_valid_claim_keys":new_keys, "valid_after":len(projection["accepted_claim_keys"]), "lost_valid_claim_keys":lost_keys,
            "validation_pending_claim_keys":projection["validation_pending_claim_keys"],
            "semantic_pending_claim_keys":[k for k in prior["result"].get("semantic_pending_claim_keys",[]) if k not in new_keys],
            "review_claim_keys":review_keys, "quantity_coverage_pending_claim_keys":coverage['pending_claim_keys'],
            "model_calls":0, "simulated_calls":0, "semantic_patch_calls":0,
            "extraction_calls":0, "database_writes":0, "admission_allowed":False, "full_document_coverage":False,
            "status":"review_pending" if review_keys else "no_new_review_needed"}
        if lost_keys:
            result["status"] = "contract_regression_pending"
        elif review and review_keys:
            proposal = projection["proposal"]["candidate"]
            ids = [projection["wire_claim_id_map"][k] for k in review_keys]
            claims = [c for c in proposal["claims"] if c["id"] in ids]
            mids = {m for c in claims for n in ("subject_mention_ids","metric_mention_ids","attribution_mention_ids") for m in c[n]}
            mentions = [m for m in proposal["mentions"] if m["id"] in mids]
            eids = {eid for c in claims for eid in c["evidence_ids"]} | {eid for m in mentions for eid in m["evidence_ids"]}
            context = {"scope":"Only newly representable claims; unchanged claims are outside this review.",
                "claims":claims, "mentions":mentions, "evidence":[e for e in proposal["evidence"] if e["id"] in eids],
                "range_proofs":[{"claim_key":x["claim_key"], "raw_value_text":x["proof"]["raw_value_text"],
                    "reported_bounds":x["proof"]["reported_bounds"]} for x in ranges["changes"] if x["claim_key"] in review_keys],
                "numeric_coverage_gaps":[g for g in coverage['gaps'] if g['claim_key'] in review_keys]}
            prompt = (REVIEW_GUIDE + "\nThis is an explicit native/range wire contract extension. Source field references were closed by code only when already-selected original evidence and exact character geometry proved them. Quotes and facts were not rewritten. "
                "Numeric intervals use measure_type=range, value_relation=range, value=null and raw_value_text with BOTH original bounds. The raw interval carrier is valid for hyphen ranges or explicit minimum/maximum wording; no midpoint or separate endpoint fields are required. "
                "A declared unit may be split across adjacent physical lines. Judge the real object, unit, period, observation/forecast and scope on the supplied full page; do not treat successful structural checks as semantic approval. "
                "For a point, code may copy one original model-selected numeric literal into an absent scalar field while retaining the already-declared level/unit. Verify that this is a point, not a threshold, range or unit conversion. "
                "Missing numeric structuring beyond these recognized carriers remains an omission; host numeric_coverage_gaps cannot be declared complete by a supported sentence label. Review only selected claims; omissions refer to their material data and relationships, not another extraction of the whole page.\n" + json.dumps(context,ensure_ascii=False))
            try:
                stage = run_stage(out/"review",stage="native_wire_changed_claim_review",prompt=prompt,schema=review_schema(ids),
                    images=[page_dir/"page.png"],inputs=[out/"projection-final.json",out/"bindings.json",out/"ranges.json",source/"run.json"],
                    dependencies=DEPENDENCIES,transport=transport)
                result["model_calls"] = stage["model_calls"]; result["simulated_calls"] = stage["simulated_calls"]
                if stage["status"] == "returned":
                    normalized = normalize_review(stage["response"],ids)
                    _write(out/"review-normalized.json",normalized)
                    result["review_counts"] = dict(Counter(x["effective_status"] for x in normalized["claims"]))
                    result["status"] = "reviewed_pending_global"
                else:
                    result["status"] = "review_stage_failed"
            except Exception as exc:
                _write(out/"review-failure.json",{"type":type(exc).__name__,"message":str(exc),"retry":False})
                result["status"] = "review_failed"
        if any(_sha(ROOT/p)!=h for p,h in identity["dependencies"].items()):
            raise ValueError("Recovery implementation changed during execution")
        if _sha(_rooted(doc["pdf_path"])) != doc["sha256"]:
            raise ValueError("Source PDF changed during recovery")
        artifacts={str(p.relative_to(out)):_sha(p) for p in out.rglob("*") if p.is_file() and p.name!=".native-wire.lock"}
        _write(out/"run.json",{"identity":identity,"result":result,"artifacts":artifacts})
        (out/"run.sha256").write_text(_sha(out/"run.json")+"\n")
        return {**result,"reused":False,"new_model_calls":result["model_calls"]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir");parser.add_argument("output_dir");parser.add_argument("--review",action="store_true")
    parser.add_argument("--point-scalars",action="store_true")
    args=parser.parse_args()
    print(json.dumps(process(args.source_dir,args.output_dir,review=args.review,point_scalars=args.point_scalars),ensure_ascii=False))


if __name__=="__main__":main()
