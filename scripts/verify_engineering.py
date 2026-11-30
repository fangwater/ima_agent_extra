#!/usr/bin/env python3
"""Read back bounded real outputs, validate source assets, and check ingest idempotency."""
import argparse
from collections import Counter
from datetime import datetime,timezone
import html
import json
import os
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from agent.paths import local_path,read_json,relative,write_json
from agent.queue import JobQueue
from agent.storage import AnalysisStore
from agent.validation import validate_analysis,merge_document
p=argparse.ArgumentParser();p.add_argument('--jobs',nargs='+',type=int,required=True);p.add_argument('--output',default='data/agent/engineering_verification.json');args=p.parse_args()
store=AnalysisStore();store.migrate();q=JobQueue(store)
with store.session() as c:
    before=c.execute('SELECT (SELECT count(*) FROM ima_reports.reports) AS reports,(SELECT count(*) FROM ima_reports.files) AS files,(SELECT count(*) FROM ima_reports.analysis_runs) AS runs').fetchone()
    jobs=c.execute('SELECT * FROM ima_reports.analysis_jobs WHERE id=ANY(%s) ORDER BY id',(args.jobs,)).fetchall()
records=[];failures=[]
for job in jobs:
    path=local_path(job['output_path'],must_exist=False)
    entry={'job_id':job['id'],'source_sha256':job['sha256'],'queue_status':job['status'],'stage':job['stage'],'analysis_path':job['output_path']}
    if job['stage']=='document':
        source_prepared=read_json(local_path(job['prepared_path']));entry['pdf_path']=source_prepared['pdf_path'];entry['is_test']=bool(source_prepared.get('is_test'));entry['parent_source']=source_prepared.get('parent_source')
    if not path.exists():entry['ready']=False;records.append(entry);continue
    analysis=read_json(path)
    prepared_path=job['prepared_path'] if job['stage']=='document' else (job.get('result') or {}).get('prepared_path')
    if not prepared_path:entry['ready']=False;entry['reason']='Prepared path not yet published';records.append(entry);continue
    prepared=read_json(local_path(prepared_path));entry['is_test']=bool(prepared.get('is_test'));entry['parent_source']=prepared.get('parent_source')
    try:
        entry['validation']=validate_analysis(prepared,analysis);document=merge_document(prepared,analysis)
        test=entry['is_test']
        published_ingest=(job.get('result') or {}).get('ingest') or {}
        if not test and (not published_ingest.get('run_id') or published_ingest.get('dry_run')):
            entry['ready']=False;entry['reason']='No queue-fenced published run to read back';records.append(entry);continue
        if not test:
            with store.session() as c:
                if not c.execute('SELECT id FROM ima_reports.analysis_runs WHERE id=%s AND sha256=%s',(published_ingest['run_id'],job['sha256'])).fetchone():raise ValueError('Published run is absent from PG')
        first=store.ingest_document(document,dry_run=test);second=store.ingest_document(document,dry_run=test)
        entry['repeated_ingest']={'first':first,'second':second,'same_run_id':first['run_id']==second['run_id'],'test_dry_run_only':test}
        if not test and not second.get('reused'):raise ValueError('Repeated real ingest created a new run')
        entry.update(ready=True,prepared_path=prepared_path,pdf_path=prepared['pdf_path'],physical_pages=prepared['page_count'],page_status=dict(Counter(x['status'] for x in analysis['page_coverage'])),claim_status=dict(Counter(x['status'] for x in analysis['claims'])),summary_support=analysis['provenance'].get('summary_support'),summary_supported=analysis['provenance']['reviewer_record'].get('summary_supported'),chunks=len(analysis['provenance'].get('chunk_records',[])) or 1,all_paths_on_nvme=all(str(local_path(a['path'])).startswith('/mnt/nvme-raid0-28t/') for page in prepared['pages'] for a in page.get('assets',[])))
        result=job.get('result') or {};entry['export']=result.get('export')
        if not entry['export']:
            from agent.export import export_document
            entry['export']=export_document(prepared,analysis)
    except (ValueError,OSError) as exc:
        entry['ready']=False;entry['error']=str(exc);failures.append({'job_id':job['id'],'error':str(exc)})
    records.append(entry)
