"""One automatically derived, field-scoped patch for known candidate contracts.

IDs come from returned payloads and local contract diagnostics, never a sample
answer list. Unsupported failures stop. This is not semantic admission.
"""
from copy import deepcopy
from .paths import ROOT,local_path,read_json,write_json,sha256,relative
from .storage import canonical
from .report_digest_lineage_recovery import normalize_declared_evidence_scope
from .report_digest_candidate_patch import patch_candidate_contract,merge_candidate_contract_patch,_hash,range_carrier_endpoints,RANGE_CARRIER_FIELDS,patch_candidate_contract_bundle,merge_candidate_contract_bundle

VERSION='report-digest-automatic-contract-route-v1'
KNOWN_FAILURES={'Only derived claims link input claims','Evidence required for scope_text field evidence','Evidence required for value_relation field evidence','Observed claim cannot contain forecast horizon/condition','Invalid decimal claim value','Evidence required for comparison_basis_text field evidence'}


def require(ok,message):
    if not ok:raise ValueError(message)


def candidate_contract_diagnostics(candidate,document=None):
    diagnostics=[];allowed={}
    def add(claim,code,fields,observed):
        diagnostics.append({'claim_id':claim['id'],'code':code,'allowed_fields':fields,'observed':observed,'claim_evidence_ids':list(claim.get('evidence_ids',[]))})
        allowed.setdefault(claim['id'],set()).update(fields)
    for claim in candidate['claims']:
        proof=claim.get('field_evidence',{})
        ends=range_carrier_endpoints(claim)
        if ends is not None:add(claim,'numeric_interval_in_scalar_slot',sorted(RANGE_CARRIER_FIELDS),{'value':claim['value'],'ordered_endpoints':list(ends),'measure_type':claim.get('measure_type'),'value_relation':claim.get('value_relation')})
        if claim.get('kind')!='derived' and claim.get('input_claim_ids'):add(claim,'nonderived_model_input_links',['input_claim_ids'],{'kind':claim.get('kind'),'input_claim_ids':claim['input_claim_ids']})
        if claim.get('comparison_basis_text') and not proof.get('comparison_basis_text'):add(claim,'comparison_basis_text_missing_original_proof',['field_evidence.comparison_basis_text'],{'comparison_basis_text':claim['comparison_basis_text']})
        if claim.get('scope_text') and not proof.get('scope_text'):add(claim,'scope_text_missing_original_proof',['field_evidence.scope_text'],{'scope_text':claim['scope_text']})
        if claim.get('value_relation') not in (None,'unknown') and not proof.get('value_relation'):add(claim,'numeric_relation_missing_original_proof',['value_relation'],{'value_relation':claim['value_relation'],'value':claim.get('value'),'raw_value_text':claim.get('raw_value_text')})
        if claim.get('kind')=='observed' and any(claim.get(key) is not None for key in ['condition','horizon','horizon_start','horizon_end']):
            fields=['kind','condition','field_evidence.condition'] if claim.get('condition') is not None else ['kind']
            add(claim,'observed_has_forward_horizon_or_condition',fields,{key:claim.get(key) for key in ['kind','condition','horizon','horizon_start','horizon_end']})
    mention_ids=[]
    if document is not None:
        from .report_digest import _native_mention_proof
        evidence={e['id']:e for e in candidate.get('evidence',[])}
        for mention in candidate.get('mentions',[]):
            bound=[evidence[ref] for ref in mention['evidence_ids']]
            literal=mention.get('literal')
            if not isinstance(literal,str) or not literal.strip():continue
            if any(literal in e['quote'] for e in bound):continue
            try:_native_mention_proof(local_path(document['pdf_path']),literal,bound)
            except ValueError as exc:
                if str(exc)!='native mention proof missing or ambiguous: 0':continue
                mention_ids.append(mention['id']);diagnostics.append({'mention_id':mention['id'],'code':'mention_literal_not_in_bound_original','allowed_fields':['literal'],'observed':{'literal':literal,'entity_kind':mention['entity_kind'],'role':mention['role']},'mention_evidence_ids':list(mention['evidence_ids'])})
    result={'version':VERSION,'diagnostics':diagnostics,'allowed_fields':{key:sorted(fields) for key,fields in sorted(allowed.items())},'hardcoded_sample_ids':False,'maximum_additional_model_calls':1}
    if mention_ids:result['allowed_mention_ids']=mention_ids
    return result


