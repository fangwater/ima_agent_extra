"""Read-only public report directory, separate from structured commodity observations."""
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs
from .paths import ROOT
from .report_taxonomy import TAXONOMY_VERSION,taxonomy_payload

INDEX=ROOT/'data/report_categories/current.json'
TAXONOMY=taxonomy_payload()
CATEGORIES={item['id']:item['label'] for item in TAXONOMY['main_categories']}
CATEGORIES[TAXONOMY['unclassified_state']['id']]=TAXONOMY['unclassified_state']['label']
THEMES={item['id']:item for item in TAXONOMY['research_themes']}
FORMS={item['id']:item for item in TAXONOMY['report_forms']}
FREQUENCIES={item['id']:item for item in TAXONOMY['frequencies']}
UNMARKED='__unmarked__'
REVIEW_STATUSES={'needs_review','no_review_required','user_classified','provisional'}
DOWNLOADS={'downloaded':'已存原 PDF','not_downloaded':'未下载','missing':'原文件缺失','unknown':'下载状态待核'}
_lock=threading.RLock();_state=None;_cache=None;_pdf_cache={}

def text(value,limit=1000):
    if not isinstance(value,str):return None
    value=re.sub(r'https?://\S+','[链接已隐藏]',value)
    return re.sub(r'[\x00-\x1f\x7f]',' ',value).strip()[:limit] or None

