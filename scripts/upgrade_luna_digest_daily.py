"""Upgrade a stopped daily controller and all queues without resetting budgets."""
from copy import deepcopy
import argparse
import fcntl
import json

from agent.paths import ROOT,local_path,read_json,write_json,sha256
from agent.luna_digest_initial import _hash
from agent.luna_digest_autopilot import implementation,_load,_save,_enqueue,_artifacts,now
from agent.luna_digest_auto_migrate import carry
from agent.luna_digest_auto_service import VERSION,load,save,validate_config,transport_failure


def recover_timed_out_extractions(source, target):
    """Schedule one successor per failed extraction on the carried checkpoint."""
    if source.resolve()==target.resolve():
        raise ValueError('Timeout recovery requires a separate carried checkpoint')
    original=_load(source)
    state=_load(target)
    failures={t['id']:t for t in original['tasks'].values()
              if t['phase']=='extract' and t['state']=='failed_no_retry' and not t.get('resolved_by')}
    reopened={}
    for ident,task in failures.items():
        if any(t.get('recovered_from_task')==ident for t in state['tasks'].values()):
            continue
        detail=transport_failure(source,{'tasks':{ident:task}},set())
        if not detail or detail['category']!='timeout':
            continue
        document=state['documents'][task['document']]
        window=document['windows'][task['window']]
        if window.get('projection') or document.get('publication') or task['revision']!=0:
            continue
        # The failed original receipt becomes verifiable as soon as its successor succeeds.
        state['tasks'][ident]['artifacts']=_artifacts(source/'tasks'/ident)
        if state['tasks'][ident]['artifacts']!=_artifacts(target/'tasks'/ident):
            raise ValueError('Copied failed extraction artifacts changed')
        successor=_enqueue(state,task['document'],task['window'],'extract',1)
        state['tasks'][successor].update(recovered_from_task=ident,transport_recovery=detail)
        window.pop('terminal_error',None)
        window['settled']=False
        reopened.setdefault(task['document'],set()).add(str(window['page']))
    for digest,pages in reopened.items():
        document=state['documents'][digest]
        for page in pages:
            revisions=document.setdefault('visual_revision',{})
            revisions[page]=revisions.get(page,0)+1
            document['visual'].pop(page,None)
            for task in state['tasks'].values():
                if task['document']==digest and task['window']=='page:'+page and task['phase'] in {'visual','visual_review'} and task['state']=='ready':
                    task['state']='superseded'
    successors=[t['id'] for t in state['tasks'].values() if t.get('transport_recovery')]
    if reopened:
        state['events'].append({'event':'verified_transport_recovery_scheduled','at':now(),
                               'extractions':successors,'new_model_calls':0})
        _save(target,state)
    return len(successors)


def verified_transport_probe(path):
    from agent.luna_digest_auto_patch import returned_stage

    stage=local_path(path,must_exist=False)
    result,request=returned_stage(stage)
    if (request['simulation'] or result['stage']!='auto_extract' or not result['model_calls']
        or not (result.get('meta') or {}).get('transport_diagnostic',{}).get('turn_completed')):
        raise ValueError('An actual completed Luna extraction transport probe is required')
    return str(stage.relative_to(ROOT))


def upgrade(config,*,reason,allow_resource_policy_change=False,allow_intake_policy_change=False,transport_probe=None):
    validate_config(config)
    if not reason.strip():raise ValueError('Concrete verified release reason required')
    folder=local_path(config['output'],must_exist=False)
    with (folder/'.service.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        path=folder/'service.json';old=load(path)
        probe=verified_transport_probe(transport_probe) if transport_probe else None
        previous_config=old['identity']['config']
        changed={key for key in config if previous_config[key]!=config[key]}
        allowed=set()
        if allow_resource_policy_change:
            allowed.update({'document_call_limit','calls_per_job','max_documents_per_cycle','max_active_jobs'})
        if allow_intake_policy_change:
            allowed.update({'keywords','daily_call_limit'})
        if changed-allowed:
            raise ValueError('Runtime migration cannot silently change scope or budgets')
        if config['document_call_limit']<previous_config['document_call_limit']:
            raise ValueError('Resource migration cannot shrink a retained document budget')
        today=now()[:10]
        if config['daily_call_limit']<old['days'].get(today,{}).get('reserved_calls',0):
            raise ValueError('Daily call limit below today\'s existing reservations')
        current={'version':VERSION,'config':config,'implementation':implementation(),
            'service_sha256':sha256(ROOT/'agent/luna_digest_auto_service.py'),'simulation':old['identity']['simulation']}
        if old['identity']==current:return {'upgraded':False,'new_model_calls':0}
        previous=sha256(path);archive=folder/'upgrades'/previous[:16];archive.mkdir(parents=True,exist_ok=True)
        write_json(archive/'service-before.json',read_json(path))
        if 'keywords' in changed and (folder/'download-index.json').is_file():
            write_json(archive/'download-index-before.json',read_json(folder/'download-index.json'))
        state=deepcopy(old);jobs=[];release=_hash(current)[:12]
        for digest,entry in state['jobs'].items():
            source=ROOT/entry['job']
            if not (source/'state.json').exists():continue
            target=folder/'jobs'/(digest+'-r'+release)
            old_job=_load(source)
            extra=max(0,config['document_call_limit']-old_job['identity']['policy']['total_call_limit'])
            migrated=carry(source,target,additional_calls=extra,reason=reason)
            if probe:
                migrated['timed_out_extractions_scheduled']=recover_timed_out_extractions(source,target)
            entry['job']=str(target.relative_to(ROOT))
            if entry['status']=='deferred':
                entry['status_before_focus']=_load(target)['status']
            else:
                entry['status']=_load(target)['status']
            docs=_load(target)['documents'].values();entry['physical_pages']=sum(d['prepared']['page_count'] for d in docs)
            jobs.append(migrated)
        state['identity']=current
        if state['days']!=old['days']:raise ValueError('Daily reservations changed during version migration')
        save(path,state)
        receipt={'upgraded':True,'source_service_sha256':previous,'days_preserved':True,
            'job_count':len(jobs),'jobs':jobs,'new_model_calls':0,'reason':reason,'transport_probe':probe,
            'policy_changes':{key:{'before':previous_config[key],'after':config[key]} for key in sorted(changed)}}
        write_json(archive/'upgrade.json',receipt);return receipt


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('config');p.add_argument('--reason',required=True)
    p.add_argument('--allow-resource-policy-change',action='store_true')
    p.add_argument('--allow-intake-policy-change',action='store_true',help='Explicitly change title filters or the daily budget')
    p.add_argument('--transport-probe',help='Verified, real extraction stage for an explicit timeout recovery release');a=p.parse_args()
    print(json.dumps(upgrade(read_json(local_path(a.config)),reason=a.reason,allow_resource_policy_change=a.allow_resource_policy_change,
                             allow_intake_policy_change=a.allow_intake_policy_change,transport_probe=a.transport_probe),ensure_ascii=False))
