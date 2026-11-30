#!/usr/bin/env python3
"""One physical page, exactly two model-call budget, no real database publication."""
import copy
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from agent import models,worker
from agent.paths import read_json,write_json,relative
from agent.validation import validate_analysis,merge_document
from agent.storage import AnalysisStore
from agent.chunks import plan_chunks
from agent.domain_postprocess import family_identity,_evidence_supports
original=ROOT/'artifacts/e17bb829d06bda245abeb3ff043d2bb3613d6e1718b266201a8ed9f6d0975cff/parse/a281c788db7b/prepared.json'
full=read_json(original);probe=copy.deepcopy(full);probe['pages']=[copy.deepcopy(full['pages'][2])]
probe.update(probe_only=True,probe_purpose='v5 chart identity schema and source binding; physical page 3 only; never latest full report')
probe['chunk']={'id':'schema-probe-phys3','physical_page_numbers':[3],'source_page_count':4,'previous_page_tail':full['pages'][1]['text'][-1200:],'next_page_head':full['pages'][3]['text'][:1200]}
directory=ROOT/'data/agent/schema_v5_probe';directory.mkdir(parents=True,exist_ok=True)
prepared_path=directory/'prepared.json';extraction=directory/'extraction.json';output=directory/'analysis.json';write_json(prepared_path,probe)
budget=worker.CallBudget(2,500000);worker._ACTIVE_BUDGET=budget;receipt={'purpose':probe['probe_purpose'],'source_sha256':full['sha256'],'physical_pages_read':[3],'max_calls':2,'published_to_pg':False,'full_document_run_replaced':False}
try:
    models.analyze_prepared(prepared_path,extraction,adapter='codex_cli')
    try:analysis=models.review_prepared(prepared_path,extraction,output)
    except worker.BudgetExceeded:
        source=output.with_name(output.stem+'.source-reviewed.json')
        if not source.exists():raise
        analysis=models.verified_claim_digest(read_json(source),'Schema probe budget is two calls; no full-document summary requested.');write_json(output,analysis)
    analysis['provenance'].update(probe_only=True,probe_physical_pages=[3]);write_json(output,analysis)
    receipt['validation']=validate_analysis(probe,analysis)
    expanded=copy.deepcopy(analysis)
    expanded['page_coverage'] += [{'page_number':n,'status':'not_reviewed','region_types':[],'open_items':['Schema probe did not read this physical page']} for n in (1,2,4)]
    expanded['page_coverage'].sort(key=lambda x:x['page_number']);expanded['summary'].setdefault('open_items',[]).append('Schema probe only: physical page 3; not a full-document analysis.')
    if expanded['provenance'].get('summary_support',{}).get('status')=='supported':
        # Adding the explicit scope limitation changes approved writing, so use
        # the exact-claim digest rather than relabeling the original approval.
        expanded=models.verified_claim_digest(expanded,'Probe expansion registers unread pages; only source-verified claims displayed.')
    parent=copy.deepcopy(full);parent.update(probe_only=True,probe_purpose=probe['probe_purpose'])
    dry_run=AnalysisStore().ingest_document(merge_document(parent,expanded),dry_run=True)
    write_json(directory/'expanded.validation-only.json',expanded)
    from agent.export import export_document
    exported=export_document(parent,expanded,output_dir='exports/engineering/schema-v5-probe')
    with AnalysisStore().session() as c:families=c.execute('SELECT code,identity FROM ima_reports.analysis_chart_families ORDER BY code').fetchall()
    previews=[]
    for chart in expanded['charts']:
        identity=family_identity(chart,expanded);supported=_evidence_supports(chart,expanded)
        matches=[f['code'] for f in families if supported and identity==f['identity']]
        previews.append({'chart_id':chart['id'],'title':chart['title'],'identity':identity,'identity_status':chart.get('identity_status'),'same_page_evidence':chart.get('identity_evidence_ids',[]),'approved_family_matches':matches,'would_reuse_family_only':len(matches)==1,'numeric_mapping_status':'review_required','new_observations':0})
    receipt.update(successful=True,charts=previews,dry_run=dry_run,export=exported,source_review=relative(output.with_name(output.stem+'.review.json')),analysis_path=relative(output))
except Exception as exc:
    receipt.update(successful=False,error_type=type(exc).__name__,reason=str(exc) if isinstance(exc,(ValueError,models.ModelOutputError,worker.BudgetExceeded)) else 'Probe did not complete')
finally:
    worker._ACTIVE_BUDGET=None;receipt.update(calls=budget.calls,reserved_or_actual_tokens=budget.tokens,usage=budget.usage)
    write_json(directory/'receipt.json',receipt)
print(json.dumps({k:v for k,v in receipt.items() if k not in ('charts','usage','dry_run')},ensure_ascii=False,default=str))
