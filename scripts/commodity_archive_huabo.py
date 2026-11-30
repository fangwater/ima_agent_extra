#!/usr/bin/env python3
"""Extract selected explicit statements from Huabao lithium morning reports."""
import json,re
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1];D=ROOT/'data/agent/commodity_archive'; rows=[]
def c(s):return re.sub(r'\s+','',s)
def quote(text,q):
 pos=[i for i,ch in enumerate(text) if not ch.isspace()];k=''.join(text[i] for i in pos).index(q);return text[pos[k]:pos[k+len(q)-1]+1]
for x in json.loads((D/'inventory.json').read_text())['documents']:
 if '华宝' not in x['pdf_path'] or '碳酸锂' not in x['pdf_path']:continue
 p=json.loads((ROOT/x['native_path']).read_text())['pages'][0];t=c(p['text']); dm=re.search(r'成文时间[:：](20\d{2})[-年](\d{1,2})[-月](\d{1,2})日?',t)
 if not dm:continue
 rd=date(*map(int,dm.groups())).isoformat()
 def add(code,subject,metric,q,val,unit,period=None,source=None,kind='reported_observation',**kw):
  q=quote(p['text'],q);bs=[b for b in p['blocks'] if c(q) in c(b['text'])];box=bs[0]['bbox'] if bs else [0,0,1,1]
  r={'id':'p1-huabo-'+code,'source_sha256':x['sha256'],'report_publisher':'华宝期货','report_date':rd,'catalog_date':x['report_date_from_catalog'],'commodity':'lithium_carbonate','subject':subject,'record_type':kind,'metric':metric,'dimensions':{'region':None,'grade':None,'original_source':source,'method':None,'sample':None,'frequency':None},'evidence':[{'physical_page':1,'quote':q,'method':'native_quote','bbox':box}],'source_consistency':'needs_review','value':val,'unit':unit,'statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':period,'extraction_review':'Written dates, source scope and methods remain incomplete; no report date substitution'+('; whole-page bbox' if box==[0,0,1,1] else ''),'provenance':{'mode':'agent_assisted','extractor':'gpt-6.1-terra','model_api_called':False}}
  r.update(kw);rows.append(r)
 for term,code in [('动力电芯','power'),('储能电芯','storage')]:
  m=re.search(r'10月，动力电芯产量[\d.]+GWh，环比[+-]?[\d.]+%，同比[+-]?[\d.]+%，储能电芯产量[\d.]+GWh',t)
  if m:
   n=re.search(term+r'产量([\d.]+)GWh',m[0]);add(code+'-output',term,'产量',m[0],n[1],'GWh','10月')
 m=re.search(r'(?:本周|上周)SMM新周度总库存[+-]?[\d,.]+吨至([\d.]+)万吨',t)
 if m:add('smm-stock','碳酸锂','SMM新周度总库存',m[0],m[1],'万吨',m[0][:2],'SMM')
 m=re.search(r'(?:上周)?开工率（含渣提锂）([\d.]+)%',t)
 if m:add('operating-rate','碳酸锂','开工率（含渣提锂）',m[0],m[1],'%','上周')
 m=re.search(r'观点[:：](震荡寻底|震荡偏弱|震荡走弱)',t)
 if m:add('view','碳酸锂','价格',m[0],None,None,kind='author_view',target_variable='碳酸锂价格',direction='down' if m[1] in ('震荡偏弱','震荡走弱') else 'unspecified',direction_literal=m[1] if m[1] in ('震荡偏弱','震荡走弱') else None,view_kind='price_expectation')
(D/'huabo_records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
print(json.dumps({'records':len(rows),'sources':len({r['source_sha256'] for r in rows})}))
