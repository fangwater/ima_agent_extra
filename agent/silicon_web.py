"""Live read-only silicon archive HTTP API. No model calls or database writes."""
import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import date,datetime,timezone
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import logging
import math
import mimetypes
import os
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs,unquote,urlsplit
import uuid
from .paths import ROOT,read_json
from .silicon_fields import category_sql,category_labels,enrich_record,TYPE_LABELS,VIEW_LABELS,MISSING_LABELS

STATIC=ROOT/'frontend/silicon'
ARCHIVE=ROOT/'data/agent/silicon_archive'
from .commodities import COMMODITIES
CONSISTENCY={'report_consistent':'与报告一致','needs_review':'报告一致性待核'}
SORTS={'report_date_desc':'r.report_date DESC NULLS LAST,r.report_publisher NULLS LAST,r.metric,r.id',
       'report_date_asc':'r.report_date ASC NULLS LAST,r.report_publisher NULLS LAST,r.metric,r.id',
       'metric':'r.metric,r.report_date DESC NULLS LAST,r.id','publisher':'r.report_publisher NULLS LAST,r.report_date DESC NULLS LAST,r.metric,r.id'}
LATEST="WITH ranked AS (SELECT *,row_number() OVER(PARTITION BY source_sha256,external_id ORDER BY version DESC) AS rn FROM ima_reports.analysis_silicon_archive), latest AS (SELECT * FROM ranked WHERE rn=1) "
LOG=logging.getLogger('silicon_web')

@contextmanager
def db():
    import psycopg
    from psycopg.rows import dict_row
    os.environ['PGSERVICEFILE']=str(ROOT/'postgresql/pg_service.conf')
    with psycopg.connect(service='ima_reports',host=str(ROOT/'postgresql/run'),port=5435,dbname='ima_reports',
        connect_timeout=3,application_name='ima_silicon_web',autocommit=True,row_factory=dict_row,
        options='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000') as con:
        identity=con.execute("SELECT current_database() AS db,current_setting('port') AS port,inet_server_addr() AS addr,current_setting('default_transaction_read_only') AS readonly").fetchone()
        if identity!={'db':'ima_reports','port':'5435','addr':None,'readonly':'on'}:raise RuntimeError('Database boundary rejected')
        with con.transaction():
            con.execute('SET LOCAL search_path=ima_reports,pg_catalog')
            yield con

def json_bytes(value):
    return json.dumps(value,ensure_ascii=False,default=str,allow_nan=False).encode()

def params(query):
    allowed={'commodity','type','record_type','category','metric','subject','publisher','q','status','source_consistency','comparability','date_from','date_to','page','page_size','sort','sha','scope'}
    raw=parse_qs(query,keep_blank_values=False,max_num_fields=30)
    if set(raw)-allowed or any(len(v)!=1 for v in raw.values()):raise ValueError('Invalid query parameters')
    values={k:v[0] for k,v in raw.items()}
    if any(len(v)>300 for v in values.values()):raise ValueError('Filter too long')
    for k in ('date_from','date_to'):
        if values.get(k):date.fromisoformat(values[k])
    if values.get('date_from') and values.get('date_to') and values['date_from']>values['date_to']:raise ValueError('Inverted dates')
    for k,allowed_values in [('commodity',COMMODITIES),('type',TYPE_LABELS),('record_type',TYPE_LABELS),('category',category_labels),('status',CONSISTENCY),('source_consistency',CONSISTENCY),('comparability',{'compatible_identity':1,'review_required':1})]:
        if values.get(k) and values[k] not in allowed_values:raise ValueError('Unknown filter value')
    if values.get('scope') not in (None,'all','views','viewpoints'):raise ValueError('Unknown scope')
    for k,default,maximum in [('page',1,100000),('page_size',30,100)]:
        try:values[k]=int(values.get(k,default))
        except (TypeError,ValueError):raise ValueError('Invalid pagination') from None
        if not 1<=values[k]<=maximum:raise ValueError('Invalid pagination')
    values.setdefault('sort','report_date_desc')
    if values['sort'] not in SORTS:raise ValueError('Unknown sort')
    if values.get('sha') and not re.fullmatch('[a-f0-9]{64}',values['sha']):raise ValueError('Invalid source')
    return values

