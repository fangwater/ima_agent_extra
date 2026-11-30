"""Resumable model -> independent review -> evidence validation -> PG -> export."""
from pathlib import Path
from contextlib import nullcontext
from .paths import ROOT,local_path,read_json,relative,write_json
from .validation import merge_document,validate_analysis,AnalysisValidationError

def run_document(prepared_path, output_path, *, adapter='codex_cli', force_model=False, max_model_retries=None, root=ROOT, _stage_only=False, lease_guard=None, publication=None):
    from . import models
    if lease_guard:lease_guard()
    from .storage import AnalysisStore
    from .export import export_document
    prepared_path=local_path(prepared_path,root)
    full=read_json(prepared_path)
    from .chunks import plan_chunks,merge_chunks
    cfg=read_json(local_path('config/agent.json',root));chunk_cfg=cfg.get('chunks',{})
    chunks=plan_chunks(full,chunk_cfg.get('max_pages',8),chunk_cfg.get('max_text_chars',65000))
    if len(chunks)>1:
        output=local_path(output_path,root,must_exist=False)
        work=output.with_name(output.stem+'.chunks');work.mkdir(parents=True,exist_ok=True)
        final_reused=output.exists() and not force_model
        if final_reused:
            analysis=read_json(output);validate_analysis(full,analysis,root)
            if not analysis['provenance'].get('document_synthesis') and analysis['provenance'].get('summary_support',{}).get('mode')!='verified_claim_digest':raise ValueError('Long document output lacks synthesis or explicit reviewed-claim fallback')
            from .queue import config_hash
            if analysis['provenance'].get('execution_fingerprint')!=config_hash(full):raise ValueError('Long output configuration/input mismatch')
            if analysis['provenance'].get('summary_support',{}).get('mode')=='verified_claim_digest':
                try:
                    analysis=models.synthesize_document(full,analysis,work/'synthesis.retry.receipt.json',root=root,max_repairs=1)
                    write_json(output,analysis);final_reused=False
                except (models.ModelOutputError,AnalysisValidationError):pass
        else:
            analyses=[]
            for chunk in chunks:
                cp=work/(chunk['chunk']['id']+'.prepared.json');ap=work/(chunk['chunk']['id']+'.analysis.json')
                write_json(cp,chunk)
                run_document(cp,ap,adapter=adapter,force_model=force_model,max_model_retries=max_model_retries,root=root,_stage_only=True,lease_guard=lease_guard)
                analyses.append(read_json(ap))
            analysis=merge_chunks(full,analyses)
            merged=work/'merged.reviewed.json';write_json(merged,analysis)
            try:analysis=models.synthesize_document(full,analysis,work/'synthesis.receipt.json',root=root,max_repairs=1)
            except (models.ModelOutputError,AnalysisValidationError) as exc:analysis=models.verified_claim_digest(analysis,str(exc))
            from .queue import config_hash
            analysis['provenance']['execution_fingerprint']=config_hash(full)
            validate_analysis(full,analysis,root)
            if lease_guard:lease_guard()
            write_json(output,analysis)
        if lease_guard:lease_guard()
        with publication() if publication else nullcontext(None) as connection:
            store=AnalysisStore(connection);store.migrate();document=merge_document(full,analysis,root)
            store.ingest_document(document,dry_run=True);ingest=store.ingest_document(document,dry_run=bool(full.get('is_test')))
            exported=export_document(full,analysis,root=root)
            from .chart_registry import paragraph_candidates
            write_json(output.with_name(output.stem+'.paragraph_candidates.json'),paragraph_candidates(document))
        return {'sha256':full['sha256'],'analysis_path':relative(output,root),'status':analysis['status'],'chunks':len(chunks),'model_output_reused':final_reused,'validation':validate_analysis(full,analysis,root),'ingest':ingest,'export':exported}

    output=local_path(output_path,root,must_exist=False)
    prepared=read_json(prepared_path)
    extraction=output.with_name(output.stem+'.extraction.json')
    progress_path=output.with_name(output.stem+'.progress.json')
    config=read_json(local_path('config/agent.json',root))
    retries=config.get('max_model_retries',2) if max_model_retries is None else max_model_retries
    if not isinstance(retries,int) or not 0 <= retries <= 2:raise ValueError('Model retry limit must be between zero and two')
    progress={'sha256':prepared['sha256'],'adapter':adapter,'failures':[],'stages':{}}
    model_reused=False;extraction_reused=False
    from .queue import config_hash
    execution_fingerprint=config_hash(prepared)
    def matching(analysis):
        p=analysis['provenance']
        return p.get('execution_fingerprint')==execution_fingerprint and p['mode']==adapter and p['extractor_model']==models.EXTRACTOR_MODEL and p['reviewer_model']==models.REVIEWER_MODEL and p['prompt_version']==models.PROMPT_VERSION
    def bounded(stage,fn):
        for attempt in range(1,retries+2):
            try:
                if lease_guard:lease_guard()
                value=fn();progress['stages'][stage]={'status':'completed','attempts':attempt};write_json(progress_path,progress);return value
            except (AnalysisValidationError,models.ModelOutputError) as exc:
                progress['failures'].append({'stage':stage,'attempt':attempt,'error_type':type(exc).__name__,'reason':str(exc)})
                progress['stages'][stage]={'status':'failed','attempts':attempt};write_json(progress_path,progress)
                if attempt==retries+1:raise
    if output.exists() and not force_model:
        analysis=read_json(output);validate_analysis(prepared,analysis,root)
        if not matching(analysis):raise ValueError('Existing output uses another model, prompt or adapter; select another output path')
        if analysis['provenance']['reviewer_record']['status']!='reviewed':raise ValueError('Existing final output lacks executed review')
        model_reused=True
        if analysis['provenance'].get('summary_support',{}).get('mode')=='verified_claim_digest':
            try:
                analysis=models.synthesize_document(prepared,analysis,output.with_name(output.stem+'.summary-retry.json'),root=root,max_repairs=1)
                write_json(output,analysis);model_reused=False
            except (models.ModelOutputError,AnalysisValidationError):pass
    else:
        if extraction.exists() and not force_model:
            existing=read_json(extraction);validate_analysis(prepared,existing,root)
            if not matching(existing):raise ValueError('Existing extraction uses another model, prompt or adapter')
            extraction_reused=True
        else:
            bounded('extraction',lambda:models.analyze_prepared(prepared_path,extraction,adapter=adapter,root=root))
            fresh=read_json(extraction);fresh['provenance']['execution_fingerprint']=execution_fingerprint;write_json(extraction,fresh)
        if adapter != 'codex_cli':raise ValueError('Automatic independent review currently requires codex_cli; API extraction can use analyze separately')
        def review_attempt():return models.review_prepared(prepared_path,extraction,output,root=root)
        analysis=bounded('review',review_attempt)
        analysis['provenance']['execution_fingerprint']=execution_fingerprint
        if lease_guard:lease_guard()
        write_json(output,analysis)
    validation=validate_analysis(prepared,analysis,root)
    if _stage_only:return {'status':analysis['status'],'analysis_path':relative(output,root)}
    if lease_guard:lease_guard()
    with publication() if publication else nullcontext(None) as connection:
        store=AnalysisStore(connection);store.migrate();document=merge_document(prepared,analysis,root)
        store.ingest_document(document,dry_run=True);ingest=store.ingest_document(document,dry_run=bool(prepared.get('is_test')))
        exported=export_document(prepared,analysis,root=root)
        from .chart_registry import paragraph_candidates
        write_json(output.with_name(output.stem+'.paragraph_candidates.json'),paragraph_candidates(document))
    return {'sha256':prepared['sha256'],'prepared_path':relative(prepared_path,root),'analysis_path':relative(output,root),
            'mode':analysis['provenance']['mode'],'status':analysis['status'],'model_output_reused':model_reused,
            'extraction_reused':extraction_reused,'validation':validation,'ingest':ingest,'export':exported,
            'stage_progress':relative(progress_path,root) if progress_path.exists() else None}
