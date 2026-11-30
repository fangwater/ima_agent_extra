"""Register honest candidate theme matches for two real CCB silicon reports.

Does not alter immutable source payloads or promote graph pixels into values.
Rerun after the new document's normal analysis ingestion to attach its instances.
"""
import json
from pathlib import Path
from agent.storage import ROOT, canonical, digest_file
from agent.fundamentals import FundamentalsStore
from agent.chart_registry import ChartFamilyRegistry

def main():
    store=FundamentalsStore(); store.migrate()
    family=ChartFamilyRegistry()
    family.approve_family('ccb_silicon_industry_inventory',{'institution':'建信期货','title':'工业硅行业总库存','source':'百川盈孚','legend':'金属硅行业总库存（周）'},actor='local-reviewer-sol-domain',reason='Read original native title/source and visually inspected page 3 in both 20261030 and 20261104 PDFs; family identity only, no numerical approval')
    metric={'code':'baichuan_reported_silicon_industry_inventory','name':'百川工业硅行业库存（研报图）','definition':'建信研报图示百川工业硅行业库存；统计样本与方法未披露，不推断图末统计日','standard_unit':'吨'}
    store.register_metric(metric)
    sid=store.register_series({'metric_code':metric['code'],'unit':'吨','dimensions':{'subject':'工业硅','region':None,'grade':None,'scope':'百川工业硅行业库存图示口径，样本待核','frequency':'weekly','method':None},'source':{'publisher':'百川盈孚','dataset':'建信期货工业硅日报行业库存图'},'standardization_level':'source_scoped','comparability':'unverified'})
    code='ccb_baichuan_silicon_inventory_candidate'
    store.create_chart_template({'code':code,'version':1,'title':'百川工业硅行业库存（图示口径候选，尚无核准点）','config':{'type':'time_series'},'bindings':[{'series_id':sid,'label':'行业库存（样本和方法待核）','axis':'left','panel':'main'}]})
    receipts=[]
    for dt in ('20261030','20261104'):
        p=ROOT/'商品期货研报/05_广期所'/f'{dt}_建信期货_工业硅日报.pdf'; sha=digest_file(p)
        with store.session() as con:
            rows=con.execute('''SELECT c.id,c.run_id,c.title,c.payload FROM ima_reports.analysis_report_charts c JOIN ima_reports.analysis_runs r ON c.run_id=r.id WHERE r.sha256=%s ORDER BY r.created_at DESC''',(sha,)).fetchall()
        rows=[r for r in rows if '行业总库存' in r['title'] or '行业库存' in r['title']]
        for r in rows:
            family.link('ccb_silicon_industry_inventory',str(r['id']),rationale='人工看图确认相同机构/标题/图例/来源的重复图主题；不批准底层可比性或日期/数值')
            store.match_report_chart(str(r['id']),code,1,rationale='原PDF第3页原生标题/百川来源及人工看图确认同维护主题；样本、方法、真实截至日不明，仅candidate，不批准数值映射',status='candidate')
        receipts.append({'pdf_path':str(p.relative_to(ROOT)),'sha256':sha,'report_date':dt,'page_number':3,'chart_title':'工业硅行业总库存（吨）','source':'百川盈孚，建信期货研究发展部','legend':'金属硅行业总库存（周）','statistical_period_end':None,'definition_method':None,'status':'approved_family_only','series_mapping_status':'candidate','chart_instance_ids':[str(r['id']) for r in rows],'new_observations':0,'reason':'原图无逐点标签，图末日期刻度不是统计截至日；样本/方法未披露','theme_template':code,'series_id':sid})
    output=ROOT/'data/agent/real_chart_pair_receipt.json'; output.write_text(json.dumps(receipts,ensure_ascii=False,indent=2))
    store.render_chart_svg(code,'exports/fundamentals/ccb_silicon_inventory_candidate.svg')
    print(canonical(receipts))
if __name__=='__main__': main()
