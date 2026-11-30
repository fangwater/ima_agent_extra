"""PostgreSQL leased queue. Enqueue never invokes a model."""
from contextlib import contextmanager
import hashlib
import json
from .paths import ROOT,local_path,read_json,relative
from .storage import AnalysisStore

def prepared_fingerprint(prepared):
    return hashlib.sha256(json.dumps({'sha256':prepared['sha256'],'is_test':prepared.get('is_test',False),'parent_source':prepared.get('parent_source'),'parse_config':prepared.get('parse_config'),'parse_key':prepared.get('parse_key'),'parser_version':prepared.get('parser_version'),'pages':[{k:p.get(k) for k in ('page_number','image_sha256','text','blocks','ocr','regions','tables','assets')} for p in prepared['pages']]},sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def config_hash(prepared=None):
    from .prompts import PROMPT_VERSION
    from .prepare import __file__ as prepare_file
    sources=['pipeline.py','models.py','chunks.py','prompts.py','validation.py','prepare.py','queue.py','worker.py','coverage.py','catalog_queue.py','identity_schema.py','review_binding.py']
    h=hashlib.sha256((json.dumps(read_json(ROOT/'config/agent.json'),sort_keys=True)+PROMPT_VERSION).encode())
    for name in sources:h.update((ROOT/'agent'/name).read_bytes())
    if prepared is not None:h.update(prepared_fingerprint(prepared).encode())
    return h.hexdigest()

class JobQueue:
    def __init__(self, store=None):self.store=store or AnalysisStore()
    def migrate(self):return self.store.migrate()
    def enqueue(self, prepared_path, *, dry_run=False):
        path=local_path(prepared_path);p=read_json(path);cfg=config_hash(p)
        output=f'data/agent/jobs/{p["sha256"]}/{cfg}/analysis.json'
        values={'sha256':p['sha256'],'config_hash':cfg,'prepared_path':relative(path),'output_path':output}
        if dry_run:return {**values,'dry_run':True,'model_calls':0}
        with self.store.session() as c:
            row=c.execute('''INSERT INTO ima_reports.analysis_jobs(sha256,config_hash,prepared_path,output_path)
                VALUES(%(sha256)s,%(config_hash)s,%(prepared_path)s,%(output_path)s)
                ON CONFLICT(sha256,config_hash,stage) DO UPDATE SET prepared_path=EXCLUDED.prepared_path
                RETURNING id,status,attempts''',values).fetchone()
        return {**values,**row,'model_calls':0}
    def recover(self):
        with self.store.session() as c:
            return c.execute("""UPDATE ima_reports.analysis_jobs SET status=CASE WHEN failure_count+1>=max_attempts THEN 'failed' ELSE 'queued' END,failure_count=failure_count+1,
                owner=NULL,lease_until=NULL,available_at=now()+interval '30 seconds',updated_at=now(),last_error='Expired worker lease recovered'
                WHERE status='running' AND lease_until<now() RETURNING id,status""").fetchall()
    def claim(self, owner, lease_seconds=900, concurrency=1, job_id=None):
        with self.store.session() as c:
            c.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.analysis.queue.claim'))")
            if c.execute("SELECT count(*) AS n FROM ima_reports.analysis_jobs WHERE status='running' AND lease_until>now()").fetchone()['n']>=concurrency:return None
            return c.execute("""WITH ready AS (SELECT id FROM ima_reports.analysis_jobs WHERE status='queued' AND available_at<=now()
                AND failure_count<max_attempts AND (%s::bigint IS NULL OR id=%s) ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)
                UPDATE ima_reports.analysis_jobs j SET status='running',owner=%s,lease_until=now()+make_interval(secs=>%s),
                attempts=attempts+1,updated_at=now() FROM ready WHERE j.id=ready.id RETURNING j.*""",(job_id,job_id,owner,lease_seconds)).fetchone()
    def guard(self, job, owner, prepared_path=None, expected_prepared=None):
        with self.store.session() as c:
            row=c.execute("SELECT id FROM ima_reports.analysis_jobs WHERE id=%s AND owner=%s AND status='running' AND lease_until>now()",(job['id'],owner)).fetchone()
            if not row:raise RuntimeError('Worker lease lost')
        if job['stage']=='pdf_document':
            from .catalog_queue import lazy_identity
            from .paths import sha256
            if sha256(local_path(job['prepared_path']))!=job['sha256']:raise RuntimeError('Queued source PDF changed')
            identity=lazy_identity(job['sha256'])
        else:identity=read_json(local_path(job['prepared_path']))
        if config_hash(identity)!=job['config_hash']:
            raise RuntimeError('Enqueued configuration or prepared input changed; enqueue a new version')
        if expected_prepared and prepared_fingerprint(read_json(local_path(prepared_path)))!=expected_prepared:
            raise RuntimeError('Prepared assets or OCR changed during execution')
    @contextmanager
    def publication(self, job, owner):
        with self.store.session() as c:
            row=c.execute("SELECT id FROM ima_reports.analysis_jobs WHERE id=%s AND owner=%s AND status='running' AND lease_until>now() FOR UPDATE",(job['id'],owner)).fetchone()
            if not row:raise RuntimeError('Worker lease lost before publication')
            yield c
    def heartbeat(self, job_id, owner, lease_seconds=900):
        with self.store.session() as c:
            return bool(c.execute("UPDATE ima_reports.analysis_jobs SET lease_until=now()+make_interval(secs=>%s),updated_at=now() WHERE id=%s AND owner=%s AND status='running' AND lease_until>now() RETURNING id",(lease_seconds,job_id,owner)).fetchone())
    def finish(self, job_id, owner, status, result=None, error=None, budget_paused=False):
        if status not in {'completed','review_required','failed','queued'}:raise ValueError('Invalid finish status')
        with self.store.session() as c:
            row=c.execute("""UPDATE ima_reports.analysis_jobs SET status=CASE WHEN %s='queued' AND failure_count+%s>=max_attempts THEN 'failed' ELSE %s END,failure_count=failure_count+%s,
                result=%s::jsonb,last_error=%s,owner=NULL,lease_until=NULL,updated_at=now(),
                available_at=now()+make_interval(secs=>least(3600,30*power(2,least(failure_count,6))::integer))
                WHERE id=%s AND owner=%s AND status='running' AND lease_until>now() RETURNING id,status""",(status,int(status=='queued' and not budget_paused),status,int(status in ('queued','failed') and not budget_paused),json.dumps(result) if result else None,error,job_id,owner)).fetchone()
            if not row:raise RuntimeError('Worker lease lost; refusing stale completion')
            return row
    def retry(self, job_id):
        with self.store.session() as c:
            return c.execute("UPDATE ima_reports.analysis_jobs SET status='queued',attempts=0,failure_count=0,available_at=now(),last_error=NULL WHERE id=%s AND status IN ('failed','review_required') RETURNING id,status",(job_id,)).fetchone()
    def status(self):
        with self.store.session() as c:
            counts=c.execute('SELECT status,count(*) AS count FROM ima_reports.analysis_jobs GROUP BY status ORDER BY status').fetchall()
            jobs=c.execute('SELECT id,sha256,stage,status,attempts,failure_count,available_at,lease_until,last_error,updated_at FROM ima_reports.analysis_jobs ORDER BY id DESC LIMIT 25').fetchall()
            runs=c.execute('SELECT * FROM ima_reports.analysis_worker_runs ORDER BY started_at DESC LIMIT 10').fetchall()
        return {'counts':counts,'latest_jobs':jobs,'worker_runs':runs}
