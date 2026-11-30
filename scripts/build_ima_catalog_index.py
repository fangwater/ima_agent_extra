#!/usr/bin/env python3
"""Index existing complete catalog bytes; optionally wait for one active local job, never scan remotely."""
import argparse,json,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from agent.ima_catalog_index import build_index,index_job,JOB_ID
p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group(required=True);g.add_argument('--legacy',action='store_true');g.add_argument('--job-id');g.add_argument('--watch-job');a=p.parse_args()
if a.legacy:
 source=ROOT/'data/subscription_web_catalog.json';result=build_index(json.loads(source.read_text()),source_path=str(source.relative_to(ROOT)))
else:
 ident=a.job_id or a.watch_job
 if not JOB_ID.fullmatch(ident):raise SystemExit('Invalid job identity')
 while True:
  try:result=index_job(ident);break
  except (FileNotFoundError,json.JSONDecodeError):
   if not a.watch_job:raise
   state_path=ROOT/'data/ima_session/state.json';state=json.loads(state_path.read_text()) if state_path.exists() else {};job=state.get('job') or {}
   if job.get('id')==ident and job.get('state') not in ('running',):raise SystemExit('Job ended without a complete catalog; index unchanged')
   time.sleep(2)
print(json.dumps(result,ensure_ascii=False))
