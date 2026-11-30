"""CLI entry point: python -m agent --help."""
import argparse
import json
from pathlib import Path
from .paths import ROOT, local_path, read_json, relative

def main(argv=None):
    config=read_json(ROOT/'config/agent.json')
    p=argparse.ArgumentParser(description='NVMe-local, evidence-first PDF analysis MVP')
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('init-db',help='Apply additive analysis_ schema on the project socket')
    prepare=sub.add_parser('prepare',help='Split/extract/render without model or database calls')
    prepare.add_argument('pdf');prepare.add_argument('--sha256');prepare.add_argument('--dpi',type=int,default=config.get('render_dpi',120))
    prepare.add_argument('--catalog',default='商品期货研报/manifest.json')
    ingest=sub.add_parser('ingest-analysis',help='Validate then transactionally persist a prepared document and model sidecar')
    ingest.add_argument('prepared');ingest.add_argument('analysis');ingest.add_argument('--dry-run',action='store_true')
    export=sub.add_parser('export',help='Export Markdown/HTML and original chart crops')
    export.add_argument('prepared');export.add_argument('analysis');export.add_argument('--output-dir')
    validate=sub.add_parser('validate',help='Validate provenance, evidence, coverage and asset fingerprints')
    validate.add_argument('prepared');validate.add_argument('analysis')
    finalize=sub.add_parser('finalize-pilot',help='Validate current pilot outputs, import twice, read back and build index')
    finalize.add_argument('--manifest',default='data/agent/pilot_manifest.json');finalize.add_argument('--auto-analysis')
    run=sub.add_parser('run',help='Resume a full noninteractive model, review, PG and export workflow')
    run.add_argument('prepared');run.add_argument('--output',required=True);run.add_argument('--adapter',choices=['codex_cli'],default='codex_cli');run.add_argument('--force-model',action='store_true');run.add_argument('--max-model-retries',type=int,choices=[0,1,2])
    review=sub.add_parser('review',help='Independently review extraction and summary through Sol CLI')
    review.add_argument('prepared');review.add_argument('analysis');review.add_argument('--output',required=True)
    analyze=sub.add_parser('analyze',help='Run configured model adapter; no implicit model calls in prepare')
    analyze.add_argument('prepared');analyze.add_argument('--output',required=True);analyze.add_argument('--adapter',choices=['api','codex_cli'],default=config.get('model_adapter','codex_cli'))
    enqueue=sub.add_parser('enqueue',help='Persist prepared jobs, without any model calls')
    enqueue.add_argument('prepared',nargs='+');enqueue.add_argument('--dry-run',action='store_true')
    lazy=sub.add_parser('enqueue-catalog',help='Lazily enqueue source SHA/path without PDF parsing or model calls')
    lazy.add_argument('--catalog',default='商品期货研报/manifest.json');lazy.add_argument('--dry-run',action='store_true');lazy.add_argument('--limit',type=int);lazy.add_argument('--output')
    sub.add_parser('status',help='Queue counts and bounded worker usage')
    retry=sub.add_parser('retry',help='Explicitly retry a failed or review-required job');retry.add_argument('job_id',type=int)
    worker=sub.add_parser('worker',help='Consume a finite sample with hard call reservations')
    worker.add_argument('--max-jobs',type=int,default=1);worker.add_argument('--max-calls',type=int,default=config.get('worker',{}).get('max_calls',12))
    worker.add_argument('--max-tokens',type=int,default=config.get('worker',{}).get('max_tokens',500000));worker.add_argument('--concurrency',type=int,default=config.get('worker',{}).get('concurrency',2))
    worker.add_argument('--job-id',type=int,help='Consume only this explicitly selected job')
    worker.add_argument('--lease-seconds',type=int,default=config.get('worker',{}).get('lease_seconds',900))
    sub.add_parser('health',help='Local parser/database/queue health without model calls')
    args=p.parse_args(argv)
    if args.command=='enqueue-catalog':
        from .catalog_queue import CatalogQueue
        from .paths import write_json
        queue=CatalogQueue();queue.migrate();result=queue.enqueue_catalog(args.catalog,dry_run=args.dry_run,limit=args.limit)
        if args.output:write_json(local_path(args.output,must_exist=False),result)
        result={**{k:v for k,v in result.items() if k not in ('jobs','missing_sources')},'missing_source_count':len(result['missing_sources'])}
    elif args.command in {'enqueue','status','retry','health'}:
        from .queue import JobQueue
        queue=JobQueue();queue.migrate()
        if args.command=='enqueue':result=[queue.enqueue(x,dry_run=args.dry_run) for x in args.prepared]
        elif args.command=='retry':result=queue.retry(args.job_id)
        elif args.command=='health':
            import shutil
            import pymupdf
            result={'root':str(ROOT),'nvme':str(ROOT).startswith('/mnt/nvme-'),'parser':'PyMuPDF '+pymupdf.VersionBind,'codex_available':bool(shutil.which('codex')),'queue':queue.status()}
        else:result=queue.status()
    elif args.command=='worker':
        from .worker import run_worker
        result=run_worker(max_jobs=args.max_jobs,max_calls=args.max_calls,max_tokens=args.max_tokens,concurrency=args.concurrency,lease_seconds=args.lease_seconds,job_id=args.job_id)
    elif args.command=='init-db':
        from .storage import AnalysisStore
        result=AnalysisStore().migrate()
    elif args.command=='prepare':
        from .prepare import prepare_document
        source=local_path(args.pdf)
        refs=[]
        if local_path(args.catalog).exists():
            from .paths import sha256
            digest=sha256(source)
            refs=[{'source_media_id':r['source_media_ids'][0],'title':r['title']} for r in read_json(local_path(args.catalog))['reports'] if r.get('sha256')==digest]
        document,path,reused=prepare_document(source,refs,args.sha256,args.dpi)
        result={'prepared_path':relative(path),'sha256':document['sha256'],'pages':document['page_count'],'reused':reused}
    elif args.command in {'ingest-analysis','export','validate'}:
        from .validation import validate_analysis,merge_document
        prepared=read_json(local_path(args.prepared));analysis=read_json(local_path(args.analysis))
        result=validate_analysis(prepared,analysis)
        if args.command=='ingest-analysis' and not args.dry_run:
            from .storage import AnalysisStore
            store=AnalysisStore()
            try:
                store.migrate()
                result=store.ingest_document(merge_document(prepared,analysis))
            finally:
                if hasattr(store,'close'):store.close()
        if args.command=='export':
            from .export import export_document
            result=export_document(prepared,analysis,args.output_dir)
    elif args.command=='finalize-pilot':
        from .pilot import finalize_pilot
        result=finalize_pilot(args.manifest,args.auto_analysis)
    elif args.command=='run':
        from .pipeline import run_document
        result=run_document(args.prepared,args.output,adapter=args.adapter,force_model=args.force_model,max_model_retries=args.max_model_retries)
    elif args.command=='review':
        from .models import review_prepared
        payload=review_prepared(local_path(args.prepared),local_path(args.analysis),local_path(args.output,must_exist=False))
        result={'analysis_path':args.output,'sha256':payload['sha256'],'status':payload['status']}
    else:
        from . import models
        if not hasattr(models,'analyze_prepared'):
            raise SystemExit('Model adapter unavailable; use prepare + reviewed sidecar + ingest-analysis')
        payload=models.analyze_prepared(local_path(args.prepared),local_path(args.output,must_exist=False),adapter=args.adapter)
        result={'analysis_path':args.output,'sha256':payload['sha256'],'status':payload['status']}
    print(json.dumps(result,ensure_ascii=False,indent=2,default=str))

if __name__=='__main__':
    try:main()
    except (ValueError,OSError,RuntimeError) as exc:
        raise SystemExit('Validation/IO error: '+str(exc)) from None