def automatic_candidate_contract_patch(candidate,prepared,document,*,output_path,timeout=600,validation_provenance=None,recorded_response=None):
    """Close explicit proof scope, validate, optionally patch once, then revalidate.

    recorded_response is only a replay verification path for an already returned
    real scoped patch: request source/scopes and raw response hashes must match.
    """
    from .report_digest import validate_digest
    closed,closure=normalize_declared_evidence_scope(candidate);diagnostics=candidate_contract_diagnostics(closed,document);output=local_path(output_path,must_exist=False)
    def checked(value):
        test=deepcopy(value)
        if validation_provenance is not None:test['provenance']=deepcopy(validation_provenance)
        return validate_digest(test,document)
    try:
        checked(closed)
    except ValueError as exc:
        failure=str(exc)
        mention_failure=any(failure=='Mention literal absent from its exact evidence (mention '+ident+'): native mention proof missing or ambiguous: 0' for ident in diagnostics.get('allowed_mention_ids',[]))
        require(bool(diagnostics['allowed_fields']) and (failure in KNOWN_FAILURES or mention_failure),'Unsupported candidate contract failure; no automatic scoped model call: '+failure)
    else:
        receipt={'version':VERSION,'model_calls':0,'patch_performed':False,'closure':closure,'diagnostics':diagnostics,'strict_candidate_validation_passed':True};write_json(output.with_suffix('.route-receipt.json'),receipt);return closed,receipt
    scope=diagnostics['allowed_fields']
    if recorded_response is None:
        if diagnostics.get('allowed_mention_ids'):
            patched,patch_receipt=patch_candidate_contract_bundle(closed,scope,diagnostics['allowed_mention_ids'],prepared,diagnostics,output_path=output,timeout=timeout)
        else:patched,patch_receipt=patch_candidate_contract(closed,list(scope),prepared,diagnostics,output_path=output,timeout=timeout,allowed_fields=scope)
        calls=1
    else:
        raw_path=local_path(recorded_response);request_path=raw_path.with_name(raw_path.name.replace('.raw-patch.json','.patch-request.json'));receipt_path=raw_path.with_name(raw_path.name.replace('.raw-patch.json','.patch-receipt.json'));request=read_json(request_path);original=read_json(receipt_path)
        require(original['request_sha256']==sha256(request_path) and original['raw_sha256']==sha256(raw_path),'Recorded scoped patch request/response bytes changed')
        require(_hash(closed)==request['inputs']['candidate_sha256'] and _hash(prepared)==request['inputs']['prepared_sha256'],'Automatic diagnostics replay source differs from the actual recorded candidate/PDF')
        recorded_scope=request['inputs']['allowed_fields'];require({key:sorted(value) for key,value in recorded_scope.items()}==scope,'Automatically derived fields differ from the actual model patch allowlist')
        mentions=diagnostics.get('allowed_mention_ids',[]);require(request['inputs'].get('allowed_mention_ids',[])==mentions,'Recorded mention patch scope differs from current source diagnostics')
        patched=merge_candidate_contract_bundle(closed,scope,mentions,read_json(raw_path)) if mentions else merge_candidate_contract_patch(closed,list(scope),read_json(raw_path),allowed_fields=scope);patch_receipt={'identity':original['identity'],'model_calls':0,'original_recorded_model_calls':1,'request_sha256':sha256(request_path),'raw_sha256':sha256(raw_path),'original_response':relative(raw_path)};calls=0;write_json(output,patched)
    checked(patched)
    receipt={'version':VERSION,'model_calls':calls,'patch_performed':True,'maximum_additional_model_calls':1,'closure':closure,'diagnostics':diagnostics,'patch':patch_receipt,'strict_candidate_validation_passed':True,'all_claims_and_unallowed_fields_preserved':True,'independent_full_review_required':True,'new_model_call_for_replay':False if recorded_response else None};write_json(output.with_suffix('.route-receipt.json'),receipt);return patched,receipt


