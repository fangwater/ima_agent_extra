#!/usr/bin/env python3
"""Dayue SHFE aluminium stock quotations, statistical date left unknown."""
import json,re
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1];D=ROOT/'data/agent/commodity_archive';rows=[]
def c(s):return re.sub(r'\s+','',s)
def quote(text,q):
 p=[i for i,ch in enumerate(text) if not ch.isspace()];k=''.join(text[i] for i in p).index(q);return text[p[k]:p[k+len(q)-1]+1]
for x in json.loads((D/'inventory.json').read_text())['documents']:
 if '大越' not in x['pdf_path'] or '沪铝早报' not in x['pdf_path']:continue
 doc=json.loads((ROOT/x['native_path']).read_text());front=c(doc['pages'][0]['text']); dm=re.search(r'(20\d{2})年(\d{1,2})月(\d{1,2})日',front)
 rd=date(*map(int,dm.groups())).isoformat() if dm else None
 for p in doc['pages'][:3]:
  t=c(p['text']);m=re.search(r'上期所铝库存较上周(?:跌|涨|下降|增加)[\d.]+吨至([\d.]+)吨',t)
  if not m:continue
  q=quote(p['text'],m[0]);bs=[b for b in p['blocks'] if c(q) in c(b['text'])];box=bs[0]['bbox'] if bs else [0,0,1,1]
  rows.append({'id':'p'+str(p['page_number'])+'-dayue-shfe-stock','source_sha256':x['sha256'],'report_publisher':'大越期货','report_date':rd,'catalog_date':x['report_date_from_catalog'],'commodity':'aluminum','subject':'铝','record_type':'reported_observation','metric':'上期所铝库存','dimensions':{'region':None,'grade':None,'original_source':'上期所','method':None,'sample':None,'frequency':None},'evidence':[{'physical_page':p['page_number'],'quote':q,'method':'native_quote','bbox':box}],'source_consistency':'needs_review','value':m[1],'unit':'吨','statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':None,'extraction_review':'Reporting snapshot date and scope not specified; no date inferred from report day','provenance':{'mode':'agent_assisted','extractor':'gpt-6.1-terra','model_api_called':False}});break
(D/'dayue_al_records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows));print(json.dumps({'records':len(rows),'sources':len({r['source_sha256'] for r in rows})}))
