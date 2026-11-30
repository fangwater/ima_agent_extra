"""Fixed-action local IMA session bridge; never proxies credentials or arbitrary requests."""
import base64
from http.cookies import SimpleCookie
import json
import re
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit
from .paths import ROOT

SOCKET=ROOT/'run/ima-session.sock'
COOKIE='ima_manager_session'
_sessions={};_lock=threading.Lock();SESSION_TTL=12*60*60
SECURITY={'Cache-Control':'no-store','Pragma':'no-cache','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"}


def same_origin(handler,*,required=False):
    host=handler.headers.get('Host','')
    try:
        parsed=urlsplit('http://'+host)
        if parsed.hostname not in {'127.0.0.1','localhost','172.16.30.38'} or parsed.port!=handler.server.server_port or parsed.username or parsed.password or parsed.path:return False
    except ValueError:return False
    origin=handler.headers.get('Origin')
    if origin is not None and origin!='http://'+host:return False
    if required and not origin:return False
    return handler.headers.get('Sec-Fetch-Site','') not in {'cross-site','same-site'}


def issue_session(handler):
    now=time.monotonic();jar=SimpleCookie()
    try:jar.load(handler.headers.get('Cookie',''))
    except Exception:pass
    sid=jar[COOKIE].value if COOKIE in jar else None
    with _lock:
        for key in list(_sessions):
            if _sessions[key]['expires']<now:del _sessions[key]
        if sid not in _sessions:
            if len(_sessions)>=128:_sessions.pop(next(iter(_sessions)))
            sid=secrets.token_urlsafe(32);_sessions[sid]={'csrf':secrets.token_urlsafe(32),'expires':now+SESSION_TTL}
        token=_sessions[sid]['csrf']
    return token,f'{COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/api/ima; Max-Age={SESSION_TTL}'


def authorized(handler):
    if not same_origin(handler,required=True):return False
    jar=SimpleCookie()
    try:jar.load(handler.headers.get('Cookie',''))
    except Exception:return False
    sid=jar[COOKIE].value if COOKIE in jar else ''
    with _lock:session=_sessions.get(sid)
    return bool(session and session['expires']>=time.monotonic() and secrets.compare_digest(session['csrf'],handler.headers.get('X-IMA-CSRF','')))


def controller(action,*,refresh=True):
    if action not in {'status','check','qr','sync_start','sync_status','sync_resume'}:raise ValueError('Unsupported IMA action')
    request={'action':action}
    if action=='qr':request['refresh']=refresh
    raw=b''
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(95);sock.connect(str(SOCKET));sock.sendall(json.dumps(request).encode()+b'\n')
        while b'\n' not in raw:
            block=sock.recv(65536)
            if not block:break
            raw+=block
            if len(raw)>2_000_000:raise ValueError('Controller response exceeds limit')
    response=json.loads(raw.split(b'\n',1)[0])
    if not isinstance(response,dict):raise ValueError('Invalid controller response')
    return public_response(response)


def _short(value,limit=160):
    if not isinstance(value,str):return None
    # All controller-facing display text is also screened at this boundary.
    if any(x in value.lower() for x in ('http:','https:','cookie','authorization','bearer','signature','secret','api_key','apikey','token','header')):return None
    return value[:limit]


def progress_response(raw):
    """Only safe display fields from the fixed current-job receipt projection."""
    if not isinstance(raw,dict):return None
    clean={}
    if raw.get('mode') in {'full','incremental','full_verify','resume'}:clean['mode']=raw['mode']
    for key in ('phase','note'):
        if value:=_short(raw.get(key),220):clean[key]=value
    for key in ('phase_started_at','last_activity_at'):
        if isinstance(raw.get(key),str) and re.fullmatch(r'[0-9T:Z+\.\- ]{10,40}',raw[key]):clean[key]=raw[key]
    for key in ('elapsed_seconds','inactivity_seconds'):
        if isinstance(raw.get(key),int) and not isinstance(raw[key],bool) and raw[key]>=0:clean[key]=raw[key]
    numeric={'catalog':('pages','entries','folders_discovered','folders_completed','folders_pending','commodity_reports_seen','commodity_unique_reports_seen','new_unique_reports_seen','total_pages','total_entries'),'selection':('selected_reports','new_reports','pending_downloads','visible_catalog_reports','merged_manifest_reports'),'download':('completed','total','succeeded','failed','bytes','unattempted')}
    for section,keys in numeric.items():
        source=raw.get(section)
        if not isinstance(source,dict):continue
        clean[section]={key:source[key] for key in keys if isinstance(source.get(key),int) and not isinstance(source[key],bool) and source[key]>=0}
        if section=='catalog':
            if isinstance(source.get('complete'),bool):clean[section]['complete']=source['complete']
            if title:=_short(source.get('current_folder'),220):clean[section]['current_folder']=title
        if section=='selection':
            if value:=_short(source.get('state')):clean[section]['state']=value
        if section=='download':
            for key in ('current_title','last_completed_title'):
                if title:=_short(source.get(key),220):clean[section][key]=title
    index=raw.get('index')
    if isinstance(index,dict):
        clean['index']={key:index[key] for key in ('visible_records','retained_records','new_items','changed_items','moved_items','not_visible_items','source_requests_saved') if isinstance(index.get(key),int) and not isinstance(index[key],bool) and index[key]>=0}
        if value:=_short(index.get('state')):clean['index']['state']=value
        if isinstance(index.get('baseline_at'),str) and re.fullmatch(r'[0-9T:Z+\.\- ]{10,40}',index['baseline_at']):clean['index']['baseline_at']=index['baseline_at']
    error=raw.get('error')
    if isinstance(error,dict):
        clean['error']={}
        for key in ('code','message'):
            if value:=_short(error.get(key),220):clean['error'][key]=value
        if isinstance(error.get('recoverable'),bool):clean['error']['recoverable']=error['recoverable']
    return clean


def public_response(raw):
    """Explicit field whitelist; no raw browser/network response reaches HTTP."""
    result={'ok':raw.get('ok') is True}
    if raw.get('error_code') in {'auth_required','expired','busy','controller_unavailable','failed','not_ready','AUTH_REQUIRED','EXPIRED','BUSY','NOT_READY','FAILED','QR_UNAVAILABLE','CONTROLLER_NOT_READY','NETWORK_ERROR','PERMISSION_DENIED','SOURCE_ERROR','INVALID_REQUEST'}:result['error_code']=raw['error_code']
    if message:=_short(raw.get('message')):result['message']=message
    status=raw.get('status',{})
    if isinstance(status,dict):
        clean={}
        for key in ('process_running','sync_running','qr_available'):
            if isinstance(status.get(key),bool):clean[key]=status[key]
        if status.get('auth_state') in {'auth_required','authenticated','expired','not_checked','checking','unavailable'}:clean['auth_state']=status['auth_state']
        if status.get('auth_error_code') in {'AUTH_REQUIRED','EXPIRED','NETWORK_ERROR','PERMISSION_DENIED','SOURCE_ERROR','NOT_READY','FAILED'}:clean['auth_error_code']=status['auth_error_code']
        for key in ('checked_at','auth_checked_at','qr_generated_at','last_success_at','started_at','session_started_at'):
            if isinstance(status.get(key),str) and re.fullmatch(r'[0-9T:Z+\.\- ]{10,40}',status[key]):clean[key]=status[key]
        if status.get('process_state') in {'starting','ready','failed'}:clean['process_state']=status['process_state']
        last=status.get('last_success')
        if isinstance(last,dict) and isinstance(last.get('at'),str) and re.fullmatch(r'[0-9T:Z+\.\- ]{10,40}',last['at']):clean['last_success']={'at':last['at']}
        caps=status.get('capabilities')
        if isinstance(caps,dict):clean['capabilities']={key:caps[key] for key in ('resume_only',) if isinstance(caps.get(key),bool)}
        job=status.get('job')
        if isinstance(job,dict):
            clean['job']={}
            if job.get('mode') in {'full','resume'}:clean['job']['mode']=job['mode']
            for key in ('id','phase','stage','state','message','started_at','updated_at','finished_at','error_code'):
                if value:=_short(job.get(key)):clean['job'][key]=value
            for key in ('total','processed','downloaded','created','reused','failed','new_reports','new_files'):
                if isinstance(job.get(key),int) and not isinstance(job[key],bool) and job[key]>=0:clean['job'][key]=job[key]
            if isinstance(job.get('counts'),dict):clean['job']['counts']={k:v for k,v in job['counts'].items() if k in {'total','processed','downloaded','created','reused','failed','new_reports','new_files','reports','files','entries','folders','catalog_rows','added','existing','missing','errors','catalog_pages','catalog_entries','remaining_folders','download_total','download_failed','pending','pg_reports','pg_unique_sha256'} and isinstance(v,int) and not isinstance(v,bool) and v>=0}
        if clean.get('job'):
            try:
                from .ima_job_progress import enrich_job
                enhanced=enrich_job(clean['job'])
                if projected:=progress_response(enhanced.get('progress')):clean['job']['progress']=projected
            except (OSError,ValueError,TypeError,KeyError,OverflowError):pass
        result['status']=clean
    if isinstance(raw.get('qr_base64'),str):
        png=base64.b64decode(raw['qr_base64'],validate=True)
        if not png.startswith(b'\x89PNG\r\n\x1a\n') or len(png)>1_000_000:raise ValueError('Invalid official QR image')
        result['qr_base64']=base64.b64encode(png).decode()
        if generated:=_short(raw.get('generated_at')):result['generated_at']=generated
    return result
