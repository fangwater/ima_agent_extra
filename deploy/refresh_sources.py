#!/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/.venv-agent/bin/python
"""Explicitly refresh a bounded list of project-local source configurations."""
import argparse,json,os,subprocess,sys
from pathlib import Path
ROOT=Path('/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra')
p=argparse.ArgumentParser();p.add_argument('list_file');p.add_argument('--run',action='store_true');p.add_argument('--apply',action='store_true');args=p.parse_args()
if args.apply and not args.run: p.error('--apply requires --run')
def local(value):
 path=(ROOT/value).resolve() if not Path(value).is_absolute() else Path(value).resolve()
 if not path.is_relative_to(ROOT) or not path.is_file(): raise ValueError('Config file must exist under the project root')
 return path
try:
 paths=json.loads(local(args.list_file).read_text())
 if not isinstance(paths,list) or len(paths)>10 or any(not isinstance(x,str) for x in paths): raise ValueError('List must contain at most 10 project-local config paths')
 configs=[local(x) for x in paths]
 if not args.run:
  print(json.dumps({'mode':'check','source_count':len(configs)},ensure_ascii=False));sys.exit(0)
 env=os.environ.copy();env.update(TMPDIR=str(ROOT/'tmp'),PIP_CACHE_DIR=str(ROOT/'.cache/pip'))
 results=[]
 for config in configs:
  cmd=[str(ROOT/'.venv-agent/bin/python'),'-m','agent.sources',str(config)] + (['--apply'] if args.apply else [])
  try:
   process=subprocess.run(cmd,cwd=ROOT,env=env,capture_output=True,text=True,timeout=90)
   receipt=json.loads(process.stdout)
   results.append({'status':receipt.get('status','error'),'applied':bool(args.apply)})
  except (OSError,subprocess.TimeoutExpired,ValueError): results.append({'status':'error','applied':bool(args.apply)})
 print(json.dumps({'mode':'apply' if args.apply else 'refresh_without_apply','results':results},ensure_ascii=False))
 if any(x['status']!='success' for x in results):sys.exit(1)
except (OSError,ValueError,json.JSONDecodeError) as exc:
 print(json.dumps({'status':'error','error_type':type(exc).__name__}));sys.exit(1)
