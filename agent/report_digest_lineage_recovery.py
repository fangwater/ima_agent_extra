"""Deterministic control-label normalization; never changes model fact output."""
from copy import deepcopy
from .paths import ROOT,local_path,relative,read_json,write_json,sha256

VERSION='report-digest-omission-label-normalization-v1'
FAILURE='Added omission claims cannot masquerade as original claim successors'
SCOPE_FAILURE='Unknown/duplicate omission repair identity'
NATIVE_FAILURE='Mention literal absent from its exact evidence'


def require(ok,message):
    if not ok:raise ValueError(message)


def normalize_declared_evidence_scope(candidate):
    """Close claim scope over explicit same-page proof IDs; choose no new proof."""
    result=deepcopy(candidate);evidence={item['id']:item for item in result['evidence']};changes=[]
    for claim in result['claims']:
        current=claim['evidence_ids'];require(isinstance(current,list) and bool(current) and all(ref in evidence for ref in current),'Evidence-scope closure requires an existing valid claim scope')
        pages={evidence[ref]['page_number'] for ref in current};declared={}
        for field,refs in claim.get('field_evidence',{}).items():
            require(isinstance(refs,list) and all(isinstance(ref,str) and ref in evidence for ref in refs),'Unknown proof ID cannot enter evidence-scope closure')
            for ref in refs:
                if ref not in current:
                    require(evidence[ref]['page_number'] in pages,'Evidence-scope closure cannot add proof from another physical page')
                    declared.setdefault(ref,[]).append(field)
        if declared:
            claim['evidence_ids']=current+sorted(declared)
            changes.append({'claim_id':claim['id'],'added_evidence_ids':sorted(declared),'explicit_field_evidence_declarations':{ref:sorted(fields) for ref,fields in sorted(declared.items())},'reason':'Master claim evidence scope closed over existing explicit same-page field_evidence references; no proof selected, invented or rewritten.'})
    return result,{'version':VERSION,'changes':changes,'candidate_fact_fields_changed':False,'field_evidence_changed':False,'new_evidence_records_created':False,'strict_revalidation_required':True}


def normalize_retained_actions(before,after,lineage):
    from .report_digest_review import claim_hash
    originals={item['id']:item for item in before['claims']};results={item['id']:item for item in after['claims']};normalized=deepcopy(lineage);changes=[]
    for row in normalized:
        ident=row.get('original_claim_id')
        if row.get('action')=='retain' and ident in originals and ident in results and row.get('result_claim_ids')==[ident]:
            old=claim_hash(originals[ident]);new=claim_hash(results[ident])
            if old!=new:
                row['action']='revise';changes.append({'original_claim_id':ident,'before_action':'retain','after_action':'revise','before_claim_hash':old,'after_claim_hash':new,'reason':'Unique same-ID successor has changed content; escalate control label to revise without changing facts, edges, IDs or model reason. Independent re-review remains required.'})
    return normalized,{'version':VERSION,'changes':changes,'candidate_facts_or_edges_changed':False,'independent_rereview_required':True}


def normalize_omission_actions(before,after,lineage,omission_lineage):
    """Canonicalize add→extend only for entirely new, explicit split successors.

    Existing claim IDs, mixed successor sets, unknown IDs and absent graph
    edges are never guessed. Strict graph/evidence validators still run later.
    """
    originals={item['id'] for item in before['claims']};results={item['id'] for item in after['claims']}
    predecessors={}
    for item in lineage:
        for successor in item.get('result_claim_ids',[]):predecessors.setdefault(successor,[]).append(item)
    normalized=deepcopy(omission_lineage);changes=[]
    for row in normalized:
        ids=row.get('result_claim_ids',[])
        if row.get('action')!='add' or not isinstance(ids,list) or not ids:continue
        if not all(isinstance(ident,str) for ident in ids) or len(ids)!=len(set(ids)) or not set(ids)<=results or set(ids)&originals:continue
        if not all(ident in predecessors and all(parent.get('action')=='split' and parent.get('original_claim_id') in originals for parent in predecessors[ident]) for ident in ids):continue
        row['action']='extend'
        changes.append({'omission_id':row.get('omission_id'),'before_action':'add','after_action':'extend','result_claim_ids':list(ids),'reason':'Every target is a new ID already explicitly declared as an original-claim split successor; canonical omission action extends those declared successors. Candidate facts/evidence, graph edges, omission identities, reasons and successor IDs are unchanged.'})
    return normalized,{'version':VERSION,'changes':changes,'candidate_facts_or_evidence_changed':False,'original_lineage_edges_changed':False,'omission_successor_edges_changed':False,'semantic_review_changed':False,'strict_revalidation_required':True,'independent_rereview_required':True}


