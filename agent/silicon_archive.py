"""Evidence-preserving silicon statement archive. No market synthesis or observation promotion."""
import csv
from datetime import date
import hashlib
import html
import json
from pathlib import Path
import re
import uuid
from .storage import AnalysisStore, NAMESPACE, ROOT, canonical, digest_file, project_path
from .fundamentals import decimal_value

from .commodities import COMMODITIES

TYPES=('reported_observation','statistical_estimate','forecast','author_view')
DIMS=('region','grade','original_source','method','sample','frequency')
VIEW_KINDS={'state_assessment','trend_expectation','price_expectation','strategy','risk_condition','unspecified'}
DIRECTIONS={'up','down','range','neutral','conditional','unspecified'}
def norm(text): return re.sub(r'\s+','',text)
def number_tokens(text):
    # A hyphen immediately following a number is a range separator, not the next number's sign.
    text=text.replace('−','-').replace('－','-').replace('﹣','-').replace('＋','+')
    text=re.sub(r'(?<=\d)[-－–—~至](?=[+-]?\d)',' RANGE ',text.replace(',',''))
    return re.findall(r'(?<![\d.])[+-]?\d+(?:\.\d+)?',text)

def has_number(value,text):
    return any(decimal_value(token)==decimal_value(value) for token in number_tokens(text))

def iso(value):
    if value is not None: date.fromisoformat(value)
    return value

