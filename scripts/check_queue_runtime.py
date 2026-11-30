#!/usr/bin/env python3
"""Finite live-PG contention and terminated-worker recovery probe, no model calls.

Uses a distinct fixture job only and removes it after saving the receipt. No source
files/reports are inserted. All subprocess and receipt artifacts remain on NVMe.
"""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from agent.queue import JobQueue
from agent.paths import write_json

def main():
    q=JobQueue();q.migrate();token=uuid.uuid4().hex;job_id=None
    with q.store.session() as c:
        source=c.execute('SELECT sha256 FROM ima_reports.files ORDER BY sha256 LIMIT 1').fetchone()['sha256']
        job_id=c.execute("INSERT INTO ima_reports.analysis_jobs(sha256,config_hash,stage,prepared_path,output_path) VALUES(%s,%s,'runtime_probe','fixture','fixture') RETURNING id",(source,token)).fetchone()['id']
    try:
        barrier=__import__('threading').Barrier(2)
        def compete(owner):
            barrier.wait()
            return JobQueue().claim(owner,2,4,job_id=job_id)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(compete,['probe-worker-a','probe-worker-b']))
        winners=[x for x in results if x]
        assert len(winners)==1,'Duplicate lease granted'
        winner=winners[0]
        # Model-independent worker process exits abruptly after acquiring the
        # same fixture's second lease; exercise real wall-clock expiration.
        time.sleep(2.2);recovered=q.recover()
        with q.store.session() as c:c.execute('UPDATE ima_reports.analysis_jobs SET available_at=now() WHERE id=%s',(job_id,))
        program="from agent.queue import JobQueue; import os; x=JobQueue().claim('terminated-probe-worker',2,4,job_id="+str(job_id)+"); assert x; os._exit(17)"
        child=subprocess.run([sys.executable,'-c',program],cwd=ROOT,env={**os.environ,'TMPDIR':str(ROOT/'tmp')},capture_output=True)
        assert child.returncode==17,'Probe did not terminate as expected'
        time.sleep(2.2);recovered2=q.recover()
        try:q.finish(job_id,'terminated-probe-worker','completed');raise AssertionError('Stale owner published')
        except RuntimeError:pass
        with q.store.session() as c:c.execute('UPDATE ima_reports.analysis_jobs SET available_at=now(),max_attempts=4 WHERE id=%s',(job_id,))
        resumed=q.claim('probe-resumed-worker',60,4,job_id=job_id)
        assert resumed and resumed['attempts']==3
        done=q.finish(job_id,'probe-resumed-worker','completed',{'is_test':True,'model_calls':0})
        receipt={'successful':True,'fixture_job_id':job_id,'two_competing_workers':2,'leases_granted':len(winners),'terminated_process_exit':child.returncode,'expired_recoveries':len([r for r in recovered+recovered2 if r['id']==job_id]),'stale_completion_rejected':True,'resumed_attempts':resumed['attempts'],'final':done,'model_calls':0,'fixture_removed':True}
        write_json(ROOT/'data/agent/queue_runtime_verification.json',receipt);print(json.dumps(receipt))
    finally:
        if job_id:
            with q.store.session() as c:c.execute('DELETE FROM ima_reports.analysis_jobs WHERE id=%s AND config_hash=%s',(job_id,token))
if __name__=='__main__':main()
