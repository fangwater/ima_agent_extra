"""Incremental local ledger index and bounded daily scheduling, without AI routing."""
from collections import Counter
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import re

from .paths import ROOT, local_path, read_json, write_json, sha256
from .luna_digest_initial import _hash
from .luna_digest_autopilot import create, run, implementation, _load
from .report_categories import RULE_VERSION as CATEGORY_RULE_VERSION, title_parts

VERSION='luna-digest-daily-service-v1.4.1'
TRANSPORT_BLOCKERS={
    'timeout', 'authentication_rejected', 'rate_or_quota_rejected',
    'model_rejected', 'provider_http_error', 'cli_execution_failed',
}
INACTIVE_JOB_STATES={
    'settled', 'source_pending', 'preparation_pending', 'document_budget_exhausted', 'deferred',
}


def save(path,payload):
    write_json(path,{'payload':payload,'sha256':_hash(payload)})


def load(path):
    record=read_json(path)
    if _hash(record['payload'])!=record['sha256']:raise ValueError('Service checkpoint checksum mismatch')
    return record['payload']


def download_document(row, ledger):
    pdf=local_path(row['path'],must_exist=False)
    if not pdf.is_relative_to((ROOT/'商品期货研报').resolve()):
        raise ValueError('Indexed original leaves report archive')
    digest=row.get('sha256')
    if not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest):
        raise ValueError('Indexed success lacks source SHA')
    return {'sha256':digest, 'pdf':str(pdf.relative_to(ROOT)), 'title':row['title'],
            'ledger':str(ledger.relative_to(ROOT)), 'classification_basis':'Title keywords only; not full-text review'}


def matches_title(title, keywords):
    body, _, _=title_parts(title)
    return any(keyword in body for keyword in keywords)


def index_downloads(folder,keywords,*,jobs_root=None):
    path=folder/'download-index.json';index=load(path) if path.exists() else {'ledgers':{},'documents':{}}
    # A new filter must see successful rows that the old filter skipped.
    filter_identity={'keywords':list(keywords),'title_rules':CATEGORY_RULE_VERSION}
    rebuild=index.get('filter')!=filter_identity
    if rebuild:
        index['documents']={}
        index['filter']=filter_identity
    parsed=0
    for ledger in sorted((jobs_root or ROOT/'data/ima_sync/jobs').glob('*/download_ledger.jsonl')):
        rel=str(ledger.relative_to(ROOT));stat=ledger.stat();previous=index['ledgers'].get(rel,{})
        if not rebuild and previous.get('size')==stat.st_size and previous.get('mtime_ns')==stat.st_mtime_ns:continue
        offset=previous.get('offset',0)
        with ledger.open('rb') as stream:
            prefix=stream.read(offset)
            if len(prefix)!=offset or previous and hashlib.sha256(prefix).hexdigest()!=previous['prefix_sha256']:
                raise ValueError('Previously indexed ledger prefix changed; retained index needs explicit reconciliation')
            rest=stream.read()
            if rebuild:
                rest=prefix+rest
                prefix=b''
            end=rest.rfind(b'\n')+1;complete=rest[:end]
        for line in complete.splitlines():
            if not line.strip():continue
            row=json.loads(line);parsed+=1
            if not row.get('success') or not matches_title(row.get('title',''),keywords):continue
            document=download_document(row,ledger)
            index['documents'].setdefault(document['sha256'],document)
        consumed=prefix+complete
        index['ledgers'][rel]={'offset':len(consumed),'prefix_sha256':hashlib.sha256(consumed).hexdigest(),
            'mtime_ns':stat.st_mtime_ns,'size':stat.st_size}
    save(path,index)
    return index,parsed