def recover_failed_extraction_contract(folder,*,timeout=600):
    """One explicitly invoked bounded patch after a returned extraction failure.

    Original stage stays failed. A separate checkpoint starts review at round0;
    it is never a claim that extraction's reserved structural repair succeeded.
    """
    from .report_digest_pipeline import run_document,normalize_partial_dates
    from .report_digest import validate_digest
    folder=local_path(folder,must_exist=False);state=read_json(folder/'automation.json')
    attempts=state.get('stages',{}).get('extract',[]);require(bool(attempts) and attempts[-1]['status']=='failed','Extraction recovery requires a retained failed returned extraction')
    original=attempts[-1];stage=local_path(original['folder'],must_exist=False);raw=stage/'candidate.unvalidated.json';failure=stage/'candidate.failure.receipt.json'
    require(raw.is_file() and failure.is_file(),'No returned extraction candidate/failure retained')
    failed=read_json(failure);candidate,date=normalize_partial_dates(read_json(raw));prepared_path=None
    for attempt in reversed(state['stages'].get('prepare',[])):
        completion=local_path(attempt['folder'],must_exist=False)/'completion.json'
        if attempt['status']=='completed' and completion.is_file():prepared_path=local_path(read_json(completion)['result']['prepared']);break
    require(prepared_path is not None,'Failed extraction has no completed prepared-source artifact')
    prepared=read_json(prepared_path);document=run_document(candidate['run_id']);require(candidate['pdf_sha256']==state['pdf_sha256']==prepared['sha256'],'Extraction recovery PDF identity mismatch')
    diagnostics=candidate_contract_diagnostics(candidate);require(failed['message'] in KNOWN_FAILURES and bool(diagnostics['allowed_fields']),'Returned extraction failure is not an allowlisted finite contract diagnostic')
    recovery=folder/'extraction-recovered';marker=folder/'extraction-recovery.checkpoint.json';pending=folder/'extraction-recovery.reservation.json'
    require(not marker.exists() and not pending.exists(),'Extraction recovery already reserved; inspect returned artifacts instead of duplicate call')
    source_artifacts={relative(p):sha256(p) for p in [raw,failure,prepared_path,stage/'candidate.input-schema.json']}
    initial=stage/'candidate.initial.failure.receipt.json'
    if initial.is_file():source_artifacts[relative(initial)]=sha256(initial)
    provenance={'extractor_identity':failed['invocation_identity'],'reviewer':'Bounded extraction contract recovery; pending full independent review','method':'bounded_extraction_contract_recovery','scope':f'Complete original physical pages 1..{prepared["page_count"]}; not verified','corrector_identity':None,'original_failed_stage_signature':original['signature']}
    write_json(pending,{'version':'extraction-contract-recovery-v1','source_artifacts':source_artifacts,'scope':diagnostics['allowed_fields'],'maximum_additional_model_calls':1,'original_extract_stage_remains_failed':True})
    patch_output=recovery/'candidate.contract-patch.json'
    repaired,route=automatic_candidate_contract_patch(candidate,prepared,document,output_path=patch_output,timeout=timeout,validation_provenance=provenance)
    require(route['model_calls']==1 and route['patch_performed'],'Explicit extraction recovery must record its single scoped correction')
    provenance['corrector_identity']=route['patch']['identity'];repaired['provenance']=provenance;after=validate_digest(repaired,document);output=recovery/'candidate.json';write_json(output,after)
    for path,digest in source_artifacts.items():require(sha256(local_path(path))==digest,'Extraction recovery changed original failed artifacts')
    artifacts={**source_artifacts,**{relative(p):sha256(p) for p in [patch_output,patch_output.with_suffix('.raw-patch.json'),patch_output.with_suffix('.patch-request.json'),patch_output.with_suffix('.patch-receipt.json'),patch_output.with_suffix('.route-receipt.json'),pending]}}
    checkpoint={'version':'extraction-contract-recovery-v1','source_pdf_sha256':state['pdf_sha256'],'candidate':relative(output),'candidate_sha256':sha256(output),'raw_original_candidate':relative(raw),'prepared':relative(prepared_path),'patch_response':relative(patch_output.with_suffix('.raw-patch.json')),'patch_receipt':relative(patch_output.with_suffix('.patch-receipt.json')),'scope':diagnostics['allowed_fields'],'provenance':provenance,'source_artifacts':artifacts,'round':0,'context':None,'model_calls':1,'original_reserved_extraction_calls':original.get('model_calls_attempted'),'original_extract_stage_remains_failed':True,'native_successful_extract_cache_claimed':False,'independent_complete_review_required':True,'date_normalization':date,'automatic_import':False}
    write_json(marker,checkpoint);return checkpoint


