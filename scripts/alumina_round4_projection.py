"""Zero-call control projection of historically repeated omission dispositions.

No review judgment, claim reference, source evidence or original artifact is changed.
"""
import json
from copy import deepcopy
from datetime import datetime,timezone
from agent.paths import relative,local_path,read_json,sha256,write_json
from agent.report_digest_pipeline import run_document
from agent.report_digest_review import validate_semantic_review,candidate_hash
from agent.report_digest_coverage import validate_document_coverage
from agent.report_digest_automation import bind_coverage_control_metadata,validate_coverage_review
from agent.report_digest_artifacts import verify_review,component_checkpoint,recorded_model_invocations
from scripts.alumina_relation_delta import BASE
from scripts.alumina_round4_patch import OUT as CANDIDATE_DIR

RAW_DIR=BASE/'review-4-compact-recovered';OLD_DIR=BASE/'review-3-recovered';DEST=BASE/'review-4-projected-recovered';CHECKPOINT=BASE/'review-4-recovered'
def require(ok,msg):
    if not ok:raise ValueError(msg)
def run():
    candidate=read_json(CANDIDATE_DIR/'candidate.json');context=read_json(CANDIDATE_DIR/'candidate.repair-context.json');raw=read_json(RAW_DIR/'review.raw-review.json');record=read_json(RAW_DIR/'review.json');failure=read_json(RAW_DIR/'review.failure.receipt.json');history=read_json(BASE/'relation-qualifier-patch-1/candidate.repair-context.json');previous=read_json(OLD_DIR/'review.document-coverage.json');timeout=read_json(CHECKPOINT/'review.failure.receipt.json')
    require(failure['stage']=='review_contract' and failure['message']=='Unknown/duplicate prior omission resolution','Unexpected source failure');require(timeout['stage']=='review_transport' and 'timeout' in timeout['message'].lower(),'Original timeout must remain')
    allrows=raw['document_coverage']['omission_resolutions'];ids=[x['omission_id'] for x in allrows];active={x['omission_id'] for x in context['document_omissions']};historic={x['omission_id'] for x in history['document_omissions']};oldrows=previous['record']['omission_resolutions'];oldmap={x['omission_id']:x for x in oldrows}
    require(active=={'o18','o19'} and len(ids)==20 and len(set(ids))==20 and set(ids)==historic and active<historic,'Returned dispositions not an exact partition of historical 20 and current two')
    historical=[deepcopy(row) for row in allrows if row['omission_id'] not in active];current=[deepcopy(row) for row in allrows if row['omission_id'] in active]
    require(len(historical)==18 and len(current)==2 and len(oldmap)==len(oldrows),'Unexpected partition')
    require(all(row['omission_id'] in oldmap and oldmap[row['omission_id']]['decision']=='accept' for row in historical),'Some historical rows were not accepted by previous review')
    require(all(row in allrows for row in historical+current) and len(historical)+len(current)==len(allrows),'Original dispositions must all be retained exactly')
    document=run_document(candidate['run_id']);pdf=local_path(document['pdf_path']);require(sha256(pdf)==candidate['pdf_sha256'],'Original PDF changed')
    import pymupdf
    with pymupdf.open(pdf) as f:native=[{'page_number':i+1,'text':p.get_text('text',sort=True)} for i,p in enumerate(f)]
    semantic=validate_semantic_review(candidate,record,page_count=document['page_count'])
    coverage_record=deepcopy(raw['document_coverage']);coverage_record['omission_resolutions']=current
    document_coverage=validate_document_coverage(candidate,native,coverage_record,review_id=semantic['review_id'],reviewer=record['reviewer'],repair_context=context,pdf_path=pdf)
    coverage_bound,binding=bind_coverage_control_metadata(context,raw['coverage_review']);lineage=validate_coverage_review(context,candidate,coverage_bound,semantic['review_id'])
    require(semantic['admission_allowed'] and document_coverage['admission_allowed'] and lineage['admission_allowed'],'Original independent review did not pass all validators')
    DEST.mkdir(parents=True,exist_ok=False)
    write_json(DEST/'review.json',record);write_json(DEST/'review.document-coverage.json',document_coverage);write_json(DEST/'review.coverage.json',lineage);write_json(DEST/'review.coverage-binding.receipt.json',binding)
    write_json(DEST/'review.input-schema.json',read_json(RAW_DIR/'review.input-schema.json'));write_json(DEST/'review.review-input.json',read_json(RAW_DIR/'review.review-input.json'))
    partition={'original_raw_sha256':sha256(RAW_DIR/'review.raw-review.json'),'original_failure_sha256':sha256(RAW_DIR/'review.failure.receipt.json'),'original_timeout_failure_sha256':sha256(CHECKPOINT/'review.failure.receipt.json'),'candidate_sha256':sha256(CANDIDATE_DIR/'candidate.json'),'context_sha256':sha256(CANDIDATE_DIR/'candidate.repair-context.json'),'previous_review3_coverage_sha256':sha256(OLD_DIR/'review.document-coverage.json'),'historical_context_sha256':sha256(BASE/'relation-qualifier-patch-1/candidate.repair-context.json'),'original_count':len(allrows),'current_resolutions':current,'historical_resolutions':historical,'no_judgment_reason_or_claim_reference_changed':True,'historical_18_previously_accepted':True,'original_raw_and_failures_unchanged':True,'model_calls':0,'database_writes':0}
    write_json(DEST/'review.omission-partition.receipt.json',partition)
    receipt={'stage':'semantic_review_control_projection','actual_model_call':False,'model_calls':0,'original_model_invocation_identity':record['reviewer']['identity'],'original_raw_sha256':partition['original_raw_sha256'],'original_failure_sha256':partition['original_failure_sha256'],'partition_sha256':sha256(DEST/'review.omission-partition.receipt.json'),'candidate_content_sha256':candidate_hash(candidate),'semantic_review':semantic,'document_coverage':document_coverage,'coverage_review':lineage,'admission_allowed':True,'automatic_import':False,'semantic_truth_certified':False,'series_comparability_granted':False,'output':relative(DEST/'review.json'),'document_coverage_path':relative(DEST/'review.document-coverage.json')}
    write_json(DEST/'review.review.receipt.json',receipt)
    verified=verify_review(CANDIDATE_DIR/'candidate.json',DEST/'review.json',DEST/'review.document-coverage.json',CANDIDATE_DIR/'candidate.repair-context.json');require(verified['admission_allowed'],'verify_review refused projection')
    # Only after all validators pass, expose standard component paths. Existing
    # failed review4 request/schema/input/receipts stay intact.
    for name in ('review.json','review.review.receipt.json','review.document-coverage.json','review.coverage.json'):
        link=CHECKPOINT/name;require(not link.exists() and not link.is_symlink(),'Standard review path already exists: '+name);link.symlink_to('../review-4-projected-recovered/'+name)
    checkpoint=component_checkpoint(BASE,candidate['pdf_sha256']);require(checkpoint['round']==4 and checkpoint['review']['admission_allowed'],'Component checkpoint did not admit review')
    ledger=recorded_model_invocations(BASE)
    result={'original_model_invocation_identity':record['reviewer']['identity'],'semantic_admission':semantic['admission_allowed'],'document_coverage_admission':document_coverage['admission_allowed'],'lineage_admission':lineage['admission_allowed'],'verify_review_admission':verified['admission_allowed'],'component_round':checkpoint['round'],'component_review_admission':checkpoint['review']['admission_allowed'],'claim_count':len(candidate['claims']),'current_omissions':len(current),'historical_omissions_retained':len(historical),'job_recorded_model_calls':ledger['recorded_unique_model_calls'],'model_calls':0,'database_writes':0,'projection_receipt':relative(DEST/'review.omission-partition.receipt.json')}
    write_json(DEST/'review.projection-verification.json',result);return result
if __name__=='__main__':print(json.dumps(run(),ensure_ascii=False,indent=2))
