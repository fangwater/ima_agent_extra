"""Explicit input-identical stage adoption across a software safety upgrade.

This does not relabel historical model calls as new executions. Actual original
model provenance and source-review receipts are preserved with an adoption proof.
"""
import copy
from .paths import ROOT,local_path,read_json,write_json,relative
from .models import extraction_prompt,_input_provenance,EXTRACTOR_MODEL,REVIEWER_MODEL,PROMPT_VERSION
from .queue import config_hash
from .validation import validate_analysis
from .coverage import normalize_chunk_coverage

def adopt_extraction(prepared_path,source_extraction,target_extraction,*,root=ROOT):
    prepared=read_json(local_path(prepared_path,root));source=read_json(local_path(source_extraction,root))
    analysis=copy.deepcopy(source.get('payload',source))
    expected=_input_provenance(prepared,extraction_prompt(prepared))
    p=analysis['provenance']
    if p.get('input_fingerprint')!=expected['input_fingerprint'] or p.get('input_assets')!=expected['input_assets']:
        raise ValueError('Stage adoption requires exactly identical model prompt and page assets')
    if (p.get('extractor_model'),p.get('reviewer_model'),p.get('prompt_version'))!=(EXTRACTOR_MODEL,REVIEWER_MODEL,PROMPT_VERSION):
        raise ValueError('Stage adoption cannot change models or prompt version')
    normalize_chunk_coverage(prepared,analysis);validate_analysis(prepared,analysis,root)
    original=p.get('execution_fingerprint');current=config_hash(prepared)
    p['cache_adoption']={'source_path':relative(local_path(source_extraction,root),root),'original_execution_fingerprint':original,
        'validated_identical_input_fingerprint':expected['input_fingerprint'],'current_execution_fingerprint':current,
        'notice':'Historical model execution reused after exact input comparison; no new model call.'}
    p['execution_fingerprint']=current
    write_json(local_path(target_extraction,root,must_exist=False),analysis)
    return {'adopted':True,'source':relative(local_path(source_extraction,root),root),'target':relative(local_path(target_extraction,root),root),'input_fingerprint':expected['input_fingerprint'],'model_calls':0}


def adopt_source_review(prepared_path,source_analysis_path,source_receipt,target_receipt,*,root=ROOT):
    from .models import review_prompt,source_review_fingerprint,source_review_contract
    prepared=read_json(local_path(prepared_path,root));original=read_json(local_path(source_analysis_path,root));original=original.get('payload',original)
    receipt=read_json(local_path(source_receipt,root));expected=_input_provenance(prepared,review_prompt(prepared,original))
    if receipt.get('provenance',{}).get('input_fingerprint')!=expected['input_fingerprint']:
        raise ValueError('Review adoption requires reconstructing the exact historical model prompt')
    if receipt['provenance'].get('requested_model')!=REVIEWER_MODEL:raise ValueError('Reviewer model changed')
    if receipt['provenance'].get('source_review_contract')!=source_review_contract():raise ValueError('Source review contract changed')
    receipt['provenance']['source_content_fingerprint']=source_review_fingerprint(prepared,original)
    receipt['source_binding_adoption']={'source_receipt':relative(local_path(source_receipt,root),root),
        'verified_original_input_fingerprint':expected['input_fingerprint'],'model_calls':0,'current_execution_fingerprint':expected['execution_fingerprint'],'source_review_contract':source_review_contract(),
        'notice':'Exact historical prompt reconstructed before binding source decisions independent of summary wording.'}
    write_json(local_path(target_receipt,root,must_exist=False),receipt)
    return {'adopted':True,'source_review':relative(local_path(target_receipt,root),root),'model_calls':0}
