"""Finite budget worker; empty queue exits, no daemon/unbounded consumption."""
import json
import threading
import uuid
from .paths import ROOT,write_json
from .queue import JobQueue

class BudgetExceeded(RuntimeError):pass
class CallBudget:
    def __init__(self,max_calls,max_tokens):
        if max_calls<1 or max_tokens<1:raise ValueError('Positive model budgets required')
        self.max_calls=max_calls;self.max_tokens=max_tokens;self.calls=0;self.tokens=0;self.usage=[];self.guard=None
    def reserve(self,prompt,image_count=0):
        if self.guard:self.guard()
        # Conservative reservation includes output allowance, CJK text, images.
        estimate=len(prompt)+image_count*5000+16000
        if self.calls>=self.max_calls or self.tokens+estimate>self.max_tokens:raise BudgetExceeded('Configured model call/token reservation exhausted')
        self.calls+=1;self.tokens+=estimate;self.usage.append({'reserved_tokens':estimate})
    def record(self,usage):
        self.usage[-1]['actual_usage']=usage
        if isinstance(usage,dict):
            actual=sum(usage.get(k,0) or 0 for k in ('input_tokens','output_tokens'))
            self.tokens+=max(0,actual-self.usage[-1]['reserved_tokens'])

_ACTIVE_BUDGET=None

def before_call(prompt,image_count=0):
    if _ACTIVE_BUDGET:_ACTIVE_BUDGET.reserve(prompt,image_count)
def after_call(usage):
    if _ACTIVE_BUDGET:_ACTIVE_BUDGET.record(usage)

def run_worker(*,max_jobs=1,max_calls=12,max_tokens=500000,concurrency=1,lease_seconds=900,job_id=None):
    global _ACTIVE_BUDGET
    from .pipeline import run_document
    from .models import ModelOutputError
    if not 1<=max_jobs<=100 or not 1<=concurrency<=4 or lease_seconds<60:raise ValueError('Invalid bounded worker limits')
    q=JobQueue();q.migrate();q.recover();owner=str(uuid.uuid4());budget=CallBudget(max_calls,max_tokens);results=[]
    with q.store.session() as c:c.execute('INSERT INTO ima_reports.analysis_worker_runs(id,max_jobs,max_calls,max_tokens) VALUES(%s,%s,%s,%s)',(owner,max_jobs,max_calls,max_tokens))
    _ACTIVE_BUDGET=budget
    try:
        for _ in range(max_jobs):
            job=q.claim(owner,lease_seconds,concurrency,job_id=job_id)
            if not job:break
            stop=threading.Event();lost=threading.Event()
            def beat():
                while not stop.wait(min(30,lease_seconds/3)):
                    try:
                        if not q.heartbeat(job['id'],owner,lease_seconds):lost.set();return
                    except Exception:lost.set();return
            thread=threading.Thread(target=beat,daemon=True);thread.start()
            try:
                budget.guard=lambda:q.guard(job,owner)
                q.guard(job,owner)
                prepared_path=job['prepared_path']
                if job['stage']=='pdf_document':
                    from .prepare import prepare_document
                    from .paths import read_json,relative
                    refs=[{'source_media_id':r['source_media_ids'][0],'title':r['title']} for r in read_json(ROOT/'商品期货研报/manifest.json')['reports'] if r.get('sha256')==job['sha256']]
                    _,prepared_path,_=prepare_document(job['prepared_path'],reports=refs,expected_sha256=job['sha256'])
                    prepared_path=relative(prepared_path)
                from .paths import read_json
                from .queue import prepared_fingerprint
                pin=prepared_fingerprint(read_json(ROOT/prepared_path))
                guard=lambda:q.guard(job,owner,prepared_path,pin)
                budget.guard=guard
                result=run_document(prepared_path,job['output_path'],lease_guard=guard,publication=lambda:q.publication(job,owner))
                if lost.is_set():raise RuntimeError('Worker heartbeat lost')
                state='review_required' if result['status']!='complete' else 'completed'
                results.append(q.finish(job['id'],owner,state,result))
            except BudgetExceeded:
                results.append(q.finish(job['id'],owner,'queued',error='Model budget exhausted; cached stages retained',budget_paused=True));break
            except ModelOutputError as exc:
                # Semantic rejection is actionable review, transport errors back off.
                semantic=any(x in str(exc) for x in ('unsupported','support rejected','cover each claim'))
                results.append(q.finish(job['id'],owner,'review_required' if semantic else 'queued',error=str(exc)))
            except Exception as exc:
                # Never persist provider bodies, headers or arbitrary exception strings.
                results.append(q.finish(job['id'],owner,'failed',error='Pipeline failure: '+type(exc).__name__))
            finally:
                budget.guard=None;stop.set();thread.join(timeout=2)
    finally:
        _ACTIVE_BUDGET=None
        receipt={'worker_id':owner,'jobs':results,'calls':budget.calls,'reserved_or_actual_tokens':budget.tokens,'usage':budget.usage}
        write_json(ROOT/'data/agent/workers'/f'{owner}.json',receipt)
        with q.store.session() as c:c.execute('UPDATE ima_reports.analysis_worker_runs SET finished_at=now(),calls=%s,tokens=%s,result=%s::jsonb WHERE id=%s',(budget.calls,budget.tokens,json.dumps(receipt),owner))
    return receipt
