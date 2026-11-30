"""Read-only, bounded progress projection of the controller's current fixed job directory.

No network, credentials, model calls, browser control or synchronization writes.
The HTTP bridge supplies the controller-owned job; no URL/path input is accepted.
"""
from __future__ import annotations
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import time
from classify_reports import classify

ROOT=Path(__file__).resolve().parents[1]
JOBS=ROOT/'data/ima_sync/jobs'
_ID=re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-\d{3}Z_[0-9a-f]{8}$')
_LOCK=threading.RLock()
_CACHE={}


def _title(value):
    text=re.sub(r'https?://\S+', '[链接已隐藏]', str(value or ''))
    return re.sub(r'[\x00-\x1f\x7f]', '', text)[:220]


def _key(value):return re.sub(r'\s+', '', str(value))
def _iso(value):return datetime.fromtimestamp(value,timezone.utc).isoformat()
def _epoch(value):
    try:return datetime.fromisoformat(str(value).replace('Z','+00:00')).timestamp()
    except (ValueError,TypeError):return None


def _file(directory,name):
    path=directory/name
    if path.is_symlink() or path.resolve().parent!=directory:return None
    return path if path.is_file() else None


def _json(directory,name,limit=20*1024*1024):
    path=_file(directory,name)
    if not path or path.stat().st_size>limit:return None
    try:return json.loads(path.read_text())
    except (ValueError,OSError):return None


def _new_cache(directory,root):
    baseline=_json(directory,'manifest.before.json')
    if baseline is None:
        try:baseline=json.loads((root/'商品期货研报/manifest.json').read_text())
        except (ValueError,OSError):baseline={}
    return {'journal_offset':0,'journal_size':0,'ledger_offset':0,'ledger_size':0,
            'folders':{},'seen_media':set(),'selected_titles':set(),'new_titles':set(),
            'selected_media':0,'baseline_titles':{_key(x.get('title','')) for x in baseline.get('reports',[])},
            'downloaded':0,'failed':0,'download_bytes':0,'ledger_media':{},'root_folder':None,
            'last_completed_title':None,'last_journal_folder':None,'last_journal_time':None,
            'phase':None,'phase_started':None,'last_poll':0,'projection':None,'last_failure_code':None,'last_failure_stage':None,'last_http_status':None}


def _lines(directory,name,cache,prefix):
    path=_file(directory,name)
    if not path:return []
    size=path.stat().st_size
    if size<cache[prefix+'_offset']:return []  # Active append-only receipts must never be truncated.
    if size==cache[prefix+'_offset']:return []
    with path.open('rb') as stream:
        stream.seek(cache[prefix+'_offset']);raw=stream.read(32*1024*1024)
    # An in-flight append may end in an incomplete JSON line; read it next time.
    end=raw.rfind(b'\n')
    if end<0:return []
    cache[prefix+'_offset']+=end+1;cache[prefix+'_size']=size
    rows=[]
    for line in raw[:end+1].splitlines():
        try:rows.append(json.loads(line))
        except (ValueError,UnicodeDecodeError):continue
    return rows