def recover_failed_semantic_contracts(folder,*,round_number=1,timeout=600):
    """Explicit one-patch recovery of a genuinely returned failed semantic repair."""
    from .report_digest_pipeline import run_document,normalize_partial_dates
    from .report_digest import validate_digest
    from .report_digest_review import validate_semantic_review,candidate_hash
    from .report_digest_coverage import verify_coverage_summary
    from .report_digest_automation import validate_lineage
    from .report_digest_lineage_recovery import normalize_retained_actions,normalize_omission_scope,normalize_omission_actions
    require(isinstance(round_number,int) and not isinstance(round_number,bool) and 1<=round_number<=4,'Recovery round must remain within the normal semantic cap')
    folder=local_path(folder,must_exist=False);state=read_json(folder/'automation.json');attempts=state.get('stages',{}).get('repair-'+str(round_number),[])
    require(attempts and attempts[-1]['status']=='failed','Semantic contract recovery requires an actual failed returned repair')
    stage=local_path(attempts[-1]['folder'],must_exist=False);raw_path=stage/'candidate.raw-repair.json';failure_path=stage/'candidate.failure.receipt.json';input_path=stage/'candidate.repair-input.json';frozen={relative(p):sha256(p) for p in [raw_path,failure_path,input_path,stage/'candidate.repair-request.json',stage/'candidate.input-schema.json']}
    original=read_json(input_path);failure=read_json(failure_path);raw=read_json(raw_path);require(failure['stage']=='semantic_repair_validation','Only returned validation failures may use scoped contract recovery')
    document=run_document(original['candidate']['run_id']);before=validate_digest(original['candidate'],document);review=original['independent_review'];summary=validate_semantic_review(before,review,page_count=document['page_count'])
    import pymupdf
    with pymupdf.open(local_path(document['pdf_path'])) as pdf:native=[{'page_number':i+1,'text':p.get_text('text',sort=True)} for i,p in enumerate(pdf)]
    coverage=verify_coverage_summary(before,native,original['independent_document_coverage'],review_id=summary['review_id'],reviewer=review['reviewer'],pdf_path=local_path(document['pdf_path']));prepared_path=None
    for attempt in reversed(state['stages'].get('prepare',[])):
        completion=local_path(attempt['folder'],must_exist=False)/'completion.json'
        if attempt['status']=='completed' and completion.is_file():prepared_path=local_path(read_json(completion)['result']['prepared']);break
    require(prepared_path is not None,'Semantic recovery lacks original prepared pages');prepared=read_json(prepared_path);frozen[relative(prepared_path)]=sha256(prepared_path)
    candidate,date=normalize_partial_dates(raw['candidate']);require(candidate['pdf_sha256']==before['pdf_sha256']==prepared['sha256'] and candidate['run_id']==before['run_id'],'Semantic recovery source identity changed')
    recovery=folder/('repair-'+str(round_number)+'-recovered');output=recovery/'candidate.json';reservation=recovery/'recovery.reservation.json';require(not output.exists() and not reservation.exists(),'Semantic recovery already reserved; inspect artifacts instead of duplicate call')
    recovery.mkdir(parents=True,exist_ok=True)
    with reservation.open('x') as stream:
        import json
        json.dump({'source_artifacts':frozen,'original_repair_identity':failure['invocation_identity'],'maximum_additional_model_calls':1,'original_failed_stage_retained':True},stream)
    # Existing checkpoint discovery treats this as pending until candidate/context exist.
    write_json(recovery/'candidate.repair-request.json',{'operation':'one_bounded_returned_contract_patch','source_artifacts':frozen,'original_failed_stage_retained':True});write_json(recovery/'candidate.repair-input.json',original)
    provenance={**candidate.get('provenance',{}),'reviewer':'Returned semantic repair plus bounded contract patch; pending full independent review','method':'bounded_semantic_repair_contract_recovery','scope':'Complete original pages and all prior claim/omission/source changes; not verified','extractor_identity':before.get('provenance',{}).get('extractor_identity'),'corrector_identity':failure['invocation_identity'],'semantic_corrector_identity':failure['invocation_identity']}
    patched,route=automatic_candidate_contract_patch(candidate,prepared,document,output_path=recovery/'candidate.contract-patch.json',timeout=timeout,validation_provenance=provenance)
    require(route['model_calls']==1 and route['patch_performed'],'Semantic contract recovery requires its exactly one real scoped patch');provenance['corrector_identity']=route['patch']['identity'];patched['provenance']=provenance;after=validate_digest(patched,document)
    lineage,retained=normalize_retained_actions(before,after,raw['lineage']);scoped,scope=normalize_omission_scope(before,lineage,raw['omission_lineage'],coverage);omission_lineage,labels=normalize_omission_actions(before,after,lineage,scoped);context=validate_lineage(before,after,review,lineage,omissions=coverage['record']['omissions'],omission_lineage=omission_lineage)
    for p,digest in frozen.items():require(sha256(local_path(p))==digest,'Semantic recovery original artifact changed')
    context_path=recovery/'candidate.repair-context.json';write_json(output,after);write_json(context_path,context);normalization=recovery/'candidate.lineage-normalization.receipt.json';write_json(normalization,{'retained_actions':retained,'omission_scope':scope,'omission_actions':labels,'date_normalization':date})
    result={'stage':'semantic_repair_contract_recovery','model_calls':1,'attempted_model_calls':0,'model_invocations':[{'invocation_identity':route['patch']['identity'],'attempted_model_calls':1,'stage':'scoped_candidate_contract_patch'}],'original_model_invocation_identity':failure['invocation_identity'],'original_failed_stage_retained':True,'source_artifacts':frozen,'candidate':relative(output),'context':relative(context_path),'candidate_content_sha256':candidate_hash(after),'automatic_contract_route':route,'normalization':relative(normalization),'strict_source_original_omission_graph_passed':True,'independent_full_review_required':True,'automatic_import':False};write_json(recovery/'candidate.repair.receipt.json',result);return result
