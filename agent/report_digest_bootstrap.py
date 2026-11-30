"""Deterministic source registration for digestion; never an analysis or review.

The caller prepares/validates all source assets first. No model, IMA or network
operation occurs here. Storage admission requires source_registration support
in the shared analysis validator before this helper is wired into automation.
"""
from copy import deepcopy
from .paths import local_path,read_json,relative,sha256
from .storage import AnalysisStore

REGISTRATION_VERSION='report-digest-source-registration-v1'


def registration_document(prepared):
    document=deepcopy(prepared)
    document.update(status='partial',evidence=[],claims=[],charts=[],summary={'open_items':['Source registered only; PDF semantic extraction and independent review have not run.']},page_coverage=[{'page_number':page['page_number'],'status':'not_reviewed','open_items':['No semantic analysis performed.']} for page in prepared['pages']],provenance={'mode':'source_registration','registration_version':REGISTRATION_VERSION,'extractor_model':None,'reviewer_model':None,'prompt_version':None,'model_calls':0,'semantic_analysis_performed':False,'reviewer_record':{'status':'pending'},'notice':'Only original bytes, physical page manifest, native text, and parser assets registered. No claims, source semantics or review inferred.'})
    return document


def ensure_source_run(prepared_path,*,run_id=None):
    prepared=read_json(local_path(prepared_path));store=AnalysisStore()
    if sha256(local_path(prepared['pdf_path']))!=prepared['sha256']:raise ValueError('Original PDF changed before registration')
    if run_id:
        run=store.read_run(run_id)
        if not run or run['sha256']!=prepared['sha256']:raise ValueError('Explicit analysis run does not identify this PDF')
        return {'run_id':str(run['id']),'reused':True,'source_registration_created':False,'model_calls':0}
    with store.session() as connection:
        row=connection.execute('SELECT id FROM ima_reports.analysis_runs WHERE sha256=%s ORDER BY created_at DESC,id DESC LIMIT 1',(prepared['sha256'],)).fetchone()
    if row:
        return {'run_id':str(row['id']),'reused':True,'source_registration_created':False,'model_calls':0}
    document=registration_document(prepared)
    dry=store.ingest_document(document,dry_run=True)
    receipt=store.ingest_document(document)
    return {**receipt,'source_registration_created':not receipt.get('reused',False),'model_calls':0,'registration_version':REGISTRATION_VERSION,'dry_run_run_id':dry['run_id']}