def find_focused_download(digest, jobs_root):
    """An explicit SHA may select a classified commodity outside routine keywords."""
    from classify_reports import classify

    base=jobs_root or ROOT/'data/ima_sync/jobs'
    for ledger in sorted(base.glob('*/download_ledger.jsonl'),reverse=True):
        with ledger.open('rb') as stream:
            for line in stream:
                if not line.endswith(b'\n') or not line.strip():
                    continue
                row=json.loads(line)
                if row.get('sha256')==digest and row.get('success') and classify(row['title']):
                    return download_document(row,ledger)
    return None


def validate_config(config):
    expected={'output','keywords','daily_call_limit','document_call_limit','calls_per_job','max_documents_per_cycle','max_active_jobs','apply'}
    if set(config)!=expected:raise ValueError('Unexpected daily runner configuration')
    if not config['keywords'] or any(not isinstance(k,str) or not k.strip() for k in config['keywords']):raise ValueError('Explicit product keywords required')
    for key,maximum in [('daily_call_limit',256),('document_call_limit',256),('calls_per_job',8),('max_documents_per_cycle',20),('max_active_jobs',20)]:
        if type(config[key]) is not int or not 1<=config[key]<=maximum:raise ValueError('Invalid daily policy: '+key)
    if type(config['apply']) is not bool:raise ValueError('Invalid daily apply policy')


def rank_new_documents(folder,documents):
    """Cheap physical-page metadata; date/title priority is not a fact date."""
    import pymupdf
    path=folder/'document-shapes.json';shapes=load(path) if path.exists() else {}
    pool=sorted(documents,key=lambda row:row['title'],reverse=True)[:128]
    for row in pool:
        source=ROOT/row['pdf'];key=row['sha256']
        if key in shapes:continue
        try:
            with pymupdf.open(source) as pdf:pages=len(pdf) if not pdf.needs_pass else None
        except (OSError,ValueError,RuntimeError):pages=None
        shapes[key]={'physical_pages':pages,'classification_basis':'Physical PDF metadata; no page skipped or fact inferred'}
    save(path,shapes)
    def order(row):
        date=re.match(r'^(\d{8})',row['title']);pages=shapes[row['sha256']]['physical_pages']
        return (-int(date[1]) if date else 0,pages if pages is not None else 10**9,row['title'])
    return [{**row,'physical_pages':shapes[row['sha256']]['physical_pages']} for row in sorted(pool,key=order)]


def transport_failure(job, queue, previously_reserved):
    """Identify a provider failure from a new task's saved transport receipt."""
    for task in queue['tasks'].values():
        if not task.get('reservation') or task['id'] in previously_reserved or task['state']!='failed_no_retry':
            continue
        result_path=job/'tasks'/task['id']/'stage/result.json'
        if not result_path.is_file():
            continue
        if result_path.with_name('result.sha256').read_text().strip()!=sha256(result_path):
            raise ValueError('Transport stage receipt checksum mismatch')
        result=read_json(result_path)
        error=result.get('error') or {}
        # Older stage receipts store only the safe diagnostic reference in the error text.
        reference=re.search(r'; diagnostic=(data/agent/model_transport/[0-9a-f-]{36}\.json)$',error.get('message',''))
        if result['status']!='failed' or error.get('type')!='ModelOutputError' or not reference:
            continue
        diagnostic=read_json(local_path(reference[1]))
        category=diagnostic.get('category')
        if diagnostic.get('stage')=='structured_cli' and category in TRANSPORT_BLOCKERS:
            return {'category':category,'task':task['id'],'job':str(job.relative_to(ROOT)),
                    'diagnostic':reference[1],'stage_result_sha256':sha256(result_path)}
    return None


def active_jobs(state, eligible=None):
    return [job for digest,job in state['jobs'].items()
            if (eligible is None or digest in eligible) and job['status'] not in INACTIVE_JOB_STATES]


def dispatch_order(job):
    return (job.get('last_dispatch',0),job.get('physical_pages') or 10**9,job['title'])


