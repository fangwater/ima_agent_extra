"""Idempotent evidence-constrained domain hooks after a normal run is committed.

No number/date promotion, model calls or source-payload mutation occurs here.
"""
import json
import uuid
from .storage import AnalysisStore, NAMESPACE, canonical
from .chart_registry import ChartRegistry, ChartFamilyRegistry, mapping_identity, paragraph_candidates
from .taxonomy import TaxonomyStore

def family_identity(chart, document):
    """Extract literals only. Known CCB source-line split is explicit, not a guess."""
    title=(chart.get('title') or '').strip(); source=(chart.get('source') or chart.get('raw_source') or '').strip()
    institution=chart.get('institution') or (document.get('metadata') or {}).get('institution')
    # Both source names must literally occur in the chart's source statement.
    if '百川盈孚' in source and '建信期货研究发展部' in source and (chart.get('source') or source=='数据来源：百川盈孚，建信期货研究发展部'):
        institution='建信期货'; source='百川盈孚'
    series=chart.get('series') or []
    legends=[s.get('label') for s in series if isinstance(s,dict)]
    # The normal extracted label is used literally; no title->legend reconstruction.
    legend=legends[0] if len(legends)==1 else None
    if not all(isinstance(x,str) and x.strip() for x in (institution,title,source,legend)):
        return None
    return {'institution':institution,'title':title,'source':source,'legend':legend}


def _evidence_supports(chart, document):
    if document.get('provenance',{}).get('mode')=='codex_cli':
        record=document['provenance'].get('reviewer_record',{})
        decision=next((d for d in record.get('chart_identity_decisions',[]) if d.get('chart_id')==chart.get('id')),None)
        if record.get('status')!='reviewed' or not decision or decision.get('decision')!='verified' or chart.get('identity_status')!='verified':return False
        if not decision.get('evidence_ids') or not set(decision['evidence_ids']) <= set(chart.get('identity_evidence_ids',[])):return False
    refs=chart.get('identity_evidence_ids') or chart.get('evidence_ids',[])
    evidence={e['id']:e for e in document.get('evidence',[])}
    return bool(refs) and all(ref in evidence and evidence[ref].get('page_number')==chart.get('page_number') and (evidence[ref].get('quote') or evidence[ref].get('bbox')) for ref in refs)