def where(values):
    clauses=[];args=[]
    columns={'commodity':'r.commodity','type':'r.record_type','record_type':'r.record_type','metric':'r.metric',
             'subject':"r.payload->>'subject'",'publisher':'r.report_publisher','status':'r.source_consistency',
             'source_consistency':'r.source_consistency','comparability':'r.comparability_status','sha':'r.source_sha256','category':category_sql}
    if values.get('scope') in ('views','viewpoints'):clauses.append('r.record_type=ANY(%s::text[])');args.append(['author_view','forecast'])
    for key,column in columns.items():
        if values.get(key):clauses.append(column+'=%s');args.append(values[key])
    for key,op in [('date_from','>='),('date_to','<=')]:
        if values.get(key):clauses.append('r.report_date'+op+'%s::date');args.append(values[key])
    if values.get('q'):
        # A literal substring search, including evidence and original variable names.
        q=values['q'].replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
        clauses.append("r.payload::text ILIKE %s ESCAPE E'\\\\'");args.append('%'+q+'%')
    return (' WHERE '+ ' AND '.join(clauses)) if clauses else '',args

def rows(con,values):
    conditions,args=where(values)
    return con.execute(LATEST+'SELECT r.*,'+category_sql+' AS category FROM latest r'+conditions+' ORDER BY '+SORTS[values['sort']],args).fetchall()

def overview(data):
    payloads=[r['payload'] for r in data]
    return {'records':len(data),'sources':len({r['source_sha256'] for r in data}),
        'numeric_records':sum(p.get('value') is not None or any(p.get(k) is not None for k in ('range_low','range_high','value_lower','value_upper')) for p in payloads),
        'by_type':dict(Counter(r['record_type'] for r in data)),'by_commodity':dict(Counter(r['commodity'] for r in data)),
        'by_category':dict(Counter(r['category'] for r in data)),
        'source_consistency':dict(Counter(r['source_consistency'] for r in data)),
        'comparability':dict(Counter(r['comparability_status'] for r in data)),
        'date_conflicts':sum(bool(p.get('date_conflict')) for p in payloads),'strict_comparable_groups':len({r['comparability_key'] for r in data if r['comparability_status']=='compatible_identity'}),'candidate_views':sum(r['record_type'] in ('author_view','forecast') for r in data),
        'evidence_pages':len({(r['source_sha256'],e['physical_page']) for r in data for e in r['payload'].get('evidence',[])})}

_metadata_lock=threading.Lock();_metadata_state=None;_metadata_value=None
def metadata():
    global _metadata_state,_metadata_value
    extra=ROOT/'data/agent/commodity_archive/inventory.json'
    files=[ARCHIVE/'inventory.json',*sorted(ARCHIVE.glob('*coverage.json'))]
    inventory_files=[files[0]]+([extra] if extra.is_file() else [])
    files+=([extra] if extra.is_file() else [])+sorted(extra.parent.glob('*coverage.json'))
    state=tuple((str(p),p.stat().st_mtime_ns,p.stat().st_size) for p in files if p.is_file())
    with _metadata_lock:
        if state==_metadata_state:return _metadata_value
        inventory={r['sha256']:r for path in inventory_files for r in read_json(path)['documents'] if path==extra or r.get('classification')=='gfex'}
        coverage={sha:{'source_sha256':sha,'title':r['titles'][0],'page_count':r['page_count'],'native_read_pages':None,'visual_read_pages':None,'native_extracted_pages':r.get('native_pages'),'fully_archived_pages':[],'source_declared_unread_pages':[],'open_items':[],'status':'partial'} for sha,r in inventory.items()}
        for path in files[1:]:
            if path==extra:continue
            value=read_json(path);value=value if isinstance(value,list) else value.get('documents',value.get('sources',[]))
            for item in value:
                sha=item.get('source_sha256',item.get('sha256'));base=coverage.get(sha)
                if base is None:continue
                for key in ('native_read_pages','visual_read_pages'):
                    v=item.get(key,item.get('native_pages_read') if key=='native_read_pages' else None)
                    if isinstance(v,list):base[key]=sorted(set((base[key] or [])+v))
                if isinstance(item.get('fully_archived_pages'),list):base['fully_archived_pages']=sorted(set(base['fully_archived_pages']+item['fully_archived_pages']))
                for key in ('unread_pages','unreviewed_pages'):
                    if isinstance(item.get(key),list):base['source_declared_unread_pages']=sorted(set(base['source_declared_unread_pages']+item[key]))
                base['open_items']+=item.get('open_items',[])
        for item in coverage.values():
            item['open_items']=list(dict.fromkeys(str(s) for s in item['open_items']))
            item['unreviewed_or_incomplete_pages']=[n for n in range(1,item['page_count']+1) if n not in item['fully_archived_pages']]
        _metadata_state=state;_metadata_value=(inventory,coverage)
        return _metadata_value