def public_item(raw):
    ident=raw.get('public_id');title=text(raw.get('title'))
    if not isinstance(ident,str) or not re.fullmatch('[a-f0-9]{32}',ident) or not title:raise ValueError('Invalid report category record')
    category=raw.get('main_category');category=category if category in CATEGORIES else 'unclassified'
    secondary=[v for v in raw.get('secondary_categories',[]) if v in CATEGORIES and v!=category]
    tags=raw.get('tags') if isinstance(raw.get('tags'),dict) else {}
    tags={key:list(dict.fromkeys(v for item in tags.get(key,[])[:40] if (v:=text(item,100)))) for key in ('exchanges','commodities','industries','stock_codes','languages','regions','topics')}
    day=raw.get('report_date')
    try:
        if not isinstance(day,str) or len(day)!=10:day=None
        else:date.fromisoformat(day)
    except ValueError:day=None
    sha=raw.get('sha256',raw.get('pdf_sha256'));sha=sha if isinstance(sha,str) and re.fullmatch('[a-f0-9]{64}',sha) else None
    state=raw.get('download_status');state=state if state in DOWNLOADS else 'unknown'
    downloaded=raw.get('downloaded') is True and state=='downloaded' and sha is not None
    if state=='downloaded' and not downloaded:state='unknown'
    result={'public_id':ident,'title':title,'main_category':category,'main_category_label':CATEGORIES[category],'secondary_categories':secondary,'tags':tags,'publisher':text(raw.get('publisher'),120),'report_date':day,'date_basis':'title_explicit_prefix' if day and raw.get('date_basis')=='title_explicit_prefix' else None,'confidence':raw.get('confidence') if raw.get('confidence') in ('high','medium','low','user_specified') else None,'needs_review':raw.get('needs_review') is not False,'classification_basis':'title_keywords','download_status':state,'download_status_label':DOWNLOADS[state],'downloaded':downloaded,'sha256':sha if downloaded else None,'pdf_url':f'/api/catalog/reports/{sha}/pdf' if downloaded else None}
    taxonomy_current=raw.get('taxonomy_version')==TAXONOMY_VERSION
    raw_themes=raw.get('research_themes',[]) if taxonomy_current else []
    result['taxonomy_version']=TAXONOMY_VERSION if taxonomy_current else None
    result['research_themes']=list(dict.fromkeys(v for v in raw_themes if isinstance(v,str) and v in THEMES)) if isinstance(raw_themes,list) else []
    result['report_form']=raw.get('report_form') if taxonomy_current and isinstance(raw.get('report_form'),str) and raw['report_form'] in FORMS else None
    result['frequency']=raw.get('frequency') if taxonomy_current and isinstance(raw.get('frequency'),str) and raw['frequency'] in FREQUENCIES else None
    requested_basis=raw.get('basis',raw.get('classification_basis','title_keywords'))
    evidence=[]
    for source in raw.get('content_evidence',[])[:8]:
        if not isinstance(source,dict):continue
        page=source.get('physical_page');quote=text(source.get('quote'),5000)
        if downloaded and source.get('source_sha256')==sha and isinstance(page,int) and not isinstance(page,bool) and 1<=page<=10000 and source.get('method') in {'native_quote','full_page_visual_review'} and quote:
            evidence.append({'source_sha256':sha,'physical_page':page,'quote':quote,'method':source['method'],'pdf_url':f'/api/catalog/reports/{sha}/pdf#page={page}'})
    if requested_basis in {'title_semantic_review','catalog_cached_introduction_evidence','gpt_contextual_inference','user_taxonomy_override'}:
        semantic=raw.get('title_semantic_evidence')
        valid=isinstance(semantic,dict)
        literal=semantic.get('literal_span') if valid else None
        reason=text(semantic.get('reason'),2000) if valid else None
        valid=valid and isinstance(literal,str) and 1<=len(literal)<=1000 and isinstance(raw.get('title'),str) and literal in raw['title'] and bool(text(literal,1000)) and bool(reason) and isinstance(semantic.get('reviewed'),bool)
        result['classification_basis']='title_semantic_review' if valid else 'title_semantic_review_pending'
        if valid:
            result['title_semantic_evidence']={'literal_span':text(literal,1000),'reason':reason,'reviewed':semantic['reviewed']}
            if semantic.get('reviewer') in {'Sol','Terra'}:result['title_semantic_evidence']['reviewer']=semantic['reviewer']
            if not semantic['reviewed']:result['needs_review']=True
        else:result['needs_review']=True
        evidence=[]
    if requested_basis in {'catalog_cached_introduction_evidence','gpt_contextual_inference','user_taxonomy_override'}:
        intro=raw.get('catalog_intro_evidence')
        valid=isinstance(intro,dict)
        quote=text(intro.get('quote'),5000) if valid else None
        reason=text(intro.get('reason'),2000) if valid else None
        valid=valid and bool(quote) and bool(reason) and isinstance(intro.get('reviewed'),bool)
        result['classification_basis']='catalog_cached_introduction_evidence' if valid else 'catalog_intro_evidence_pending'
        result['needs_review']=True
        if valid:
            result['catalog_intro_evidence']={'quote':quote,'reason':reason,'reviewed':intro['reviewed']}
            if intro.get('reviewer') in {'Sol','Terra'}:result['catalog_intro_evidence']['reviewer']=intro['reviewer']
        evidence=[]
        previous_semantic=raw.get('prior_title_semantic_classification')
        if isinstance(previous_semantic,dict) and previous_semantic.get('main_category') in CATEGORIES:
            result['prior_title_semantic_classification']={'main_category':previous_semantic['main_category'],'main_category_label':CATEGORIES[previous_semantic['main_category']],'basis':'title_semantic_review','confidence':previous_semantic.get('confidence') if previous_semantic.get('confidence') in {'high','medium','low'} else None}
    contextual=raw.get('gpt_contextual_evidence')
    if requested_basis=='gpt_contextual_inference' or isinstance(contextual,dict):
        result['needs_review']=True
        result['classification_status']='provisional'
        evidence=[]
        valid=isinstance(contextual,dict)
        fields={k:text(contextual.get(k),3000) for k in ('target_quote','reason','gap')} if valid else {}
        valid=valid and all(fields.values()) and contextual.get('reviewed') is True
        sources=[]
        if valid:
            for source in contextual.get('context_sources',[])[:8]:
                if not isinstance(source,dict):continue
                source_title=text(source.get('title'),1000);quote=text(source.get('quote'),3000)
                if source_title and quote:sources.append({'title':source_title,'quote':quote})
            result['gpt_contextual_evidence']={**fields,'confidence':contextual.get('confidence') if contextual.get('confidence') in {'low','medium'} else 'low','reviewed':True,'context_sources':sources,'source_notice':'上下文样本是其他报告，不能视为本篇原文证据'}
        if requested_basis=='gpt_contextual_inference':
            result['classification_basis']='gpt_contextual_inference' if valid and sources else 'gpt_contextual_inference_pending'
            if not (valid and sources):result.update(main_category='unclassified',main_category_label=CATEGORIES['unclassified'])
        if category=='unclassified' and valid and raw.get('gpt_suggested_category') in CATEGORIES and raw['gpt_suggested_category']!='unclassified':
            result['gpt_suggested_category']=raw['gpt_suggested_category']
            result['gpt_suggested_category_label']=CATEGORIES[raw['gpt_suggested_category']]
            result['gpt_suggestion_confidence']='low'
            result['gpt_alternative_categories']=[{'category':c,'label':CATEGORIES[c]} for c in raw.get('gpt_alternative_categories',[])[:8] if isinstance(c,str) and c in CATEGORIES]
        prior=raw.get('prior_catalog_intro_classification')
        if isinstance(prior,dict) and prior.get('main_category') in CATEGORIES:
            result['prior_catalog_intro_classification']={'main_category':prior['main_category'],'main_category_label':CATEGORIES[prior['main_category']],'basis':'catalog_cached_introduction_evidence'}
    if requested_basis=='user_taxonomy_override':
        user_evidence=raw.get('user_taxonomy_evidence')
        reason=text(user_evidence.get('reason'),3000) if isinstance(user_evidence,dict) else None
        source_text=text(user_evidence.get('source_text'),3000) if isinstance(user_evidence,dict) else None
        evidence=[]
        if reason and source_text:
            result['classification_basis']='user_taxonomy_override'
            result['classification_status']='user_classified'
            result['confidence']='user_specified'
            result['needs_review']=False
            result['user_taxonomy_evidence']={'reason':reason,'source_text':source_text,'decided_at':text(user_evidence.get('decided_at'),80)}
            if raw.get('gpt_suggested_category') in CATEGORIES:
                result['historical_gpt_suggestion']={'category_label':CATEGORIES[raw['gpt_suggested_category']],'confidence':'low'}
        else:
            result.update(classification_basis='user_taxonomy_override_pending',main_category='unclassified',main_category_label=CATEGORIES['unclassified'],needs_review=True)
        for key in ('gpt_suggested_category','gpt_suggested_category_label','gpt_suggestion_confidence','gpt_alternative_categories'):
            result.pop(key,None)
    if requested_basis=='cover_or_abstract_evidence':
        result['classification_basis']='cover_or_abstract_evidence' if evidence else 'content_evidence_pending'
        if not evidence:result['needs_review']=True
    if any(e['method']=='full_page_visual_review' for e in evidence):result['needs_review']=True
    result['content_evidence']=evidence
    previous=raw.get('title_classification')
    if isinstance(previous,dict) and previous.get('main_category') in CATEGORIES:
        result['title_classification']={'main_category':previous['main_category'],'main_category_label':CATEGORIES[previous['main_category']],'basis':'title_keywords','confidence':previous.get('confidence') if previous.get('confidence') in ('high','medium','low') else None}
    result['dimension_basis']=None
    if taxonomy_current and raw.get('dimension_basis') in {'title_keywords','title_keywords_and_explicit_user_topics'}:
        dim=raw.get('dimension_evidence')
        if isinstance(dim,dict):
            title_matches=[];user_matches=[]
            for match in dim.get('title_matches',[])[:50]:
                if not isinstance(match,dict):continue
                kind=match.get('dimension');ident=match.get('id');quote=match.get('quote')
                if not isinstance(kind,str) or not isinstance(ident,str):continue
                valid_id=(kind=='research_themes' and ident in result['research_themes']) or (kind in {'report_form','frequency'} and ident is not None and ident==result[kind])
                if valid_id and isinstance(quote,str) and quote in raw['title'] and text(quote,1000):title_matches.append({'dimension':kind,'id':ident,'quote':text(quote,1000)})
            if 'user_taxonomy_evidence' in result:
                for match in dim.get('user_topic_matches',[])[:40]:
                    if not isinstance(match,dict):continue
                    if match.get('theme_id') in result['research_themes'] and match.get('label') in result['tags']['topics']:
                        user_matches.append({'theme_id':match['theme_id'],'label':text(match['label'],100)})
            result['dimension_basis']='title_keywords_and_explicit_user_topics' if user_matches else 'title_keywords'
            result['dimension_evidence']={'title_matches':title_matches,'user_topic_matches':user_matches}
    result['review_reasons']=[v for raw_reason in raw.get('review_reasons',[])[:5] if (v:=text(raw_reason,180))]
    result['_search']=' '.join(str(v) for v in [title,result['publisher'],*secondary,*[THEMES[v]['label'] for v in result['research_themes']],*[v for values in tags.values() for v in values]] if v).casefold()
    return result

