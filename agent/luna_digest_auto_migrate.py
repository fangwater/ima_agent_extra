"""Verified successor checkpoints; historical jobs and decisions stay immutable."""
from copy import deepcopy
import fcntl
from pathlib import Path
import shutil

from .paths import ROOT, local_path, read_json, write_json, sha256
from .luna_digest_autopilot import create, _load, _save, _enqueue, _verify_completed, implementation, now
from .luna_digest_initial import _hash
from .report_digest_review import candidate_hash

VERSION = 'luna-digest-successor-migration-v1'
CHANGED = {'agent/luna_digest_autopilot.py', 'agent/luna_digest_auto_contract.py',
           'agent/luna_digest_auto_backend.py', 'agent/luna_digest_auto_index.py',
           'agent/luna_digest_image_facts.py','agent/luna_digest_image_store.py','db/image_fact_schema.sql','agent/luna_digest_auto_patch.py'}


def fork(source_job, output_dir, *, additional_calls, backend=None):
    if type(additional_calls) is not int or not 0 <= additional_calls <= 128: raise ValueError('Explicit bounded additional-call policy required')
    source=local_path(source_job,must_exist=False);out=local_path(output_dir,must_exist=False)
    if source==out or source in out.parents: raise ValueError('Successor must be separate from the retained job')
    with (source/'.queue.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);old=_load(source)
        if any(t['state']=='running' for t in old['tasks'].values()): raise ValueError('Cannot migrate an in-flight request')
        _verify_completed(source,old)
        current=implementation();previous=old['identity']['implementation']
        changed={k for k in set(current)|set(previous) if current.get(k)!=previous.get(k)}
        if not changed <= CHANGED: raise ValueError('Unsupported semantic/parser dependency change; explicit compatibility work required')
        # Changed source versions must still exist verbatim in retained runtime
        # snapshots. Merely changing a checkpoint checksum is insufficient.
        archive_roots=list((ROOT/'data/agent_improvements').glob('*/runtime*'))
        for rel in changed & previous.keys():
            if not any((p/rel).is_file() and sha256(p/rel)==previous[rel] for p in archive_roots):
                raise ValueError('Missing retained implementation for migration: '+rel)
        source_hash=sha256(source/'state.json')
        identity={'version':VERSION,'source_job':str(source.relative_to(ROOT)),
                  'source_state_sha256':source_hash,'additional_calls':additional_calls,'implementation':current}
        receipt_path=out/'migration.json'
        if receipt_path.exists():
            receipt=read_json(receipt_path)
            if receipt['identity']!=identity: raise ValueError('Successor migration identity changed')
            _load(out)
            return {**receipt,'reused':True,'new_model_calls':0}
        if out.exists() and any(out.iterdir()): raise ValueError('Migration target is occupied; do not overwrite a partial successor')
        ledger=read_json(source/'call-ledger.json')
        recorded=sum(c['model_calls'] for c in ledger['calls'])
        if recorded>old['reserved_calls']: raise ValueError('Historical calls exceed checkpoint reservations')
        policy={**old['identity']['policy'],'total_call_limit':old['reserved_calls']+additional_calls,
                'ocr_enabled':True,'max_index_questions':6}
        if policy['total_call_limit']>256: raise ValueError('Combined lifetime call budget exceeds cap')
        create([ROOT/s['path'] for s in old['identity']['sources']],out,policy=policy,backend=backend)
        with (out/'.queue.lock').open('a+') as target_lock:
            fcntl.flock(target_lock,fcntl.LOCK_EX|fcntl.LOCK_NB);state=_load(out)
            state['tasks']={};state['order']=[]
            state['reserved_calls']=old['reserved_calls']
            state['inherited_call_ledger']=[{**deepcopy(c),'origin_job':str(source.relative_to(ROOT))} for c in ledger['calls']]
            carried=[]
            for digest,doc in state['documents'].items():
                prior=old['documents'][digest]
                if sha256(ROOT/prior['path'])!=digest: raise ValueError('Migration original PDF changed')
                if sha256(ROOT/prior['prepared']['path'])!=prior['prepared']['sha256']: raise ValueError('Migration prepared source changed')
                doc['run_id']=prior['run_id']
                for wid,w in doc['windows'].items():
                    match=prior['windows'].get(wid)
                    if not match or match['round']!=0 or match['units']!=w['units']: raise ValueError('Primary physical source denominator changed')
                    if not match.get('wire'):
                        _enqueue(state,digest,wid,'extract');continue
                    w.update(namespace=match.get('namespace',digest+':'+wid),
                        migration_wire=match['wire'],migration_wire_sha256=sha256(ROOT/match['wire']))
                    if match.get('migration_patch_stage'):
                        for key in ['migration_patch_stage','migration_patch_scope','migration_patch_wire']:w[key]=match[key]
                    if match.get('review'):
                        review=read_json(ROOT/match['review']);candidate=read_json(ROOT/review['projection_path'])['candidate']
                        if candidate_hash(candidate)!=review['candidate_sha256'] or review['record']['candidate_content_sha256']!=review['candidate_sha256']:
                            raise ValueError('Retained prior review hash mismatch')
                        w['review']=match['review']
                    last_task=old['tasks'].get(match.get('snapshot_task'))
                    if last_task and last_task['phase']=='repair':
                        stage=source/'tasks'/last_task['id']/'stage'
                        if (stage/'result.json').exists():
                            from .luna_digest_auto_patch import returned_stage
                            result,request=returned_stage(stage)
                            patch_scope=source/'tasks'/last_task['id']/'patch-scope.json'
                            original_scope=read_json(patch_scope)
                            wires=[rel for rel in request['inputs'] if Path(rel).name=='wire.json' and
                                   _hash(read_json(ROOT/rel))==original_scope['payload_sha256']]
                            if len(wires)!=1:raise ValueError('Cannot uniquely bind original patch base wire')
                            w.update(migration_patch_stage=str(stage.relative_to(ROOT)),
                                migration_patch_scope=str(patch_scope.relative_to(ROOT)),migration_patch_wire=wires[0])
                    _enqueue(state,digest,wid,'resume')
                    carried.append({'pdf':digest,'window':wid,'wire':w['migration_wire'],
                        'wire_sha256':w['migration_wire_sha256'],'prior_review':w.get('review')})
            state['migration']={'source_job':str(source.relative_to(ROOT)),'source_state_sha256':source_hash,
                'historical_windows_retained_at_source':sum(len(d['windows']) for d in old['documents'].values()),
                'active_primary_windows':len(carried),'notice':'Legacy omission windows remain immutable history. New descendants are routed only from valid current coverage, never inferred from old control-ID descriptions.'}
            state['events'].append({'event':'verified_successor_fork','at':now(),'source_checkpoint_sha256':source_hash,'new_model_calls':0})
            state['status']='ready';_save(out,state)
            receipt={'identity':identity,'carried_windows':carried,'inherited_recorded_model_calls':recorded,
                'inherited_reservations':old['reserved_calls'],'combined_call_limit':policy['total_call_limit'],
                'new_model_calls':0,'old_checkpoint_unchanged':sha256(source/'state.json')==source_hash,
                'new_semantic_reviews_claimed':False,'reused':False}
            write_json(receipt_path,receipt);return receipt


def carry(source_job,output_dir,*,additional_calls=0,reason):
    """Carry every completed/ready/failed task, including omission descendants.

    Use this for control/binding-only compatibility changes. It does not
    re-extract documents or reset semantic repair counts. Failed returned
    review mappings may get one code-only binding task; transport failures
    and incomplete semantic patches are never automatically retried.
    """
    from .luna_digest_autopilot import VERSION as runtime_version,_artifacts
    from .report_digest import validate_digest
    from .luna_digest_auto_patch import returned_stage
    if type(additional_calls) is not int or not 0<=additional_calls<=256 or not isinstance(reason,str) or not reason.strip():
        raise ValueError('Explicit bounded carry policy and concrete reason required')
    source=local_path(source_job,must_exist=False);out=local_path(output_dir,must_exist=False)
    if source==out or source in out.parents:raise ValueError('Carry target must be separate')
    with (source/'.queue.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);old=_load(source)
        if any(t['state']=='running' for t in old['tasks'].values()):raise ValueError('Do not carry in-flight tasks')
        _verify_completed(source,old);current=implementation();previous=old['identity']['implementation']
        changed={k for k in set(previous)|set(current) if previous.get(k)!=current.get(k)}
        if not changed<=CHANGED:raise ValueError('Carry rejects unrelated semantic/parser dependency changes')
        archives=list((ROOT/'data/agent_improvements').glob('*/runtime*'))
        for rel in changed & previous.keys():
            if not any((p/rel).is_file() and sha256(p/rel)==previous[rel] for p in archives):raise ValueError('Missing original carry runtime snapshot: '+rel)
        for doc in old['documents'].values():
            if sha256(ROOT/doc['path'])!=doc['sha256'] or sha256(ROOT/doc['prepared']['path'])!=doc['prepared']['sha256']:
                raise ValueError('Carry original PDF/preparation changed')
            document={'sha256':doc['sha256'],'pdf_path':str(ROOT/doc['path']),'page_count':doc['prepared']['page_count']}
            for w in doc['windows'].values():
                if w.get('projection'):
                    candidate=read_json(ROOT/w['projection'])['candidate'];checked=validate_digest(candidate,document)
                    if any(candidate[g]!=checked[g] for g in ['claims','sources','mentions','evidence']):raise ValueError('Carry would rewrite research data')
        identity={'version':VERSION,'mode':'carry_full_checkpoint','source':str(source.relative_to(ROOT)),
            'source_state_sha256':sha256(source/'state.json'),'implementation':current,
            'additional_calls':additional_calls,'reason':reason}
        if (out/'carry-migration.json').exists():
            receipt=read_json(out/'carry-migration.json')
            if receipt['identity']!=identity:raise ValueError('Carry identity changed')
            _load(out);return {**receipt,'reused':True}
        if out.exists():raise ValueError('Carry target already exists')
        if old['identity']['policy']['total_call_limit']+additional_calls>256:raise ValueError('Carry call cap exceeds maximum')
        # Everything copied is immutable historical data; all research paths
        # remain bound to their original files. Only this new queue changes.
        shutil.copytree(source,out,ignore=shutil.ignore_patterns('.queue.lock','PAUSE'))
        state=deepcopy(old);state['identity']['implementation']=current;state['identity']['version']=runtime_version
        state['identity']['policy']['total_call_limit']+=additional_calls;rebound=[]
        if changed:
            for digest,doc in state['documents'].items():
                if doc.get('publication'):_enqueue(state,digest,'document','publish','compatibility-audit-'+_hash(current))
        for task in list(state['tasks'].values()):
            if task['state']!='failed_no_retry' or task.get('resolved_by') or task['phase'] not in {'review','coverage','repair'}:continue
            if task.get('error') not in {'Unlinked omission','Prior omission silently disappeared','Invalid global patch controls'}:continue
            stage=source/'tasks'/task['id']/'stage'
            result,request=returned_stage(stage)
            if task['phase']=='repair':
                from .luna_digest_auto_patch import normalize
                from .luna_digest_patch_followup import canonicalize_patch
                from .luna_digest_patch_partition import partition
                doc=state['documents'][task['document']];w=doc['windows'][task['window']]
                wire=read_json(ROOT/w['wire']);scope=read_json(source/'tasks'/task['id']/'scope.json')
                patch_scope=read_json(source/'tasks'/task['id']/'patch-scope.json')
                document={'sha256':doc['sha256'],'pdf_path':str(ROOT/doc['path']),'page_count':doc['prepared']['page_count']}
                fixed=normalize(canonicalize_patch(result['response'])['response'],wire)
                try:partition(wire,document,scope,patch_scope,fixed['response'])
                except (ValueError,KeyError,TypeError):continue
            new_id=_enqueue(state,task['document'],task['window'],task['phase'],100000+task['revision'])
            new=state['tasks'][new_id];new.update(reuse_model_stage=str(stage.relative_to(ROOT)),recovered_from_task=task['id'],
                original_execution_identity='luna-stage:'+_hash({'job':str(source.relative_to(ROOT)),'task':task['id'],'request_sha256':result['request_sha256']}))
            task['artifacts']=_artifacts(out/'tasks'/task['id'])
            w=state['documents'][task['document']]['windows'][task['window']];w['settled']=False
            rebound.append({'original_task':task['id'],'code_binding_task':new_id})
        state['events'].append({'event':'verified_full_checkpoint_carry','at':now(),'identity':identity,
            'new_model_calls':0,'binding_recoveries':rebound,'semantic_patch_counts_preserved':True})
        state['status']='ready';_save(out,state);_verify_completed(out,state)
        receipt={'identity':identity,'reused':False,'new_model_calls':0,'binding_recoveries':rebound,
            'all_windows_carried':sum(len(d['windows']) for d in state['documents'].values()),
            'reserved_calls_preserved':state['reserved_calls'],'combined_call_limit':state['identity']['policy']['total_call_limit'],
            'source_checkpoint_unchanged':sha256(source/'state.json')==identity['source_state_sha256']}
        write_json(out/'carry-migration.json',receipt);return receipt
