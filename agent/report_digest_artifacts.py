"""Explicit component checkpoints and revalidation of completed digest artifacts.

Artifacts retain their original execution identity and schema. Revalidation is
not a claim that the current prompt was run, and never spends a model call.
"""
from pathlib import Path
from .paths import ROOT,local_path,relative,read_json,write_json,sha256
from .report_digest_review import candidate_hash,validate_semantic_review
from .report_digest_coverage import verify_coverage_summary
from .report_digest import validate_digest

VERSION='report-digest-artifact-checkpoint-v1'


def require(ok,message):
    if not ok:raise ValueError(message)


def _native(document):
    import pymupdf
    with pymupdf.open(local_path(document['pdf_path'])) as pdf:return [{'page_number':i+1,'text':page.get_text('text',sort=True)} for i,page in enumerate(pdf)]


def verify_candidate_context(candidate_path,context_path=None):
    from .report_digest_pipeline import run_document
    raw=read_json(local_path(candidate_path));document=run_document(raw['run_id']);candidate=validate_digest(raw,document)
    context=read_json(local_path(context_path)) if context_path else None
    if context is not None:
        before=validate_digest(context['original_candidate'],document)
        require(candidate_hash(before)==context['before_candidate_hash'] and candidate_hash(candidate)==context['after_candidate_hash'],'Component context does not bind exact normalized original/current candidates')
        from .report_digest_review import review_hash
        from .report_digest_automation import validate_lineage,fingerprint
        job=next((parent for parent in local_path(candidate_path).parents if (parent/'automation.json').is_file()),None);origin=None
        require(job is not None,'Component context lacks a job provenance boundary')
        for path in job.rglob('*.repair-input.json'):
            item=read_json(path)
            if item.get('independent_review') and review_hash(item['independent_review'])==context['prior_review_id'] and candidate_hash(item['candidate'])==context['before_candidate_hash']:origin=item;break
        require(origin is not None,'Component context has no exact retained independent-review input snapshot')
        prior=origin['independent_review'];summary=validate_semantic_review(before,prior,page_count=document['page_count']);prior_coverage=origin.get('independent_document_coverage')
        if prior_coverage is not None:
            verify_coverage_summary(before,_native(document),prior_coverage,review_id=summary['review_id'],reviewer=prior['reviewer'],pdf_path=local_path(document['pdf_path']))
            require(context.get('document_omissions',[])==prior_coverage['record']['omissions'],'Component lineage omission authority changed')
        rebuilt=validate_lineage(before,candidate,prior,context['lineage'],omissions=context.get('document_omissions',[]),omission_lineage=context.get('omission_lineage',[]))
        require(fingerprint(rebuilt)==fingerprint(context),'Component context fails complete current original-claim/omission/source-change graph validation')
    return candidate,document,context


def verify_review(candidate_path,review_path,coverage_path,context_path=None):
    from .report_digest_automation import validate_coverage_review
    candidate,document,context=verify_candidate_context(candidate_path,context_path);record=read_json(local_path(review_path));summary=validate_semantic_review(candidate,record,page_count=document['page_count']);coverage=verify_coverage_summary(candidate,_native(document),read_json(local_path(coverage_path)),review_id=summary['review_id'],reviewer=record['reviewer'],pdf_path=local_path(document['pdf_path']));lineage_coverage=None
    if context is not None:
        path=local_path(review_path).with_name(local_path(review_path).stem+'.coverage.json');lineage_coverage=validate_coverage_review(context,candidate,read_json(path)['record'],summary['review_id'])
    admitted=summary['admission_allowed'] and coverage['admission_allowed'] and (lineage_coverage is None or lineage_coverage['admission_allowed'])
    return {'semantic_review':summary,'document_coverage':coverage,'coverage_review':lineage_coverage,'admission_allowed':bool(admitted),'candidate':relative(local_path(candidate_path)),'output':relative(local_path(review_path)),'document_coverage_path':relative(local_path(coverage_path)),'model_calls':0,'native_current_prompt_execution_claimed':False}


