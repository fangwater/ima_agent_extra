"""Reviewed exact identity reuse; titles alone never publish a mapping."""
import hashlib
import json
import re
import uuid
from .storage import AnalysisStore, NAMESPACE, canonical
from .fundamentals import FundamentalsStore, _required

IDENTITY_FIELDS=('publisher','dataset','subject','metric_code','unit','scope','frequency','method','legends')
def mapping_identity(value):
    result={k:value.get(k) for k in IDENTITY_FIELDS}
    for k,v in result.items():
        if k=='legends':
            if not isinstance(v,list) or not v or any(not isinstance(x,str) or not x.strip() for x in v): raise ValueError('Explicit ordered legend identity required')
        else: _required(v,'chart mapping '+k)
    return result

def signature(value): return hashlib.sha256(canonical(mapping_identity(value)).encode()).hexdigest()

class ChartRegistry(AnalysisStore):
    @staticmethod
    def _check_bindings(con, chart_code, chart_version, series_ids, legends):
        # A mapping covers the complete template, never an implicit subset.
        # Lock parent first: FK inserts into bindings must wait while this review commits.
        template=con.execute('SELECT code FROM ima_reports.analysis_chart_templates WHERE code=%s AND version=%s FOR UPDATE',(chart_code,chart_version)).fetchone()
        if not template: raise ValueError('Unknown chart template')
        rows=con.execute('SELECT series_id,label FROM ima_reports.analysis_chart_bindings WHERE chart_code=%s AND chart_version=%s FOR UPDATE',(chart_code,chart_version)).fetchall()
        expected=[(str(uuid.UUID(str(sid))),label) for sid,label in zip(series_ids,legends)]
        actual=[(str(r['series_id']),r['label']) for r in rows]
        if len(expected)!=len(set(expected)) or sorted(expected)!=sorted(actual):
            raise ValueError('Registry mapping must exactly match all template series and legend bindings')
    def approve(self, identity, chart_code, chart_version, series_ids, *, actor, reason):
        from psycopg.types.json import Jsonb
        _required(actor,'actor'); _required(reason,'reason'); ident=mapping_identity(identity); sig=signature(ident)
        if len(series_ids)!=len(ident['legends']): raise ValueError('Each ordered legend needs an explicit series')
        with self.session() as con:
            self._check_bindings(con,chart_code,chart_version,series_ids,ident['legends'])
            for sid in series_ids:
                row=con.execute('SELECT metric_code,unit,dimensions,source FROM ima_reports.analysis_series WHERE id=%s',(sid,)).fetchone()
                if not row: raise ValueError('Unknown series')
                if (row['metric_code']!=ident['metric_code'] or row['unit']!=ident['unit'] or any(row['dimensions'].get(k)!=ident[k] for k in ('subject','scope','frequency','method')) or any(row['source'].get(k)!=ident[k] for k in ('publisher','dataset'))): raise ValueError('Mapping identity differs from bound series')
            con.execute('INSERT INTO ima_reports.analysis_chart_mapping_registry(signature,identity,chart_code,chart_version,series_ids,actor,reason) VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',(sig,Jsonb(ident),chart_code,chart_version,Jsonb(series_ids),actor,reason))
            row=con.execute('SELECT chart_code,chart_version,series_ids FROM ima_reports.analysis_chart_mapping_registry WHERE signature=%s',(sig,)).fetchone()
            if row!={'chart_code':chart_code,'chart_version':chart_version,'series_ids':series_ids}: raise ValueError('Reviewed identity immutable; conflicting mapping needs review')
        return sig
    def reuse(self, report_chart_id, identity):
        from psycopg.types.json import Jsonb
        sig=signature(identity)
        with self.session() as con:
            row=con.execute('SELECT * FROM ima_reports.analysis_chart_mapping_registry WHERE signature=%s',(sig,)).fetchone()
            if not row: return {'status':'review_required','reason':'No exact reviewed identity match'}
            self._check_bindings(con,row['chart_code'],row['chart_version'],row['series_ids'],row['identity']['legends'])
            chart=con.execute('SELECT payload FROM ima_reports.analysis_report_charts WHERE id=%s',(report_chart_id,)).fetchone()
            if not chart: raise ValueError('Unknown report chart instance')
            # Caller must supply source-extracted structured identity, retained in instance.
            if chart['payload'].get('mapping_identity') != mapping_identity(identity):
                return {'status':'review_required','reason':'Instance lacks matching extracted identity'}
            FundamentalsStore(con).match_report_chart(report_chart_id,row['chart_code'],row['chart_version'],rationale='Exact independently reviewed registry identity '+sig,status='verified')
            receipt={'status':'reused','chart_code':row['chart_code'],'version':row['chart_version'],'series_ids':row['series_ids'],'notice':'Mapping only; observations require independently reviewed claim/date/value evidence.'}
            con.execute('INSERT INTO ima_reports.analysis_chart_reuse_receipts(report_chart_id,signature,status,receipt) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',(report_chart_id,sig,'reused',Jsonb(receipt)))
            return receipt

def paragraph_candidates(document):
    """Find numeric source paragraphs and link overlapping existing claims.

    No date inference or automatic numeric promotion. This runs without a model.
    """
    result=[]
    for page in document.get('pages',[]):
        for paragraph in re.split(r'\n\s*\n|(?<=[。；])',page.get('text_body',page.get('text',''))):
            if not re.search(r'\d[\d,.]*\s*(?:万吨|吨|美元|元|%|％|万桶)',paragraph): continue
            if not any(k in paragraph for k in ('库存','价格','产量','进口','出口','开工','需求','供应')): continue
            linked=[c['id'] for c in document.get('claims',[]) if c.get('text') and (c['text'] in paragraph or paragraph.strip() in c['text'])]
            result.append({'id':'paragraph:'+hashlib.sha256((str(page.get('page_number'))+paragraph).encode()).hexdigest()[:20],'page_number':page.get('page_number'),'quote':paragraph.strip(),'claim_ids':linked,'status':'review_required','reason':'Resolve metric/scope/source/statistical period; no report-date substitution'})
    return result

class ChartFamilyRegistry(AnalysisStore):
    """Report-level visual identity, independent from numeric series approval."""
    def approve_family(self, code, identity, *, actor, reason, version=1):
        from psycopg.types.json import Jsonb
        for key in ('institution','title','source','legend'): _required(identity.get(key),'family.'+key)
        _required(actor,'actor'); _required(reason,'reason')
        with self.session() as con:
            con.execute('INSERT INTO ima_reports.analysis_chart_families(code,version,identity,actor,reason) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',(code,version,Jsonb(identity),actor,reason))
            row=con.execute('SELECT version,identity FROM ima_reports.analysis_chart_families WHERE code=%s',(code,)).fetchone()
            if row!={'version':version,'identity':identity}: raise ValueError('Immutable family identity; use new code for changes')
        return code
    def link(self, family_code, report_chart_id, *, rationale):
        _required(rationale,'rationale')
        with self.session() as con:
            con.execute("INSERT INTO ima_reports.analysis_chart_family_instances(family_code,report_chart_id,status,rationale) VALUES(%s,%s,'approved_family_only',%s) ON CONFLICT DO NOTHING",(family_code,report_chart_id,rationale))
        return {'family_code':family_code,'report_chart_id':str(report_chart_id),'status':'approved_family_only','numeric_mapping_approved':False}