def source_info(sha,payload=None):
    inventory,_=metadata();m=inventory.get(sha,{})
    p=payload or {}
    return {'sha256':sha,'title':(m.get('titles') or ['来源报告'])[0],'publisher':p.get('report_publisher',m.get('report_publisher')),
        'report_date':p.get('report_date',m.get('report_date')),'catalog_date':p.get('catalog_date',m.get('report_date_from_catalog')),
        'date_conflict':p.get('date_conflict'),'page_count':m.get('page_count'),'pdf_url':f'/api/reports/{sha}/pdf'}

_link_state=None;_link_statuses={}
def crop_link_status(identifier,index,fallback):
    global _link_state,_link_statuses
    path=ARCHIVE/'page_evidence_receipt.json'
    if not path.exists():return fallback
    state=(path.stat().st_mtime_ns,path.stat().st_size)
    with _metadata_lock:
        if state!=_link_state:
            value=read_json(path);_link_statuses={(r['archive_id'],r['evidence_index']):r['crop_status'] for r in value['links']};_link_state=state
        return _link_statuses.get((str(identifier),index),fallback)

def item(row):
    payload={**row['payload'],'comparability_status':row['comparability_status']}
    data=enrich_record(payload);report=source_info(row['source_sha256'],payload)
    data.update(id=str(row['id']),archive_id=str(row['id']),external_id=row['external_id'],version=row['version'],value_display=data['display_value'],commodity_label=COMMODITIES.get(row['commodity']),report=report)
    data['evidence']=[]
    for index,e in enumerate(payload.get('evidence',[])):
        number=e['physical_page'];entry={**e,'pdf_url':report['pdf_url']+'#page='+str(number),'page_image_url':f'/api/reports/{row["source_sha256"]}/pages/{number}/image','page_pdf_url':f'/api/reports/{row["source_sha256"]}/pages/{number}/pdf','crop_url':f'/api/records/{row["id"]}/evidence/{index}/crop','crop_status':crop_link_status(row['id'],index,'declared_bbox' if e.get('bbox') else 'locate_native_or_full_page')}
        from .silicon_pages import reading_context
        entry.update(reading_context(row['source_sha256'],number))
        data['evidence'].append(entry)
    return data