def verify_extraction_checkpoint(folder,pdf_sha256):
    """Rebuild a separately recovered extraction without rewriting its failure."""
    marker=folder/'extraction-recovery.checkpoint.json';pending=folder/'extraction-recovery.reservation.json'
    if not marker.is_file():
        require(not pending.exists(),'Extraction contract recovery is reserved/incomplete; do not duplicate extraction or correction calls')
        return None
    from .report_digest_pipeline import normalize_partial_dates,run_document
    from .report_digest_candidate_patch import merge_candidate_contract_patch
    from .report_digest_lineage_recovery import normalize_declared_evidence_scope
    declared=read_json(marker)
    require(declared.get('source_pdf_sha256')==pdf_sha256 and declared.get('original_extract_stage_remains_failed') is True and declared.get('native_successful_extract_cache_claimed') is False,'Extraction recovery source/history declaration mismatch')
    for path,digest in declared['source_artifacts'].items():require(sha256(local_path(path))==digest,'Extraction recovery original/patch artifact changed')
    state=read_json(folder/'automation.json');attempts=state.get('stages',{}).get('extract',[])
    require(any(x['status']=='failed' and x['signature']==declared['provenance']['original_failed_stage_signature'] for x in attempts),'Original extraction failure history missing')
    raw,_=normalize_partial_dates(read_json(local_path(declared['raw_original_candidate'])));raw,_=normalize_declared_evidence_scope(raw)
    receipt=read_json(local_path(declared['patch_receipt']));require(receipt['status']=='validated' and receipt['model_calls']==1,'Extraction recovery lacks one genuine completed scoped patch')
    require(receipt['raw_sha256']==sha256(local_path(declared['patch_response'])) and receipt['inputs']['allowed_fields']==declared['scope'],'Extraction patch response/scope binding changed')
    rebuilt=merge_candidate_contract_patch(raw,list(declared['scope']),read_json(local_path(declared['patch_response'])),allowed_fields=declared['scope']);rebuilt['provenance']=declared['provenance'];document=run_document(rebuilt['run_id']);rebuilt=validate_digest(rebuilt,document)
    candidate=local_path(declared['candidate']);require(sha256(candidate)==declared['candidate_sha256'] and read_json(candidate)==rebuilt,'Recovered extraction candidate differs from exact allowed-field replay')
    return {'version':VERSION,'round':0,'candidate':relative(candidate),'context':None,'candidate_sha256':sha256(candidate),'context_sha256':None,'source_pdf_sha256':pdf_sha256,'original_execution_preserved':True,'native_current_runner_stage_claimed':False,'extraction_contract_recovery':True,'checkpoint':relative(marker),'checkpoint_sha256':sha256(marker)}