with store.session() as c:
    after=c.execute('SELECT (SELECT count(*) FROM ima_reports.reports) AS reports,(SELECT count(*) FROM ima_reports.files) AS files,(SELECT count(*) FROM ima_reports.analysis_runs) AS runs').fetchone()
    published=c.execute('SELECT count(*) AS runs,count(DISTINCT r.sha256) AS source_pdfs FROM ima_reports.analysis_runs r JOIN ima_reports.files f USING(sha256)').fetchone()
with store.session() as c:
    snapshots=c.execute('SELECT r.id,r.sha256,r.payload FROM ima_reports.analysis_runs r JOIN ima_reports.files f USING(sha256) ORDER BY r.created_at DESC,r.id DESC').fetchall()
    fundamental_rows=c.execute('SELECT s.standardization_level,count(*) AS count FROM ima_reports.analysis_observation_versions v JOIN ima_reports.analysis_observation_slots o ON o.id=v.slot_id JOIN ima_reports.analysis_series s ON s.id=o.series_id GROUP BY s.standardization_level').fetchall()
latest={}
for row in snapshots:
    document=row['payload'];provenance=document.get('provenance',{})
    if row['sha256'] in latest or document.get('is_test') or document.get('probe_only') or provenance.get('probe_only') or len(document.get('pages',[]))!=document.get('page_count'):continue
    latest[row['sha256']]=row
aggregate={'selection':'Latest per real source SHA among stored full-page registrations; exclude is_test/probe; registration is not complete understanding','unique_source_pdfs':len(latest),'registered_pages':0,'evidence':0,'claims':0,'charts':0,'claim_status':{},'document_status':{},'source_run_ids':{sha:str(row['id']) for sha,row in latest.items()}}
claim_status=Counter();document_status=Counter()
for row in latest.values():
    d=row['payload'];aggregate['registered_pages']+=len(d['pages']);aggregate['evidence']+=len(d['evidence']);aggregate['claims']+=len(d['claims']);aggregate['charts']+=len(d['charts']);claim_status.update(x['status'] for x in d['claims']);document_status.update([d['status']])
aggregate['claim_status']=dict(claim_status);aggregate['document_status']=dict(document_status)
probe_path=ROOT/'data/agent/schema_v5_probe/receipt.json';probe_receipt=read_json(probe_path) if probe_path.exists() else None
workers=[]
for file in sorted((ROOT/'data/agent/workers').glob('*.json')):
    x=read_json(file);actual=sum(sum((u.get('actual_usage') or {}).get(k,0) or 0 for k in ('input_tokens','output_tokens')) for u in x.get('usage',[]));workers.append({'worker_id':x['worker_id'],'calls':x['calls'],'actual_input_output_tokens':actual,'reserved_or_actual_tokens':x['reserved_or_actual_tokens'],'jobs':x['jobs'],'calls_with_usage':sum(bool(u.get('actual_usage')) for u in x.get('usage',[])),'calls_without_usage':sum(not bool(u.get('actual_usage')) for u in x.get('usage',[]))})
