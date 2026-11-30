"""Versioned title/metadata index from complete local IMA catalogs; no network or DB writes."""
from datetime import datetime,timezone
import hashlib,json,math,re
from pathlib import Path
from .paths import write_bytes_atomic

ROOT=Path(__file__).resolve().parents[1]
JOB_ID=re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-\d{3}Z_[0-9a-f]{8}$')
TIME_FIELDS=('update_time','create_time','last_modify_time','last_open_time','is_top','updateTime','createTime','lastModifyTime','lastOpenTime','isTop')
FIELDS=('media_id','title','media_type','parent_folder_id','file_size','md5_sum')+TIME_FIELDS

def _to_ms(ts):
 if isinstance(ts,str) and re.fullmatch(r'[0-9]+',ts):ts=int(ts)
 if type(ts) not in (int,float) or ts<=0 or (isinstance(ts,float) and not math.isfinite(ts)):return 0
 return ts*1000 if ts<100_000_000_000 else ts

def _folder_metadata(row):
 if not isinstance(row,dict):return {}
 return {key:value for key,value in row.items() if key in ('version','is_update','total_size')
         and (type(value) in (int,bool) or isinstance(value,str) and len(value)<=256 and not re.search(r'https?:',value,re.I))}

def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
def sha(raw):return hashlib.sha256(raw).hexdigest()
def atomic(path,value):
 write_bytes_atomic(path,canonical(value)+b'\n',temp_dir=ROOT/'tmp')

def _load_latest(root):
 base=Path(root)/'data/ima_catalog_index';pointer=base/'latest.json'
 try:p=json.loads(pointer.read_text())
 except FileNotFoundError:return None,None
 digest=p.get('sha256') if isinstance(p,dict) else None
 if not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest):raise ValueError('Invalid index fingerprint')
 raw=(base/'versions'/(digest+'.json')).read_bytes()
 if sha(raw)!=digest:raise ValueError('Index snapshot checksum mismatch')
 snapshot=json.loads(raw)
 if not isinstance(snapshot,dict) or not isinstance(snapshot.get('records'),dict):
  raise ValueError('Invalid index snapshot')
 return digest,snapshot

def load_latest(root=ROOT):
 return _load_latest(root)[1]