def component_checkpoint(folder,pdf_sha256):
    """Discover only complete, source-validated component artifacts; block duplicates."""
    folder=local_path(folder,must_exist=False);latest=verify_extraction_checkpoint(folder,pdf_sha256);pending=[]
    for number in range(1,5):
        repair=folder/f'repair-{number}-recovered';candidate=repair/'candidate.json';context=repair/'repair-context.json'
        if not context.is_file():context=repair/'candidate.repair-context.json'
        if candidate.is_file() and context.is_file():
            payload,document,_=verify_candidate_context(candidate,context);require(payload['pdf_sha256']==pdf_sha256,'Component checkpoint is another PDF')
            latest={'version':VERSION,'round':number,'candidate':relative(candidate),'context':relative(context),'candidate_sha256':sha256(candidate),'context_sha256':sha256(context),'source_pdf_sha256':pdf_sha256,'original_execution_preserved':True,'native_current_runner_stage_claimed':False}
            review=folder/f'review-{number}-recovered'/'review.json';receipt=review.with_name('review.review.receipt.json');coverage=review.with_name('review.document-coverage.json')
            if receipt.is_file() and review.is_file() and coverage.is_file():
                original=read_json(receipt);checked=verify_review(candidate,review,coverage,context);checked.update(stage='imported_component_review',original_component_receipt=relative(receipt),original_component_receipt_sha256=sha256(receipt),original_recorded_model_calls=original.get('model_calls',original.get('attempted_model_calls')),candidate_content_sha256=candidate_hash(payload));latest['review']=checked
                latest['review_artifact_sha256']={relative(path):sha256(path) for path in [review,receipt,coverage,review.with_name('review.coverage.json'),review.with_name('review.input-schema.json'),review.with_name('review.review-input.json')] if path.is_file()}
            elif review.with_name('review.input-schema.json').exists():pending.append({'round':number,'operation':'independent_review','path':relative(review.parent),'reason':'Started component has no complete validated final receipt; do not launch a duplicate model call'})
        elif (repair/'candidate.repair-request.json').exists():pending.append({'round':number,'operation':'semantic_repair','path':relative(repair),'reason':'Started component has no complete validated candidate/context; do not launch a duplicate model call'})
    if latest:
        latest['pending_components']=pending;write_json(folder/'component-checkpoint.receipt.json',latest)
    if pending:
        require(not any(item['round']>=(latest['round'] if latest else 0) for item in pending),'Component operation is in flight or failed without a validated result; inspect retained request/failure artifacts before recovery')
    final_marker=folder/'bounded-reference-final.checkpoint.json'
    if final_marker.is_file():
        declared=read_json(final_marker)
        require(declared.get('source_pdf_sha256')==pdf_sha256 and declared.get('bounded_extra_reference_correction') is True,'Final reference checkpoint source/authorization mismatch')
        for path,digest in declared['source_artifacts'].items():require(sha256(local_path(path))==digest,'Final reference checkpoint artifact changed')
        candidate=local_path(declared['candidate']);context=local_path(declared['context']);verify_candidate_context(candidate,context)
        review=local_path(declared['review'],must_exist=False);receipt=review.with_name(review.stem+'.review.receipt.json');coverage=review.with_name(review.stem+'.document-coverage.json')
        require(review.is_file() and receipt.is_file() and coverage.is_file(),'Bounded final reference correction is awaiting its complete independent review; do not duplicate calls')
        checked=verify_review(candidate,review,coverage,context);original=read_json(receipt);checked.update(stage='imported_component_review',original_component_receipt=relative(receipt),original_component_receipt_sha256=sha256(receipt),original_recorded_model_calls=original.get('model_calls',original.get('attempted_model_calls')))
        latest={'version':VERSION,'round':4,'bounded_extra_reference_correction':True,'ordinary_semantic_round_cap_extended':False,'candidate':relative(candidate),'context':relative(context),'candidate_sha256':sha256(candidate),'context_sha256':sha256(context),'source_pdf_sha256':pdf_sha256,'review':checked,'review_artifact_sha256':{relative(path):sha256(path) for path in [review,receipt,coverage,review.with_name(review.stem+'.coverage.json'),review.with_name(review.stem+'.input-schema.json'),review.with_name(review.stem+'.review-input.json'),final_marker] if path.is_file()},'native_current_runner_stage_claimed':False}
        write_json(folder/'component-checkpoint.receipt.json',latest)
    return latest