def restore_deferred_jobs(state, limit, eligible):
    available=limit-len(active_jobs(state,eligible))
    deferred=sorted((job for digest,job in state['jobs'].items()
                     if digest in eligible and job['status']=='deferred'),key=dispatch_order)
    for job in deferred[:max(0,available)]:
        job['status']=job.pop('status_before_focus')


def tick(config,*,backend=None,jobs_root=None,day=None,prepare_only=False,focus_sha256=None,focus_calls=None):
    validate_config(config);folder=local_path(config['output'],must_exist=False);folder.mkdir(parents=True,exist_ok=True)
    if focus_sha256 is not None and not re.fullmatch('[0-9a-f]{64}',focus_sha256):
        raise ValueError('Focus must identify an indexed PDF by SHA-256')
    if focus_calls is not None and (focus_sha256 is None or type(focus_calls) is not int or not 1<=focus_calls<=8):
        raise ValueError('Focus call cap requires a selected PDF and must be in 1..8')
    if (folder/'PAUSE').exists():return {'status':'paused','new_call_reservations':0}
    identity={'version':VERSION,'config':config,'implementation':implementation(),
        'service_sha256':sha256(Path(__file__)),'simulation':bool(getattr(backend,'simulation',False))}
    with (folder/'.service.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        checkpoint=folder/'service.json';state=load(checkpoint) if checkpoint.exists() else {'identity':identity,'jobs':{},'days':{}}
        if state['identity']!=identity:raise ValueError('Daily policy/runtime changed; no silent replay')
        index,parsed=index_downloads(folder,config['keywords'],jobs_root=jobs_root)
        day=day or datetime.now(timezone.utc).date().isoformat();daily=state['days'].setdefault(day,{'reserved_calls':0,'completed_reservations':0})
        added=0;attempted=0
        limit=config['max_active_jobs']
        eligible=set(index['documents'])
        if focus_sha256 is None:
            restore_deferred_jobs(state,limit,eligible)
            candidates=[row for digest,row in index['documents'].items() if digest not in state['jobs']]
        else:
            row=index['documents'].get(focus_sha256) or find_focused_download(focus_sha256,jobs_root)
            if row is None:
                raise ValueError('Focused PDF is absent from the successful commodity download ledgers')
            eligible.add(focus_sha256)
            focused=state['jobs'].get(focus_sha256)
            candidates=[row] if focused is None else []
            if focused is None or focused['status']=='deferred':
                pdf=ROOT/row['pdf']
                if not pdf.is_file() or sha256(pdf)!=focus_sha256:
                    raise ValueError('Focused original PDF is missing or changed')
                active=active_jobs(state,eligible)
                if len(active)>=limit:
                    deferred=max(active,key=dispatch_order)
                    deferred['status_before_focus']=deferred['status']
                    deferred['status']='deferred'
                if focused is not None:
                    focused['status']=focused.pop('status_before_focus')
        save(checkpoint,state)
        candidates=rank_new_documents(folder,candidates)
        for row in candidates:
            digest=row['sha256']
            if attempted>=config['max_documents_per_cycle'] or len(active_jobs(state,eligible))>=limit:break
            if digest in state['jobs']:continue
            attempted+=1
            pdf=ROOT/row['pdf'];job=folder/'jobs'/digest
            entry={**row,'job':str(job.relative_to(ROOT)),'status':'planning'};state['jobs'][digest]=entry;save(checkpoint,state)
            if not pdf.is_file() or sha256(pdf)!=digest:
                entry['status']='source_pending';save(checkpoint,state);continue
            try:
                create([pdf],job,policy={'total_call_limit':config['document_call_limit'],'apply_to_db':config['apply']},backend=backend)
                entry['status']='ready';added+=1
            except (ValueError,OSError,RuntimeError) as exc:
                entry.update(status='preparation_pending',error_type=type(exc).__name__,error=str(exc))
            save(checkpoint,state)
        new=0
        # New short reports get an early turn; persistent dispatch counters
        # then rotate existing jobs so long reports continue across days.
        entries=sorted((job for digest,job in state['jobs'].items() if digest in eligible),key=dispatch_order) if focus_sha256 is None else [state['jobs'][focus_sha256]]
        for entry in entries:
            if prepare_only:break
            if entry['status'] in INACTIVE_JOB_STATES:continue
            if entry['status']=='planning':
                pdf=ROOT/entry['pdf']
                if not pdf.is_file() or sha256(pdf)!=entry['sha256']:
                    entry['status']='source_pending';save(checkpoint,state);continue
                create([pdf],ROOT/entry['job'],policy={'total_call_limit':config['document_call_limit'],'apply_to_db':config['apply']},backend=backend)
                entry['status']='ready';save(checkpoint,state)
            job=ROOT/entry['job']
            dispatch_calls=0
            while True:
                remaining=config['daily_call_limit']-daily['reserved_calls']
                if remaining<0:raise ValueError('Daily reservation counter exceeds policy')
                allowance=int(remaining>0 and not daily.get('transport_failure'))
                previously_reserved=set()
                if allowance:
                    previously_reserved={t['id'] for t in _load(job)['tasks'].values() if t.get('reservation')}
                    # An unknown interruption keeps this one reservation charged.
                    daily['reserved_calls']+=1
                    save(checkpoint,state)
                result=run(job,max_new_calls=allowance,backend=backend)
                used=result['new_call_reservations']
                daily['reserved_calls']-=allowance-used
                daily['completed_reservations']+=used
                new+=used
                dispatch_calls+=used
                if used:
                    failure=transport_failure(job,_load(job),previously_reserved)
                    if failure:
                        daily['transport_failure']=failure
                    save(checkpoint,state)
                if (not used or not result['ready_tasks'] or daily.get('transport_failure')
                    or dispatch_calls>=(focus_calls or config['calls_per_job']) or daily['reserved_calls']==config['daily_call_limit']):
                    break
            if dispatch_calls:
                state['dispatch_counter']=state.get('dispatch_counter',0)+1;entry['last_dispatch']=state['dispatch_counter']
            entry['status']='document_budget_exhausted' if result['ready_tasks'] and result['total_call_reservations']>=config['document_call_limit'] else result['status']
            entry['last_result']=result;save(checkpoint,state)
            if backend is None:
                from .luna_digest_index_views import publish
                entry['query_view']=publish(ROOT/entry['job']);save(checkpoint,state)
        restore_deferred_jobs(state,limit,eligible)
        save(checkpoint,state)
        status='daily_budget_exhausted' if daily['reserved_calls']>=config['daily_call_limit'] else 'checkpoint_saved'
        if daily.get('transport_failure'):
            status='model_transport_paused'
        result={'status':'prepared_without_model_calls' if prepare_only else status,'new_call_reservations':new,'day':day,'daily_reserved_calls':daily['reserved_calls'],
            'documents':len(state['jobs']),'new_documents':added,'new_document_attempts':attempted,'new_ledger_rows_parsed':parsed,'ai_routing_calls':0,
            'states':dict(Counter(j['status'] if digest in eligible else 'outside_scope'
                                  for digest,j in state['jobs'].items())),
            'transport_failure':daily.get('transport_failure'),'focus_sha256':focus_sha256}
        write_json(folder/'status.json',result);return result


def main():
    import argparse
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('config');p.add_argument('--prepare-only',action='store_true')
    p.add_argument('--focus-sha256',help='Give one successfully downloaded commodity PDF the current daily budget')
    p.add_argument('--focus-calls',type=int,help='Bound this invocation within the remaining daily budget');a=p.parse_args()
    print(json.dumps(tick(read_json(local_path(a.config)),prepare_only=a.prepare_only,
                          focus_sha256=a.focus_sha256,focus_calls=a.focus_calls),ensure_ascii=False))


if __name__=='__main__':main()