def load():
    global _state,_cache
    if not INDEX.is_file():raise FileNotFoundError('Public report classification index not ready')
    stat=INDEX.stat();state=(stat.st_mtime_ns,stat.st_size)
    if stat.st_size>64*1024*1024:raise ValueError('Report index exceeds supported size')
    with _lock:
        if state==_state:return _cache
        raw=json.loads(INDEX.read_text());items=[public_item(r) for r in raw.get('items',[])]
        categories={key:sum(r['main_category']==key for r in items) for key in CATEGORIES}
        summary={'records':len(items),'by_category':categories,'by_download_status':dict(Counter(r['download_status'] for r in items)),'downloaded_records':sum(r['downloaded'] for r in items),'unique_local_pdfs':len({r['sha256'] for r in items if r['downloaded']}),'needs_review':sum(r['needs_review'] for r in items),'by_classification_basis':dict(Counter(r['classification_basis'] for r in items))}
        facets={'publishers':sorted({r['publisher'] for r in items if r['publisher']}),'exchanges':sorted({v for r in items for v in r['tags']['exchanges']}),'commodities':sorted({v for r in items for v in r['tags']['commodities']})}
        _cache={'items':items,'summary':summary,'facets':facets,'version':text(raw.get('version'),100),'generated_at':text(raw.get('generated_at'),60),'classification_basis':'mixed_evidence' if any(r['classification_basis']!='title_keywords' for r in items) else 'title_keywords','allowed_sha256':{r['sha256'] for r in items if r['downloaded']}}
        _state=state;return _cache

