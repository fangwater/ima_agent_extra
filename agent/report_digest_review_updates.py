"""Read-only post-publication review overlays, never mutations of digest facts.

The registry and source artifacts are checksummed; each review must bind the
exact current candidate. Updates can lower readiness, never create approval.
"""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from .paths import ROOT,local_path,read_json,sha256
from .report_digest_review import candidate_hash,validate_semantic_review

VERSION='report-digest-review-updates-v1'
REGISTRY=ROOT/'data/report_digest/review_updates/current.json'

def _require(ok,message):
    if not ok:raise ValueError(message)

def _file(reference,root):
    _require(isinstance(reference,dict),'Review update artifact reference is missing')
    path=local_path(reference.get('path',''),root)
    _require(re.fullmatch('[a-f0-9]{64}',reference.get('sha256','')) is not None and sha256(path)==reference['sha256'],'Review update artifact checksum differs')
    return read_json(path)

def _pending(candidate,reason):
    issue={'field':'review_integrity','code':'followup_integrity_unverified','reason':reason}
    return {'report':{'status':'pending','label':'后续审查登记待核','affected_claims':len(candidate.get('claims',[])),'integrity_valid':False,'notice':'后续审查登记无法完整验证，保留事实并暂停本版核对通过展示。'},'claims':{c['id']:{'status':'pending','label':'后续审查登记待核','issues':[issue],'context_quotes':[],'recorded_at':None} for c in candidate.get('claims',[])},'events':[],'integrity_issues':[issue],'not_flagged_claims':[]}

def load_review_updates(candidate,*,page_count=None,registry_path=REGISTRY,root=ROOT):
    """Use separately registered artifacts; absent/broken registry fails visibly closed."""
    try:
        path=local_path(registry_path,root)
        expected=path.with_suffix(path.suffix+'.sha256').read_text().strip()
        _require(re.fullmatch('[a-f0-9]{64}',expected) is not None and sha256(path)==expected,'Review update registry checksum differs')
        registry=read_json(path)
        _require(registry.get('schema_version')==VERSION and isinstance(registry.get('entries'),list),'Review update registry contract differs')
    except (OSError,ValueError,KeyError,TypeError):return _pending(candidate,'后续审查登记缺失、损坏或完整性校验未通过。')
    result={'report':None,'claims':{},'events':[],'integrity_issues':[],'not_flagged_claims':[]}
    current_hash=candidate_hash(candidate);claim_ids={c['id'] for c in candidate.get('claims',[])}
    for entry in registry['entries']:
        if not isinstance(entry,dict):return _pending(candidate,'后续审查登记结构无法核验。')
        if entry.get('pdf_sha256')!=candidate.get('pdf_sha256') or entry.get('candidate_content_sha256')!=current_hash:continue
        try:
            status=entry.get('status');_require(status in {'pending','changes_required'},'Review updates cannot grant approval')
            targets=entry.get('affected_claim_ids');_require(isinstance(targets,list) and all(isinstance(v,str) and v in claim_ids for v in targets) and len(targets)==len(set(targets)),'Review update target claims differ')
            stamp=datetime.fromisoformat(entry['recorded_at'].replace('Z','+00:00'));_require(stamp.tzinfo is not None,'Review update time must include timezone')
            review=None;adjudication={};summary=None
            if status=='changes_required':
                review=_file(entry['review'],root);summary=validate_semantic_review(candidate,review,page_count=page_count)
                _require(not summary['admission_allowed'] and summary['status'] in {'changes_required','rejected'},'Review update must contain concrete unresolved findings')
                flagged={v['claim_id'] for v in review['claims'] if v['decision']!='accept' or any(i['severity']=='blocking' for i in v['issues'])}
                _require(flagged<=set(targets),'Review update omits an unresolved reviewed claim')
                if entry.get('adjudication'):
                    adjudication=_file(entry['adjudication'],root)
                    _require(adjudication.get('pdf_sha256')==candidate['pdf_sha256'],'Adjudication PDF identity differs')
                    items=adjudication.get('items',[]);_require(isinstance(items,list),'Adjudication issues missing')
                    _require({v.get('claim_id') for v in items}==set(targets),'Adjudication does not cover all update targets')
            by_claim={v['claim_id']:v for v in review['claims']} if review else {}
            adjudicated={v['claim_id']:v for v in adjudication.get('items',[])}
            for ident in targets:
                issues=[{key:issue.get(key) for key in ('field','code','reason')} for issue in by_claim.get(ident,{}).get('issues',[]) if issue.get('severity')=='blocking']
                context=adjudicated.get(ident,{})
                if context.get('reason'):issues.append({'field':'context','code':context.get('verdict','context_adjudication'),'reason':context['reason']})
                if not issues:issues=[{'field':'review','code':'followup_pending','reason':entry.get('reason','后续核对尚未完成。')}]
                page=context.get('original_page');quotes=[]
                if isinstance(page,int) and not isinstance(page,bool) and page>0 and (page_count is None or page<=page_count):
                    quotes=[{'physical_page':page,'quote':quote} for quote in context.get('quotes',[]) if isinstance(quote,str) and quote.strip()]
                # A newer pending note cannot conceal an already registered failure.
                previous=result['claims'].get(ident)
                first_stamp=min(stamp,datetime.fromisoformat(previous['first_recorded_at'])) if previous else stamp
                if previous and previous['status']=='changes_required' and status=='pending':
                    previous['first_recorded_at']=first_stamp.isoformat()
                    continue
                result['claims'][ident]={'status':status,'label':'后续核对待修订' if status=='changes_required' else '后续独立核对中','issues':issues,'context_quotes':quotes,'recorded_at':entry['recorded_at'],'first_recorded_at':first_stamp.isoformat()}
            result['events'].append({'status':status,'recorded_at':entry['recorded_at'],'affected_claims':len(targets),'notice':entry.get('reason','后续审查问题仍待处理。')})
        except (OSError,ValueError,KeyError,TypeError):
            return _pending(candidate,'本版后续审查或裁决记录的绑定、范围或完整性校验未通过。')
    if result['events']:
        failed=any(v['status']=='changes_required' for v in result['claims'].values())
        result['report']={'status':'changes_required' if failed else 'pending','label':'后续复核有未解决问题' if failed else '后续独立核对中','affected_claims':len(result['claims']),'integrity_valid':True,'notice':'原事实与原核对记录保留；后续问题未解决，不能把本报告视为全面复核通过。'}
        result['not_flagged_claims']=sorted(claim_ids-set(result['claims']))
    return result