def normalize_omission_scope(before,lineage,omission_lineage,document_coverage):
    active={item['omission_id'] for item in document_coverage['record']['omissions']}
    history={item['omission_id'] for item in document_coverage.get('repair_omission_context',{}).get('document_omissions',[])}
    accepted={item['omission_id']:item for item in document_coverage['record'].get('omission_resolutions',[]) if item['decision']=='accept'}
    original_ids={item['id'] for item in before['claims']};graph={item['original_claim_id']:set(item['result_claim_ids']) for item in lineage}
    kept=[];retired=[];seen=set()
    for row in omission_lineage:
        ident=row.get('omission_id');require(ident not in seen,'Duplicate omission identity cannot be normalized away');seen.add(ident)
        if ident in active:kept.append(deepcopy(row));continue
        require(ident in history and ident in accepted,'Unknown or unresolved omission identity cannot be retired')
        ids=row.get('result_claim_ids',[]);prior=accepted[ident]['claim_ids'];successors=set().union(*(graph.get(key,set()) for key in prior))
        require(row.get('action')=='extend' and isinstance(ids,list) and bool(ids) and len(ids)==len(set(ids)) and set(ids)<=original_ids and set(ids)==successors,'Historical omission mapping cannot authorize new claims or change its accepted successor graph')
        retired.append({'original_mapping':deepcopy(row),'prior_independent_resolution':deepcopy(accepted[ident]),'reason':'Historical omission independently accepted in the previous review; this redundant mapping only names existing current original claims and exactly follows their explicit successor graph. Retained here, not used as active omission authorization.'})
    return kept,{'version':VERSION,'active_omission_ids':sorted(active),'retired_historical_mappings':retired,'unknown_or_unresolved_ids_dropped':False,'new_claim_authority_from_retired_mappings':False,'candidate_facts_or_evidence_changed':False}


def returned_repair_recovery(cache,stage_name,current_inputs):
    keys=['policy','timeout','max_pages','transport_sha256','measure_validation_sha256','extraction_schema_sha256','prompt','model','effort','candidate_sha256','review_sha256','document_coverage_sha256']
    from .report_digest import SOURCE_BINDING_COMPATIBLE_BASE_SHA256
    from .report_digest_coverage import STRICT_COMPATIBLE_BASE_SHA256
    for item in reversed(cache.state['stages'].get(stage_name,[])):
        if not all(item['inputs'].get(key)==current_inputs.get(key) for key in keys):continue
        if item['inputs'].get('digest_validation_sha256') not in {current_inputs.get('digest_validation_sha256'),SOURCE_BINDING_COMPATIBLE_BASE_SHA256}:continue
        if item['inputs'].get('document_coverage_contract_sha256') not in {current_inputs.get('document_coverage_contract_sha256'),STRICT_COMPATIBLE_BASE_SHA256}:continue
        folder=local_path(item['folder'],must_exist=False);complete=folder/'completion.json'
        if item['status']=='completed' and complete.is_file():
            result=read_json(complete)['result']
            if result.get('stage') in {'semantic_repair','semantic_repair_control_recovery'}:return {'mode':'reuse_completed','inputs':item['inputs'],'original_signature':item['signature']}
        failure=folder/'candidate.failure.receipt.json';raw=folder/'candidate.raw-repair.json'
        if item['status']=='failed' and failure.is_file() and raw.is_file():
            detail=read_json(failure)
            if detail.get('stage')=='semantic_repair_validation' and (detail.get('message') in {FAILURE,SCOPE_FAILURE} or detail.get('message','').startswith(NATIVE_FAILURE)):
                return {'mode':'replay_control','inputs':item['inputs'],'original_signature':item['signature'],'raw_repair':relative(raw),'failure_receipt':relative(failure)}
    return None


