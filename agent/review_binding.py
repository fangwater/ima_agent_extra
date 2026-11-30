"""Bind executed source review to exact current claims/evidence/chart identities."""
import copy
import hashlib
import json

SOURCE_VERSION='claims-charts-v5'
LEGACY_VERSION='claims-v4'

def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def source_view(prepared,analysis,version=SOURCE_VERSION):
    content={'pages':[{'page_number':p['page_number'],'text':p['text'],'image_sha256':p.get('image_sha256')} for p in prepared['pages']],
        'evidence':copy.deepcopy(analysis['evidence']),
        'claims':[{k:copy.deepcopy(v) for k,v in c.items() if k not in ('status','review_notes')} for c in analysis['claims']]}
    if version==SOURCE_VERSION:
        content['charts']=[{k:copy.deepcopy(v) for k,v in c.items() if k not in ('identity_status','identity_review')} for c in analysis.get('charts',[])]
    return content

def _inverse(value,prefix,top=False):
    if isinstance(value,list):return [_inverse(x,prefix) for x in value]
    if not isinstance(value,dict):return value
    result={}
    for key,child in value.items():
        if key=='id' and top or key in ('claim_id','chart_id'):
            result[key]=child[len(prefix):] if isinstance(child,str) and child.startswith(prefix) else child
        elif (key=='evidence_ids' or key.endswith('_evidence_ids') or key=='claim_ids' or key.endswith('_claim_ids') or key=='chart_ids' or key.endswith('_chart_ids')) and isinstance(child,list):
            result[key]=[x[len(prefix):] if isinstance(x,str) and x.startswith(prefix) else x for x in child]
        else:result[key]=_inverse(child,prefix)
    return result

def validate_review_binding(prepared,analysis):
    """Legacy unbound stored snapshots are handled by storage's immutable guard."""
    if analysis['provenance'].get('mode')!='codex_cli':return True
    provenance=analysis['provenance'];main=provenance['reviewer_record']
    if main.get('status')!='reviewed':return True
    def check(p,a,record):
        expected=record.get('source_content_fingerprint')
        if not expected:return False
        version=record.get('source_content_version',LEGACY_VERSION)
        if version not in (SOURCE_VERSION,LEGACY_VERSION):raise ValueError('Unknown source review binding version')
        actual=source_view(p,a,version)
        if fingerprint(actual)!=expected:raise ValueError('Current claim/evidence/chart content differs from executed source review')
        snapshot=record.get('source_content_snapshot')
        if snapshot is not None and (fingerprint(snapshot)!=expected or snapshot!=actual):raise ValueError('Source review snapshot differs from current content')
        if version==SOURCE_VERSION:
            decisions=record.get('claim_decisions',[]);by_id={d['claim_id']:d['decision'] for d in decisions}
            if len(by_id)!=len(decisions) or set(by_id)!={c['id'] for c in a['claims']}:raise ValueError('Source decisions do not cover current claims')
            if any(c['status']=='verified' and by_id[c['id']]!='verified' for c in a['claims']):raise ValueError('Verified claim was not approved by its executed review')
            identity_decisions=record.get('chart_identity_decisions',[]);identities={d['chart_id']:d for d in identity_decisions}
            if len(identities)!=len(identity_decisions) or set(identities)!={c['id'] for c in a.get('charts',[])}:raise ValueError('Source review does not cover current chart identities')
            for chart in a.get('charts',[]):
                if chart.get('identity_status')=='verified' and identities[chart['id']]['decision']!='verified':raise ValueError('Chart identity was not approved by its executed review')
        return True
    chunks=provenance.get('chunk_records')
    v5=main.get('source_content_version')==SOURCE_VERSION or any(c.get('reviewer_record',{}).get('source_content_version')==SOURCE_VERSION for c in (chunks or []))
    if v5:
        support=provenance.get('summary_support',{})
        if main.get('summary_supported') is True and (support.get('status')!='supported' or support.get('summary_fingerprint')!=fingerprint(analysis['summary'])):raise ValueError('Current summary differs from its actual support approval')
        if support.get('mode')=='verified_claim_digest':
            by_id={c['id']:c for c in analysis['claims']}
            if main.get('summary_supported') is not False:raise ValueError('Reviewed-claim digest cannot claim summary support approval')
            for point in analysis['summary'].get('points',[]):
                ids=point.get('claim_ids',[])
                claim=by_id.get(ids[0]) if len(ids)==1 else None
                if not claim or claim['status']!='verified' or point.get('text')!=claim['text'] or point.get('evidence_ids')!=claim['evidence_ids']:raise ValueError('Reviewed-claim digest must copy exact verified text and evidence')
    if not chunks:
        numbers={p['page_number'] for p in main.get('input_assets',[])}
        subset={**prepared,'pages':[p for p in prepared['pages'] if not numbers or p['page_number'] in numbers]}
        if numbers and any(p['page_number'] not in numbers and p['status']!='not_reviewed' for p in analysis['page_coverage']):raise ValueError('Coverage marks pages outside executed source review as read')
        return check(subset,analysis,main)
    prefixes=tuple(f'b{i+1:04d}_' for i in range(len(chunks)))
    for key in ('evidence','claims','charts'):
        if any(sum(x['id'].startswith(prefix) for prefix in prefixes)!=1 for x in analysis.get(key,[])):raise ValueError('Current object has no unique executed chunk ownership')
    for index,chunk in enumerate(chunks):
        prefix=f'b{index+1:04d}_';record=chunk['reviewer_record']
        numbers={p['page_number'] for p in record.get('input_assets',chunk.get('input_assets',[]))}
        subset={**prepared,'pages':[p for p in prepared['pages'] if p['page_number'] in numbers]}
        current={key:[_inverse(x,prefix,top=True) for x in analysis.get(key,[]) if x['id'].startswith(prefix)] for key in ('evidence','claims','charts')}
        if not check(subset,current,record):return False
    return True