def postprocess_run(run_id, *, store=None, connection=None):
    """Persist readable candidates; reuse only evidence-backed exact identities.

    Family rules are independently approved beforehand. Registry numeric mapping
    approval is never inferred from a family. Caller may pass a rollback store.
    """
    from psycopg.types.json import Jsonb
    if store is not None and connection is not None: raise ValueError('Pass store or connection, not both')
    base=store or AnalysisStore(connection)
    results=[]
    with base.session() as con:
        domain=AnalysisStore(con); run=domain.read_run(run_id)
        if not run: raise ValueError('Unknown run')
        document=run['payload']
        def save(kind,key,status,payload):
            ident=uuid.uuid5(NAMESPACE,'domain-candidate:'+str(run_id)+':'+kind+':'+key)
            # Candidate refresh is idempotent; future manual rejected/accepted states stay protected.
            con.execute("INSERT INTO ima_reports.analysis_domain_candidates(id,run_id,entity_type,external_id,status,payload) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(run_id,entity_type,external_id) DO UPDATE SET status=excluded.status,payload=excluded.payload WHERE analysis_domain_candidates.status IN ('review_required','resolved','reused','approved_family_only') AND (analysis_domain_candidates.status,analysis_domain_candidates.payload) IS DISTINCT FROM (excluded.status,excluded.payload)",(ident,run_id,kind,key,status,Jsonb(payload)))
            saved=con.execute('SELECT status,payload FROM ima_reports.analysis_domain_candidates WHERE id=%s',(ident,)).fetchone()
            result={**saved['payload'],'id':str(ident),'entity_type':kind,'external_id':key,'status':saved['status']};results.append(result)
        for paragraph in paragraph_candidates(document): save('paragraph',paragraph['id'],'review_required',paragraph)
        for candidate in document.get('fundamentals_candidates',[]):
            save('metric',candidate['id'],'review_required',{'candidate':candidate,'notice':'Independent claim/series approval still required'})
        taxonomy=TaxonomyStore(con)
        installed=bool(con.execute("SELECT version FROM ima_reports.analysis_taxonomy_versions WHERE version='2'").fetchone())
        def resolve_subject(subject):
            return taxonomy.resolve(subject,version='2') if installed else {'literal':subject,'status':'review_required','reason':'Vocabulary v2 is not installed'}
        for claim in document.get('claims',[]):
            if claim.get('metric'):
                save('metric_claim',claim['id'],'review_required',{'literal':claim['metric'],'claim_id':claim['id'],'evidence_ids':claim.get('evidence_ids',[]),'reason':'Literal metric requires controlled definition and full series identity review'})
            subject=claim.get('dimensions',{}).get('subject')
            if subject:
                resolved=resolve_subject(subject)
                save('commodity',claim['id'],resolved['status'],resolved)
        families=con.execute('SELECT code,identity FROM ima_reports.analysis_chart_families ORDER BY code').fetchall()
        charts=con.execute('SELECT id,external_id,payload FROM ima_reports.analysis_report_charts WHERE run_id=%s ORDER BY external_id',(run_id,)).fetchall()
        for row in charts:
            chart=row['payload']; supported=_evidence_supports(chart,document)
            for index,entry in enumerate(chart.get('series') or []):
                if not isinstance(entry,dict):
                    save('chart_metric',row['external_id']+':'+str(index),'review_required',{'literal':entry,'chart_id':str(row['id']),'evidence_ids':chart.get('evidence_ids',[]),'reason':'Series identifier literal lacks extracted identity; no inference'})
                    continue
                if entry.get('subject'):
                    resolved=resolve_subject(entry['subject'])
                    save('chart_commodity',row['external_id']+':'+str(index),resolved['status'],{**resolved,'chart_id':str(row['id']),'evidence_ids':chart.get('evidence_ids',[])})
                save('chart_metric',row['external_id']+':'+str(index),'review_required',{'literal':entry.get('metric_code') or entry.get('label'),'series_metadata':entry,'chart_id':str(row['id']),'evidence_ids':chart.get('evidence_ids',[]),'reason':'Chart label candidate; no numeric promotion'})
            family=family_identity(chart,document)
            matches=[f for f in families if family and f['identity']==family] if supported else []
            if len(matches)==1:
                receipt=ChartFamilyRegistry(con).link(matches[0]['code'],str(row['id']),rationale='Postprocess: exact approved institution/title/source/legend with same-page source evidence; family only')
                save('chart_family',row['external_id'],'approved_family_only',{**receipt,'extracted_identity':family,'raw_identity':{'title':chart.get('title'),'source':chart.get('source'),'raw_source':chart.get('raw_source'),'institution':chart.get('institution'),'series':chart.get('series')},'source_split_rule':'ccb-baichuan-literal-v1' if chart.get('raw_source') and not chart.get('source') and family.get('source')=='百川盈孚' else None,'evidence_ids':chart.get('evidence_ids',[])})
            else:
                save('chart_family',row['external_id'],'review_required',{'identity':family,'chart_id':str(row['id']),'evidence_ids':chart.get('evidence_ids',[]),'reason':'Missing evidence/identity or no unique exact approved family rule'})
            identity=chart.get('mapping_identity')
            if isinstance(identity,dict) and supported:
                try:
                    mapping_identity(identity)
                    # All proposed source semantics must also be directly present in
                    # the instance's extracted series/source fields, never template defaults.
                    series=chart.get('series') or []
                    literal_ok=(all(isinstance(s,dict) for s in series) and len(series)==len(identity['legends']) and [s.get('label') for s in series]==identity['legends'] and all(s.get('subject')==identity['subject'] and s.get('unit')==identity['unit'] and s.get('frequency')==identity['frequency'] and s.get('method')==identity['method'] and s.get('scope')==identity['scope'] and s.get('metric_code')==identity['metric_code'] for s in series) and chart.get('publisher')==identity['publisher'] and chart.get('dataset')==identity['dataset'])
                    receipt=ChartRegistry(con).reuse(str(row['id']),identity) if literal_ok else {'status':'review_required','reason':'Mapping identity is not corroborated by extracted instance fields'}
                except ValueError as exc: receipt={'status':'review_required','reason':str(exc)}
            else: receipt={'status':'review_required','reason':'Full independently extracted mapping identity or same-page evidence is missing'}
            save('chart_series',row['external_id'],receipt['status'],{**receipt,'chart_id':str(row['id']),'evidence_ids':chart.get('evidence_ids',[])})
    return json.loads(canonical({'run_id':str(run_id),'candidates':results}))

def main(argv=None):
    import argparse
    p=argparse.ArgumentParser();p.add_argument('run_id');a=p.parse_args(argv)
    print(json.dumps(postprocess_run(a.run_id),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