def parameters(query):
    values=parse_qs(query,keep_blank_values=True)
    allowed={'category','exchange','commodity','publisher','download_status','q','date_from','date_to','page','page_size','sort','research_theme','report_form','frequency','review_status'}
    if set(values)-allowed or any(len(v)!=1 for v in values.values()):raise ValueError('Unsupported catalog parameters')
    result={k:v[0].strip() for k,v in values.items()}
    if any(len(v)>200 for v in result.values()):raise ValueError('Catalog filter too long')
    if result.get('category') and result['category'] not in CATEGORIES:raise ValueError('Unknown main category')
    if result.get('download_status') and result['download_status'] not in DOWNLOADS:raise ValueError('Unknown download status')
    if result.get('review_status') and result['review_status'] not in REVIEW_STATUSES:raise ValueError('Unknown classification review status')
    for key,choices in [('research_theme',THEMES),('report_form',FORMS),('frequency',FREQUENCIES)]:
        if result.get(key) and result[key] not in choices and result[key]!=UNMARKED:raise ValueError('Unknown taxonomy filter')
    for key in ('date_from','date_to'):
        if result.get(key):
            if len(result[key])!=10:raise ValueError('Date filters require ISO day')
            date.fromisoformat(result[key])
    if result.get('date_from') and result.get('date_to') and result['date_from']>result['date_to']:raise ValueError('Inverted date range')
    for key,default,maximum in [('page',1,100000),('page_size',30,100)]:
        value=result.get(key,str(default))
        if not value.isdecimal() or not 1<=int(value)<=maximum:raise ValueError('Invalid catalog pagination')
        result[key]=int(value)
    result.setdefault('sort','date_desc')
    if result['sort'] not in {'date_desc','date_asc','title'}:raise ValueError('Invalid catalog sort')
    return result