def completed_digest_artifact(folder,pdf_sha256,cache):
    """Strictly revalidate a completed accepted result, without prompt replay."""
    folder=local_path(folder,must_exist=False);path=folder/'automation.receipt.json'
    if not path.is_file():return None
    previous=read_json(path)
    if previous.get('status')!='review_admitted' or not previous.get('semantic_review_admitted'):return None
    for history in cache.state['stages'].values():
        for item in history:
            if item['status']!='completed':continue
            completion=local_path(item['folder'],must_exist=False)/'completion.json'
            require(completion.is_file() and (not item.get('completion_file_sha256') or sha256(completion)==item['completion_file_sha256']) and cache._verified(read_json(completion),item['signature']),'Completed stage artifact integrity changed; do not regenerate silently')
    candidate=local_path(previous['candidate']);payload=read_json(candidate);require(payload['pdf_sha256']==pdf_sha256,'Completed digest artifact belongs to another PDF')
    context=None
    for history in cache.state['stages'].values():
        for item in history:
            if item['status']=='completed':
                result=read_json(local_path(item['folder'],must_exist=False)/'completion.json')['result']
                if result.get('candidate')==relative(candidate) and result.get('context'):context=result['context']
    if context is None:
        sibling=candidate.with_name(candidate.stem+'.repair-context.json')
        if sibling.is_file():context=relative(sibling)
        elif (candidate.parent/'repair-context.json').is_file():context=relative(candidate.parent/'repair-context.json')
    checked=verify_review(candidate,previous['review'],previous['document_coverage_path'],context)
    require(checked['admission_allowed'],'Previously accepted artifact no longer passes current strict validators; no automatic import')
    compatibility={'version':VERSION,'status':'completed_artifact_revalidated','original_pipeline_receipt_sha256':sha256(path),'candidate_sha256':sha256(candidate),'review_sha256':sha256(local_path(previous['review'])),'document_coverage_sha256':sha256(local_path(previous['document_coverage_path'])),'current_validator_sha256':{name:sha256(ROOT/'agent'/name) for name in ['report_digest.py','report_digest_measure.py','report_digest_review.py','report_digest_coverage.py']},'native_current_prompt_execution_claimed':False,'model_calls':0,'admission_allowed':True}
    write_json(folder/'completed-artifact.compatibility.receipt.json',compatibility)
    return {**previous,'semantic_review_admitted':True,'document_coverage':checked['document_coverage'],'resume_mode':'verified_completed_artifact','compatibility_receipt':relative(folder/'completed-artifact.compatibility.receipt.json'),'model_calls_attempted_this_invocation':0,'model_call_budget_this_invocation':0,'unknown_call_stages':[]}


def recorded_model_invocations(folder):
    """Unique recorded model boundaries, including external scoped patch receipts."""
    folder=local_path(folder,must_exist=False);entries={}
    def add(identity,path,kind):
        if isinstance(identity,str) and identity.startswith('configured-cli-'):
            entry=entries.setdefault(identity,{'identity':identity,'attempted_calls':1,'receipts':[],'kinds':[]})
            if relative(path) not in entry['receipts']:entry['receipts'].append(relative(path))
            if kind not in entry['kinds']:entry['kinds'].append(kind)
    for path in folder.rglob('*.json'):
        if not any(word in path.name for word in ['receipt','failure']):continue
        try:record=read_json(path)
        except (OSError,ValueError):continue
        if not isinstance(record,dict):continue
        stage=record.get('stage','')
        if record.get('attempted_model_calls',0)>0 and record.get('invocation_identity'):add(record['invocation_identity'],path,stage)
        for item in record.get('model_invocations',[]):
            if item.get('attempted_model_calls',0)>0:add(item.get('invocation_identity'),path,item.get('stage',''))
        if stage=='extract' and record.get('actual_model_call'):add(record.get('invocation_identity'),path,stage)
        if stage=='semantic_review' and record.get('actual_model_call'):add(record.get('semantic_review',{}).get('reviewer',{}).get('identity'),path,stage)
        if stage=='semantic_repair' and record.get('actual_model_call') and record.get('candidate'):
            candidate=local_path(record['candidate'],must_exist=False)
            if candidate.is_file():add(read_json(candidate).get('provenance',{}).get('corrector_identity'),path,stage)
        if record.get('identity') and (record.get('reserved_model_calls')==1 or record.get('original_reserved_model_calls')==1) and record.get('status') in {'validated','failed','recovered_validated'}:add(record['identity'],path,'scoped_candidate_contract_patch')
    result={'version':VERSION,'recorded_unique_model_calls':len(entries),'entries':list(entries.values()),'count_basis':'Unique recorded execution identities, not summed aggregate budgets; includes failed original calls and external scoped patches. Reservations without outcome receipts are not asserted as actual calls.'};write_json(folder/'model-invocations.ledger.json',result);return result
