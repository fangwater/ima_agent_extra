#!/usr/bin/env python3
"""Selected CTFC platinum/palladium daily passages; native characters kept exactly."""
import json,re,unicodedata
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1];D=ROOT/'data/agent/commodity_archive';rows=[]
def norm_char(ch):return unicodedata.normalize('NFKC',ch)
for x in json.loads((D/'inventory.json').read_text())['documents']:
 if '中信期货' not in x['pdf_path'] or not any(k in x['pdf_path'] for k in ('铂','钯')):continue
 doc=json.loads((ROOT/x['native_path']).read_text());
 for p in doc['pages'][:2]:
  text=p['text']; chars=[];pos=[]
  for i,ch in enumerate(text):
   if ch.isspace():continue
   for a in norm_char(ch):chars.append(a);pos.append(i)
  t=''.join(chars);rd=re.search(r'中信期货研究\|.*?(20\d{2})-(\d{2})-(\d{2})',t)
  if not rd:continue
  report=date(*map(int,rd.groups())).isoformat()
  def emit(code,commodity,subject,kind,metric,m,value=None,unit=None,period=None,day=None,**kw):
   raw=text[pos[m.start()]:pos[m.end()-1]+1];blocks=[b for b in p['blocks'] if re.sub(r'\s+','',raw) in re.sub(r'\s+','',b['text'])];box=blocks[0]['bbox'] if blocks else [0,0,1,1]
   r={'id':'p'+str(p['page_number'])+'-citic-'+code,'source_sha256':x['sha256'],'report_publisher':'中信期货','report_date':report,'catalog_date':x['report_date_from_catalog'],'commodity':commodity,'subject':subject,'record_type':kind,'metric':metric,'dimensions':{'region':None,'grade':None,'original_source':'广期所' if kind=='reported_observation' else None,'method':None,'sample':None,'frequency':None},'evidence':[{'physical_page':p['page_number'],'quote':raw,'method':'native_quote','bbox':box}],'source_consistency':'needs_review','value':value,'unit':unit,'statistical_period_start':day,'statistical_period_end':day,'statistical_period_literal':period,'year_inferred':bool(day),'date_basis':'Month/day in warehouse text; year inferred from report date' if day else None,'extraction_review':'Native quote preserved; source refers to exchange warehouse receipts in 手; independent verification pending'+('; whole-page bbox' if box==[0,0,1,1] else ''),'provenance':{'mode':'agent_assisted','extractor':'gpt-6.1-terra','model_api_called':False}}
   r.update(kw);rows.append(r)
  m=re.search(r'据广期所数据,(\d{1,2})月(\d{1,2})日,广期所铂仓单(?:为)?([\d,]+)手,环比[+-]?[\d,]+手;广期所钯仓单(?:为)?([\d,]+)手',t)
  if m:
   day=date(int(rd[1]),int(m[1]),int(m[2])).isoformat();period=m[1]+'月'+m[2]+'日'
   emit('pt-warehouse','platinum','铂','reported_observation','广期所仓单',m,m[3].replace(',',''),'手',period,day)
   emit('pd-warehouse','palladium','钯','reported_observation','广期所仓单',m,m[4].replace(',',''),'手',period,day)
  for subject,commodity,marker,nextmarker in [('铂','platinum','铂观点:', '钯观点:'),('钯','palladium','钯观点:','风险提示')]:
   start=t.find(marker);end=t.find(nextmarker,start+1)
   if start<0 or end<0:continue
   segment=t[start:end];vm=re.search(r'预计[^。]{0,18}'+subject+r'价[^。]{0,18}震荡[^。]*',segment)
   if vm:
    a=start+vm.start();b=start+vm.end(); mm=re.search(re.escape(t[a:b]),t[a:b]);
    # Maintain absolute indices and use unspecified direction to avoid changing quoted semantics.
    class Span:
     def start(self):return a
     def end(self):return b
    emit(subject+'-view',commodity,subject,'author_view','价格',Span(),target_variable=subject+'价',direction='unspecified',view_kind='price_expectation',author='王雨欣、王美丹',author_attribution='报告署名；不推断段落个人归属')
  break
(D/'citic_ptpd_records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows));print(json.dumps({'records':len(rows),'sources':len({r['source_sha256'] for r in rows})}))
