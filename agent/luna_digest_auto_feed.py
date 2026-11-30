"""Incremental local IMA-download feed; no IMA requests or AI routing."""
import argparse
import fcntl
from pathlib import Path

from .paths import ROOT,local_path,read_json,write_json,sha256
from .luna_digest_initial import _hash
from .luna_digest_autopilot import create,run,policy_with,implementation,_load

VERSION='luna-digest-auto-feed-v1'


def discover(keywords, *, jobs_root=None):
    """Consume successful download receipts; title filters are not text review."""
    base=jobs_root or ROOT/'data/ima_sync/jobs';rows={}
    for ledger in sorted(base.glob('*/download_ledger.jsonl'),key=lambda p:p.stat().st_mtime,reverse=True):
        for line in ledger.read_text().splitlines():
            if not line.strip():continue
            import json
            row=json.loads(line)
            if not row.get('success') or not any(k in row.get('title','') for k in keywords):continue
            path=local_path(row['path']);archive=ROOT/'商品期货研报'
            if not path.is_relative_to(archive.resolve()):raise ValueError('Downloaded PDF outside original archive')
            digest=row.get('sha256')
            if not isinstance(digest,str) or len(digest)!=64:raise ValueError('Missing download SHA')
            if digest not in rows:
                rows[digest]={'pdf':str(path.relative_to(ROOT)),'sha256':digest,'title':row['title'],
                    'downloaded_at':row.get('downloaded_at'),'ledger':str(ledger.relative_to(ROOT)),
                    'classification_basis':'filename keywords; not full-text classification'}
    return sorted(rows.values(),key=lambda r:(r['title'],r['downloaded_at'] or ''),reverse=True)


def cycle(output_dir, *, keywords, max_documents=1,total_call_limit=16,max_new_calls=4,
          apply=False,backend=None,jobs_root=None):
    if not keywords or any(not isinstance(k,str) or not k.strip() for k in keywords):raise ValueError('Explicit product keywords required')
    if type(max_documents) is not int or not 1<=max_documents<=20:raise ValueError('Invalid document cap')
    if type(total_call_limit) is not int or not 0<=total_call_limit<=256:raise ValueError('Invalid global call limit')
    if type(max_new_calls) is not int or not 0<=max_new_calls<=256:raise ValueError('Invalid invocation budget')
    folder=local_path(output_dir,must_exist=False);folder.mkdir(parents=True,exist_ok=True)
    identity={'version':VERSION,'keywords':keywords,'max_documents':max_documents,'total_call_limit':total_call_limit,
        'apply':bool(apply),'implementation':{**implementation(),'agent/luna_digest_auto_feed.py':sha256(Path(__file__))},
        'simulation':bool(getattr(backend,'simulation',False))}
    with (folder/'.feed.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (folder/'feed.json').exists():
            if (folder/'feed.sha256').read_text().strip()!=sha256(folder/'feed.json'):raise ValueError('Feed checkpoint changed')
            state=read_json(folder/'feed.json')
            if state['identity']!=identity:raise ValueError('Feed policy/dependencies changed; preserve old feed')
        else:state={'identity':identity,'documents':{},'rejected':[]}
        def save():
            write_json(folder/'feed.json',state);(folder/'feed.sha256').write_text(sha256(folder/'feed.json')+'\n')
        save()
        for row in discover(keywords,jobs_root=jobs_root):
            if len(state['documents'])>=max_documents:break
            if row['sha256'] in state['documents']:continue
            if sha256(ROOT/row['pdf'])!=row['sha256']:raise ValueError('Downloaded original checksum changed')
            job=folder/'jobs'/row['sha256']
            # Save selection before preparation, so a crash cannot select a
            # second copy of the same original or silently substitute a title.
            state['documents'][row['sha256']]={**row,'job':str(job.relative_to(ROOT)),'state':'planning'};save()
        for row in state['documents'].values():
            if row['state']=='planning':
                try:
                    create([ROOT/row['pdf']],ROOT/row['job'],policy={'total_call_limit':total_call_limit,'apply_to_db':bool(apply)},backend=backend)
                    row['state']='queued'
                except (OSError,ValueError,RuntimeError) as exc:
                    row.update(state='preparation_pending',error_type=type(exc).__name__,error=str(exc))
                save()
        used=0;new=0
        for row in state['documents'].values():
            if (ROOT/row['job']/'state.json').exists():used+=_load(ROOT/row['job'])['reserved_calls']
        for row in state['documents'].values():
            if row['state']=='preparation_pending':continue
            allowance=min(max_new_calls-new,total_call_limit-used)
            result=run(ROOT/row['job'],max_new_calls=max(0,allowance),backend=backend)
            new+=result['new_call_reservations'];used+=result['new_call_reservations'];row['state']=result['status'];save()
        state['status']='budget_exhausted' if used>=total_call_limit else 'ready_or_settled'
        state['call_reservations']=used;state['last_new_reservations']=new;save()
        return {'status':state['status'],'documents':len(state['documents']),'new_call_reservations':new,
            'total_call_reservations':used,'classification_basis':'Title keywords only','ai_routing_calls':0}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('output');p.add_argument('--keyword',action='append',required=True)
    p.add_argument('--max-documents',type=int,default=1);p.add_argument('--total-call-limit',type=int,default=16)
    p.add_argument('--max-new-calls',type=int,default=4);p.add_argument('--apply',action='store_true');a=p.parse_args()
    print(cycle(a.output,keywords=a.keyword,max_documents=a.max_documents,total_call_limit=a.total_call_limit,
        max_new_calls=a.max_new_calls,apply=a.apply))


if __name__=='__main__':main()
