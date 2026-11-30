#!/usr/bin/env python3
"""Literal Dayue lithium morning report passages, no inferred weekly dates."""
import json,re
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1];D=ROOT/'data/agent/commodity_archive';rows=[]
def c(s):return re.sub(r'\s+','',s)
def quote(text,q):
 p=[i for i,ch in enumerate(text) if not ch.isspace()];k=''.join(text[i] for i in p).index(q);return text[p[k]:p[k+len(q)-1]+1]
for x in json.loads((D/'inventory.json').read_text())['documents']:
 if '大越' not in x['pdf_path'] or '碳酸锂' not in x['pdf_path']:continue
 doc=json.loads((ROOT/x['native_path']).read_text());
 if len(doc['pages'])<3:continue
 front=c(doc['pages'][0]['text']);dm=re.search(r'(20\d{2})年(\d{1,2})月(\d{1,2})日',front)
 if not dm:continue
 rd=date(*map(int,dm.groups())).isoformat();p=doc['pages'][2];t=c(p['text'])
 def add(code,subject,metric,m,value,unit,period=None):
  q=quote(p['text'],m[0]);bs=[b for b in p['blocks'] if c(q) in c(b['text'])];box=bs[0]['bbox'] if bs else [0,0,1,1]
  rows.append({'id':'p3-dayue-'+code,'source_sha256':x['sha256'],'report_publisher':'大越期货','report_date':rd,'catalog_date':x['report_date_from_catalog'],'commodity':'lithium_carbonate','subject':subject,'record_type':'reported_observation','metric':metric,'dimensions':{'region':None,'grade':None,'original_source':None,'method':None,'sample':'样本企业' if '样本企业' in m[0] else None,'frequency':None},'evidence':[{'physical_page':3,'quote':q,'method':'native_quote','bbox':box}],'source_consistency':'needs_review','value':value,'unit':unit,'statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':period,'extraction_review':'Period start/end, underlying data source and survey sample unresolved; report day does not define statistical date'+('; whole-page bbox' if box==[0,0,1,1] else ''),'provenance':{'mode':'agent_assisted','extractor':'gpt-6.1-terra','model_api_called':False}})
 for code,subject,metric,pattern,period in [('output','碳酸锂','产量',r'上周碳酸锂产量为([\d.]+)吨','上周'),('lfp-stock','磷酸铁锂','样本企业库存',r'上周磷酸铁锂样本企业库存为([\d.]+)吨','上周'),('ternary-stock','三元材料','样本企业库存',r'上周三元材料样本企业库存为([\d.]+)吨','上周'),('smelter-stock','碳酸锂','冶炼厂库存',r'冶炼厂库存为([\d.]+)吨',None),('downstream-stock','碳酸锂','下游库存',r'下游库存为([\d.]+)吨',None),('other-stock','碳酸锂','其他库存',r'其他库存为([\d.]+)吨',None),('total-stock','碳酸锂','总体库存',r'总体库存为([\d.]+)吨',None)]:
  m=re.search(pattern,t)
  if m:add(code,subject,metric,m,m[1],'吨',period)
(D/'dayue_records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows));print(json.dumps({'records':len(rows),'sources':len({r['source_sha256'] for r in rows})}))