def records(values):
    data=load();items=data['items']
    def matches(r):
        if values.get('category') and r['main_category']!=values['category']:return False
        review=values.get('review_status')
        if review=='needs_review' and not r['needs_review']:return False
        if review=='no_review_required' and r['needs_review']:return False
        if review in {'user_classified','provisional'} and r.get('classification_status')!=review:return False
        if values.get('research_theme'):
            theme=values['research_theme']
            if theme==UNMARKED:
                if r['research_themes']:return False
            elif theme not in r['research_themes']:return False
        for key in ('report_form','frequency'):
            if values.get(key) and ((r[key] is not None) if values[key]==UNMARKED else r[key]!=values[key]):return False
        if values.get('exchange') and values['exchange'] not in r['tags']['exchanges']:return False
        if values.get('commodity') and values['commodity'] not in r['tags']['commodities']:return False
        if values.get('publisher') and r['publisher']!=values['publisher']:return False
        if values.get('download_status') and r['download_status']!=values['download_status']:return False
        if values.get('date_from') and (not r['report_date'] or r['report_date']<values['date_from']):return False
        if values.get('date_to') and (not r['report_date'] or r['report_date']>values['date_to']):return False
        return not values.get('q') or values['q'].casefold() in r['_search']
    selected=[r for r in items if matches(r)]
    if values['sort']=='title':selected.sort(key=lambda r:(r['title'],r['public_id']))
    elif values['sort']=='date_asc':selected.sort(key=lambda r:(r['report_date'] or '9999-99-99',r['title'],r['public_id']))
    else:selected.sort(key=lambda r:(r['report_date'] or '',r['title'],r['public_id']),reverse=True)
    start=(values['page']-1)*values['page_size'];output=[{k:v for k,v in r.items() if not k.startswith('_')} for r in selected[start:start+values['page_size']]]
    return {'items':output,'total':len(selected),'page':values['page'],'page_size':values['page_size'],'total_pages':(len(selected)+values['page_size']-1)//values['page_size'],'filtered_downloaded':sum(r['downloaded'] for r in selected),'filtered_needs_review':sum(r['needs_review'] for r in selected),'classification_basis':data['classification_basis']}

def bootstrap():
    data=load()
    return {k:data[k] for k in ('summary','facets','version','generated_at','classification_basis')}|{'category_labels':CATEGORIES,'download_labels':DOWNLOADS,'taxonomy':taxonomy_payload()}

def resolve_pdf(sha,connection):
    if sha not in load()['allowed_sha256']:return None
    rows=connection.execute('SELECT DISTINCT file_path FROM ima_reports.catalog WHERE sha256=%s AND file_path IS NOT NULL ORDER BY file_path',(sha,)).fetchall()
    for row in rows:
        path=(ROOT/Path(row['file_path'])).resolve()
        if not path.is_relative_to((ROOT/'商品期货研报').resolve()) or not path.is_file() or path.suffix.lower()!='.pdf':continue
        stat=path.stat();key=(str(path),stat.st_mtime_ns,stat.st_size)
        with _lock:cached=_pdf_cache.get(sha)==key
        if not cached:
            digest=hashlib.sha256()
            with path.open('rb') as stream:
                if stream.read(5)!=b'%PDF-':continue
                stream.seek(0)
                for block in iter(lambda:stream.read(1024*1024),b''):digest.update(block)
            if digest.hexdigest()!=sha:continue
            with _lock:
                if len(_pdf_cache)>=4096:_pdf_cache.clear()
                _pdf_cache[sha]=key
        return path
    return None
