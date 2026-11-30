"""Durable code-owned PDF/window queue, bounded calls and crash checkpoints."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import fcntl
from pathlib import Path
import uuid

from .paths import ROOT, local_path, read_json, write_json, sha256
from .luna_digest_initial import _hash
from .report_digest_coverage import source_units

VERSION='luna-digest-autopilot-v1.10'
PHASES={'resume','extract','repair','review','coverage','visual','visual_review','index','link','publish'}
DEFAULT_POLICY={'total_call_limit':32,'window_lines':20,'window_chars':3000,
    'max_document_pages':40,'max_repairs_per_window':1,'max_omission_rounds':1,'apply_to_db':False,
    'ocr_enabled':True,'max_index_questions':6}


def now():return datetime.now(timezone.utc).isoformat()


def policy_with(value):
    if set(value)-set(DEFAULT_POLICY):raise ValueError('Unknown autopilot policy')
    p={**DEFAULT_POLICY,**value}
    for k,lo,hi in [('total_call_limit',0,256),('window_lines',4,40),('window_chars',500,6000),
                    ('max_document_pages',1,40),('max_repairs_per_window',0,1),('max_omission_rounds',0,2),('max_index_questions',0,12)]:
        if type(p[k]) is not int or not lo<=p[k]<=hi:raise ValueError('Invalid policy '+k)
    if not isinstance(p['apply_to_db'],bool):raise ValueError('Invalid apply policy')
    if not isinstance(p['ocr_enabled'],bool):raise ValueError('Invalid OCR policy')
    return p


def windows(native, policy):
    """Every nonblank original line has exactly one primary owner; no skips."""
    result=[]
    for page in native:
        units=source_units([page]);group=[];size=0
        for unit in units:
            if group and (len(group)>=policy['window_lines'] or size+len(unit['quote'])>policy['window_chars']):
                result.append({'page':page['page_number'],'units':group});group=[];size=0
            group.append(unit);size+=len(unit['quote'])
        if group:result.append({'page':page['page_number'],'units':group})
        if not units:result.append({'page':page['page_number'],'units':[]})
    for w in result:
        w['id']=_hash({'page':w['page'],'units':w['units']})[:24]
        w['round']=0;w['parent']=None
    return result


def implementation():
    from .luna_digest_backlog import DEPENDENCIES
    extra=['luna_digest_autopilot','luna_digest_auto_backend','luna_digest_auto_contract',
           'report_digest_coverage','report_digest_review','report_digest_review_repair','report_digest_bootstrap','prepare',
           'luna_digest_auto_index','luna_digest_image_facts','luna_digest_image_store','luna_digest_auto_patch']
    names=sorted(set(DEPENDENCIES+['agent/'+n+'.py' for n in extra]+['db/image_fact_schema.sql']))
    return {n:sha256(ROOT/n) for n in names}


def _save(folder,state):
    write_json(folder/'state.json',state)
    (folder/'state.sha256').write_text(sha256(folder/'state.json')+'\n')


def _load(folder):
    if (folder/'state.sha256').read_text().strip()!=sha256(folder/'state.json'):raise ValueError('Queue checkpoint checksum mismatch')
    return read_json(folder/'state.json')


def _artifacts(target):
    return {str(p.relative_to(target)):sha256(p) for p in target.rglob('*') if p.is_file() and p.name!='.stage.lock'}


def _verify_completed(folder,state):
    for task in state['tasks'].values():
        if task['state']=='succeeded' or task.get('resolved_by'):
            if _artifacts(folder/'tasks'/task['id'])!=task.get('artifacts'):
                raise ValueError('Completed task artifact changed')


def _enqueue(state,document,window,phase,revision=0):
    if phase not in PHASES:raise ValueError('Unsupported fixed phase')
    key=_hash({'document':document,'window':window,'phase':phase,'revision':revision})[:28]
    if key not in state['tasks']:
        state['tasks'][key]={'id':key,'document':document,'window':window,'phase':phase,'revision':revision,
            'state':'ready','created_at':now(),'reservation':None}
        state['order'].append(key)
    return key


def create(pdf_paths, output_dir, *, policy=None, backend=None):
    from .luna_digest_auto_backend import Backend
    backend=backend or Backend();p=policy_with(policy or {})
    folder=local_path(output_dir,must_exist=False);folder.mkdir(parents=True,exist_ok=True)
    sources=[]
    for value in pdf_paths:
        path=local_path(value)
        if path.suffix.lower()!='.pdf':raise ValueError('Original PDFs required')
        sources.append({'path':str(path.relative_to(ROOT)),'sha256':sha256(path)})
    if not sources or len(sources)>20:raise ValueError('Plan requires 1..20 explicit original PDFs')
    unique={s['sha256']:s for s in sources}
    identity={'version':VERSION,'sources':sources,'policy':p,'implementation':implementation(),
        'simulation':bool(getattr(backend,'simulation',False))}
    with (folder/'.queue.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (folder/'state.json').exists():
            state=_load(folder)
            if state['identity']!=identity:raise ValueError('Queue source/policy/implementation changed; preserve old job')
            if state['status']!='planning':return state
        else:
            if any(x.name!='.queue.lock' for x in folder.iterdir()):raise ValueError('Uncommitted queue folder')
            state={'identity':identity,'created_at':now(),'documents':{},'tasks':{},'order':[],
                'reserved_calls':0,'events':[],'status':'planning','simulation':identity['simulation']}
            _save(folder,state)
        for digest,s in unique.items():
            if digest in state['documents']:continue
            prepared=backend.prepare(ROOT/s['path'],folder/'documents'/digest,p)
            native=[{'page_number':page['page_number'],'text':page['text']} for page in prepared['pages']]
            ws=windows(native,p)
            d={'sha256':digest,'path':s['path'],'prepared':prepared,'native':native,
                'windows':{w['id']:w for w in ws},'window_order':[w['id'] for w in ws],
                'run_id':None,'state':'queued','visual':{},'publication':None}
            state['documents'][digest]=d
            for w in ws:_enqueue(state,digest,w['id'],'extract')
            _save(folder,state)
        state['status']='ready';_save(folder,state);return state


def _follow(state,task,outcome):
    doc=state['documents'][task['document']];w=doc['windows'].get(task['window'])
    if task.get('reuse_review_task'):
        state['tasks'][task['reuse_review_task']]['resolved_by']=task['id']
    if task.get('recovered_from_task'):
        state['tasks'][task['recovered_from_task']]['resolved_by']=task['id']
        w.pop('terminal_error',None)
    if task['phase'] in {'extract','resume'}:
        if outcome.get('native_empty'):
            w['settled']=True
        elif outcome.get('pending') and state['identity']['policy']['max_repairs_per_window']:
            _enqueue(state,task['document'],w['id'],'repair',0)
        else:_enqueue(state,task['document'],w['id'],'review',0)
    elif task['phase']=='repair':_enqueue(state,task['document'],w['id'],'review',task['revision']+1)
    elif task['phase'] in {'review','coverage'}:
        if outcome.get('blocking_claim_keys') and not w.get('repair_used') and state['identity']['policy']['max_repairs_per_window']:
            _enqueue(state,task['document'],w['id'],'repair',task['revision'])
            return
        if (outcome.get('coverage_diagnostics') or outcome.get('resolution_diagnostics')) and not w.get('coverage_used'):
            _enqueue(state,task['document'],w['id'],'coverage',task['revision'])
            return
        w['settled']=True
        # The host selects only exact source units explicitly found omitted.
        targets={u for row in outcome.get('coverage',[]) if row['disposition']=='omitted' for u in [row['unit_id']]}
        if targets and w['round']<state['identity']['policy']['max_omission_rounds']:
            units=[u for u in w['units'] if u['unit_id'] in targets]
            child={**{k:v for k,v in w.items() if k in ['page']},'units':units,'round':w['round']+1,'parent':w['id']}
            child['prior_omissions']=outcome.get('omissions',[])
            child['id']=_hash({'parent':w['id'],'units':units,'round':child['round']})[:24]
            if child['id'] not in doc['windows']:
                doc['windows'][child['id']]=child;doc['window_order'].append(child['id'])
                doc.setdefault('visual_revision',{})[str(w['page'])]=doc.get('visual_revision',{}).get(str(w['page']),0)+1
                doc['visual'].pop(str(w['page']),None)
                _enqueue(state,task['document'],child['id'],'extract')
    if task['phase'] in {'review','coverage','extract','repair'}:
        for page in {w['page'] for w in doc['windows'].values()}:
            own=[w for w in doc['windows'].values() if w['page']==page]
            if own and all(w.get('settled') or w.get('terminal_error') for w in own):
                _enqueue(state,task['document'],'page:'+str(page),'visual',doc.get('visual_revision',{}).get(str(page),0))
    if task['phase']=='visual' and outcome.get('image_review_needed'):
        _enqueue(state,task['document'],task['window'],'visual_review',task['revision']);return
    if task['phase'] in {'visual','visual_review'}:doc['visual'][str(outcome['page'])]=task['id']
    revision=_hash({'visual':doc['visual'],'reviews':[w.get('review') for w in doc['windows'].values()]})
    if len(doc['visual'])==doc['prepared']['page_count'] and task['phase'] not in {'index','link','publish'}:
        _enqueue(state,task['document'],'document','index',revision)
    if task['phase']=='index':
        doc['reference_index']=outcome['index']
        _enqueue(state,task['document'],'document','publish',str(task['revision'])+':index')
        if outcome['semantic_questions']:_enqueue(state,task['document'],'document','link',task['revision'])
    if task['phase']=='link':
        doc['reference_index']=outcome['index'];_enqueue(state,task['document'],'document','publish',str(task['revision'])+':linked')
    if task['phase']=='publish':doc['state']=outcome['status'];doc['publication']=task['id']


def verified_review_stage(folder,state,task_id):
    """Read an actual returned stage, with original audit and every input hash."""
    task=state['tasks'][task_id]
    if task['phase']!='review' or task['state'] not in {'failed_no_retry','succeeded'}:raise ValueError('Not an actual original review stage')
    stage=folder/'tasks'/task_id/'stage';result=read_json(stage/'result.json')
    if (stage/'result.sha256').read_text().strip()!=sha256(stage/'result.json'):raise ValueError('Original review receipt changed')
    if result['status']!='returned':raise ValueError('Cannot reuse a failed model response')
    actual={str(p.relative_to(stage)):sha256(p) for p in stage.rglob('*') if p.is_file() and p.name not in {'.stage.lock','result.json','result.sha256'}}
    if actual!=result['artifacts']:raise ValueError('Original returned review artifacts changed')
    request=read_json(stage/'request.json')
    for rel,h in request['inputs'].items():
        if sha256(local_path(rel))!=h:raise ValueError('Original review input changed')
    wrapper=read_json(stage/'response.json')
    if _hash(wrapper['response'])!=wrapper['response_sha256'] or wrapper['response']!=result['response']:
        raise ValueError('Original review response changed')
    if not state['simulation']:
        from .luna_digest_initial_recover import _audit
        _audit(wrapper['meta'])
    return result


def upgrade_review_bindings(output_dir):
    """Explicit v1→v1.1 host-reference migration; preserve all old decisions.

    No failed model request is retried. Only an already returned response whose
    unit-ID references pass the current full binder can produce a code task.
    """
    from .luna_digest_auto_contract import bind_review
    from .report_digest import validate_digest
    folder=local_path(output_dir,must_exist=False)
    with (folder/'.queue.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);state=_load(folder)
        current=implementation();old=state['identity']['implementation']
        changed={k for k in set(old)|set(current) if old.get(k)!=current.get(k)}
        allowed={'agent/luna_digest_auto_contract.py','agent/luna_digest_auto_backend.py','agent/luna_digest_autopilot.py'}
        if not changed:return {'upgraded':False,'new_model_calls':0,'binding_tasks':[]}
        if VERSION!='luna-digest-autopilot-v1.3':
            raise ValueError('The legacy binding migration is pinned to v1.3; use its retained runtime, never silently migrate omission identities')
        if not changed<=allowed or state['identity']['version'] not in {'luna-digest-autopilot-v1','luna-digest-autopilot-v1.1','luna-digest-autopilot-v1.2'}:
            raise ValueError('This migration only accepts the declared v1 control-binding change')
        _verify_completed(folder,state)
        if any(t['state']=='running' for t in state['tasks'].values()):raise ValueError('Do not upgrade in-flight tasks')
        for doc in state['documents'].values():
            if sha256(ROOT/doc['path'])!=doc['sha256']:raise ValueError('Source changed before migration')
            document={'sha256':doc['sha256'],'pdf_path':str(ROOT/doc['path']),'page_count':doc['prepared']['page_count']}
            for w in doc['windows'].values():
                if w.get('projection'):
                    candidate=read_json(ROOT/w['projection'])['candidate'];checked=validate_digest(candidate,document)
                    if any(candidate[g]!=checked[g] for g in ['claims','sources','evidence','mentions']):
                        raise ValueError('Migration would change a research subgraph')
        previous=sha256(folder/'state.json');archive=folder/'upgrades'/previous[:16];archive.mkdir(parents=True,exist_ok=True)
        write_json(archive/'original-state.json',state)
        (archive/'original-state.sha256').write_text(sha256(archive/'original-state.json')+'\n')
        rebound=[];unresolved=[]
        for task in list(state['tasks'].values()):
            if task['phase']!='review' or task.get('resolved_by'):continue
            doc=state['documents'][task['document']];w=doc['windows'][task['window']]
            latest=str((folder/'tasks'/task['id']/'review.json').relative_to(ROOT))==w.get('review')
            if not ((task['state']=='succeeded' and latest) or
                    (task['state']=='failed_no_retry' and task.get('error')=='Omission does not identify original page text')):continue
            try:
                original_task=task.get('reuse_review_task',task['id'])
                result=verified_review_stage(folder,state,original_task)
                context=read_json(folder/'tasks'/original_task/'review-input.json')
                candidate=read_json(ROOT/w['projection'])['candidate']
                checked=bind_review(result['response'],candidate,context['units'],doc['native'],execution_identity=original_task,
                    stamp=result.get('meta',{}).get('processed_at'),prior_omissions=w.get('prior_omissions',[]))
                if not checked['control_bindings'] and not checked['coverage_diagnostics']:raise ValueError('No changed binding/coverage decision')
                new_id=_enqueue(state,task['document'],task['window'],'review',2000+task['revision'])
                state['tasks'][new_id]['reuse_review_task']=original_task
                task['artifacts']=_artifacts(folder/'tasks'/task['id'])
                # A previous coverage call under the invalid shared-enum
                # schema cannot answer the newly unconstrained semantic
                # question. Permit one corrected, bounded coverage context.
                w['coverage_used']=False
                w.pop('terminal_error',None);w['settled']=False
                write_json(archive/(task['id']+'.binding.json'),checked)
                rebound.append({'original_task':original_task,'code_binding_task':new_id,'bindings':len(checked['control_bindings']),
                    'coverage_questions':len(checked['coverage_diagnostics'])})
            except (ValueError,KeyError,TypeError) as exc:unresolved.append({'task':task['id'],'reason':str(exc)})
        state['identity']['implementation']=current;state['identity']['version']=VERSION
        state['events'].append({'event':'explicit_control_binding_upgrade','at':now(),'original_checkpoint_sha256':previous,
            'changed_dependencies':sorted(changed),'binding_tasks':rebound,'unresolved':unresolved,'new_model_calls':0})
        _save(folder,state)
        result={'upgraded':True,'original_checkpoint_sha256':previous,'binding_tasks':rebound,'unresolved':unresolved,'new_model_calls':0}
        write_json(archive/'upgrade.json',result);return result


def run(output_dir, *, max_new_calls=8, max_steps=1000, backend=None):
    from .luna_digest_auto_backend import Backend
    backend=backend or Backend();folder=local_path(output_dir,must_exist=False)
    if type(max_new_calls) is not int or not 0<=max_new_calls<=256:raise ValueError('Invalid invocation call budget')
    if type(max_steps) is not int or not 1<=max_steps<=10000:raise ValueError('Invalid step budget')
    with (folder/'.queue.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);state=_load(folder)
        if state['identity']['implementation']!=implementation():raise ValueError('Queue dependencies changed; no silent replay')
        if state['simulation']!=bool(getattr(backend,'simulation',False)):raise ValueError('Simulation/production mismatch')
        for s in state['identity']['sources']:
            if sha256(ROOT/s['path'])!=s['sha256']:raise ValueError('Original PDF changed')
        _verify_completed(folder,state)
        new_calls=0;steps=0
        for task in list(state['tasks'].values()):
            if task['state']=='running':
                target=folder/'tasks'/task['id']
                if (target/'outcome.json').exists():
                    if (target/'outcome.sha256').read_text().strip()!=sha256(target/'outcome.json'):raise ValueError('Recovered outcome checksum mismatch')
                    outcome=read_json(target/'outcome.json');task['state']='succeeded';task['outcome']=str((target/'outcome.json').relative_to(ROOT));_follow(state,task,outcome)
                    task['artifacts']=_artifacts(target)
                    state['events'].append({'task':task['id'],'event':'recovered_complete_result','at':now()})
                elif (target/'stage/result.json').exists() or task['phase']=='publish':task['state']='replay_ready'
                else:
                    task['state']='interrupted_no_retry'
                    if task['window'] in state['documents'][task['document']]['windows']:
                        state['documents'][task['document']]['windows'][task['window']].update(settled=True,terminal_error='interrupted_no_retry')
        # An unknown interrupted request is never repeated. Even when it was
        # the last task, continue to a blocked document outcome rather than
        # leaving an apparently queued document with no runnable successor.
        for digest,doc in state['documents'].items():
            for page in {w['page'] for w in doc['windows'].values()}:
                if all(w.get('settled') or w.get('terminal_error') for w in doc['windows'].values() if w['page']==page):
                    _enqueue(state,digest,'page:'+str(page),'visual',doc.get('visual_revision',{}).get(str(page),0))
        _save(folder,state)
        priorities={'publish':0,'resume':0,'index':0,'link':1,'repair':1,'review':2,'coverage':2,'extract':3,'visual':4,'visual_review':4}
        while steps<max_steps:
            candidates=[t for t in state['tasks'].values() if t['state'] in {'ready','replay_ready'}]
            def code_only(t):
                return t['phase'] in {'publish','index','resume'} or (t['phase']=='extract' and not state['documents'][t['document']]['windows'][t['window']]['units'])
            available=[t for t in candidates if code_only(t) or t['state']=='replay_ready' or t.get('reuse_review_task') or t.get('reuse_model_stage') or
                (new_calls<max_new_calls and state['reserved_calls']<state['identity']['policy']['total_call_limit'])]
            if not available:break
            task=min(available,key=lambda t:(0 if t['state']=='replay_ready' else 1,priorities[t['phase']],state['order'].index(t['id'])))
            replay=task['state']=='replay_ready';cost=0 if code_only(task) or replay or task.get('reuse_review_task') or task.get('reuse_model_stage') else 1
            if cost and (new_calls+cost>max_new_calls or state['reserved_calls']+cost>state['identity']['policy']['total_call_limit']):
                continue
            if (folder/'PAUSE').exists():break
            task.update(state='running',started_at=now())
            if cost:
                task['reservation']={'call_slots':1,'at':now()};state['reserved_calls']+=1;new_calls+=1
            _save(folder,state);target=folder/'tasks'/task['id'];target.mkdir(parents=True,exist_ok=True)
            doc=state['documents'][task['document']]
            try:
                if doc['run_id'] is None:
                    doc['run_id']=backend.register(doc,state['identity']['policy']);_save(folder,state)
                outcome=backend.execute(folder,state,task,replay_only=replay)
                write_json(target/'outcome.json',outcome);(target/'outcome.sha256').write_text(sha256(target/'outcome.json')+'\n')
                task.update(state='succeeded',outcome=str((target/'outcome.json').relative_to(ROOT)),finished_at=now())
                task['artifacts']=_artifacts(target)
                _follow(state,task,outcome)
            except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
                task.update(state='failed_no_retry',error_type=type(exc).__name__,error=str(exc),finished_at=now())
                doc['state']='admission_pending'
                if task['window'] in doc['windows']:
                    doc['windows'][task['window']].update(settled=True,terminal_error=type(exc).__name__)
                state['events'].append({'task':task['id'],'event':'failed_no_retry','at':now(),'type':type(exc).__name__})
                # Failure is terminal for this stage, not for other windows.
                for page in {w['page'] for w in doc['windows'].values()}:
                    if all(w.get('settled') or w.get('terminal_error') for w in doc['windows'].values() if w['page']==page):
                        _enqueue(state,task['document'],'page:'+str(page),'visual',doc.get('visual_revision',{}).get(str(page),0))
            steps+=1;_save(folder,state)
        ready=sum(t['state'] in {'ready','replay_ready'} for t in state['tasks'].values())
        state['status']='paused_at_checkpoint' if (folder/'PAUSE').exists() else 'budget_exhausted' if ready else 'settled'
        state['last_run']={'at':now(),'reserved_new_calls':new_calls,'steps':steps,'remaining_ready_tasks':ready}
        _save(folder,state);backend.publish_status(folder,state)
        return {'status':state['status'],'new_call_reservations':new_calls,'total_call_reservations':state['reserved_calls'],
            'ready_tasks':ready,'tasks':len(state['tasks']),'documents':len(state['documents'])}


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    c=sub.add_parser('create');c.add_argument('output');c.add_argument('pdf',nargs='+');c.add_argument('--total-call-limit',type=int,default=32)
    c.add_argument('--window-lines',type=int,default=20);c.add_argument('--apply',action='store_true')
    r=sub.add_parser('run');r.add_argument('output');r.add_argument('--max-new-calls',type=int,default=8);r.add_argument('--max-steps',type=int,default=1000)
    s=sub.add_parser('status');s.add_argument('output')
    u=sub.add_parser('upgrade-review-bindings');u.add_argument('output')
    a=p.parse_args()
    if a.action=='create':
        state=create(a.pdf,a.output,policy={'total_call_limit':a.total_call_limit,'window_lines':a.window_lines,'apply_to_db':a.apply})
        print({'documents':len(state['documents']),'initial_windows':len(state['tasks']),'total_call_limit':state['identity']['policy']['total_call_limit']})
    elif a.action=='run':print(run(a.output,max_new_calls=a.max_new_calls,max_steps=a.max_steps))
    elif a.action=='upgrade-review-bindings':print(upgrade_review_bindings(a.output))
    else:
        state=_load(local_path(a.output,must_exist=False));print({'status':state['status'],'calls_reserved':state['reserved_calls'],'tasks':Counter(t['state'] for t in state['tasks'].values())})


if __name__=='__main__':
    from collections import Counter
    main()
