#!/usr/bin/env python3
"""CTFC two platinum/palladium weekly reports: explicit native dated figures."""
import json,re,calendar
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1];D=ROOT/'data/agent/commodity_archive';rows=[]
def c(s):return re.sub(r'\s+','',s)
def locate(text,q):
 p=[i for i,ch in enumerate(text) if not ch.isspace()];k=''.join(text[i] for i in p).index(q);return text[p[k]:p[k+len(q)-1]+1]
for x in json.loads((D/'inventory.json').read_text())['documents']:
 if not x['sha256'].startswith(('84c25dd1','efc65828')):continue
 doc=json.loads((ROOT/x['native_path']).read_text());rd=x['report_date_from_catalog']
 for pn,subject,commodity in [(2,'铂金','platinum'),(3,'钯金','palladium')]:
  p=doc['pages'][pn-1];t=c(p['text'])
  def add(code,metric,m,val,unit,period,start,end,source,basis,inferred):
   q=locate(p['text'],m[0]);b=[z for z in p['blocks'] if c(q) in c(z['text'])];box=b[0]['bbox'] if b else [0,0,1,1]
   rows.append({'id':f'p{pn}-citic-weekly-{code}','source_sha256':x['sha256'],'report_publisher':'中信期货','report_date':rd,'catalog_date':rd,'commodity':commodity,'subject':subject,'record_type':'reported_observation','metric':metric,'dimensions':{'region':'中国' if code=='imports' else ('全球' if code=='etf' else None),'grade':None,'original_source':source,'method':None,'sample':None,'frequency':None},'evidence':[{'physical_page':pn,'quote':q,'method':'native_quote','bbox':box}],'source_consistency':'needs_review','value':val,'unit':unit,'statistical_period_start':start,'statistical_period_end':end,'statistical_period_literal':period,'date_basis':basis,'year_inferred':inferred,'extraction_review':'Report attribution names data service; original collection method and sample unresolved','provenance':{'mode':'agent_assisted','extractor':'gpt-6.1-terra','model_api_called':False}})
  m=re.search(r'据同花顺数据，(20\d{2})年(\d{1,2})月，中国'+subject+r'进口量为([\d.]+)千克',t)
  if m:
   year=int(m[1]);month=int(m[2]);add('imports','中国进口量',m,m[3],'千克',m[1]+'年'+m[2]+'月',date(year,month,1).isoformat(),date(year,month,calendar.monthrange(year,month)[1]).isoformat(),'同花顺','Year and month explicit; endpoints are calendar month',False)
  for code,metric,pattern,unit,source in [('nymex-stock','NYMEX库存',r'据同花顺数据，截至(\d{1,2})月(\d{1,2})日，NYMEX'+subject+r'库存为([\d.]+)吨','吨','同花顺'),('etf','全球ETF持仓',r'据彭博数据，截至(\d{1,2})月(\d{1,2})日，全球'+subject+r'ETF持仓为([\d.]+)万盎司','万盎司','彭博')]:
   m=re.search(pattern,t)
   if m:
    day=date(int(rd[:4]),int(m[1]),int(m[2])).isoformat();add(code,metric,m,m[3],unit,m[1]+'月'+m[2]+'日',day,day,source,'Month/day stated; year inferred from report date',True)
(D/'citic_weekly_records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows));print(json.dumps({'records':len(rows),'sources':len({r['source_sha256'] for r in rows})}))
