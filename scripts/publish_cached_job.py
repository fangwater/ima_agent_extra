#!/usr/bin/env python3
"""Publish an already reviewed cached output under a fresh lease, zero model calls."""
import argparse
import json
from pathlib import Path
import sys
import uuid
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from agent.paths import read_json,local_path
from agent.queue import JobQueue,config_hash
from agent.validation import validate_analysis,merge_document
from agent.storage import AnalysisStore
from agent.export import export_document
p=argparse.ArgumentParser();p.add_argument('job_id',type=int);args=p.parse_args();q=JobQueue();q.migrate()
with q.store.session() as c:job=c.execute('SELECT * FROM ima_reports.analysis_jobs WHERE id=%s',(args.job_id,)).fetchone()
if not job or job['stage']!='document' or job['status']=='running':raise SystemExit('Need an idle document job with final cached output')
prepared=read_json(local_path(job['prepared_path']));analysis=read_json(local_path(job['output_path']))
validate_analysis(prepared,analysis)
if analysis['provenance']['reviewer_record'].get('status')!='reviewed':raise SystemExit('Source review was not executed')
if analysis['provenance'].get('execution_fingerprint')!=config_hash(prepared):raise SystemExit('Cached configuration/input changed')
if job['status'] in ('failed','review_required'):q.retry(job['id'])
owner='cached-publication-'+str(uuid.uuid4());lease=q.claim(owner,900,2,job_id=job['id'])
if not lease:raise SystemExit('No publication lease available')
try:
    q.guard(lease,owner)
    with q.publication(lease,owner) as connection:
        store=AnalysisStore(connection);document=merge_document(prepared,analysis)
        store.ingest_document(document,dry_run=True);ingest=store.ingest_document(document,dry_run=bool(prepared.get('is_test')))
        exported=export_document(prepared,analysis)
    result={'sha256':prepared['sha256'],'prepared_path':job['prepared_path'],'analysis_path':job['output_path'],'status':analysis['status'],'model_output_reused':True,'validation':validate_analysis(prepared,analysis),'ingest':ingest,'export':exported,'model_calls':0,'publication_only':True}
    done=q.finish(job['id'],owner,'completed' if analysis['status']=='complete' else 'review_required',result)
    print(json.dumps({'job':done,'model_calls':0,'validation':result['validation'],'run_id':ingest['run_id'],'export':exported},ensure_ascii=False,default=str))
except Exception as exc:
    q.finish(job['id'],owner,'failed',error='Cached publication failure: '+type(exc).__name__)
    raise