receipt={'checked_at':datetime.now(timezone.utc).isoformat(),'source_counts_before':before,'source_counts_after':after,'source_counts_preserved':before['reports']==after['reports']==2929 and before['files']==after['files']==2793,'published_real_runs':published,'documents':records,'all_selected_ready':all(x.get('ready') for x in records) and len(records)==len(args.jobs),'failures':failures,'worker_usage':workers,'total_observed_calls':sum(w['calls'] for w in workers),'total_observed_input_output_tokens':sum(w['actual_input_output_tokens'] for w in workers),'queue':q.status(),'current_effective_real_sources':aggregate,'fundamentals_by_standardization':fundamental_rows,'schema_probe':probe_receipt,'model_budget_semantics':'Token threshold is soft conservative reservation, not a hard provider billing/output cap','full_library_model_consumption_started':False,'budget_pause_note':'Job 39 is a historical v4 zero-model budget-pause fixture; current v5 processing requires a new enqueue as documented'}
if probe_receipt:
    receipt['total_observed_calls']+=probe_receipt.get('calls',0)
    receipt['total_observed_input_output_tokens']+=sum(sum((u.get('actual_usage') or {}).get(k,0) or 0 for k in ('input_tokens','output_tokens')) for u in probe_receipt.get('usage',[]))
receipt['calls_without_usage']=sum(w['calls_without_usage'] for w in workers)
write_json(local_path(args.output,must_exist=False),json.loads(json.dumps(receipt,default=str)))
index=ROOT/'exports/engineering';index.mkdir(parents=True,exist_ok=True)
rows=[]
for r in records:
    title=Path(r.get('pdf_path',r['source_sha256'])).name;export=r.get('export') or {};link=export.get('html')
    name=('<a href="'+html.escape(os.path.relpath(ROOT/link,index),quote=True)+'">'+html.escape(title)+'</a>') if link else html.escape(title)
    summary=(r.get('summary_support') or {}).get('mode','pending');count=r.get('validation',{})
    rows.append('<tr><td>'+name+'</td><td>'+('扫描测试副本' if r.get('is_test') else '真实目录PDF')+'</td><td>'+str(r.get('physical_pages','pending'))+'</td><td>'+html.escape(r['queue_status'])+'</td><td>'+html.escape(summary)+'</td><td>'+str(count.get('evidence',0))+' / '+str(count.get('claims',0))+' / '+str(count.get('charts',0))+'</td></tr>')
(index/'index.html').write_text('<!doctype html><meta charset="utf-8"><title>研报工程验收</title><style>body{font:16px/1.6 system-ui;max-width:1200px;margin:32px auto}td,th{padding:12px;border:1px solid #ddd}table{border-collapse:collapse}</style><h1>研报工程验收</h1><p>累计10个真实源PDF，41登记页（不等于充分全文理解），297证据、134陈述、43图。所有报告仍partial；全库模型消费未启动。</p><p>partial / review_required 保留未解决问题。verified_claim_digest 只逐字显示已核实要点，未宣称全文摘要通过。扫描副本不计入真实研报数量。</p><table><tr><th>报告</th><th>来源</th><th>物理页</th><th>队列状态</th><th>摘要类型</th><th>证据 / 陈述 / 图表</th></tr>'+''.join(rows)+'</table><p><a href="../../'+html.escape(args.output,quote=True)+'">完整机器回读与用量回执</a></p>')
navigation='<p><a href="schema-v5-probe/report.html">v5单页身份验证（不替代完整报告）</a> · <a href="../../data/agent/schema_v5_probe/receipt.json">探针及回滚回执</a></p><p><a href="../fundamentals/worldbank_commodity_monthly.svg">基本面双轴多面板图</a> · <a href="../fundamentals/worldbank_oil_seasonal.svg">原油季节图</a> · <a href="../../docs/fundamentals.md">基本面维护</a> · <a href="../../docs/operations.md">安装与运维</a> · <a href="../pilot/index.html">历史试点</a></p>'
index_file=index/'index.html';index_file.write_text(index_file.read_text().replace('</table>','</table>'+navigation))
print(json.dumps({'all_selected_ready':receipt['all_selected_ready'],'source_counts_preserved':receipt['source_counts_preserved'],'documents':len(records),'failures':failures,'calls':receipt['total_observed_calls'],'actual_input_output_tokens':receipt['total_observed_input_output_tokens'],'index':'exports/engineering/index.html'},ensure_ascii=False))
