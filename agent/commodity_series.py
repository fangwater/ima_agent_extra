"""Build finite, literal report snapshot offers from imported commodity records.

No statistical-date inference, conversions, forecast promotion or cross-source merge.
"""
import argparse
import hashlib
import json
import re
from .commodities import COMMODITIES
from .silicon_archive import SiliconArchive
from .storage import canonical, project_path


def build(records):
    grouped={}
    for record in records:
        raw={**record.get('payload',record),'archive_id':str(record.get('id',record.get('archive_id','')))}
        if raw.get('commodity') not in set(COMMODITIES)-{'industrial_silicon','polysilicon'}:continue
        if raw.get('record_type')!='reported_observation' or raw.get('value') is None or not raw.get('unit') or not raw.get('report_date') or not raw.get('report_publisher') or not raw.get('subject'):continue
        basis=None
        day=raw.get('statistical_period_end')
        if day and raw.get('statistical_period_start')==day:
            y,m,d=map(int,day.split('-'))
            text=re.sub(r'\s+','',(raw.get('statistical_period_literal') or '')+''.join(e['quote'] for e in raw['evidence']))
            match=re.search(rf'{y}[年/\-]0?{m}[月/\-]0?{d}日?',text)
            if match:basis={'kind':'explicit_full_statistical_date','date':day,'literal':match[0]}
        if not basis and day and raw.get('statistical_period_start')==day and raw.get('year_inferred') is True:
            literal=raw.get('statistical_period_literal') or ''
            match=re.fullmatch(r'(\d{1,2})[.月/\-](\d{1,2})日?',literal)
            if match and int(match[1])==m and int(match[2])==d and raw['report_date'][:4]==str(y) and literal in text:
                basis={'kind':'explicit_month_day_report_year','date':day,'literal':literal,'year_inferred':True,'external_year_confirmed':False,'year_evidence':'报告日期 '+raw['report_date']+'；原文仅月日，年份按报告年推定'}
        raw['_date_basis']=basis
        # Unknown source/method/sample fields are never shared between documents.
        identity={k:raw.get(k) for k in ('commodity','subject','metric','unit','report_publisher','dimensions','dimension_applicability')}
        if any(v is None for v in raw['dimensions'].values()):identity['source_sha256']=raw['source_sha256']
        identity['axis_mode']='statistical_date' if basis else 'report_date'
        key=hashlib.sha256(canonical(identity).encode()).hexdigest()
        grouped.setdefault(key,[]).append(raw)
    entries=[]
    for key,rows in sorted(grouped.items()):
        r=rows[0];scope=canonical(r['dimensions']);statistical=bool(r['_date_basis'])
        definition={'code':'commodity_report_'+key[:24],'version':1,'commodity':r['commodity'],'label':r['subject']+' · '+r['metric']+' · '+r['report_publisher']+('（统计日）' if statistical else '（报告日快照）'),'subject':r['subject'],'metric':r['metric'],'metric_literal':r['metric'],'unit':r['unit'],'report_publisher':r['report_publisher'],'original_source_literal':r['dimensions'].get('original_source'),'dimensions_literal':r['dimensions'],'dimension_applicability_literal':r.get('dimension_applicability',{}),'source':{'publisher':r['report_publisher'],'dataset':'报告原文数值引用'},'source_kind':'report_archive_observation','scope_literal':scope,'axis_mode':'statistical_date' if statistical else 'report_date','axis_label':'原文明示完整统计日期' if statistical else '报告披露日期（非统计日期）','frequency':'publication_snapshot','standardization_level':'source_scoped','comparability':'unverified','max_gap_days':10,'notice':'按来源机构、实际对象、原指标、原单位及全部已声明口径隔离；未知口径再按原PDF隔离。横轴仅为报告披露日，不代表连续实际统计时间；原统计期和整页证据逐点保留。'}
        if statistical and any(r['_date_basis']['kind']=='explicit_month_day_report_year' for r in rows):
            definition['version']=3
            definition['axis_label']='统计月日，年份按报告推定（外部年份未确认）'
        if statistical:definition['notice']=('统计月日按原文，年份按报告推定且未由外部确认；' if definition['version']==3 else '仅使用原文明示完整统计日期；')+'保留逐点日期依据、来源、全部口径及原PDF，不跨未知口径合并。'
        conflicts=sorted({raw['source_internal_conflict_literal'] for raw in rows if raw.get('source_internal_conflict_literal')})
        if conflicts:definition['source_internal_conflict_literal']='；'.join(conflicts)
        if any(v is None for v in r['dimensions'].values()):definition['source_sha256_literal']=r['source_sha256']
        points=[]
        for r in rows:
            e=r['evidence'][0]
            points.append({'date':r['_date_basis']['date'] if statistical else r['report_date'],'value':r['value'],'citations':[{'archive_id':r['archive_id'],'source_sha256':r['source_sha256'],'evidence_index':0,'physical_page':e['physical_page'],'quote':e['quote'],'source_consistency':r.get('source_consistency'),'source_internal_conflict_literal':r.get('source_internal_conflict_literal'),'date_basis':r['_date_basis'] if statistical else {'kind':'report_disclosure','date':r['report_date']},'statistical_period_literal':r.get('statistical_period_literal'),'original_statistical_period_start':r.get('statistical_period_start'),'original_statistical_period_end':r.get('statistical_period_end')}]})
        if len({p['date'] for p in points})==1:
            definition['label']+=' · 单点覆盖'
            definition['notice']+=' 当前仅1个日期节点，仅展示来源散点，不推断连续走势。'
        entries.append({'definition':definition,'actor':'commodity-archive-import','reason':'Literal source-scoped report-day snapshots; no statistical date inference','points':points})
    return {'series':entries}


def version_offers(payload,store=None):
    store=store or SiliconArchive()
    with store.session() as con:
        for entry in payload['series']:
            definition=entry['definition']
            prior=con.execute('SELECT * FROM ima_reports.analysis_silicon_chart_series WHERE code=%s ORDER BY version DESC LIMIT 1',(definition['code'],)).fetchone()
            if not prior:continue
            identity=lambda d:{k:v for k,v in d.items() if k!='version'}
            changed=canonical(identity(definition))!=canonical(identity(prior['definition']))
            if changed and con.execute('SELECT 1 FROM ima_reports.analysis_silicon_chart_corrections WHERE series_id=%s LIMIT 1',(prior['id'],)).fetchone():
                raise ValueError('Reviewed corrections exist: migrate this offer with explicit correction lineage')
            definition['version']=prior['version']+int(changed)
    return payload


def main():
    p=argparse.ArgumentParser();p.add_argument('output');args=p.parse_args()
    payload=version_offers(build(SiliconArchive().records()));path=project_path(args.output,must_exist=False);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'series':len(payload['series']),'points':sum(len(e['points']) for e in payload['series']),'path':str(path)},ensure_ascii=False))
if __name__=='__main__':main()
