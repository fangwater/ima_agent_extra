"""One evidence-based timeout recovery of the same full fourth-round review."""
import json,uuid,hashlib
from datetime import datetime,timezone
from copy import deepcopy
from agent import models
from agent.paths import local_path,relative,read_json,sha256,write_json
from agent.report_digest_review import candidate_hash
from agent.report_digest_pipeline import review_digest
from agent.report_digest_artifacts import verify_candidate_context
from scripts import alumina_round4_patch as fix
from scripts import alumina_relation_delta as base
PREVIOUS=base.BASE/'review-4-recovered';OUT=base.BASE/'review-4-compact-recovered'
MARKER='\n以下是此前修复的完整历史谱系与上次独立复审'
def require(ok,msg):
    if not ok:raise ValueError(msg)
def prepare():
    before,document,history,prior_review,prior_coverage,native,images,frozen=fix.inputs();p=fix.OUT;receipt=read_json(p/'candidate.repair.receipt.json');require(receipt['inputs']==frozen,'Candidate provenance changed');candidate=p/'candidate.json';context=p/'candidate.repair-context.json';require(receipt['candidate_sha256']==candidate_hash(read_json(candidate)) and receipt['context_sha256']==sha256(context),'Candidate/context changed');verify_candidate_context(candidate,context)
    failed=read_json(PREVIOUS/'review.failure.receipt.json');request=read_json(PREVIOUS/'review.request.json');require(failed['stage']=='review_transport' and failed['error_type']=='ModelOutputError' and 'timeout' in failed['message'].lower() and not (PREVIOUS/'review.raw-review.json').exists(),'Requires retained timeout with no original result')
    require(MARKER in request['prompt'] and request['prompt'].count(MARKER)==1,'Cannot isolate only duplicated history appendix');base_prompt=request['prompt'].split(MARKER)[0]
    history_without_candidate={k:deepcopy(v) for k,v in history.items() if k!='original_candidate'}
    # Keep all prior item judgments, original-omission dispositions and complete
    # lineage/aux graph; only duplicate candidate and coverage representations go.
    prior_resolutions=prior_coverage['record']['omission_resolutions'];require(len(history_without_candidate['lineage'])==60 and len(history_without_candidate['document_omissions'])==20 and len(prior_resolutions)==20,'Historical scope changed')
    history_bundle={'previous_repair_context_without_duplicate_candidate':history_without_candidate,'previous_independent_review':prior_review,'previous_omission_resolutions':prior_resolutions,'previous_document_coverage_summary_sha256':sha256(base.BASE/'review-3-recovered/review.document-coverage.json'),'previous_original_candidate_content_sha256':history['before_candidate_hash']}
    prompt=base_prompt+'\n以下为上轮完整历史谱系与原遗漏处置（重复的旧候选和coverage摘要以哈希保留）；当前context两项遗漏和全部原页、62条claim、source、auxiliary及逐行coverage均须独立逐项审核。每项实际通过的结论只需最短理由；不要省略schema字段、处置或审核分母。\n'+json.dumps(history_bundle,ensure_ascii=False)
    corehash=sha256(base.CORE);frozen.update({relative(x):sha256(x) for x in [candidate,context,p/'candidate.repair-input.json',p/'candidate.repair.receipt.json',PREVIOUS/'review.request.json',PREVIOUS/'review.failure.receipt.json',PREVIOUS/'review.input-schema.json',PREVIOUS/'review.review-input.json',local_path(__file__)]})
    require(request['schema']==read_json(PREVIOUS/'review.input-schema.json'),'Original schema binding differs')
    for path,h in request['inputs'].items():require(sha256(local_path(path))==h,'Original review input changed: '+path)
    frozen.update(request['inputs'])
    preservation={'prior_timeout_request_sha256':sha256(PREVIOUS/'review.request.json'),'prior_timeout_receipt_sha256':sha256(PREVIOUS/'review.failure.receipt.json'),'candidate_sha256':candidate_hash(read_json(candidate)),'candidate_file_sha256':sha256(candidate),'context_sha256':sha256(context),'schema_sha256':sha256(PREVIOUS/'review.input-schema.json'),'unchanged_base_prompt':True,'full_original_source_and_62_claims':True,'current_lineage_count':len(read_json(context)['lineage']),'current_omissions_count':len(read_json(context)['document_omissions']),'prior_original_lineage_count':len(history_without_candidate['lineage']),'prior_omissions_count':len(history_without_candidate['document_omissions']),'prior_omission_resolutions_count':len(prior_resolutions),'previous_review_all_claim_and_source_decisions_retained':True,'historical_auxiliary_graph_count':len(history_without_candidate['auxiliary_changes']),'removed_only':'Duplicated prior original candidate and prior document coverage summary; original hashes, all historical lineage/omission/auxiliary graph, all previous review decisions and omission resolutions retained.','old_prompt_characters':len(request['prompt']),'new_prompt_characters':len(prompt),'new_prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),'model_calls':0}
    return prompt,request['schema'],frozen,preservation

def run(inspect=False):
    prompt,schema,frozen,manifest=prepare();OUT.mkdir(parents=True,exist_ok=True)
    if inspect:
        write_json(OUT/'review.prepared-request.json',{'prompt':prompt,'schema':schema,'model':models.REVIEWER_MODEL,'reasoning_effort':'high','forbid_tools':True,'timeout':600,'inputs':frozen});write_json(OUT/'preservation.audit.json',manifest);return manifest
    require((OUT/'preservation.audit.json').exists() and read_json(OUT/'preservation.audit.json')==manifest,'Run and inspect preservation audit before any call')
    staged=read_json(OUT/'review.prepared-request.json');require(staged['prompt']==prompt and staged['schema']==schema and staged['inputs']==frozen,'Prepared request changed')
    identity='review4-compact-reservation:'+str(uuid.uuid4());base.reserve(OUT/'review.reservation.json',{'identity':identity,'inputs':frozen,'reserved_model_calls':1,'recovery_reason':'Retained unique 600-second timeout, no raw result; duplicate historical candidate/coverage removed while complete review scope retained.','created_at':datetime.now(timezone.utc).isoformat()})
    original=models.structured_cli
    def capture(current_prompt,current_schema,model,**kwargs):
        require(current_schema==schema and model==models.REVIEWER_MODEL and kwargs.get('timeout')==600 and kwargs.get('forbid_tools') is True and kwargs.get('reasoning_effort')=='high','Review route/schema changed')
        require(current_prompt==read_json(PREVIOUS/'review.request.json')['prompt'].split(MARKER)[0], 'Core-generated base prompt changed')
        write_json(OUT/'review.request.json',{'identity':identity,'inputs':frozen,'prompt':prompt,'schema':schema,'model':model,**kwargs});return original(prompt,schema,model,**kwargs)
    models.structured_cli=capture
    try:
        result=review_digest(fix.OUT/'candidate.json',OUT/'review.json',mode='model',prepared_path=base.PREP,context_path=fix.OUT/'candidate.repair-context.json',timeout=600)
        for path,h in frozen.items():require(sha256(local_path(path))==h,'Frozen recovery input changed')
        write_json(OUT/'review.wrapper.receipt.json',{'identity':identity,'model_calls':1,'inputs':frozen,'request_sha256':sha256(OUT/'review.request.json'),'raw_sha256':sha256(OUT/'review.raw-review.json'),'admission_allowed':result['admission_allowed'],'database_writes':0})
        return {'admission_allowed':result['admission_allowed'],'model_calls':1,'output':relative(OUT/'review.json')}
    except Exception as e:
        write_json(OUT/'review.wrapper.failure.json',{'identity':identity,'attempted_model_calls':1,'request_sha256':sha256(OUT/'review.request.json') if (OUT/'review.request.json').exists() else None,'raw_sha256':sha256(OUT/'review.raw-review.json') if (OUT/'review.raw-review.json').exists() else None,'error_type':type(e).__name__,'message':str(e),'automatic_retry':False,'database_writes':0});raise
    finally:models.structured_cli=original
if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('action',choices=['inspect','review']);a=p.parse_args();print(json.dumps(run(a.action=='inspect'),ensure_ascii=False,indent=2))
