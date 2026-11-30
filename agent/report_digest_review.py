"""Auditable semantic-review admission, separate from source binding and truth.

A sidecar is an explicit review artifact, not authentication of a person's identity.
Candidate self-described provenance never substitutes for this separate argument.
"""
from copy import deepcopy
from datetime import datetime
import hashlib
import re
from .storage import canonical

REVIEW_VERSION='report-digest-review-v1'
REVIEW_PROMPT_VERSION='report-digest-semantic-review-6-original-relation'
REVIEW_METADATA_KEY='semantic_review'
CHECK_FIELDS=('claim_kind','subject_metric','numeric_value_unit','direction_valuation','period_horizon','source_attribution','quote_context')
METHODS={'independent_agent_pdf_review','human_pdf_review','configured_cli_pdf_review'}

def _require(value,message):
    if not value:raise ValueError(message)

def candidate_body(candidate):
    """Only core-generated review metadata is excluded; all research fields bind."""
    result=deepcopy(candidate);result.pop(REVIEW_METADATA_KEY,None);return result

def candidate_hash(candidate):return hashlib.sha256(canonical(candidate_body(candidate)).encode()).hexdigest()
def source_hash(source):return hashlib.sha256(canonical(source).encode()).hexdigest()
def claim_hash(claim):return hashlib.sha256(canonical(claim).encode()).hexdigest()
def review_hash(review):return hashlib.sha256(canonical(review).encode()).hexdigest()

def review_schema():
    def obj(properties):return {'type':'object','additionalProperties':False,'properties':properties,'required':list(properties)}
    text={'type':'string','minLength':1}
    texts={'type':'array','items':text,'uniqueItems':True}
    issue=obj({'field':{'type':'string'},'code':text,'severity':{'enum':['blocking','warning']},'reason':text})
    return obj({'schema_version':{'const':REVIEW_VERSION},'candidate_content_sha256':text,'run_id':text,'pdf_sha256':text,
      'reviewer':obj({'name':text,'identity':text,'method':{'enum':sorted(METHODS)},'version':text,'reviewed_at':text,'independent':{'type':'boolean'},'independence_note':text}),
      'review_scope':obj({'physical_pages':{'type':'array','items':{'type':'integer','minimum':1},'uniqueItems':True},'evidence_ids':texts,'source_roles_checked':{'type':'boolean'},'all_claims_checked':{'type':'boolean'}}),
      'claims':{'type':'array','items':obj({'claim_id':text,'claim_content_sha256':text,'decision':{'enum':['accept','revise','reject','needs_evidence']},'checked_fields':{'type':'array','items':{'enum':list(CHECK_FIELDS)},'uniqueItems':True},'evidence_ids':texts,'issues':{'type':'array','items':issue}})},
      'sources':{'type':'array','items':obj({'source_id':text,'source_content_sha256':text,'decision':{'enum':['accept','revise','reject','needs_evidence']},'evidence_ids':texts,'issues':{'type':'array','items':issue}})},
      'document_issues':{'type':'array','items':issue},'overall':obj({'decision':{'enum':['pass','changes_required','reject']},'reason':text,'limitations':{'type':'array','minItems':1,'items':text}})})

def review_template(candidate,*,identity='REPLACE_WITH_SEPARATE_REVIEWER_IDENTITY',name='REPLACE_WITH_REVIEWER',method='independent_agent_pdf_review'):
    """Unreviewed template; pass validate_digest-normalized input first.

    Pipeline review entry points normalize and save that exact input automatically.
    This template is not execution of a semantic review.
    """
    data=candidate_body(candidate)
    return {'schema_version':REVIEW_VERSION,'candidate_content_sha256':candidate_hash(data),'run_id':data['run_id'],'pdf_sha256':data['pdf_sha256'],
      'reviewer':{'name':name,'identity':identity,'method':method,'version':REVIEW_PROMPT_VERSION,'reviewed_at':'REPLACE_WITH_ACTUAL_ISO_TIMESTAMP','independent':False,'independence_note':'REPLACE_WITH_HOW_THIS_REVIEW_WAS_SEPARATE'},
      'review_scope':{'physical_pages':sorted({e['page_number'] for e in data['evidence']}),'evidence_ids':[e['id'] for e in data['evidence']],'source_roles_checked':False,'all_claims_checked':False},
      'claims':[{'claim_id':c['id'],'claim_content_sha256':claim_hash(c),'decision':'needs_evidence','checked_fields':[],'evidence_ids':c['evidence_ids'],'issues':[{'field':'all','code':'not_reviewed','severity':'blocking','reason':'Template only; no semantic review performed'}]} for c in data['claims']],
      'sources':[{'source_id':source['id'],'source_content_sha256':source_hash(source),'decision':'needs_evidence','evidence_ids':source['evidence_ids'],'issues':[{'field':'role_assignment','code':'not_reviewed','severity':'blocking','reason':'Source roles and dataset identity not reviewed'}]} for source in data['sources']],
      'document_issues':[{'field':'all','code':'not_reviewed','severity':'blocking','reason':'Check source roles, original-page context and all candidate claims'}],
      'overall':{'decision':'changes_required','reason':'Unreviewed template; not admissible','limitations':['Only an unreviewed template; no truth, series comparability or complete-report claim']}}

