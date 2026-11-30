#!/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/.venv-agent/bin/python
"""Read-only, bounded and redacted operational status; no schema migration."""
import json
import os
import subprocess
import sys
from pathlib import Path
ROOT=Path('/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra')
COMPAT=Path('/home/fanghaizhou/ima_agent_extra')
os.environ.update(PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(ROOT/'tmp'), PIP_CACHE_DIR=str(ROOT/'.cache/pip'), PGSERVICEFILE=str(ROOT/'postgresql/pg_service.conf'), PGSERVICE='ima_reports')
sys.dont_write_bytecode=True
result={}
result['storage']={'root_exists':ROOT.is_dir(),'compatibility_symlink':COMPAT.is_symlink() and COMPAT.resolve()==ROOT,'physical_root':str(ROOT)}
for name, executable, statement in [
 ('agent',ROOT/'.venv-agent/bin/python','import pymupdf,PIL,psycopg;print(pymupdf.VersionBind)'),
 ('ocr',ROOT/'.venv-ocr/bin/python','import cv2,onnxruntime;from rapidocr_onnxruntime import RapidOCR; RapidOCR(intra_op_num_threads=1,inter_op_num_threads=1);print("ready")')]:
 try:
  p=subprocess.run([str(executable),'-c',statement],capture_output=True,text=True,timeout=30,env=os.environ)
  result[name]={'status':'ok' if p.returncode==0 else 'failed','version_or_result':p.stdout.strip()[:100] if p.returncode==0 else None}
 except (OSError,subprocess.TimeoutExpired) as e:
  result[name]={'status':'failed','error_type':type(e).__name__}
try:
 import psycopg
 with psycopg.connect(service='ima_reports',connect_timeout=3) as c:
  with c.transaction():
   c.execute('SET TRANSACTION READ ONLY')
   db,port,addr=c.execute("SELECT current_database(),current_setting('port'),inet_server_addr()").fetchone()
   if (db,port,addr)!=('ima_reports','5435',None): raise ValueError('wrong database target')
   result['database']={'status':'ok','database':db,'port':int(port),'local_socket':True}
   jobs=c.execute("SELECT to_regclass('ima_reports.analysis_jobs') IS NOT NULL").fetchone()[0]
   result['queue']={'status':'ok','counts':dict(c.execute('SELECT status,count(*) FROM ima_reports.analysis_jobs GROUP BY status').fetchall())} if jobs else {'status':'missing_schema'}
   sources=c.execute("SELECT to_regclass('ima_reports.analysis_source_refreshes') IS NOT NULL").fetchone()[0]
   result['sources']={'status':'ok','latest_refresh_at':c.execute('SELECT max(known_at) FROM ima_reports.analysis_source_refreshes').fetchone()[0]} if sources else {'status':'missing_schema','latest_refresh_at':None}
except Exception as exc:
 result['database']={'status':'failed','error_type':type(exc).__name__}
 result.setdefault('queue',{'status':'unavailable'}); result.setdefault('sources',{'status':'unavailable'})
try:
 worker=subprocess.run([str(ROOT/'.venv-ocr/bin/python'),str(ROOT/'agent/ocr_worker.py')], input=json.dumps({'path':str(ROOT/'tmp/nonexistent-health-probe.png')})+'\n', text=True, capture_output=True, timeout=30, env=os.environ)
 reply=json.loads(worker.stdout.splitlines()[-1])
 result['ocr_worker']={'status':'ok' if worker.returncode==0 and bool(reply.get('error')) else 'failed'}
except (OSError,subprocess.TimeoutExpired,ValueError,IndexError) as exc:
 result['ocr_worker']={'status':'failed','error_type':type(exc).__name__}
index_path='exports/engineering/index.html' if (ROOT/'exports/engineering/index.html').is_file() else 'exports/pilot/index.html'
result['local_results_index']={'exists':(ROOT/index_path).is_file(),'path':index_path}
print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
if not (result['storage']['compatibility_symlink'] and result['storage']['root_exists'] and all(result[x]['status']=='ok' for x in ('agent','ocr','ocr_worker','database','queue','sources'))): sys.exit(1)
