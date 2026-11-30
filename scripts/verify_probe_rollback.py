#!/usr/bin/env python3
"""Zero-model validation of the saved one-page probe; all new run rows roll back."""
import copy
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import psycopg
from agent.paths import read_json,write_json
from agent.storage import AnalysisStore
from agent.validation import merge_document
from agent.domain_postprocess import postprocess_run,family_identity,_evidence_supports
base=ROOT/'data/agent/schema_v5_probe';receipt=read_json(base/'receipt.json');analysis=read_json(base/'expanded.validation-only.json')
analysis['provenance'].update(probe_only=True,probe_physical_pages=[3]);write_json(base/'expanded.validation-only.json',analysis)
source=read_json(base/'analysis.json');source['provenance'].update(probe_only=True,probe_physical_pages=[3]);write_json(base/'analysis.json',source)
prepared=read_json('artifacts/e17bb829d06bda245abeb3ff043d2bb3613d6e1718b266201a8ed9f6d0975cff/parse/a281c788db7b/prepared.json');prepared.update(probe_only=True,probe_purpose=receipt['purpose'])
document=merge_document(prepared,analysis);store=AnalysisStore();store.migrate()
def counts(c):return c.execute('SELECT (SELECT count(*) FROM ima_reports.analysis_runs) AS runs,(SELECT count(*) FROM ima_reports.analysis_observation_versions) AS observations,(SELECT count(*) FROM ima_reports.analysis_chart_family_instances) AS family_instances').fetchone()
with store.session() as c:before=counts(c)
result=None
with store.session() as c:
    transient=copy.deepcopy(document)
    # The only removal of the publication guard is inside this unconditional
    # rollback fixture. The persisted sidecars retain probe_only protection.
    transient.pop('probe_only',None);transient['provenance'].pop('probe_only',None)
    current=AnalysisStore(c);ingest=current.ingest_document(transient)
    first=postprocess_run(ingest['run_id'],connection=c);second=postprocess_run(ingest['run_id'],connection=c)
    family=[x for x in second['candidates'] if x['entity_type']=='chart_family' and x['status']=='approved_family_only']
    inside=counts(c);assert family,'Approved literal family did not match'
    assert inside['observations']==before['observations'],'Probe promoted an unverified numeric observation'
    result={'run_id':ingest['run_id'],'family_matches':family,'same_second_result':first==second,'new_observations':0,'all_run_rows_rolled_back':True,'before':before,'inside_transaction':inside}
    raise psycopg.Rollback()
with store.session() as c:
    after=counts(c);families=c.execute('SELECT code,identity FROM ima_reports.analysis_chart_families ORDER BY code').fetchall()
assert after==before,'Probe fixture persisted data'
previews=[]
for chart in analysis['charts']:
    identity=family_identity(chart,analysis);supported=_evidence_supports(chart,analysis)
    matches=[f['code'] for f in families if supported and identity==f['identity']]
    previews.append({'chart_id':chart['id'],'title':chart['title'],'identity':identity,'raw_identity':{'institution':chart.get('institution'),'source':chart.get('source'),'raw_source':chart.get('raw_source'),'series':chart['series']},'identity_status':chart.get('identity_status'),'same_page_evidence':chart.get('identity_evidence_ids',[]),'approved_family_matches':matches,'would_reuse_family_only':len(matches)==1,'numeric_mapping_status':'review_required','new_observations':0})
receipt.update(charts=previews,rollback_verification={**result,'after':after},published_to_pg=False,full_document_run_replaced=False)
write_json(base/'receipt.json',receipt)
from agent.export import export_document
receipt['export']=export_document(prepared,analysis,output_dir='exports/engineering/schema-v5-probe');write_json(base/'receipt.json',receipt)
print(json.dumps({'successful':True,'model_calls':0,'rollback':True,'family_matches':len(result['family_matches']),'new_observations':0,'counts_preserved':before==after}))