class Handler(BaseHTTPRequestHandler):
    server_version='SiliconArchive/1.0';sys_version=''
    protocol_version='HTTP/1.1'
    def setup(self):super().setup();self.connection.settimeout(15)
    def log_message(self,format,*args):LOG.info('%s %s %s',self.client_address[0],getattr(self,'command','?'),urlsplit(getattr(self,'path','')).path)
    def headers_out(self,status,length,mime,extra=None):
        self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(length));self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','same-origin')
        for k,v in (extra or {}).items():self.send_header(k,v)
        self.end_headers()
    def json(self,value,status=200):
        data=json_bytes(value);self.headers_out(status,len(data),'application/json; charset=utf-8',{'Cache-Control':'no-store'})
        if self.command!='HEAD':self.wfile.write(data)
    def reject_write(self):
        self.close_connection=True
        self.json({'error':'只支持读取'},405)
    do_PUT=reject_write;do_DELETE=reject_write;do_PATCH=reject_write
    def ima_json(self,value,status=200,extra=None):
        from .ima_web_bridge import SECURITY
        data=json_bytes(value);self.headers_out(status,len(data),'application/json; charset=utf-8',{**SECURITY,**(extra or {})})
        if self.command!='HEAD':self.wfile.write(data)
    def ima_get(self,path):
        from .ima_web_bridge import same_origin,issue_session,controller
        if not same_origin(self):return self.ima_json({'error':'仅支持本站访问'},403)
        if path=='/api/ima/session':
            token,cookie=issue_session(self)
            return self.ima_json({'csrf':token},extra={'Set-Cookie':cookie})
        try:
            if path=='/api/ima/qr':
                current=controller('sync_status')
                if not current.get('status',{}).get('qr_available'):return self.ima_json({'ok':False,'error_code':'NOT_READY','message':'当前尚无二维码，请点击“刷新二维码”。','status':current.get('status',{})},409)
                return self.ima_json(controller('qr',refresh=False))
            return self.ima_json(controller('sync_status'))
        except (OSError,ValueError,TimeoutError):return self.ima_json({'ok':False,'error_code':'controller_unavailable','message':'登录服务正在启动或暂不可用，请稍后重试。'},503)
    def do_POST(self):
        from .ima_web_bridge import authorized,controller
        actions={'/api/ima/check':'check','/api/ima/qr':'qr','/api/ima/sync':'sync_start','/api/ima/resume':'sync_resume'}
        if self.path not in actions:return self.reject_write()
        self.close_connection=True
        if not authorized(self):return self.ima_json({'ok':False,'error':'请从本站管理页重试。'},403)
        if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Type','').split(';',1)[0].strip().lower()!='application/json':return self.ima_json({'ok':False,'error':'仅支持JSON请求。'},415)
        length=self.headers.get('Content-Length','')
        if not length.isdecimal() or not 1<=int(length)<=1024:return self.ima_json({'ok':False,'error':'请求大小无效。'},413)
        try:
            body=json.loads(self.rfile.read(int(length)).decode('utf-8'))
            if not isinstance(body,dict) or body:raise ValueError()
        except (ValueError,UnicodeError):return self.ima_json({'ok':False,'error':'请求字段无效。'},400)
        try:
            if self.path=='/api/ima/resume':
                current=controller('sync_status')
                if not current.get('status',{}).get('capabilities',{}).get('resume_only'):return self.ima_json({'ok':False,'error_code':'NOT_READY','message':'当前服务尚未启用继续下载功能。','status':current.get('status',{})},409)
            result=controller(actions[self.path]);code=result.get('error_code','').lower()
            return self.ima_json(result,200 if result['ok'] else 409 if code=='busy' else 403 if code in {'auth_required','expired'} else 503)
        except (OSError,ValueError,TimeoutError):return self.ima_json({'ok':False,'error_code':'controller_unavailable','message':'登录服务暂不可用，请稍后重试。'},503)
    def do_HEAD(self):self.do_GET()
    def do_GET(self):
        try:
            parsed=urlsplit(self.path);path=unquote(parsed.path)
            if '\x00' in path or '\\' in path or any(p in ('.','..') or p.startswith('.') for p in path.split('/') if p):return self.json({'error':'未找到'},404)
            if path in ('/digests','/digests/'):
                return self.static('/assets/digests.html')
            if path.startswith('/api/digests/'):
                return self.digest_api(path,parsed.query)
            if path in ('/reports','/reports/'):
                return self.static('/assets/catalog.html')
            if match:=re.fullmatch(r'/api/catalog/reports/([a-f0-9]{64})/pdf',path):
                if parsed.query:return self.json({'error':'请求参数无效'},400)
                return self.catalog_pdf(match[1])
            if path in ('/api/catalog/bootstrap','/api/catalog/reports'):
                return self.catalog_api(path,parsed.query)
            if path.startswith('/api/catalog/'):return self.json({'error':'未找到'},404)
            if path in ('/ima','/ima/','/ima.html','/assets/ima.html'):
                return self.json({'error':'独立扫码页已下线，请直接使用 8790 首页顶栏「IMA 扫码登录」'},410)
            if path in ('/api/ima/session','/api/ima/status','/api/ima/qr'):
                if parsed.query:return self.ima_json({'error':'请求参数无效'},400)
                return self.ima_get(path)
            if path.startswith('/api/ima/'):return self.ima_json({'error':'未找到'},404)
            if path.startswith('/api/'):
                if path=='/api/history/download':return self.generated_file(ROOT/'exports/silicon/silicon-public-history-20261111.zip','application/zip',download_name='silicon-public-history-20261111.zip')
                if path=='/api/history/manifest':return self.generated_file(ROOT/'exports/silicon/silicon-public-history-20261111.manifest.json','application/json; charset=utf-8',download_name='silicon-public-history-20261111.manifest.json')
                if match:=re.fullmatch(r'/api/reports/([a-f0-9]{64})/pages/([1-9][0-9]{0,3})/(image|pdf)',path):return self.page_file(match[1],int(match[2]),match[3])
                if match:=re.fullmatch(r'/api/reports/([a-f0-9]{64})/pages',path):return self.page_list(match[1],params(parsed.query))
                if match:=re.fullmatch(r'/api/records/([a-f0-9-]{36})/evidence/([0-9]{1,3})/crop',path):return self.evidence_crop(match[1],int(match[2]))
                if match:=re.fullmatch(r'/api/reports/([a-f0-9]{64})/pdf',path):return self.pdf(match[1])
                return self.api(path,params(parsed.query))
            return self.static(path)
        except (ValueError,OverflowError):self.json({'error':'请求参数无效'},400)
        except (BrokenPipeError,ConnectionResetError,TimeoutError):return
        except Exception as exc:
            LOG.error('Request failed (%s)',type(exc).__name__)
            self.json({'error':'服务暂不可用，请稍后重试'},503)
    def api(self,path,values):
        if path=='/api/health':
            with db() as con:con.execute('SELECT 1')
            return self.json({'status':'ok','database':'local_read_only','data_source':'PostgreSQL latest archive','time':datetime.now(timezone.utc).isoformat()})
        if path in ('/api/series','/api/chart-views') or re.fullmatch(r'/api/(?:series|chart-views)/[a-zA-Z0-9_-]{1,100}',path):
            from .silicon_series import list_series,read_series
            from .silicon_chart_views import list_chart_views,read_chart_view
            with db() as con:
                if path=='/api/chart-views':result={'items':list_chart_views(connection=con)}
                elif path.startswith('/api/chart-views/'):result=read_chart_view(path.removeprefix('/api/chart-views/'),connection=con)
                elif path=='/api/series':result={'items':list_series(connection=con)}
                else:result=read_series(path.removeprefix('/api/series/'),connection=con)
            if result is None:return self.json({'error':'未找到指标'},404)
            def enrich_citations(value):
                if isinstance(value,list):
                    for child in value:enrich_citations(child)
                elif isinstance(value,dict):
                    sha=value.get('source_sha256');number=value.get('physical_page')
                    if sha and number:
                        from .silicon_pages import reading_context
                        value.update(reading_context(sha,number))
                        value['page_image_url']=f'/api/reports/{sha}/pages/{number}/image';value['page_pdf_url']=f'/api/reports/{sha}/pages/{number}/pdf';value['pdf_url']=f'/api/reports/{sha}/pdf#page={number}'
                        if value.get('archive_id') and value.get('evidence_index') is not None:value['crop_url']=f'/api/records/{value["archive_id"]}/evidence/{value["evidence_index"]}/crop'
                    for child in value.values():enrich_citations(child)
            enrich_citations(result);return self.json(result)
        if path.startswith('/api/records/'):
            identifier=path.removeprefix('/api/records/')
            try:uuid.UUID(identifier)
            except ValueError:return self.json({'error':'未找到记录'},404)
            with db() as con:r=con.execute(LATEST+'SELECT r.*,'+category_sql+' AS category FROM latest r WHERE r.id=%s',(identifier,)).fetchone()
            return self.json({'record':item(r)}) if r else self.json({'error':'未找到记录'},404)
        if path not in ('/api/bootstrap','/api/overview','/api/records','/api/reports','/api/coverage'):return self.json({'error':'未找到'},404)
        with db() as con:
            data=rows(con,values);summary=overview(data)
            if path in ('/api/bootstrap','/api/overview'):
                all_data=rows(con,{'sort':'report_date_desc'})
                facets={}
                for key,getter,labels in [('commodity',lambda r:r['commodity'],COMMODITIES),('type',lambda r:r['record_type'],TYPE_LABELS),('category',lambda r:r['category'],category_labels),('publisher',lambda r:r['report_publisher'],{}),('subject',lambda r:r['payload'].get('subject'),{}),('metric',lambda r:r['metric'],{}),('status',lambda r:r['source_consistency'],CONSISTENCY)]:
                    facets[key]=[{'value':v,'label':labels.get(v,v)} for v in sorted({getter(r) for r in all_data if getter(r) is not None})]
                return self.json({'overview':summary,'facets':facets,'labels':{'types':TYPE_LABELS,'categories':category_labels,'view_kinds':VIEW_LABELS,'missing':MISSING_LABELS,'commodities':COMMODITIES},'updated_at':datetime.now(timezone.utc).isoformat(),'notes':['报告所述观测不是市场真实性认证','未知口径不自动合并；当前严格可比数量以筛选统计为准','行情列日期不一定是原统计期']})
            if path=='/api/records':
                start=(values['page']-1)*values['page_size'];selected=data[start:start+values['page_size']]
                return self.json({'items':[item(r) for r in selected],'total':len(data),'page':values['page'],'page_size':values['page_size'],'total_pages':math.ceil(len(data)/values['page_size']),'summary':summary})
            grouped={}
            for r in data:grouped.setdefault(r['source_sha256'],[]).append(r)
            if path=='/api/reports':
                output=[{**source_info(sha,rs[0]['payload']),'records':len(rs),'evidence_pages':sorted({e['physical_page'] for r in rs for e in r['payload'].get('evidence',[])})} for sha,rs in grouped.items()]
                return self.json({'items':output,'total':len(output),'summary':summary})
            inventory,coverage=metadata();output=[]
            for sha,rs in grouped.items():
                m=coverage.get(sha,{'source_sha256':sha,'open_items':['阅读范围未登记'],'native_read_pages':None,'visual_read_pages':None,'status':'partial'})
                output.append({**m,'records':len(rs),'pages_with_records':sorted({e['physical_page'] for r in rs for e in r['payload'].get('evidence',[])}),'pdf_url':f'/api/reports/{sha}/pdf'})
            return self.json({'items':output,'summary':{'sources':len(output),'physical_pages':sum(r.get('page_count',0) or 0 for r in output),'evidence_pages':summary['evidence_pages'],'records':len(data)}})
    def digest_api(self,path,query):
        from .report_digest_api import response,parameters,factor_csv
        if path not in {'/api/digests/bootstrap','/api/digests/claims','/api/digests/entities','/api/digests/sources','/api/digests/groups','/api/digests/source-refs','/api/digests/inputs','/api/digests/factors'}:return self.json({'error':'未找到'},404)
        with db() as con:result=response(path,query,con)
        if result is None:return self.json({'error':'未找到'},404)
        if path in {'/api/digests/factors','/api/digests/inputs'} and parameters(query).get('format')=='csv':
            body=factor_csv(result);self.headers_out(200,len(body),'text/csv; charset=utf-8',{'Content-Disposition':'attachment; filename="'+('report-research-inputs.csv' if path.endswith('/inputs') else 'report-factor-candidates.csv')+'"','Cache-Control':'no-store'})
            if self.command!='HEAD':self.wfile.write(body)
            return
        if path in {'/api/digests/factors','/api/digests/inputs'} and parameters(query).get('format')=='json':
            body=json_bytes(result);self.headers_out(200,len(body),'application/json; charset=utf-8',{'Content-Disposition':'attachment; filename="'+('report-research-inputs.json' if path.endswith('/inputs') else 'report-factor-candidates.json')+'"','Cache-Control':'no-store'})
            if self.command!='HEAD':self.wfile.write(body)
            return
        return self.json(result)
    def allowed_source(self,sha):
        with db() as con:
            allowed=con.execute('SELECT 1 FROM ima_reports.analysis_silicon_archive WHERE source_sha256=%s LIMIT 1',(sha,)).fetchone()
            if allowed and (source:=metadata()[0].get(sha)):return source
            from .report_digest_api import allowed_source
            return allowed_source(con,sha)
    def page_list(self,sha,values):
        source=self.allowed_source(sha)
        if not source:return self.json({'error':'未找到来源报告'},404)
        from .silicon_pages import manifest_path
        path=manifest_path(sha)
        if not path.exists():return self.json({'report':source_info(sha),'items':[],'total':source['page_count'],'asset_status':'pending','page':values['page'],'page_size':values['page_size'],'total_pages':math.ceil(source['page_count']/values['page_size'])},202)
        manifest=read_json(path);start=(values['page']-1)*values['page_size']
        items=[{k:p[k] for k in ('physical_page','width','height','image_width','image_height')} for p in manifest['pages'][start:start+values['page_size']]]
        for item in items:
            n=item['physical_page'];item.update(image_url=f'/api/reports/{sha}/pages/{n}/image',pdf_url=f'/api/reports/{sha}/pages/{n}/pdf')
        return self.json({'report':source_info(sha),'items':items,'total':manifest['page_count'],'page':values['page'],'page_size':values['page_size'],'total_pages':math.ceil(manifest['page_count']/values['page_size']),'asset_status':'ready','renderer':manifest['renderer']})
    def generated_file(self,path,mime,etag=None,status_name=None,download_name=None):
        from .silicon_pages import BASE
        path=Path(path).resolve()
        allowed_downloads={(ROOT/'exports/silicon').resolve()/name for name in ('silicon-public-history-20261111.zip','silicon-public-history-20261111.manifest.json')}
        allowed=(path in allowed_downloads) if download_name else path.is_relative_to(BASE.resolve()) and path.suffix in ('.jpg','.png','.pdf')
        if not allowed or not path.is_file():return self.json({'error':'资产未就绪'},404)
        size=path.stat().st_size;extra={'Cache-Control':'private, max-age=3600','Accept-Ranges':'bytes'}
        if etag:extra['ETag']='"'+etag+'"'
        if status_name:extra['X-Evidence-Crop-Status']=status_name
        if download_name:extra['Content-Disposition']='attachment; filename="'+download_name+'"';extra['Cache-Control']='no-cache'
        if etag and self.headers.get('If-None-Match')==extra['ETag']:return self.headers_out(304,0,mime,extra)
        start=0;end=size-1;status=200
        if requested:=self.headers.get('Range'):
            match=re.fullmatch(r'bytes=(\d*)-(\d*)',requested)
            if not match or not any(match.groups()):return self.headers_out(416,0,mime,{**extra,'Content-Range':f'bytes */{size}'})
            lo,hi=match.groups()
            if lo:start=int(lo);end=min(int(hi),end) if hi else end
            else:start=max(0,size-int(hi))
            if start>=size or end<start:return self.headers_out(416,0,mime,{**extra,'Content-Range':f'bytes */{size}'})
            status=206;extra['Content-Range']=f'bytes {start}-{end}/{size}'
        self.headers_out(status,end-start+1,mime,extra)
        if self.command=='HEAD':return
        with path.open('rb') as stream:
            stream.seek(start);remaining=end-start+1
            while remaining:
                block=stream.read(min(65536,remaining))
                if not block:break
                self.wfile.write(block);remaining-=len(block)
    def page_file(self,sha,number,kind):
        if not self.allowed_source(sha):return self.json({'error':'未找到来源报告'},404)
        from .silicon_pages import page_asset,manifest_path
        if not manifest_path(sha).exists():return self.json({'error':'页面正在准备'},404)
        try:asset=page_asset(sha,number)
        except ValueError:return self.json({'error':'未找到物理页'},404)
        key='image_path' if kind=='image' else 'pdf_path'
        return self.generated_file(ROOT/asset[key],'image/jpeg' if kind=='image' else 'application/pdf',asset[key+'_sha256'])
    def evidence_crop(self,identifier,index):
        try:uuid.UUID(identifier)
        except ValueError:return self.json({'error':'未找到证据'},404)
        with db() as con:row=con.execute('SELECT source_sha256,payload FROM ima_reports.analysis_silicon_archive WHERE id=%s',(identifier,)).fetchone()
        if not row:return self.json({'error':'未找到证据'},404)
        evidence=row['payload'].get('evidence',[])
        if index>=len(evidence):return self.json({'error':'未找到证据'},404)
        source=self.allowed_source(row['source_sha256'])
        if not source:return self.json({'error':'未找到来源报告'},404)
        from .silicon_pages import crop,manifest_path
        if not manifest_path(source['sha256']).exists():return self.json({'error':'页面正在准备'},404)
        path,status=crop(source,evidence[index]);return self.generated_file(path,'image/png' if path.suffix=='.png' else 'image/jpeg',status_name=status)
    def static(self,path):
        name='index.html' if path in ('/','/index.html') else path.removeprefix('/assets/') if path.startswith('/assets/') else path.lstrip('/')
        target=(STATIC/name).resolve()
        allowed={'.html','.css','.js','.svg','.png','.jpg','.jpeg','.ico','.woff','.woff2'}
        if not target.is_relative_to(STATIC.resolve()) or target.suffix not in allowed or not target.is_file():return self.json({'error':'未找到'},404)
        data=target.read_bytes();etag='"'+hashlib.sha256(data).hexdigest()+'"'
        if self.headers.get('If-None-Match')==etag:return self.headers_out(304,0,'text/plain',{'ETag':etag})
        self.headers_out(200,len(data),mimetypes.guess_type(target.name)[0] or 'application/octet-stream',{'Cache-Control':'no-cache','ETag':etag})
        if self.command!='HEAD':self.wfile.write(data)
    def catalog_api(self,path,query):
        from . import report_catalog
        try:
            if path=='/api/catalog/bootstrap':
                if query:raise ValueError('Bootstrap accepts no query')
                result=report_catalog.bootstrap()
            else:result=report_catalog.records(report_catalog.parameters(query))
        except (FileNotFoundError,OSError):return self.json({'error':'研报分类目录正在准备，请稍后重试。'},503)
        with db() as con:
            archive=con.execute(LATEST+'SELECT source_sha256,count(*) AS n FROM latest GROUP BY source_sha256').fetchall()
        sources={r['source_sha256'] for r in archive}
        if path=='/api/catalog/bootstrap':
            result['summary']=dict(result['summary'])
            result['summary']['existing_fundamental_records']=sum(r['n'] for r in archive)
            result['summary']['catalog_pdfs_with_fundamental_records']=len(report_catalog.load()['allowed_sha256']&sources)
        else:
            for item in result['items']:item['has_extracted_records']=item['sha256'] in sources if item.get('sha256') else None
        return self.json(result)
    def catalog_pdf(self,sha):
        from .report_catalog import resolve_pdf
        try:
            with db() as con:path=resolve_pdf(sha,con)
        except (FileNotFoundError,OSError):path=None
        if path is None:return self.json({'error':'该原PDF未下载或暂不可用。'},404)
        return self.serve_report_pdf(path,sha)
    def pdf(self,sha):
        source=self.allowed_source(sha)
        if not source:return self.json({'error':'未找到来源报告'},404)
        with db() as con:
            r=con.execute('SELECT file_path FROM ima_reports.catalog WHERE sha256=%s AND file_path IS NOT NULL ORDER BY file_path LIMIT 1',(sha,)).fetchone()
        raw_path=r['file_path'] if r else source.get('pdf_path')
        if not raw_path:return self.json({'error':'来源报告暂不可用'},404)
        path=(ROOT/Path(raw_path)).resolve()
        if not path.is_relative_to((ROOT/'商品期货研报').resolve()) or not path.is_file():return self.json({'error':'来源报告暂不可用'},404)
        from .paths import sha256
        with path.open('rb') as stream:magic=stream.read(5)
        if magic!=b'%PDF-' or sha256(path)!=sha:return self.json({'error':'来源报告校验未通过'},404)
        return self.serve_report_pdf(path,sha)
    def serve_report_pdf(self,path,sha):
        size=path.stat().st_size;etag='"'+sha+'"';extra={'Accept-Ranges':'bytes','ETag':etag,'Cache-Control':'private, max-age=3600','Content-Disposition':'inline; filename="report.pdf"'}
        if self.headers.get('If-None-Match')==etag:return self.headers_out(304,0,'application/pdf',extra)
        start=0;end=size-1;status=200;requested=self.headers.get('Range')
        if requested and self.headers.get('If-Range',etag)==etag:
            match=re.fullmatch(r'bytes=(\d*)-(\d*)',requested)
            if not match or not any(match.groups()):return self.headers_out(416,0,'application/pdf',{**extra,'Content-Range':f'bytes */{size}'})
            first,last=match.groups()
            if first:start=int(first);end=min(int(last),size-1) if last else size-1
            else:start=max(0,size-int(last))
            if start>=size or end<start:return self.headers_out(416,0,'application/pdf',{**extra,'Content-Range':f'bytes */{size}'})
            status=206;extra['Content-Range']=f'bytes {start}-{end}/{size}'
        self.headers_out(status,end-start+1,'application/pdf',extra)
        if self.command=='HEAD':return
        with path.open('rb') as stream:
            stream.seek(start);remaining=end-start+1
            while remaining:
                block=stream.read(min(65536,remaining))
                if not block:break
                self.wfile.write(block);remaining-=len(block)

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--host',default='0.0.0.0');parser.add_argument('--port',type=int,default=8786);args=parser.parse_args(argv)
    if not 1<=args.port<=65535:parser.error('Invalid port')
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    server=ThreadingHTTPServer((args.host,args.port),Handler);server.daemon_threads=True
    LOG.info('Silicon read-only service listening on %s:%s',args.host,args.port)
    try:server.serve_forever(poll_interval=.5)
    finally:server.server_close()
if __name__=='__main__':main()
