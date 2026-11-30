#!/usr/bin/env python3
"""Extract tested recurring Cinda aluminium morning-report prose formats."""
import json,re,sys
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1];D=ROOT/'data/agent/commodity_archive'; inv=json.loads((D/'inventory.json').read_text())['documents']; rows=[]
def compact(s):return re.sub(r'\s+','',s)
def locate(text,compact_quote):
    positions=[i for i,c in enumerate(text) if not c.isspace()]; t=''.join(text[i] for i in positions);n=t.index(compact_quote);return text[positions[n]:positions[n+len(compact_quote)-1]+1]
def emit(item,page,code,subject,commodity,metric,quote,value,unit,period,perioddate,source=None,kind='reported_observation',**extra):
    quote=locate(page['text'],quote); matches=[b for b in page['blocks'] if compact(quote) in compact(b['text'])]; bbox=matches[0]['bbox'] if matches else [0,0,1,1]
    rec={'id':'p1-cinda-'+code,'source_sha256':item['sha256'],'report_publisher':'信达期货','report_date':item['report_date_from_catalog'],'catalog_date':item['report_date_from_catalog'],'date_basis':'Statistical month/day quoted; year inferred from report date','year_inferred':True,'commodity':commodity,'subject':subject,'record_type':kind,'metric':metric,'dimensions':{'region':None,'grade':None,'original_source':source,'method':None,'sample':None,'frequency':None},'evidence':[{'physical_page':1,'quote':quote,'method':'native_quote','bbox':bbox}],'source_consistency':'needs_review','value':value,'unit':unit,'statistical_period_start':perioddate,'statistical_period_end':perioddate,'statistical_period_literal':period,'provenance':{'mode':'agent_assisted','extractor':'gpt-6.1-terra','model_api_called':False},'extraction_review':'Selected recurring literal prose; source/sample and statistical convention unknown; quoted passages do not establish full page coverage'+('; bbox is whole page' if bbox==[0,0,1,1] else '')}
    rec.update(extra)
    if code in ('ingot-outflow','bar-outflow'):
        rec.update(statistical_period_start=None,statistical_period_end=None,statistical_period_literal=None,date_basis='The sentence date identifies the stock snapshot; the outflow period is not explicit',year_inferred=None)
        rec['extraction_review']+='; outflow time period is unclear and not inherited from inventory snapshot date'
    rows.append(rec)
for x in inv:
    if '信达期货_铝早报' not in x['pdf_path']:continue
    doc=json.loads((ROOT/x['native_path']).read_text());p=doc['pages'][0];t=compact(p['text']); dt=re.search(r'报告日期：?(20\d{2})年(\d{1,2})月(\d{1,2})日',t)
    if not dt:continue
    rd=date(*map(int,dt.groups())).isoformat()
    if rd!=x['report_date_from_catalog']:continue
    # Only explicit 10.29/11.2 date within each source's own supply/inventory section.
    supply=re.search(r'(\d{1,2})\.(\d{1,2})数据显示供应数据[^。]*周度总产量[+-]?[\d.]+至([\d.]+)万吨，开工率[+-]?[\d.]+至([\d.]+)%[，,]周度运行产能[+-]?[\d.]+至([\d.]+)万吨',t)
    if supply:
        per=f'{int(supply[1])}.{int(supply[2])}'; day=date(int(dt[1]),int(supply[1]),int(supply[2])).isoformat()
        for code,metric,val,unit in [('supply-production','周度总产量',supply[3],'万吨'),('supply-operating-rate','开工率',supply[4],'%'),('supply-operating-capacity','周度运行产能',supply[5],'万吨')]:emit(x,p,code,'氧化铝','alumina',metric,supply[0],val,unit,per,day)
    stock=re.search(r'(\d{1,2})\.(\d{1,2})数据显示，铝锭库存[+-]?[\d.]+至([\d.]+)万吨，出库量[+-]?[\d.]+至([\d.]+)万吨；铝棒库存[+-]?[\d.]+至([\d.]+)万吨，出库量[+-]?[\d.]+至([\d.]+)万吨',t)
    if stock:
        per=f'{int(stock[1])}.{int(stock[2])}';day=date(int(dt[1]),int(stock[1]),int(stock[2])).isoformat()
        for code,subject,metric,val in [('ingot-stock','铝锭','库存',stock[3]),('ingot-outflow','铝锭','出库量',stock[4]),('bar-stock','铝棒','库存',stock[5]),('bar-outflow','铝棒','出库量',stock[6])]:emit(x,p,code,subject,'aluminum',metric,stock[0],val,'万吨',per,day)
    # Retain written strategy as an author view and do not infer price direction from a trade recommendation.
    for q,code,commodity,subject in [('建议轻仓逢高沽空思路对待','alumina-strategy','alumina','氧化铝'),('铝价预计维持区间运行','al-price','aluminum','电解铝')]:
        if q in t:emit(x,p,code,subject,commodity,'策略建议' if code=='alumina-strategy' else '价格',q,None,None,None,None,kind='author_view',target_variable='氧化铝交易策略' if code=='alumina-strategy' else '铝价',direction='unspecified' if code=='alumina-strategy' else 'range',direction_literal=None if code=='alumina-strategy' else '维持区间运行',view_kind='strategy' if code=='alumina-strategy' else 'price_expectation',author='楼家豪、高天辰',author_attribution='报告署名；不推断段落个人归属')
(D/'cinda_records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
print(json.dumps({'records':len(rows),'sources':len(set(r['source_sha256'] for r in rows))},ensure_ascii=False))
