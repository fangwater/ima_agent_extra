#!/usr/bin/env python3
"""Extract constrained, literal recurring Everbright lithium reports."""
import json,re
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1]; D=ROOT/'data/agent/commodity_archive'; rows=[]
def c(s):return re.sub(r'\s+','',s)
def quote(text,q):
    pos=[i for i,ch in enumerate(text) if not ch.isspace()]; k=''.join(text[i] for i in pos).index(q);return text[pos[k]:pos[k+len(q)-1]+1]
for x in json.loads((D/'inventory.json').read_text())['documents']:
 if '光大期货_碳酸锂日报' not in x['pdf_path']:continue
 p=json.loads((ROOT/x['native_path']).read_text())['pages'][0];t=c(p['text']);dm=re.search(r'碳酸锂日报[（(](20\d{2})年(\d{1,2})月(\d{1,2})日[）)]',t)
 if not dm:continue
 rd=date(*map(int,dm.groups())).isoformat()
 def add(code,subject,metric,q,val,unit='吨',kind='reported_observation',period='周度',**extra):
    q=quote(p['text'],q); bs=[b for b in p['blocks'] if c(q) in c(b['text'])];box=bs[0]['bbox'] if bs else [0,0,1,1]
    r={'id':'p1-everbright-'+code,'source_sha256':x['sha256'],'report_publisher':'光大期货','report_date':rd,'catalog_date':x['report_date_from_catalog'],'date_conflict':rd!=x['report_date_from_catalog'],'commodity':'lithium_carbonate','subject':subject,'record_type':kind,'metric':metric,'dimensions':{'region':None,'grade':None,'original_source':None,'method':None,'sample':None,'frequency':'周度' if period=='周度' else None},'evidence':[{'physical_page':1,'quote':q,'method':'native_quote','bbox':box}],'source_consistency':'needs_review','value':val,'unit':unit,'statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':period,'formation_date':None,'extraction_review':'Period date, original data source, sample unknown; report date is not substituted; later reports may repeat old values'+('; whole-page bbox' if box==[0,0,1,1] else ''),'provenance':{'mode':'agent_assisted','extractor':'gpt-6.1-terra','model_api_called':False}}
    r.update(extra);rows.append(r)
 # Sections provide the commodity context for abbreviated component lines.
 supply=re.search(r'供给端，周度产量环比(?:增加|减少|下降)[\d.]+吨至([\d.]+)吨',t)
 if supply:add('weekly-output','碳酸锂','周度产量',supply[0],supply[1])
 for term,code in [('锂辉石提锂','spodumene'),('锂云母提锂','lepidolite'),('盐湖提锂','brine'),('回收提锂','recycling'),('锂渣提锂','slag')]:
    if supply:
     end=t.find('。',supply.start());semi=t.find('；',supply.start()); end=min(v for v in (end,semi) if v>=0);section=t[supply.start():end];m=re.search(term+r'环比(?:增加|减少|下降)[\d.]+吨至([\d.]+)吨',section)
     if m:add('weekly-output-'+code,'碳酸锂',term+'周度产量',supply[0]+'，'+m[0] if supply[0]+'，'+m[0] in t else t[supply.start():supply.start()+m.end()],m[1])
 stock=re.search(r'库存端，周度库存环比(?:增加|减少|下降)[\d.]+吨至([\d.]+)吨',t)
 if stock:
    for label,code in [('上游','upstream'),('正极厂','cathode'),('贸易商','trader'),('电芯厂及其他','cells-other')]:
     segment=t[stock.start():t.find('。',stock.start()) if t.find('。',stock.start())>=0 else len(t)];m=re.search(label+r'环比(?:增加|减少|下降)[\d.]+吨至([\d.]+)吨',segment)
     if m:add('stock-'+code,'碳酸锂',label+'周度库存',segment[:m.end()],m[1])
    add('stock-total','碳酸锂','周度库存',stock[0],stock[1])
 forecast=re.search(r'(\d{1,2})月预计碳酸锂产量环比(?:增加|减少|下降)[\d.]+吨至([\d.]+)吨',t)
 if forecast:add('monthly-output-estimate','碳酸锂','月产量',forecast[0],forecast[2],kind='statistical_estimate' if int(forecast[1])==int(dm[2]) else 'forecast',period=forecast[1]+'月',assumptions_literal='预计')
(D/'everbright_records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
print(json.dumps({'records':len(rows),'sources':len({r['source_sha256'] for r in rows})}))