def validate_record(record,pdf):
    r=dict(record)
    for key in ('id','source_sha256','commodity','record_type','metric'):
        if not isinstance(r.get(key),str) or not r[key].strip(): raise ValueError('Required explicit '+key)
    if r['record_type'] not in TYPES or r['commodity'] not in COMMODITIES: raise ValueError('Unsupported record type or commodity')
    if not re.fullmatch('[a-f0-9]{64}',r['source_sha256']): raise ValueError('Invalid source SHA')
    if r.get('source_consistency') not in {'report_consistent','needs_review'}: raise ValueError('Explicit report consistency status required')
    if r.get('report_publisher') is None:
        if r['source_consistency']=='report_consistent': raise ValueError('Unknown report institution remains needs_review')
    elif not isinstance(r['report_publisher'],str) or not r['report_publisher'].strip(): raise ValueError('Invalid report institution')
    if r.get('subject') is not None and (not isinstance(r['subject'],str) or not r['subject'].strip()): raise ValueError('subject is actual object literal string or null')
    applicability=r.get('dimension_applicability',{})
    for key,value in applicability.items():
        if key not in DIMS or value not in {'applicable','not_applicable'}: raise ValueError('Invalid dimension applicability')
        if value=='not_applicable' and not r.get('dimension_applicability_reason',{}).get(key): raise ValueError('Not-applicable dimension requires explicit rationale')
    dimensions=r.get('dimensions')
    if not isinstance(dimensions,dict) or any(k not in dimensions for k in DIMS): raise ValueError('All six dimensions must be explicit, unknown=null')
    if any(v is not None and (not isinstance(v,str) or not v.strip()) for v in dimensions.values()): raise ValueError('Dimensions must be strings or null')
    for key in ('report_date','statistical_period_start','statistical_period_end','formation_date','horizon_start','horizon_end','catalog_date'): iso(r.get(key))
    r.setdefault('date_conflict',r['report_date']!=r['catalog_date'] if r.get('report_date') and r.get('catalog_date') else None)
    for start,end in (('statistical_period_start','statistical_period_end'),('horizon_start','horizon_end')):
        if r.get(start) and r.get(end) and r[start]>r[end]: raise ValueError('Inverted period')
    evidence=r.get('evidence')
    if not isinstance(evidence,list) or not evidence: raise ValueError('Direct source evidence required')
    quotes=[]
    for e in evidence:
        page=e.get('physical_page')
        if isinstance(page,bool) or not isinstance(page,int) or not 1<=page<=len(pdf): raise ValueError('Invalid original physical page')
        quote=e.get('quote')
        if not isinstance(quote,str) or not quote.strip(): raise ValueError('Literal quote/readout required')
        if e.get('method')=='native_quote':
            if norm(quote) not in norm(pdf[page-1].get_text()): raise ValueError('Quote absent from original physical page')
        elif e.get('method')=='visual_readout':
            box=e.get('bbox')
            if not isinstance(box,list) or len(box)!=4 or any(isinstance(x,bool) or not isinstance(x,(int,float)) or not 0<=x<=1 for x in box) or box[0]>=box[2] or box[1]>=box[3]: raise ValueError('Visual readout requires a bounded normalized bbox')
            if any(r.get(k) is not None for k in ('value','range_low','range_high','value_lower','value_upper')) and not e.get('exact_label'): raise ValueError('Visual numeric value requires explicit exact_label, never an unlabeled curve estimate')
        else: raise ValueError('Unknown evidence method')
        quotes.append(quote)
    joined=norm(' '.join(quotes))
    if r['record_type']=='author_view':
        if r.get('view_kind','unspecified') not in VIEW_KINDS: raise ValueError('Unknown view_kind')
        if r.get('value') is not None: raise ValueError('Author view cannot masquerade as numeric observation')
        if not r.get('target_variable') or r.get('direction') not in DIRECTIONS: raise ValueError('View requires target variable and explicit direction/unspecified')
        if r['direction']!='unspecified' and not r.get('direction_literal'): raise ValueError('Directional view requires original direction literal')
        for key in ('direction_literal','horizon_literal','conditions_literal','drivers_literal'):
            if r.get(key) and norm(r[key]) not in joined: raise ValueError('View '+key+' absent from its evidence')
    elif r.get('value') is not None:
        value=decimal_value(r['value']); r['value']=str(value)
        if r.get('unit') is None:
            if r['source_consistency']=='report_consistent': raise ValueError('Report-consistent numeric unit required; unknown unit remains needs_review')
        elif not isinstance(r['unit'],str) or not r['unit'].strip(): raise ValueError('Unit must be explicit string or null')
        literal=str(r.get('raw_value',r['value'])).replace(',','')
        # Financial raw precision remains present; no implicit conversion here.
        if decimal_value(literal)!=value: raise ValueError('Raw/standard numeric mismatch; use original unit/value')
        if not has_number(literal,' '.join(quotes)): raise ValueError('Numeric literal absent from evidence')
    for bound in ('range_low','range_high','value_lower','value_upper'):
        if r.get(bound) is not None:
            r[bound]=str(decimal_value(r[bound]))
            if not has_number(r[bound],' '.join(quotes)): raise ValueError('Range bound absent from evidence')
    if r['source_consistency']=='report_consistent' and any(r.get(k) is not None for k in ('value','range_low','range_high','value_lower','value_upper')) and not r.get('unit'): raise ValueError('Report-consistent numbers/bounds require a unit; unknown remains needs_review')
    if r.get('range_low') is not None and r.get('range_high') is not None and decimal_value(r['range_low'])>decimal_value(r['range_high']): raise ValueError('Inverted numerical range')
    return r

def comparison(r):
    missing=[k for k in DIMS if r['dimensions'].get(k) is None and r.get('dimension_applicability',{}).get(k)!='not_applicable']
    if not r.get('subject'): missing.append('subject')
    if not r.get('report_publisher'): missing.append('report_publisher')
    if r['record_type']=='author_view':
        missing += [k for k in ('target_variable','horizon_start','horizon_end') if r.get(k) is None]
        if r.get('direction')=='unspecified': missing.append('direction')
    else: missing += [k for k in ('unit','statistical_period_start','statistical_period_end') if r.get(k) is None]
    if r['source_consistency']!='report_consistent': missing.append('source_consistency')
    identity={'commodity':r['commodity'],'subject':r.get('subject'),'dimension_applicability':r.get('dimension_applicability',{}),'record_type':r['record_type'],'metric':r['metric'],'dimensions':r['dimensions'],'unit':r.get('unit'),'target_variable':r.get('target_variable'),'contract':r.get('target_contract',r.get('contract')),'view_kind':r.get('view_kind','unspecified') if r['record_type']=='author_view' else None,'horizon_start':r.get('horizon_start') if r['record_type']=='author_view' else None,'horizon_end':r.get('horizon_end') if r['record_type']=='author_view' else None}
    # Unknowns are never collapsed into a comparable group, including across reports.
    key='unresolved:'+r['source_sha256']+':'+r['id'] if missing else 'identity:'+hashlib.sha256(canonical(identity).encode()).hexdigest()
    return ('review_required' if missing else 'compatible_identity'),key,missing

