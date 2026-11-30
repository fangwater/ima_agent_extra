"""One bounded explanatory recovery for empty fresh-batch pages.

Consumes saved original extractions. Never retries a failed extraction, repeats
a nonempty extraction, or exceeds the total batch call limit.
"""
import argparse
import fcntl
from pathlib import Path

from .luna_digest_initial import ROOT, _read, _write, _sha, _rooted
from .luna_digest_native_wire import verified_run
from .luna_digest_fresh_review import process, DEPENDENCIES

VERSION='luna-digest-batch-empty-recovery-v1'


def run(batch_dir, output_dir, *, max_total_model_calls=12, processor=None):
    if type(max_total_model_calls) is not int or not 0<=max_total_model_calls<=12:
        raise ValueError('Total batch call budget must be 0..12')
    batch=_rooted(batch_dir);out=_rooted(output_dir,exists=False)
    if out==batch or out.is_relative_to(batch):raise ValueError('Recovery must not mutate batch receipts')
    state=_read(batch/'batch.json')
    if (batch/'batch.sha256').read_text().strip()!=_sha(batch/'batch.json'):raise ValueError('Batch checksum mismatch')
    if state.get('status')!='finished_with_pending_admission' or state['identity']['route']!='fresh' or state['simulation']:
        raise ValueError('Completed real fresh batch required')
    selected=[]
    for task in state['tasks']:
        folder=batch/task['key']
        actual={str(p.relative_to(batch)) for p in folder.rglob('*') if p.is_file()}
        if actual!=set(task.get('artifacts',{})):raise ValueError('Task artifacts changed')
        for rel,h in task.get('artifacts',{}).items():
            p=batch/rel
            if not p.resolve().is_relative_to(folder) or _sha(p)!=h:raise ValueError('Task artifact checksum mismatch')
        if _sha(ROOT/task['pdf'])!=task['sha256']:raise ValueError('Source PDF changed')
        if not (folder/'initial/run.json').exists():continue
        verified_run(folder/'initial',lock_name='.initial.lock')
        for page in task['pages']:
            source=folder/'initial/pages'/f'{page:04d}'
            response=source/'extract/response.json'
            if not response.exists() or (source/'extract/failure.json').exists():continue
            raw=_read(response)['response']
            if raw['claims']:continue
            selected.append({'task':task['key'],'page':page,'source_run':str((folder/'initial').relative_to(ROOT)),
                'source_response_sha256':_sha(response),
                'output':str((out/task['key']).relative_to(ROOT)) if len(task['pages'])==1 else str((out/task['key']/f'{page:04d}').relative_to(ROOT))})
    out.mkdir(parents=True,exist_ok=True)
    identity={'version':VERSION,'batch':str(batch.relative_to(ROOT)),'batch_sha256':_sha(batch/'batch.json'),
        'selected':selected,'max_total_model_calls':max_total_model_calls,'simulation':processor is not None,
        'dependencies':{p:_sha(ROOT/p) for p in [*DEPENDENCIES,'agent/luna_digest_batch_recovery.py']}}
    with (out/'.recovery.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (out/'run.json').exists():
            old=verified_run(out,lock_name='.recovery.lock')
            if old['identity']!=identity:raise ValueError('Recovery source/policy/dependencies changed')
            return {**old['result'],'new_model_calls':0,'reused':True}
        if (out/'reservation.json').exists():raise RuntimeError('Interrupted recovery coordinator; no automatic retry')
        base_calls=len(list(batch.rglob('reservation.json')))
        _write(out/'reservation.json',{'identity':identity,'base_batch_model_calls':base_calls})
        rows=[];new_calls=0
        for task in selected:
            target=ROOT/task['output']
            existing_calls=len(list(out.rglob('*/reservation.json')))
            if (target/'run.json').exists():
                saved=verified_run(target,lock_name='.fresh-review.lock')
                source=Path(task['source_run'])/'pages'/f"{task['page']:04d}"
                if saved['result']['source']!=str(source) or not saved['identity'].get('recover_empty'):
                    raise ValueError('Existing overlay is not this empty-page recovery')
            elif target.exists() and any(p.is_file() for p in target.rglob('*')):
                rows.append({**task,'status':'interrupted_no_retry'});continue
            elif base_calls+existing_calls+2>max_total_model_calls:
                rows.append({**task,'status':'budget_blocked'});continue
            result=(processor or process)(ROOT/task['source_run'],task['page'],target,recover_empty=True)
            new_calls+=result['new_model_calls']
            rows.append({**task,'status':result['status'],'result':result})
        total=base_calls+len(list(out.rglob('*/reservation.json')))
        if total>max_total_model_calls:raise ValueError('Total batch call budget exceeded')
        if any(_sha(ROOT/p)!=h for p,h in identity['dependencies'].items()):raise ValueError('Recovery implementation changed during execution')
        result={'pages':rows,'base_batch_calls':base_calls,'total_model_calls':total,
            'new_model_calls':new_calls,'automatic_retries':0,'database_writes':0,'admission_allowed':False}
        artifacts={str(p.relative_to(out)):_sha(p) for p in out.rglob('*') if p.is_file() and p.name!='.recovery.lock'}
        _write(out/'run.json',{'identity':identity,'result':result,'artifacts':artifacts})
        (out/'run.sha256').write_text(_sha(out/'run.json')+'\n')
        return {**result,'reused':False}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('batch');p.add_argument('output')
    p.add_argument('--max-total-model-calls',type=int,default=12);a=p.parse_args()
    print(run(a.batch,a.output,max_total_model_calls=a.max_total_model_calls))


if __name__=='__main__':main()