def _validate_shape(value,schema,path='$'):
    if 'const' in schema:_require(value==schema['const'],path+': invalid constant')
    if 'enum' in schema:_require(value in schema['enum'],path+': invalid enum')
    kind=schema.get('type')
    types={'object':lambda x:isinstance(x,dict),'array':lambda x:isinstance(x,list),'string':lambda x:isinstance(x,str),'boolean':lambda x:isinstance(x,bool),'integer':lambda x:isinstance(x,int) and not isinstance(x,bool)}
    if kind:_require(types[kind](value),path+': invalid type')
    if isinstance(value,dict):
        properties=schema.get('properties',{});_require(set(schema.get('required',[]))<=set(value),path+': missing field')
        if schema.get('additionalProperties') is False:_require(set(value)<=set(properties),path+': unknown field')
        for key,child in value.items():
            if key in properties:_validate_shape(child,properties[key],path+'.'+key)
    elif isinstance(value,list):
        _require(len(value)>=schema.get('minItems',0),path+': missing items')
        if schema.get('uniqueItems'):_require(len({canonical(v) for v in value})==len(value),path+': duplicate items')
        if 'items' in schema:
            for i,child in enumerate(value):_validate_shape(child,schema['items'],path+'['+str(i)+']')
    elif isinstance(value,str):_require(len(value.strip())>=schema.get('minLength',0),path+': empty value')
    elif isinstance(value,int) and not isinstance(value,bool):_require(value>=schema.get('minimum',value),path+': invalid integer')