def build_index(catalog,*,root=ROOT,source_path=None):
 root=Path(root).resolve()
 if not catalog.get('complete') or not catalog.get('recursive'):raise ValueError('Index baseline requires a complete recursive catalog')
 previous_sha,previous=_load_latest(root);seen_at=catalog.get('collected_at') or datetime.now(timezone.utc).isoformat();source_sha=sha(canonical(catalog))
 previous_summary=(previous or {}).get('summary') or {}
 if previous and previous.get('source_sha256')==source_sha and 'early_stop_ready' in previous_summary:return {'created':False,**previous_summary,'snapshot_sha256':previous_sha}
 prior=(previous or {}).get('records',{});records={};events=[];active={};time_fields=set();folder_names={catalog.get('knowledge_base_id'):'智汇研（根目录）'}
 for row in catalog['knowledge_list']:
  ident=row.get('media_id')
  if not isinstance(ident,str) or not ident:raise ValueError('Catalog record requires a media identity')
  metadata={key:row[key] for key in FIELDS if key in row and isinstance(row[key],(str,int,float,bool,type(None)))}
  for key,value in metadata.copy().items():
   if isinstance(value,str) and re.search(r'https?://\S*\?\S*',value,re.I):
    if key=='title':metadata[key]=re.sub(r'https?://\S*\?\S*','[链接已隐藏]',value,flags=re.I)
    else:del metadata[key]
  time_fields.update(k for k in TIME_FIELDS if metadata.get(k) is not None)
  fingerprint=sha(canonical(metadata));old=prior.get(ident);record={'metadata':metadata,'fingerprint':fingerprint,'visibility':'visible','first_seen_at':old.get('first_seen_at',seen_at) if old else seen_at,'last_seen_at':seen_at}
  if isinstance(row.get('introduction'),str) and row['introduction']:
   record['introduction']=re.sub(r'https?://\S*\?\S*','[链接已隐藏]',row['introduction'],flags=re.I)
  if old is None:events.append({'kind':'added','media_id':ident})
  else:
   if old.get('visibility')!='visible':events.append({'kind':'restored','media_id':ident})
   if old['fingerprint']!=fingerprint:
    events.append({'kind':'changed','media_id':ident,'prior_fingerprint':old['fingerprint']})
    if old['metadata'].get('parent_folder_id')!=metadata.get('parent_folder_id'):events.append({'kind':'moved','media_id':ident,'prior_parent_folder_id':old['metadata'].get('parent_folder_id'),'parent_folder_id':metadata.get('parent_folder_id')})
  records[ident]=record;active[ident]=record
  if metadata.get('media_type')==99:folder_names[ident]=metadata.get('title') or '未命名目录'
 for ident,old in prior.items():
  if ident in records:continue
  records[ident]={**old,'visibility':'not_visible','not_visible_since':old.get('not_visible_since',seen_at)}
  if old.get('visibility')=='visible':events.append({'kind':'not_visible','media_id':ident,'reason':'Absent from this visible-source snapshot; may be retention window or removal, not a physical-file deletion'})
 folders={str(ident):{'title':title,'members':[]} for ident,title in folder_names.items() if ident is not None}
 for ident,record in active.items():
  parent=record['metadata'].get('parent_folder_id') or catalog.get('knowledge_base_id');entry=folders.setdefault(str(parent),{'title':folder_names.get(parent,'未命名目录'),'members':[]})
  entry['members'].append([ident,record['fingerprint']])
 supplied_meta=catalog.get('folder_metadata')
 if not isinstance(supplied_meta,dict):supplied_meta={}
 for ident,entry in folders.items():
  entry['fingerprint']=sha(canonical(sorted(entry['members'])));entry['member_count']=len(entry['members']);del entry['members']
  entry['folder_metadata']=_folder_metadata(supplied_meta.get(ident) or {})
 counts={kind:sum(e['kind']==kind for e in events) for kind in ('added','changed','moved','restored','not_visible')}
 merged=catalog.get('collection_mode')=='incremental_merged'
 baseline_at=previous_summary.get('baseline_at',seen_at) if merged else seen_at
 summary={'baseline_at':baseline_at,'visible_records':len(active),'retained_records':len(records),'folders':len(folders),'events':counts,'metadata_reused_records':sum(ident in prior and prior[ident].get('visibility')=='visible' and prior[ident]['fingerprint']==record['fingerprint'] for ident,record in active.items()),'metadata_time_fields_observed':sorted(time_fields),'source_requests_saved':int(catalog.get('pages_saved_estimate') or 0) if merged else 0,'source_coverage':'Live directory pages merged with the prior visible catalog' if merged else 'Complete recursive traversal of source-visible entries; source may change while pagination proceeds','strong_consistency_guaranteed':False,'early_stop_ready':False}
 pdfs=timed_pdfs=0;watermark=0
 for record in active.values():
  row=record['metadata'];updated=_to_ms(row.get('update_time')) or _to_ms(row.get('updateTime'))
  if row.get('media_type')==1:
   pdfs+=1;timed_pdfs+=updated>0
  if row.get('media_type')!=99 and not (row.get('is_top') or row.get('isTop')):watermark=max(watermark,updated)
 if pdfs and timed_pdfs*100>=pdfs*99 and watermark:
  summary.update(early_stop_ready=True,watermark_max_update_time_ms=watermark)
 snapshot={'format_version':1,'created_at':datetime.now(timezone.utc).isoformat(),'source_sha256':source_sha,'source_catalog_path':source_path,'source_collected_at':seen_at,'previous_snapshot_sha256':previous_sha,'summary':summary,'records':records,'folders':folders,'events':events}
 raw=canonical(snapshot)+b'\n';digest=sha(raw);base=root/'data/ima_catalog_index';destination=base/'versions'/(digest+'.json');destination.parent.mkdir(parents=True,exist_ok=True)
 if destination.exists() and destination.read_bytes()!=raw:raise ValueError('Refusing to overwrite immutable index snapshot')
 if not destination.exists():write_bytes_atomic(destination,raw,temp_dir=ROOT/'tmp')
 atomic(base/'latest.json',{'sha256':digest,'baseline_at':baseline_at,'summary':summary})
 return {'created':True,**summary,'snapshot_sha256':digest}

def index_job(job_id,*,root=ROOT):
 root=Path(root).resolve()
 if not JOB_ID.fullmatch(job_id):raise ValueError('Invalid fixed job identity')
 base=root/'data/ima_sync/jobs';directory=base/job_id
 if directory.is_symlink() or directory.resolve().parent!=base.resolve():raise ValueError('Job directory leaves fixed synchronization root')
 source=directory/'catalog.json'
 if source.is_symlink() or source.resolve().parent!=directory.resolve():raise ValueError('Catalog file leaves fixed job directory')
 return build_index(json.loads(source.read_text()),root=root,source_path=str(source.relative_to(root)))
