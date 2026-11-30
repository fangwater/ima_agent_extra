"""Single independent full-page review of the validated bounded alumina repair."""
import json
import uuid
from datetime import datetime, timezone
from agent import models
from agent.paths import relative, local_path, read_json, sha256, write_json
from agent.report_digest_review import candidate_hash
from agent.report_digest_pipeline import review_digest
from agent.report_digest_artifacts import verify_candidate_context
from scripts import alumina_relation_delta as first
from scripts import alumina_qualifier_patch as fix

OUT=first.BASE/'review-3-recovered'
def require(ok,msg):
    if not ok:raise ValueError(msg)
def run():
    before,review,prep,images,frozen,original,original_context,diag=fix.prepare();p=fix.OUT;receipt=read_json(p/'patch.receipt.json');require(receipt['inputs']==frozen,'Patch frozen inputs differ');candidate=p/'candidate.json';context=p/'candidate.repair-context.json'
    require(receipt['candidate_sha256']==candidate_hash(read_json(candidate)) and receipt['context_sha256']==sha256(context),'Patch candidate or context changed')
    verify_candidate_context(candidate,context)
    frozen.update({relative(x):sha256(x) for x in [candidate,context,p/'candidate.repair-input.json',p/'patch.receipt.json',p/'patch.raw.json',p/'patch.request.json',p/'patch.raw-attestation.json',local_path(__file__)]})
    OUT.mkdir(parents=True,exist_ok=True);identity='full-review-reservation:'+str(uuid.uuid4());first.reserve(OUT/'review.reservation.json',{'identity':identity,'inputs':frozen,'reserved_model_calls':1,'created_at':datetime.now(timezone.utc).isoformat()})
    original=models.structured_cli
    def capture(prompt,schema,model,**kwargs):
        require(model==models.REVIEWER_MODEL and kwargs.get('forbid_tools') is True and kwargs.get('reasoning_effort')=='high' and kwargs.get('timeout')==600,'Review route changed')
        write_json(OUT/'review.request.json',{'identity':identity,'inputs':frozen,'prompt':prompt,'schema':schema,'model':model,**kwargs});return original(prompt,schema,model,**kwargs)
    models.structured_cli=capture
    try:
        result=review_digest(candidate,OUT/'review.json',mode='model',prepared_path=first.PREP,context_path=context,timeout=600)
        for path,h in frozen.items():require(sha256(local_path(path))==h,'Frozen review input changed')
        write_json(OUT/'review.wrapper.receipt.json',{'identity':identity,'model_calls':1,'inputs':frozen,'request_sha256':sha256(OUT/'review.request.json'),'raw_sha256':sha256(OUT/'review.raw-review.json'),'result':result,'database_writes':0});return result
    except Exception as e:
        write_json(OUT/'review.wrapper.failure.json',{'identity':identity,'attempted_model_calls':1,'raw_sha256':sha256(OUT/'review.raw-review.json') if (OUT/'review.raw-review.json').exists() else None,'request_sha256':sha256(OUT/'review.request.json') if (OUT/'review.request.json').exists() else None,'error_type':type(e).__name__,'message':str(e),'automatic_retry':False,'database_writes':0});raise
    finally:models.structured_cli=original

if __name__=='__main__': print(json.dumps(run(),ensure_ascii=False,indent=2))