def validate_semantic_review(candidate,review,*,page_count=None):
    """Validate review completeness/binding; do not assert semantic truth."""
    data=candidate_body(candidate);_validate_shape(review,review_schema())
    _require(review['candidate_content_sha256']==candidate_hash(data),'Semantic review candidate hash mismatch')
    _require(str(review['run_id'])==str(data['run_id']) and review['pdf_sha256']==data['pdf_sha256'],'Semantic review report identity mismatch')
    actor=review['reviewer'];_require(actor['independent'] is True,'A separate independent review is required')
    _require(not any('REPLACE_WITH' in actor[field] for field in ['name','identity','reviewed_at','independence_note']),'Unfilled review template is not a review')
    stamp=datetime.fromisoformat(actor['reviewed_at'].replace('Z','+00:00'));_require(stamp.tzinfo is not None,'Review time must identify its timezone')
    provenance=data.get('provenance',{})
    for field in ['extractor_identity','corrector_identity']:
        identity=provenance.get(field)
        if identity:_require(actor['identity']!=identity,'Extractor/corrector cannot review its own candidate execution')
    evidence={e['id']:e for e in data['evidence']};claims={c['id']:c for c in data['claims']};scope=review['review_scope']
    _require(scope['source_roles_checked'] is True and scope['all_claims_checked'] is True,'Semantic review scope is incomplete')
    _require(set(scope['evidence_ids'])==set(evidence),'Review must cover all candidate evidence, including source-role evidence')
    _require({e['page_number'] for e in evidence.values()}<=set(scope['physical_pages']),'Review misses cited original physical pages')
    if page_count is not None:_require(all(1<=p<=page_count for p in scope['physical_pages']),'Review physical page outside source PDF')
    _require(bool(claims),'A new empty-claims digest cannot be admitted as the current report version')
    seen=set();blocking=[];warnings=[]
    for item in review['claims']:
        key=item['claim_id'];_require(key in claims and key not in seen,'Unknown or duplicate claim review');seen.add(key)
        _require(item['claim_content_sha256']==claim_hash(claims[key]),'Claim review content hash mismatch')
        _require(set(item['checked_fields'])==set(CHECK_FIELDS),'Claim semantic checks are incomplete')
        _require(set(claims[key]['evidence_ids']) <= set(item['evidence_ids']) <= set(evidence),'Claim review misses candidate source references')
        if item['decision']!='accept':_require(bool(item['issues']),'A non-accepted claim needs concrete issues')
        if item['decision']!='accept':blocking.append({'claim_id':key,'decision':item['decision']})
        for issue in item['issues']:
            (blocking if issue['severity']=='blocking' else warnings).append({'claim_id':key,**issue})
    _require(seen==set(claims),'Semantic review does not cover every candidate claim')
    sources={source['id']:source for source in data['sources']};seen_sources=set()
    for item in review['sources']:
        key=item['source_id'];_require(key in sources and key not in seen_sources,'Unknown or duplicate source review');seen_sources.add(key)
        _require(item['source_content_sha256']==source_hash(sources[key]),'Source review content hash mismatch')
        _require(set(sources[key]['evidence_ids']) <= set(item['evidence_ids']) <= set(evidence),'Source review misses candidate source evidence')
        if item['decision']!='accept':
            _require(bool(item['issues']),'Non-accepted source needs concrete issues');blocking.append({'source_id':key,'decision':item['decision']})
        for issue in item['issues']:(blocking if issue['severity']=='blocking' else warnings).append({'source_id':key,**issue})
    _require(seen_sources==set(sources),'Semantic review does not cover every source, including unclaimed chart sources')
    for issue in review['document_issues']:(blocking if issue['severity']=='blocking' else warnings).append(issue)
    decision=review['overall']['decision']
    _require(decision!='pass' or not blocking,'Passing semantic review contains unresolved blocking issues')
    admitted=decision=='pass' and not blocking
    return {'status':'passed' if admitted else 'rejected' if decision=='reject' else 'changes_required','admission_allowed':admitted,'review_id':review_hash(review),'candidate_content_sha256':candidate_hash(data),'reviewer':deepcopy(actor),'claim_count':len(claims),'source_count':len(sources),'blocking_issues':blocking,'warnings':warnings,'limitations':review['overall']['limitations'],'source_binding_is_not_truth':True,'series_comparability_granted':False,'independence_basis':'Separate explicit review artifact; declared reviewer identity, compared with extractor execution identity when available; not cryptographic identity authentication'}

def review_admission(candidate,review=None,*,page_count=None):
    if review is None:return {'status':'missing','admission_allowed':False,'candidate_content_sha256':candidate_hash(candidate),'reason':'Explicit independently reviewed sidecar required for a new digest version'}
    try:return validate_semantic_review(candidate,review,page_count=page_count)
    except (ValueError,KeyError,TypeError) as exc:return {'status':'invalid','admission_allowed':False,'candidate_content_sha256':candidate_hash(candidate),'reason':str(exc)}

def legacy_snapshot_admission(candidate,*,fingerprint,digest_id):
    """Finite frozen replay exception, only after core found the exact stored row."""
    from .storage import ROOT
    import json
    rows=json.loads((ROOT/'config/digest_review_legacy_v1.json').read_text())['digests']
    if fingerprint!=hashlib.sha256(canonical(candidate).encode()).hexdigest():return None
    found=next((row for row in rows if row['id']==str(digest_id) and row['fingerprint']==fingerprint and row['pdf_sha256']==candidate['pdf_sha256']),None)
    if not found:return None
    return {'status':'legacy_reviewed_snapshot','admission_allowed':True,'candidate_content_sha256':candidate_hash(candidate),'scope':'Exact existing frozen pilot fingerprint only; historical manual review is not new automated review or proof of truth/comparability','series_comparability_granted':False}

def stored_review_projection(candidate,*,fingerprint,digest_id,page_count=None):
    metadata=candidate.get(REVIEW_METADATA_KEY,{})
    if isinstance(metadata,dict) and isinstance(metadata.get('record'),dict):
        result=review_admission(candidate,metadata['record'],page_count=page_count)
        if result['admission_allowed']:return result
    legacy=legacy_snapshot_admission(candidate,fingerprint=fingerprint,digest_id=digest_id)
    return legacy or {'status':'unreviewed','admission_allowed':False,'candidate_content_sha256':candidate_hash(candidate),'reason':'No valid hash-bound review or exact frozen historical snapshot'}