class SiliconArchive(AnalysisStore):
    def import_records(self,records,*,apply=False):
        import pymupdf
        from psycopg.types.json import Jsonb
        result=[];pdfs={}
        class Rollback(Exception): pass
        try:
            with self.session() as con:
                for original in records:
                    sha=original.get('source_sha256');
                    if sha not in pdfs:
                        row=con.execute('SELECT file_path FROM ima_reports.catalog WHERE sha256=%s AND file_path IS NOT NULL LIMIT 1',(sha,)).fetchone()
                        if not row: raise ValueError('Source SHA has no original catalog file')
                        path=project_path(row['file_path'])
                        if digest_file(path)!=sha: raise ValueError('Original PDF SHA mismatch')
                        pdfs[sha]=pymupdf.open(path)
                    r=validate_record(original,pdfs[sha]); status,key,missing=comparison(r)
                    digest=hashlib.sha256(canonical(r).encode()).hexdigest(); ident=uuid.uuid5(NAMESPACE,'silicon-archive:'+digest)
                    con.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',('silicon-archive:'+sha+':'+r['id'],))
                    old=con.execute('SELECT id,version FROM ima_reports.analysis_silicon_archive WHERE fingerprint=%s',(digest,)).fetchone()
                    if old: result.append({'id':str(old['id']),'version':old['version'],'reused':True});continue
                    version=con.execute('SELECT coalesce(max(version),0)+1 AS n FROM ima_reports.analysis_silicon_archive WHERE source_sha256=%s AND external_id=%s',(sha,r['id'])).fetchone()['n']
                    con.execute('''INSERT INTO ima_reports.analysis_silicon_archive(id,source_sha256,external_id,version,fingerprint,record_type,commodity,metric,report_publisher,report_date,value,unit,statistical_period_start,statistical_period_end,source_consistency,comparability_status,comparability_key,payload) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',(ident,sha,r['id'],version,digest,r['record_type'],r['commodity'],r['metric'],r.get('report_publisher'),r.get('report_date'),r.get('value'),r.get('unit'),r.get('statistical_period_start'),r.get('statistical_period_end'),r['source_consistency'],status,key,Jsonb({**r,'comparability_missing':missing})))
                    result.append({'id':str(ident),'version':version,'reused':False,'comparability_status':status})
                if not apply: raise Rollback()
        except Rollback: pass
        finally:
            for pdf in pdfs.values():pdf.close()
        return {'applied':apply,'records':result}
    def records(self,*,commodity=None,record_type=None):
        with self.session() as con:
            rows=con.execute('''WITH latest AS(SELECT *,row_number() OVER(PARTITION BY source_sha256,external_id ORDER BY version DESC) AS rank FROM ima_reports.analysis_silicon_archive) SELECT * FROM latest WHERE rank=1 AND (%s::text IS NULL OR commodity=%s) AND (%s::text IS NULL OR record_type=%s) ORDER BY report_date,source_sha256,external_id''',(commodity,commodity,record_type,record_type)).fetchall()
        return json.loads(canonical(rows))
    def export(self,directory,*,commodity=None,record_type=None):
        from .silicon_archive_export import export_archive
        return export_archive(self,directory,commodity=commodity,record_type=record_type)

def main(argv=None):
    import argparse
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest='command',required=True)
    imp=sub.add_parser('import');imp.add_argument('jsonl');imp.add_argument('--apply',action='store_true')
    exp=sub.add_parser('export');exp.add_argument('directory');exp.add_argument('--commodity',choices=list(COMMODITIES));exp.add_argument('--type',choices=TYPES)
    a=p.parse_args(argv);store=SiliconArchive();store.migrate()
    if a.command=='import':result=store.import_records([json.loads(line) for line in project_path(a.jsonl).read_text().splitlines() if line.strip()],apply=a.apply)
    else:result=store.export(a.directory,commodity=a.commodity,record_type=a.type)
    print(json.dumps(result,ensure_ascii=False,default=str))
if __name__=='__main__':main()