def enrich_job(job,*,_root=None,_now=None):
    """Return a copy with a public progress object, or unchanged on invalid/missing job."""
    if not isinstance(job,dict) or not _ID.fullmatch(str(job.get('id',''))):return job
    root=Path(_root or ROOT).resolve();base=root/'data/ima_sync/jobs';directory=base/job['id']
    if directory.is_symlink() or not directory.is_dir() or directory.resolve().parent!=base.resolve():return job
    directory=directory.resolve();now=float(_now or time.time());cache_key=str(directory)
    with _LOCK:
        if cache_key not in _CACHE:
            _CACHE.clear();_CACHE[cache_key]=_new_cache(directory,root)
        cache=_CACHE[cache_key]
        if cache['projection'] is not None and now-cache['last_poll']<1:
            return {**job,'progress':cache['projection']}
        for page in _lines(directory,'catalog.json.pages.jsonl',cache,'journal'):
            if cache['root_folder'] is None:cache['root_folder']=page.get('folder')
            cache['last_journal_folder']=page.get('folder')
            for item in page.get('items',[]):
                media=item.get('media_id')
                if item.get('media_type')==99 and media:
                    cache['folders'][media]=_title(item.get('title'))
                if item.get('media_type')!=1 or not media or media in cache['seen_media']:continue
                cache['seen_media'].add(media)
                if classify(item.get('title','')) is None:continue
                cache['selected_media']+=1;key=_key(item.get('title',''))
                cache['selected_titles'].add(key)
                if key not in cache['baseline_titles']:cache['new_titles'].add(key)
        for row in _lines(directory,'download_ledger.jsonl',cache,'ledger'):
            media=row.get('media_id')
            if not media or row.get('reused_local_md5'):continue
            prior=cache['ledger_media'].get(media)
            if prior:
                if prior.get('success'):cache['downloaded']-=1;cache['download_bytes']-=max(0,int(prior.get('bytes') or 0))
                else:cache['failed']-=1
            cache['ledger_media'][media]=row;cache['last_completed_title']=_title(row.get('title'))
            if row.get('success'):
                cache['downloaded']+=1;cache['download_bytes']+=max(0,int(row.get('bytes') or 0))
            else:
                cache['failed']+=1
                kind=row.get('error_kind')
                cache['last_failure_code']=kind if isinstance(kind,str) and re.fullmatch(r'[A-Z_]{1,64}',kind) else str(row['code']) if isinstance(row.get('code'),int) else 'EXPORT_ERROR_UNCLASSIFIED'
                stage=row.get('error_stage');cache['last_failure_stage']=stage if isinstance(stage,str) and re.fullmatch(r'[a-z_]{1,64}',stage) else None
                cache['last_http_status']=row.get('http_status') if isinstance(row.get('http_status'),int) else None
        state=_json(directory,'catalog.json.state.json') or {}
        prepared=_json(directory,'receipt.json') or {}
        jobs=_json(directory,'download_jobs.json')
        native=_json(directory,'progress.json',limit=256*1024) or {}
        counts=job.get('counts') or {};queue=state.get('queue') or [];visited=state.get('visited') or []
        current=queue[0].get('id') if queue else cache['last_journal_folder']
        folder=cache['folders'].get(current)
        if not folder:folder='智汇研（根目录）' if current and current==cache['root_folder'] else '目录名称待读取' if current else None
        phase=job.get('stage') or 'unknown'
        if cache['phase']!=phase:
            cache['phase']=phase;cache['phase_started']=job.get('started_at') if phase=='catalog' else None
        phase_start=native.get('phase_started_at') if native.get('phase')==phase else cache['phase_started']
        activity=[v for v in [_epoch(job.get('updated_at')),_epoch(job.get('started_at'))] if v]
        for name in ['catalog.json.state.json','catalog.json.pages.jsonl','download_jobs.json','download_ledger.jsonl','progress.json','sync_receipt.json']:
            p=_file(directory,name)
            if p:activity.append(p.stat().st_mtime)
        last=max(activity) if activity else None;started=_epoch(job.get('started_at'))
        complete=bool(state.get('complete'))
        selection_ready=jobs is not None
        total=len(jobs.get('jobs',[])) if selection_ready else None
        current_title=_title(native.get('current_title')) if native.get('phase')=='download' and native.get('current_title') else None
        error=None
        if job.get('state') in ('failed','partial','interrupted') or job.get('error_code'):
            error={'code':_title(job.get('error_code') or 'PARTIAL'),
                   'message':_title(job.get('message') or '任务尚未全部完成，已完成文件和账本保留'),
                   'recoverable':True}
            if cache['failed'] and not job.get('error_code'):
                error['code']=cache['last_failure_code']
                remaining=max(0,total-cache['downloaded']-cache['failed']) if total is not None else None
                error['message']=f"下载{cache['failed']}项失败"+(f"、{remaining}项尚未尝试" if remaining is not None else '')+'；'+('旧版账本未记录具体导出错误，需定点诊断。' if error['code']=='EXPORT_ERROR_UNCLASSIFIED' else '官方返回错误码，原有文件与账本保留。')
                if cache['last_failure_stage']:error['stage']=cache['last_failure_stage']
                if cache['last_http_status'] is not None:error['http_status']=cache['last_http_status']
        pages=int(state.get('pages') or counts.get('catalog_pages') or 0)
        entries=int(state.get('entries') or counts.get('catalog_entries') or len(cache['seen_media']))
        finished=_epoch(job.get('finished_at')) if job.get('state')!='running' else None
        progress={'version':1,'source':'local_job_receipts','phase':phase,'mode':job.get('mode') if job.get('mode') in ('full','resume') else 'full',
          'phase_started_at':phase_start,'last_activity_at':_iso(last) if last else None,
          'elapsed_seconds':max(0,int((finished or now)-started)) if started else None,
          'inactivity_seconds':max(0,int(now-last)) if last else None,
          'catalog':{'pages':pages,'entries':entries,'folders_discovered':len(cache['folders'])+1,
             'folders_completed':len(visited),'folders_pending':len(queue),
             'current_folder':folder if phase=='catalog' else None,
             'commodity_reports_seen':cache['selected_media'],
             'commodity_unique_reports_seen':len(cache['selected_titles']),
             'new_unique_reports_seen':len(cache['new_titles']),
             'total_pages':pages if complete else None,'total_entries':entries if complete else None,'complete':complete},
          'selection':{'state':'finalized' if selection_ready else 'counting' if pages else 'not_started',
             'selected_reports':prepared.get('new_reports')+prepared.get('baseline_reports',0) if selection_ready and isinstance(prepared.get('new_reports'),int) else None,
             'merged_manifest_reports':prepared.get('new_reports')+prepared.get('baseline_reports',0) if selection_ready and isinstance(prepared.get('new_reports'),int) else None,
             'visible_catalog_reports':len(cache['selected_titles']) if complete else None,
             'new_reports':prepared.get('new_reports') if selection_ready else None,
             'pending_downloads':prepared.get('pending_selected_reports',total) if selection_ready else None},
          'download':{'completed':cache['downloaded']+cache['failed'],'total':total,
             'succeeded':cache['downloaded'],'failed':cache['failed'],'bytes':cache['download_bytes'],
             'unattempted':max(0,total-cache['downloaded']-cache['failed']) if total is not None else None,
             'current_title':current_title,'last_completed_title':cache['last_completed_title']},
          'error':error,
          'note':'目录总量尚未知；显示已发现数量，不估算百分比。' if not complete else '目录读取完成；标题关键词分类，非全文审阅。'}
        index=_json(root/'data/ima_catalog_index','latest.json',limit=256*1024)
        if index:
            summary=index.get('summary') or {};events=summary.get('events') or {}
            progress['index']={'state':'ready' if complete else 'baseline_ready_scan_running','baseline_at':summary.get('baseline_at'),
                'visible_records':summary.get('visible_records'),'retained_records':summary.get('retained_records'),
                'new_items':events.get('added'),'changed_items':events.get('changed'),'moved_items':events.get('moved'),
                'reused_items':summary.get('metadata_reused_records',max(0,int(summary.get('visible_records') or 0)-int(events.get('added') or 0)-int(events.get('changed') or 0)-int(events.get('restored') or 0))),
                'not_visible_items':events.get('not_visible'),'source_requests_saved':summary.get('source_requests_saved',0),
                'metadata_time_fields_observed':summary.get('metadata_time_fields_observed',[]),
                'coverage':'已完成的版本化可见目录快照；非强一致全库变更流'}
        cache['projection']=progress;cache['last_poll']=now
        return {**job,'progress':progress}
