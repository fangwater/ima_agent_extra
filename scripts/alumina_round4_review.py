"""Single independent full-source review of the fourth-round scoped correction."""
import json,uuid
from datetime import datetime,timezone
from agent import models
from agent.paths import local_path,relative,read_json,sha256,write_json
from agent.report_digest_review import candidate_hash
from agent.report_digest_pipeline import review_digest
from agent.report_digest_artifacts import verify_candidate_context
from scripts import alumina_round4_patch as fix
from scripts import alumina_relation_delta as base
OUT=base.BASE/'review-4-recovered'
def require(ok,msg):
    if not ok:raise ValueError(msg)
def run():
    before,document,old_context,old_review,old_coverage,native,images,frozen=fix.inputs();p=fix.OUT;receipt=read_json(p/'candidate.repair.receipt.json');require(receipt['inputs']==frozen,'Frozen fourth-round inputs changed');candidate=p/'candidate.json';context=p/'candidate.repair-context.json'
    require(receipt['candidate_sha256']==candidate_hash(read_json(candidate)) and receipt['context_sha256']==sha256(context),'Candidate or context changed');verify_candidate_context(candidate,context)
    frozen.update({relative(x):sha256(x) for x in [candidate,context,p/'candidate.repair-input.json',p/'candidate.repair.receipt.json',p/'candidate.raw-repair.json',p/'candidate.repair-request.json',p/'candidate.raw-attestation.json',local_path(__file__)]})
    OUT.mkdir(parents=True,exist_ok=True);identity='review4-reservation:'+str(uuid.uuid4());base.reserve(OUT/'review.reservation.json',{'identity':identity,'inputs':frozen,'reserved_model_calls':1,'created_at':datetime.now(timezone.utc).isoformat()})
    original=models.structured_cli
    def capture(prompt,schema,model,**kwargs):
        require(model==models.REVIEWER_MODEL and kwargs.get('forbid_tools') is True and kwargs.get('reasoning_effort')=='high' and kwargs.get('timeout')==600,'Review route changed')
        prompt+='\n以下是此前修复的完整历史谱系与上次独立复审，仅作连续追溯参考；当前context的两项遗漏仍须逐项复审，先前18项被接受的原遗漏不得从历史抹掉。所有原页、全部claim、source、auxiliary和每行coverage仍逐一审核。对于真实通过的条目只写满足schema所需最短理由，保留每个独立处置、所有问题和证据，不省略字段或改变审核分母。\n'+json.dumps({'previous_repair_context':old_context,'previous_independent_review':old_review,'previous_document_coverage':old_coverage},ensure_ascii=False)
        write_json(OUT/'review.request.json',{'identity':identity,'inputs':frozen,'prompt':prompt,'schema':schema,'model':model,**kwargs});return original(prompt,schema,model,**kwargs)
    models.structured_cli=capture
    try:
        result=review_digest(candidate,OUT/'review.json',mode='model',prepared_path=base.PREP,context_path=context,timeout=600)
        for path,h in frozen.items():require(sha256(local_path(path))==h,'Review frozen input changed')
        write_json(OUT/'review.wrapper.receipt.json',{'identity':identity,'model_calls':1,'inputs':frozen,'request_sha256':sha256(OUT/'review.request.json'),'raw_sha256':sha256(OUT/'review.raw-review.json'),'admission_allowed':result['admission_allowed'],'database_writes':0})
        return {'admission_allowed':result['admission_allowed'],'model_calls':1,'output':relative(OUT/'review.json')}
    except Exception as e:
        write_json(OUT/'review.wrapper.failure.json',{'identity':identity,'attempted_model_calls':1,'request_sha256':sha256(OUT/'review.request.json') if (OUT/'review.request.json').exists() else None,'raw_sha256':sha256(OUT/'review.raw-review.json') if (OUT/'review.raw-review.json').exists() else None,'error_type':type(e).__name__,'message':str(e),'automatic_retry':False,'database_writes':0});raise
    finally:models.structured_cli=original
if __name__=='__main__':print(json.dumps(run(),ensure_ascii=False,indent=2))
