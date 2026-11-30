"""Reject ungrounded, malformed or incorrectly attributed analysis sidecars."""
import math
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from .paths import ROOT, local_path, sha256

class AnalysisValidationError(ValueError):
    pass

def _require(test, message):
    if not test:
        raise AnalysisValidationError(message)

def _bbox(value):
    _require(isinstance(value, list) and len(value) == 4, 'Evidence bbox must have four numbers')
    _require(all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in value), 'Invalid bbox number')
    _require(0 <= value[0] < value[2] <= 1 and 0 <= value[1] < value[3] <= 1, 'BBox leaves display page')

def _norm(text):
    return re.sub(r'\s+', '', text)

def validate_analysis(prepared, analysis, root=ROOT, verify_assets=True):
    _require(isinstance(analysis,dict) and isinstance(prepared,dict), 'Analysis and prepared documents must be objects')
    _require(analysis.get('schema_version') == '1.0', 'Unsupported analysis schema')
    _require(analysis.get('sha256') == prepared.get('sha256'), 'Analysis SHA does not match PDF')
    _require(analysis.get('status') in {'partial','complete'}, 'Invalid document analysis status')
    for key in ['provenance','page_coverage','evidence','claims','summary','charts']:
        _require(key in analysis, 'Missing required field: ' + key)
    for key in ['page_coverage','evidence','claims','charts']:
        _require(isinstance(analysis[key],list) and all(isinstance(x,dict) for x in analysis[key]), key + ' must be an object list')
    _require(isinstance(analysis['summary'],dict) and isinstance(analysis['provenance'],dict), 'Summary and provenance must be objects')
    prov = analysis['provenance']
    registration=prov.get('mode')=='source_registration'
    _require(prov.get('mode') in {'agent_assisted','api','codex_cli','source_registration'}, 'Unknown analysis provenance mode')
    if registration:
        _require(analysis['status']=='partial' and not any(analysis[key] for key in ['evidence','claims','charts']), 'Source registration cannot contain semantic records or claim completeness')
        _require(prov.get('model_calls')==0 and prov.get('semantic_analysis_performed') is False and all(prov.get(key) is None for key in ['extractor_model','reviewer_model','prompt_version']), 'Source registration cannot claim model analysis')
        _require(prov.get('registration_version')=='report-digest-source-registration-v1', 'Unknown source registration version')
        _require(analysis['summary']=={'open_items':['Source registered only; PDF semantic extraction and independent review have not run.']}, 'Source registration cannot contain inferred summary')
        _require(all(page.get('status')=='not_reviewed' for page in analysis['page_coverage']) and prov.get('reviewer_record',{}).get('status')=='pending', 'Source registration cannot claim reviewed pages')
    else:
        _require(all(prov.get(k) for k in ['extractor_model','reviewer_model','prompt_version']), 'Incomplete provenance')
    record = prov.get('reviewer_record', {})
    _require(isinstance(record,dict), 'Reviewer record must be an object')
    _require(record.get('status') in {'pending','reviewed'}, 'Explicit reviewer_record required')
    pages = {p['page_number']: p for p in prepared['pages']}
    expected=set(prepared.get('chunk',{}).get('physical_page_numbers',range(1,prepared['page_count']+1)))
    _require(set(pages) == expected and expected <= set(range(1,prepared['page_count']+1)), 'Prepared physical pages are incomplete')
    if verify_assets:
        _require(sha256(local_path(prepared['pdf_path'],root)) == prepared['sha256'], 'Source PDF changed')
        for page in pages.values():
            for asset in page.get('assets', []):
                _require(sha256(local_path(asset['path'],root)) == asset['sha256'], 'Prepared asset checksum mismatch')
    coverage = analysis['page_coverage']
    _require(len(coverage) == len(pages) and {p['page_number'] for p in coverage} == set(pages), 'Coverage must register every physical page once')
    _require(all(p.get('status') in {'reviewed','partial','not_reviewed'} for p in coverage), 'Invalid page coverage status')
    if analysis['status'] == 'complete':
        _require(all(p['status']=='reviewed' and not p.get('open_items') for p in coverage), 'Complete analysis has unresolved pages')
        _require(record['status']=='reviewed', 'Complete analysis requires executed review')
        _require(not analysis['summary'].get('open_items'), 'Complete analysis has unresolved summary items')
    evidence = {}
    for item in analysis['evidence']:
        ident = item.get('id')
        _require(isinstance(ident,str) and ident and ident not in evidence, 'Missing or duplicate evidence ID')
        page = pages.get(item.get('page_number'))
        _require(page is not None, 'Evidence references absent physical page')
        _bbox(item.get('bbox'))
        method = item.get('method')
        _require(method in {'native_text','visual'}, 'Unknown evidence method')
        _require(isinstance(item.get('quote'),str) and bool(item['quote'].strip()), 'Evidence quote/readout required')
        if method == 'native_text':
            if item.get('quote_resolution') == 'exact_native_block_v1':
                block=next((b for b in page.get('blocks',[]) if b['id']==item.get('block_id')),None)
                _require(block is not None and _norm(item['quote'])==_norm(block['text']), 'Native evidence does not match its exact block ID')
                _require(item['bbox']==block['bbox'], 'Native evidence bbox differs from its exact block')
            else:
                _require(_norm(item['quote']) in _norm(page['text']), 'Native quote not found on referenced page')
        else:
            _require(item.get('image_path') == page['image_path'] and item.get('image_sha256') == page['image_sha256'], 'Visual evidence image fingerprint mismatch')
        if method == 'native_text':
            matching = [b for b in page.get('blocks', []) if _norm(item['quote']) in _norm(b['text'])]
            if matching:
                box = item['bbox']
                _require(any(max(box[0],b['bbox'][0]) < min(box[2],b['bbox'][2]) and max(box[1],b['bbox'][1]) < min(box[3],b['bbox'][3]) for b in matching), 'Native quote bbox misses its text block')
        evidence[ident] = item
    claims = {}
    for claim in analysis['claims']:
        ident = claim.get('id')
        _require(isinstance(ident,str) and ident and ident not in claims, 'Missing or duplicate claim ID')
        _require(claim.get('kind') in {'observation','estimate','forecast','viewpoint','event','derived_inference'}, 'Unknown claim kind')
        _require(claim.get('status') in {'candidate','review_required','verified'}, 'Invalid claim status')
        _require(bool(claim.get('text')), 'Claim text required')
        _require(isinstance(claim.get('evidence_ids'),list) and claim['evidence_ids'] and all(isinstance(x,str) for x in claim['evidence_ids']) and set(claim['evidence_ids']) <= evidence.keys(), 'Claim has unresolved evidence')
        if claim.get('value') is not None:
            _require(isinstance(claim['value'], str), 'Numeric claim value must be decimal string')
            try:
                _require(Decimal(claim['value']).is_finite(), 'Numeric value must be finite')
            except InvalidOperation as exc:
                raise AnalysisValidationError('Invalid decimal claim value') from exc
        for field in ['unit','period_start','period_end','scope','metric','source']:
            _require(claim.get(field) is None or isinstance(claim[field],str), 'Claim ' + field + ' must be string or null')
        if claim['status'] == 'verified':
            _require(record['status']=='reviewed' and ident in record.get('reviewed_claim_ids', []), 'Verified claim lacks executed review record')
        claims[ident] = claim
    _require(set(record.get('reviewed_claim_ids', [])) <= claims.keys(), 'Reviewer record references unknown claims')
    for item in analysis['summary'].get('points', []) + analysis['summary'].get('risks', []):
        _require(bool(item.get('text')), 'Summary item text required')
        refs = item.get('evidence_ids', [])
        crefs = item.get('claim_ids', [])
        _require(bool(refs or crefs), 'Summary item lacks evidence')
        _require(set(refs) <= evidence.keys() and set(crefs) <= claims.keys(), 'Summary references missing evidence or claim')
        _require(all(claims[c]['status']=='verified' for c in crefs), 'Summary claim reference is unverified')
    chart_ids = set()
    for chart in analysis['charts']:
        _require(chart.get('id') and chart['id'] not in chart_ids, 'Duplicate or missing chart ID')
        chart_ids.add(chart['id'])
        _require(chart.get('page_number') in pages, 'Chart references absent physical page')
        _bbox(chart.get('bbox'))
        _require(chart.get('evidence_ids') and set(chart['evidence_ids']) <= evidence.keys(), 'Chart evidence is unresolved')
        _require(any(evidence[e]['page_number']==chart['page_number'] for e in chart['evidence_ids']), 'Chart needs evidence on its own physical page')
        for key in ('institution','source','publisher','dataset','raw_source'):
            if key in chart:_require(chart[key] is None or isinstance(chart[key],str) and bool(chart[key].strip()),'Chart identity field must be nonempty string or null')
        for key in ('identity_evidence_ids',):
            if key in chart:_require(isinstance(chart[key],list) and set(chart[key]) <= evidence.keys() and all(evidence[e]['page_number']==chart['page_number'] for e in chart[key]), 'Chart identity evidence is unresolved or on another page')
        for series in chart.get('series',[]):
            if isinstance(series,dict):_require(isinstance(series.get('evidence_ids',[]),list) and set(series.get('evidence_ids',[])) <= evidence.keys() and all(evidence[e]['page_number']==chart['page_number'] for e in series.get('evidence_ids',[])), 'Series identity evidence is unresolved or on another page')
        if analysis['status']=='complete':
            _require(chart.get('numeric_status') not in {'unreadable','review_required'}, 'Complete analysis has unresolved charts')
        _require(chart.get('numeric_status') in {'exact_labels','qualitative_only','digitized_estimate','unreadable','review_required'}, 'Invalid chart numeric status')
    from .review_binding import validate_review_binding
    try:
        bound=validate_review_binding(prepared,analysis)
        if prov.get('mode')=='codex_cli' and record.get('status')=='reviewed' and prov.get('prompt_version','').startswith('engineering-5'):_require(bound,'Executed v5 source review binding required')
    except ValueError as exc:raise AnalysisValidationError(str(exc)) from exc
    return {'valid': True, 'pages': len(pages), 'evidence': len(evidence), 'claims': len(claims), 'charts': len(chart_ids), 'status': analysis['status']}

def merge_document(prepared, analysis, root=ROOT):
    validate_analysis(prepared, analysis, root)
    return {**prepared, **analysis, 'pages': prepared['pages']}