def replay_semantic_repair(prepared_path,candidate_path,review_path,raw_repair_path,failure_path,output_path,*,document_coverage_path,original_inputs):
    from .report_digest_pipeline import run_document,normalize_partial_dates,bound_pages
    from .report_digest import validate_digest,native_mention_proofs
    from .report_digest_review import validate_semantic_review,candidate_hash
    from .report_digest_coverage import verify_coverage_summary
    from .report_digest_automation import validate_lineage
    require(sha256(local_path(candidate_path))==original_inputs['candidate_sha256'],'Recovered semantic repair source candidate changed')
    require(sha256(local_path(review_path))==original_inputs['review_sha256'],'Recovered semantic repair source review changed')
    require(sha256(local_path(document_coverage_path))==original_inputs['document_coverage_sha256'],'Recovered semantic repair source coverage changed')
    raw_path=local_path(raw_repair_path);failure=read_json(local_path(failure_path));native_failure=failure.get('message','').startswith(NATIVE_FAILURE);require(failure.get('stage')=='semantic_repair_validation' and (failure.get('message') in {FAILURE,SCOPE_FAILURE} or native_failure),'Only observed graph-label, historical-omission scope or proven native-mention failures are eligible')
    raw=read_json(raw_path);before_raw=read_json(local_path(candidate_path));document=run_document(before_raw['run_id']);before=validate_digest(before_raw,document);prepared=read_json(local_path(prepared_path));bound_pages(prepared,original_inputs['max_pages'])
    require(prepared['sha256']==before['pdf_sha256'] and prepared['page_count']==document['page_count'],'Recovered semantic repair PDF identity mismatch')
    for page in prepared['pages']:require(sha256(local_path(page['image_path']))==page['image_sha256'],'Recovered semantic repair source image changed')
    review=read_json(local_path(review_path));summary=validate_semantic_review(before,review,page_count=document['page_count'])
    import pymupdf
    with pymupdf.open(local_path(document['pdf_path'])) as pdf:native=[{'page_number':index+1,'text':page.get_text('text',sort=True)} for index,page in enumerate(pdf)]
    coverage=verify_coverage_summary(before,native,read_json(local_path(document_coverage_path)),review_id=summary['review_id'],reviewer=review['reviewer'],pdf_path=local_path(document['pdf_path']))
    closed,scope_closure=normalize_declared_evidence_scope(raw['candidate']);repaired,date_receipt=normalize_partial_dates(closed)
    repaired['provenance']={**repaired.get('provenance',{}),'reviewer':'Model semantic correction; pending independent re-review','method':'bounded_semantic_repair_cli','scope':'Original physical pages with exact prior review issues; not verified','extractor_identity':before.get('provenance',{}).get('extractor_identity'),'corrector_identity':failure['invocation_identity'],'prompt_version':original_inputs['prompt'],'requested_model':original_inputs['model'],'returned_model':None}
    after=validate_digest(repaired,document);scoped,scope=normalize_omission_scope(before,raw['lineage'],raw['omission_lineage'],coverage);omission_lineage,normalization=normalize_omission_actions(before,after,raw['lineage'],scoped)
    native_proofs=native_mention_proofs(after,document)
    require(bool(normalization['changes'] or scope['retired_historical_mappings'] or (native_failure and native_proofs)),'No deterministic control normalization or native-source proof applies; do not alter returned semantics')
    normalization['omission_scope']=scope
    normalization['native_mention_proofs']=native_proofs
    normalization['declared_evidence_scope_closure']=scope_closure
    context=validate_lineage(before,after,review,raw['lineage'],omissions=coverage['record']['omissions'],omission_lineage=omission_lineage)
    output=local_path(output_path,must_exist=False);context_path=output.with_name(output.stem+'.repair-context.json');normalization_path=output.with_name(output.stem+'.lineage-normalization.receipt.json')
    normalization.update(original_raw_repair=relative(raw_path),original_raw_repair_sha256=sha256(raw_path),original_failure_receipt=relative(local_path(failure_path)),original_model_invocation_identity=failure['invocation_identity'],date_normalization=date_receipt)
    write_json(output,after);write_json(context_path,context);write_json(normalization_path,normalization)
    receipt={'stage':'semantic_repair_control_recovery','model_calls':0,'attempted_model_calls':0,'original_model_invocation_identity':failure['invocation_identity'],'original_raw_repair':relative(raw_path),'original_raw_repair_sha256':sha256(raw_path),'original_failure_receipt':relative(local_path(failure_path)),'candidate':relative(output),'context':relative(context_path),'candidate_content_sha256':candidate_hash(after),'before_candidate_hash':candidate_hash(before),'normalization':relative(normalization_path),'strict_graph_and_source_validation_passed':True,'candidate_fact_fields_manually_changed':False,'independent_rereview_required':True,'automatic_import':False,'_cache_files':[prepared_path,candidate_path,review_path,document_coverage_path,raw_path,local_path(failure_path)]}
    write_json(output.with_name(output.stem+'.repair.receipt.json'),{key:value for key,value in receipt.items() if key!='_cache_files'});return receipt
