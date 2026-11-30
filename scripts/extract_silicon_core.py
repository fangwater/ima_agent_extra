#!/usr/bin/env python3
"""Evidence-selected native silicon archive. No model calls, summaries or inferred direction."""
import hashlib,json,re,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from agent.paths import read_json,write_json
SOURCES=read_json(ROOT/'data/agent/silicon_archive/core_sources.json');OUT=ROOT/'data/agent/silicon_archive/core_records.jsonl'
records=[];coverage=[]
def norm(s):return re.sub(r'\s+','',s)
def find_quote(text,needle):
    compact=[];positions=[]
    for i,c in enumerate(text):
        if not c.isspace():compact.append(c);positions.append(i)
    n=''.join(compact).find(norm(needle))
    if n<0:raise ValueError('Quote absent: '+needle)
    return text[positions[n]:positions[n+len(norm(needle))-1]+1]
def ev(page,needle):
    quote=find_quote(page['text'],needle);blocks=[b for b in page['blocks'] if norm(quote) in norm(b['text'])]
    return {'physical_page':page['page_number'],'quote':quote,'method':'native_quote','bbox':blocks[0]['bbox'] if blocks else None}
def emit(row,doc,page,code,commodity,kind,metric,needle,subject=None,value=None,unit=None,**extra):
    evidence=[ev(page,needle)]
    record={'id':f'p{page["page_number"]}-{code}','source_sha256':row['sha256'],'report_publisher':doc.get('_publisher'),'report_date':doc.get('_date'),'catalog_date':row['report_date_from_catalog'],'commodity':commodity,'subject':subject or ('多晶硅' if commodity=='polysilicon' else '工业硅'),'record_type':kind,'metric':metric,'dimensions':{'region':None,'grade':None,'original_source':None,'method':None,'sample':None,'frequency':None},'evidence':evidence,'source_consistency':'needs_review','value':value,'unit':unit,'statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':None,'formation_date':None,'assumptions_literal':None,'extraction_review':'native_literal_selected; dimensions and temporal interpretation require independent review'}
    dims=extra.pop('dimensions',{});record['dimensions'].update(dims);record.update(extra)
    for key in ('drivers_literal','conditions_literal'):
        if record.get(key):
            if norm(record[key]) not in norm(page['text']):raise ValueError('Unsupported literal '+key)
            record['evidence'].append(ev(page,record[key]))
    records.append(record);return record
# Explicitly selected and checked passages from the two CCB polysilicon snapshots.
for row in SOURCES:
    if not row['sha256'].startswith(('49786606','7ba5ba0b','6aac62bb','2a2b3634','8d308860')):continue
    doc=read_json(ROOT/row['native_path']);front=norm('\n'.join(p['text'] for p in doc['pages'][:2]));doc['_publisher']='建信期货' if 'ccbfutures.com' in front else '信达期货'
    dates=re.findall(r'(20\d{2})年(\d{1,2})月(\d{1,2})日',front);doc['_date']='-'.join((dates[0][0],dates[0][1].zfill(2),dates[0][2].zfill(2))) if dates else None
    start=len(records)
    if doc['_publisher']=='建信期货':
        p=doc['pages'][1];t=norm(p['text'])
        selections=[('operating-capacity','开工产能','开工产能降至119.4万吨','119.4','万吨',{'original_source':'百川'}),('factory-stock','厂家库存','厂家库存继续累积至41.3万吨','41.3','万吨',{}),('september-output','产量','9月11.6万吨','11.6','万吨',{})]
        for code,metric,needle,value,unit,dims in selections:
            if norm(needle) in t:emit(row,doc,p,code,'polysilicon','reported_observation',metric,needle,value=value,unit=unit,dimensions=dims,statistical_period_literal='9月' if code=='september-output' else None)
        if '龙头10月内整体开工降至35%以下' in t:emit(row,doc,p,'operating-rate-cap','polysilicon','reported_observation','龙头开工率','龙头10月内整体开工降至35%以下',value=None,unit='%',range_high='35',bound_operator='<',value_literal='35%以下',statistical_period_literal='10月内')
        # Quantified forecast/estimate is not an actual production observation.
        if '10月产量预计9.5-10.5万吨' in t:emit(row,doc,p,'october-output-estimate','polysilicon','statistical_estimate','产量','10月产量预计9.5-10.5万吨',value=None,unit='万吨',range_low='9.5',range_high='10.5',value_literal='9.5-10.5万吨',statistical_period_literal='10月',assumptions_literal='预计',period_relation='current_period_estimate' if doc['_date'] and doc['_date'][5:7]=='10' else 'past_period_estimate')
        if '全产业链库存超50万吨' in t:emit(row,doc,p,'chain-stock-bound','polysilicon','reported_observation','全产业链库存','全产业链库存超50万吨',subject='全产业链',value=None,unit='万吨',range_low='50',bound_operator='>',value_literal='超50万吨')
        v='预计PS2612短期大致运行区间35000-37000元/吨，操作上区间思路'
        if norm(v) in t:emit(row,doc,p,'price-range-view','polysilicon','forecast','PS2612期货价格',v,target_variable='PS2612期货价格',direction='range',direction_literal='运行区间35000-37000元/吨',view_kind='price_expectation',horizon_literal='短期',horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal='减产推进与政策底线约束下方空间，但高库存、弱需求与底线执行的不确定性压制反弹高度',author='潘馨天',value=None,range_low='35000',range_high='37000',unit='元/吨')
        q='供给端，收缩方向已经明确'
        if q in t:emit(row,doc,p,'supply-view','polysilicon','author_view','供给',q,target_variable='多晶硅供给',direction='down',direction_literal='收缩方向已经明确',view_kind='state_assessment',horizon_literal=None,horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal=None,author='潘馨天')
        p3=doc['pages'][2]
        if '多晶硅现金成本降至34.75元/公斤' in norm(p3['text']):emit(row,doc,p3,'daq-cost','polysilicon','reported_observation','现金成本','多晶硅现金成本降至34.75元/公斤',value='34.75',unit='元/公斤',subject='大全能源多晶硅',statistical_period_literal='Q3',dimensions={'original_source':'大全能源三季报'})
    else:
        p=doc['pages'][0];t=norm(p['text']);author='楼家豪、张岱玮'
        for code,needle,value,unit,metric in [('weekly-output','多晶硅：周产2.1万吨','2.1','万吨','周产量'),('output-change','环比-2.33%','-2.33','%','周产量环比变化'),('weekly-stock','周库存持续走高至37.1万吨','37.1','万吨','周库存'),('stock-change','环比+1.9%','1.9','%','周库存环比变化')]:
            if norm(needle) in t:emit(row,doc,p,code,'polysilicon','reported_observation',metric,needle,value=value,unit=unit,statistical_period_literal='周；未明确起止日',dimensions={'frequency':'周'})
        for code,commodity,metric,needle,direction,kind,horizon in [('supply-industrial','industrial_silicon','供给','工业硅的供给开始进入到实质性的收紧阶段','down','trend_expectation',None),('poly-strategy','polysilicon','交易策略','多晶硅：逢低做多','unspecified','strategy',None),('industrial-strategy','industrial_silicon','交易策略','工业硅：空单离场','unspecified','strategy',None),('poly-cost-view','polysilicon','成本','平水期-枯水期对于多晶硅成本整体有上行的影响','up','trend_expectation','平水期-枯水期')]:
            if norm(needle) in t:emit(row,doc,p,code,commodity,'author_view',metric,needle,target_variable=metric,direction=direction,direction_literal=needle,view_kind=kind,horizon_literal=horizon,horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal=None,author=author)
    coverage.append({'source_sha256':row['sha256'],'pdf_path':row['pdf_path'],'owner':'core','native_pages_read':[p['page_number'] for p in doc['pages'][:3]],'records':len(records)-start,'unquantified':'Curve-only charts not digitized; statement ranges/bounds retained without exact point promotion'})
# Daily Everbright inventory cells: physical row coordinates and dated column,
# never concatenated-number regex extraction.
import pymupdf
from agent.prepare import _bbox
for row in SOURCES:
    if '光大期货' not in ' '.join(row['titles']) or row['page_count']!=8:continue
    doc=read_json(ROOT/row['native_path']);doc['_publisher']='光大期货'
    matches=re.findall(r'(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日',doc['pages'][0]['text'])
    doc['_date']='-'.join((matches[0][0],matches[0][1].zfill(2),matches[0][2].zfill(2))) if matches else None
    start=len(records);issues=[]
    with pymupdf.open(ROOT/row['pdf_path']) as pdf:
        p=pdf[1];words=p.get_text('words',sort=True)
        headers=[w for w in words if re.fullmatch(r'20\d{2}/\d{1,2}/\d{1,2}',w[4]) and w[1]<180]
        headers=sorted(headers,key=lambda w:w[0]);native=doc['pages'][1]
        if len(headers)!=2:issues.append('Date-column headers not uniquely resolved')
        else:
            current=headers[1];cx=(current[0]+current[2])/2;currentdate=current[4]
            anchors={}
            for commodity,label in [('industrial_silicon','工业硅仓单（日度）'),('polysilicon','多晶硅仓单（日度）')]:
                hit=[w for w in words if norm(w[4])==label]
                if len(hit)==1:anchors[commodity]=(hit[0][1]+hit[0][3])/2
            unit_words={c:next((w for w in words if norm(w[4])==literal),None) for c,literal in [('industrial_silicon','工业硅（万吨）'),('polysilicon','多晶硅（万吨）')]}
            for commodity,labels in [('industrial_silicon',['广期所库存（周度）','黄埔港（周度）','天津港（周度）','昆明港（周度）','工业硅厂库（周度）','工业硅社库合计']),('polysilicon',['广期所库存（周度）','多晶硅厂库（周度）','多晶硅社库合计'])]:
                if commodity not in anchors or unit_words[commodity] is None:issues.append('Missing table unit/group anchor '+commodity);continue
                lower=anchors[commodity];upper=anchors.get('polysilicon',10000) if commodity=='industrial_silicon' else 10000
                for index,label in enumerate(labels):
                    row_words=[w for w in words if norm(w[4])==label and lower<(w[1]+w[3])/2<upper]
                    if len(row_words)!=1:issues.append('Ambiguous/missing row '+commodity+' '+label);continue
                    cell_label=row_words[0];cy=(cell_label[1]+cell_label[3])/2
                    numeric=[w for w in words if abs((w[1]+w[3])/2-cy)<2 and abs((w[0]+w[2])/2-cx)<30 and re.fullmatch(r'[+-]?\d+(?:\.\d+)?',w[4])]
                    if len(numeric)!=1:issues.append('Ambiguous/missing current column cell '+label);continue
                    cell=numeric[0];unit=unit_words[commodity]
                    evidence=[{'physical_page':2,'quote':w[4],'method':'native_quote','bbox':_bbox(w[:4],p)} for w in (cell_label,cell,current,unit)]
                    region=next((r for r in ('黄埔港','天津港','昆明港') if r in label),None)
                    record={'id':f'p2-coordinate-{commodity}-{index}','source_sha256':row['sha256'],'report_publisher':doc['_publisher'],'report_date':doc['_date'],'catalog_date':row['report_date_from_catalog'],'commodity':commodity,'subject':'工业硅' if commodity=='industrial_silicon' else '多晶硅','record_type':'reported_observation','metric':label,'dimensions':{'region':region,'grade':None,'original_source':'SMM、百川盈孚、iFind、GFE、光大期货研究所（表末联合列示，未逐行指派）','method':None,'sample':None,'frequency':'周度'},'value':cell[4],'unit':'万吨','statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':'周度','as_of_date_literal':currentdate,'formation_date':None,'assumptions_literal':None,'evidence':evidence,'source_consistency':'needs_review','extraction_review':'coordinate-selected native row/current-date column; independent column audit pending','table_column':{'header':current[4],'header_bbox':_bbox(current[:4],p),'value_bbox':_bbox(cell[:4],p),'row_bbox':_bbox(cell_label[:4],p),'unit_bbox':_bbox(unit[:4],p)},'date_caution':'Daily monitoring column date is not proof of the statistical week-end'}
                    # Literal table attribution appears on same physical page.
                    source_phrase='资料来源：SMM、百川盈孚、iFind、GFE、光大期货研究所'
                    if norm(source_phrase) in norm(native['text']):record['evidence'].append(ev(native,source_phrase))
                    records.append(record)
    # Only explicit author statements; never convert strategy into price direction.
    p1=doc['pages'][0];text=norm(p1['text'])
    snippets=[('industrial-state','industrial_silicon','工业硅价格','工业硅延续偏弱格局','unspecified','state_assessment'),('polysilicon-range','polysilicon','多晶硅价格','多晶硅延续低位震荡','range','price_expectation')]
    for code,commodity,target,needle,direction,kind in snippets:
        if needle in text:emit(row,doc,p1,code,commodity,'author_view',target,needle,target_variable=target,direction=direction,direction_literal=needle,view_kind=kind,horizon_literal=None,horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal=None,author=None)
    coverage.append({'source_sha256':row['sha256'],'page_count':row['page_count'],'owner':'core','native_read_pages':[1,2],'pages_with_records':sorted({e['physical_page'] for r in records[start:] for e in r['evidence']}),'records':len(records)-start,'status':'partial','open_items':issues+['Pages3-7 native figure captions cached; curves not digitized or treated as point data','Remaining dated author statements require separate passage review','Weekly statistical endpoints and individual row provider attribution unknown']})

# Remaining CINDA daily sources: manually read first-page fundamentals/rating/strategy.
for row in SOURCES:
    if row['sha256'].startswith(('2a2b3634','8d308860')) or '信达期货' not in ' '.join(row['titles']):continue
    doc=read_json(ROOT/row['native_path']);doc['_publisher']='信达期货';p=doc['pages'][0];text=norm(p['text'])
    dates=re.findall(r'(20\d{2})年(\d{1,2})月(\d{1,2})日',text);doc['_date']='-'.join((dates[0][0],dates[0][1].zfill(2),dates[0][2].zfill(2))) if dates else None
    start=len(records)
    for code,needle,value,unit,metric in [('weekly-output','多晶硅：周产2.1万吨','2.1','万吨','周产量'),('output-change','环比-2.33%','-2.33','%','周产量环比变化'),('weekly-stock','周库存持续走高至37.1万吨','37.1','万吨','周库存'),('stock-change','环比+1.9%','1.9','%','周库存环比变化')]:
        if norm(needle) in text:emit(row,doc,p,code,'polysilicon','reported_observation',metric,needle,value=value,unit=unit,statistical_period_literal='周' if code in ('weekly-output','weekly-stock') else None,dimensions={'frequency':'周'},period_caution='Same basic figures recur across different report dates; original statistical week not established')
    specs=[('industrial-rating','industrial_silicon','走势评级','工业硅：震荡','range','price_expectation',None),('poly-rating','polysilicon','走势评级','多晶硅：下跌','down','price_expectation',None),('industrial-strategy','industrial_silicon','交易策略','工业硅：空单离场','unspecified','strategy',None),('poly-strategy','polysilicon','交易策略','多晶硅：离场观望','unspecified','strategy',None),('poly-production-view','polysilicon','产量同比变化','11月整体的产量预计仍保持同比缩减','down','trend_expectation','11月')]
    for code,commodity,metric,needle,direction,kind,horizon in specs:
        if norm(needle) in text:emit(row,doc,p,code,commodity,'author_view',metric,needle,target_variable=metric,direction=direction,direction_literal=needle,view_kind=kind,horizon_literal=horizon,horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal=None,author='楼家豪、张岱玮')
    # Some PDFs interleave the analyst sidebar through the right column; preserve
    # gaps instead of constructing a synthetic contiguous sentence.
    if '工业硅处在供需两弱得格局' in text:emit(row,doc,p,'supply-demand-state','industrial_silicon','author_view','供需格局','工业硅处在供需两弱得格局',target_variable='工业硅供需格局',direction='unspecified',direction_literal='供需两弱',view_kind='state_assessment',horizon_literal=None,horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal=None,author='楼家豪、张岱玮')
    coverage.append({'source_sha256':row['sha256'],'page_count':row['page_count'],'owner':'core','native_read_pages':[1],'pages_with_records':[1],'records':len(records)-start,'status':'partial','open_items':['Native chart captions cached; no curve points digitized','Statistical week unspecified; recurring figures not treated as fresh daily actuals','Strategy is not a price-up/down inference']})
# CCB November4 additional fundamentals and forecast: separate from price tape.
for row in SOURCES:
    if not row['sha256'].startswith('6aac62bb'):continue
    doc=read_json(ROOT/row['native_path']);doc['_publisher']='建信期货';doc['_date']='2026-11-04';p=doc['pages'][1];text=norm(p['text'])
    for code,metric,needle,value,unit,kind,period,src in [('oct-output','产量','10月控产落地、产量降至9.5万吨','9.5','万吨','reported_observation','10月',None),('nov-output','产量','SMM预计11月产量进一步降至约8.5万吨','8.5','万吨','forecast','11月','SMM'),('nov-output-mom','产量环比下降幅度','环比下降11.25%','11.25','%','forecast','11月','SMM'),('nov-output-yoy','产量同比下降幅度','同比下降25.65%','25.65','%','forecast','11月','SMM'),('factory-stock-nov','厂家库存','厂家库存继续累积至41.7万吨','41.7','万吨','reported_observation',None,None)]:
        if norm(needle) in text:emit(row,doc,p,code,'polysilicon',kind,metric,needle,value=value,unit=unit,statistical_period_literal=period,dimensions={'original_source':src})
    needle='预计PS2612短期大致运行区间32000-35000元/吨，操作上区间思路'
    if norm(needle) in text:emit(row,doc,p,'price-range-nov','polysilicon','forecast','PS2612期货价格',needle,value=None,unit='元/吨',range_low='32000',range_high='35000',value_literal='32000-35000元/吨',view_kind='price_expectation',target_variable='PS2612期货价格',direction='range',direction_literal='运行区间32000-35000元/吨',horizon_literal='短期',horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal='减产推进与政策底线约束下方空间，但高库存、弱需求与底线执行的不确定性压制反弹高度',author='潘馨天')
# Mixed daily report: the plain prose explicitly names physical fundamentals.
for row in SOURCES:
    if not row['sha256'].startswith('655e2475'):continue
    doc=read_json(ROOT/row['native_path']);doc['_publisher']=None;doc['_date']='2026-10-30';p=doc['pages'][0];start=len(records)
    specs=[('industrial-social-stock','industrial_silicon','工业硅','主要地区社会库存','SMM统计10月22日工业硅主要地区社会库存共42万吨','42','万吨','10月22日'),('poly-week-output','polysilicon','多晶硅','周度产量','多晶硅周度产量21800.00吨','21800.00','吨',None),('wafer-stock','polysilicon','硅片','库存','硅片库存26.52GW','26.52','GW',None),('wafer-production','polysilicon','硅片','产量','硅片产量12.29GW','12.29','GW',None),('warrant-count','industrial_silicon','工业硅','仓单总数','2026-10-28仓单总数为31327手','31327','手','2026-10-28'),('warrant-negative','industrial_silicon','工业硅','仓单较前一日变化','较前一日变化-1037手','-1037','手',None)]
    for code,commodity,subject,metric,needle,value,unit,period in specs:emit(row,doc,p,code,commodity,'reported_observation',metric,needle,subject=subject,value=value,unit=unit,statistical_period_literal=period,dimensions={'original_source':'SMM'} if code not in ('warrant-count','warrant-negative') else {})
    needle='价格预计维持区间震荡'
    emit(row,doc,p,'industrial-range','industrial_silicon','author_view','价格',needle,target_variable='工业硅价格',direction='range',direction_literal='维持区间震荡',view_kind='price_expectation',horizon_literal=None,horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal=None,author=None)
    coverage.append({'source_sha256':row['sha256'],'page_count':row['page_count'],'owner':'core','native_read_pages':[1],'pages_with_records':[1],'records':len(records)-start,'status':'partial','open_items':['Report institution requires original issuer header confirmation','Pages2-5 silicon-related remaining prose and numerical tables await independent read','Poly stock37.00 omitted as the prose gives no unit; no guessed unit']})
# Harmonize range schema and exact literals in all batches.
for record in records:
    if record.get('statistical_period_literal')=='周；未明确起止日':record['statistical_period_literal']='周';record['period_caution']='Statistical week start/end not established'
    if '表末联合列示' in str(record['dimensions'].get('original_source')):
        record['dimensions']['original_source']='SMM、百川盈孚、iFind、GFE、光大期货研究所';record['source_attribution_caution']='Joint table footer; no per-row provider attribution'
    if '合计' in record['metric'] and record.get('table_column'):
        record['dimensions']['frequency']=None;record['statistical_period_literal']=None

# Signed warrant-change cells: preserve the source minus sign and leave missing unit null.
for row in SOURCES:
    if '光大期货' not in ' '.join(row['titles']) or row['page_count']!=8:continue
    doc=read_json(ROOT/row['native_path']);dates=re.findall(r'(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日',doc['pages'][0]['text']);date='-'.join((dates[0][0],dates[0][1].zfill(2),dates[0][2].zfill(2))) if dates else None
    with pymupdf.open(ROOT/row['pdf_path']) as pdf:
        page=pdf[1];words=page.get_text('words',sort=True);heads=sorted([w for w in words if re.fullmatch(r'20\d{2}/\d{1,2}/\d{1,2}',w[4]) and w[1]<180],key=lambda w:w[0]);changes=[w for w in words if w[4]=='涨跌' and w[1]<180]
        if len(heads)!=2 or len(changes)!=1:continue
        cx=(changes[0][0]+changes[0][2])/2
        for commodity,label in [('industrial_silicon','工业硅仓单（日度）'),('polysilicon','多晶硅仓单（日度）')]:
            labels=[w for w in words if w[4]==label]
            if len(labels)!=1:continue
            y=(labels[0][1]+labels[0][3])/2;cells=[w for w in words if abs((w[1]+w[3])/2-y)<2 and abs((w[0]+w[2])/2-cx)<30 and re.fullmatch(r'-\d+(?:\.\d+)?',w[4])]
            if len(cells)!=1:continue
            cell=cells[0];evidence=[{'physical_page':2,'quote':w[4],'method':'native_quote','bbox':_bbox(w[:4],page)} for w in (labels[0],cell,changes[0],heads[0],heads[1])]
            records.append({'id':f'p2-coordinate-change-{commodity}','source_sha256':row['sha256'],'report_publisher':'光大期货','report_date':date,'commodity':commodity,'subject':'工业硅' if commodity=='industrial_silicon' else '多晶硅','record_type':'reported_observation','metric':'仓单数量变化（表头涨跌）','dimensions':{'region':None,'grade':None,'original_source':None,'method':None,'sample':None,'frequency':'日度'},'value':cell[4],'unit':None,'statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':'日度','column_dates_literal':[heads[0][4],heads[1][4]],'evidence':evidence,'source_consistency':'needs_review','unit_caution':'The table warrant row gives no explicit count unit; do not inherit tonnes from stock rows','extraction_review':'signed numeric cell selected by row/column bbox, not whitespace-flattened numbers'})

# Reviewed written forward/state statements in Everbright daily commentaries.
for row in SOURCES:
    if '光大期货' not in ' '.join(row['titles']) or row['page_count']!=8:continue
    doc=read_json(ROOT/row['native_path']);p=doc['pages'][0];text=norm(p['text']);doc['_publisher']='光大期货'
    dates=re.findall(r'(20\d{2})年(\d{1,2})月(\d{1,2})日',text);doc['_date']='-'.join((dates[0][0],dates[0][1].zfill(2),dates[0][2].zfill(2))) if dates else None
    for code,commodity,target,needle,direction,kind,horizon in [('supply-shrink-state','polysilicon','供给','多晶硅供给逐月缩减的态势明朗','down','state_assessment',None),('industrial-uncertainty','industrial_silicon','价格方向','等待新疆复产传闻证实或证伪后明确方向','conditional','risk_condition',None),('poly-stock-focus','polysilicon','厂库','多晶硅厂库是否连续边际去库将是重点','unspecified','risk_condition',None),('industrial-rebound-condition','industrial_silicon','价格反弹','后续能否反弹需关注是否有焦煤企稳或新疆东部复产证伪出现','conditional','price_expectation','后续'),('poly-range-late','polysilicon','价格模式','多晶硅仍未走出震荡模式','range','state_assessment',None)]:
        if norm(needle) in text:emit(row,doc,p,code,commodity,'author_view',target,needle,target_variable=target,direction=direction,direction_literal=needle,view_kind=kind,horizon_literal=horizon,horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal=None,author=None)
    needle='11月硅料厂排产有望下调至8.5万吨下方'
    if norm(needle) in text:emit(row,doc,p,'nov-poly-plan-bound','polysilicon','forecast','硅料厂排产',needle,value=None,unit='万吨',range_high='8.5',value_literal='8.5万吨下方',bound_operator='<',statistical_period_literal='11月',period_relation='current_month_forward_plan')
    needle='新疆大厂东部产区拟复产10台矿热炉'
    if norm(needle) in text:emit(row,doc,p,'furnace-restart-rumour','industrial_silicon','forecast','拟复产矿热炉数量',needle,subject='矿热炉',value='10',unit='台',dimensions={'region':'新疆东部产区'},assumptions_literal=None,plan_status='market_rumour_not_actual_restart')
# One scanned CITIC note, read directly from rendered original page (no OCR/API).
for row in SOURCES:
    if not row['sha256'].startswith('7f213f30'):continue
    definitions=[('oct-production','reported_observation','产量','9.6','万吨','SMM数据显示10月多晶硅产量9.6万吨，环比上月下降2.4万吨。',[.064,.186,.936,.217],{'statistical_period_literal':'10月','dimensions':{'original_source':'SMM'}}),('oct-production-drop','reported_observation','产量环比减少量','2.4','万吨','SMM数据显示10月多晶硅产量9.6万吨，环比上月下降2.4万吨。',[.064,.186,.936,.217],{'statistical_period_literal':'10月','dimensions':{'original_source':'SMM'}}),('q4-supply','author_view','供应',None,None,'不过四季度多晶硅供应预计有所回落，供需压力阶段性缓和。',[.064,.187,.935,.21],{'target_variable':'多晶硅供应','direction':'down','direction_literal':'预计有所回落','view_kind':'trend_expectation','horizon_literal':'四季度'}),('stock-conditional','author_view','库存',None,None,'后续仍需关注库存变动，若行业减产得到持续验证，多晶硅库存有望转向去化。',[.064,.215,.935,.227],{'target_variable':'多晶硅库存','direction':'conditional','direction_literal':'有望转向去化','view_kind':'trend_expectation','conditions_literal':'若行业减产得到持续验证'}),('price-conditional','author_view','价格',None,None,'若供应持续收缩并带动库存转向去化，中期来看价格存在向上弹性。',[.064,.244,.935,.266],{'target_variable':'多晶硅价格','direction':'conditional','direction_literal':'向上弹性','view_kind':'price_expectation','horizon_literal':'中期','conditions_literal':'若供应持续收缩并带动库存转向去化'}),('strategy-long','author_view','交易策略',None,None,'策略方面，单边继续关注卖出看跌期权和逢低试多，博弈供需改善带来的向上弹性。',[.064,.252,.935,.268],{'target_variable':'多晶硅交易策略','direction':'unspecified','direction_literal':'卖出看跌期权和逢低试多','view_kind':'strategy'})]
    for code,kind,metric,value,unit,quote,bbox,extra in definitions:
        dims={'region':None,'grade':None,'original_source':None,'method':None,'sample':None,'frequency':None};dims.update(extra.pop('dimensions',{}))
        record={'id':'p1-visual-'+code,'source_sha256':row['sha256'],'report_publisher':'中信期货','report_date':'2026-11-05','commodity':'polysilicon','subject':'多晶硅','record_type':kind,'metric':metric,'dimensions':dims,'value':value,'unit':unit,'statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':None,'horizon_start':None,'horizon_end':None,'author':None,'evidence':[{'physical_page':1,'quote':quote,'method':'visual_readout','bbox':bbox}],'source_consistency':'needs_review','extraction_review':'Original physical page rendered locally; manually read image, pending independent visual audit'};record.update(extra);records.append(record)
    coverage.append({'source_sha256':row['sha256'],'page_count':1,'owner':'core','native_read_pages':[],'visual_read_pages':[1],'pages_with_records':[1],'records':len(definitions),'status':'partial','open_items':['Scanned page manually read; record bbox and transcription await independent audit','Report author name left null pending small-print confirmation','Statistical year for literal10月 not filled from report date']})
# Keep per-source coverage explicit, and attach report-signature evidence when present.
coverage_by_source={}
for item in coverage:
    sha=item['source_sha256'];current=coverage_by_source.setdefault(sha,{'source_sha256':sha,'owner':'core','native_read_pages':[],'visual_read_pages':[],'open_items':[],'status':'partial'})
    current['native_read_pages']=sorted(set(current['native_read_pages']+item.get('native_read_pages',item.get('native_pages_read',[]))))
    current['visual_read_pages']=sorted(set(current['visual_read_pages']+item.get('visual_read_pages',[])));current['open_items']+=item.get('open_items',[])
for row in SOURCES:
    item=coverage_by_source.setdefault(row['sha256'],{'source_sha256':row['sha256'],'owner':'core','native_read_pages':[],'visual_read_pages':[],'open_items':['No verified extraction yet'],'status':'partial'})
    item.update(page_count=row['page_count'],pages_with_records=sorted({e['physical_page'] for r in records if r['source_sha256']==row['sha256'] for e in r['evidence']}),records=sum(r['source_sha256']==row['sha256'] for r in records),native_cached_pages=list(range(1,row['page_count']+1)))
    if 'unquantified' in item:item['open_items'].append(item.pop('unquantified'))
coverage=list(coverage_by_source.values())

# Complete Huatai written strategy page and issuer attribution from copyright page.
for row in SOURCES:
    if not row['sha256'].startswith('655e2475'):continue
    doc=read_json(ROOT/row['native_path']);doc['_publisher']='华泰期货';doc['_date']='2026-10-30';p=doc['pages'][1]
    emit(row,doc,p,'poly-range-conditional','polysilicon','author_view','价格','在供需矛盾实质性缓解前，价格预计维持震荡运行',target_variable='多晶硅价格',direction='range',direction_literal='预计维持震荡运行',view_kind='price_expectation',horizon_literal=None,horizon_start=None,horizon_end=None,conditions_literal='在供需矛盾实质性缓解前',drivers_literal=None,author=None)
    emit(row,doc,p,'poly-short-range','polysilicon','author_view','主力合约价格','主力合约短期预计持续震荡',target_variable='多晶硅主力合约价格',direction='range',direction_literal='预计持续震荡',view_kind='price_expectation',horizon_literal='短期',horizon_start=None,horizon_end=None,conditions_literal=None,drivers_literal=None,author=None)
    for record in records:
        if record['source_sha256']==row['sha256']:
            record['report_publisher']='华泰期货';record['publisher_evidence']={'physical_page':6,'quote':find_quote(doc['pages'][5]['text'],'华泰期货有限公司版权所有并保留一切权利。')}
    coverage_by_source[row['sha256']]['native_read_pages']=[1,2,3,4,5,6,7]
    coverage_by_source[row['sha256']]['open_items']=['Pages3-5 are chart index/captions; no plotted point numerals promoted','Page3 chart6 labels production unit as元/吨; source unit anomaly retained, no production value inferred','Poly stock37.00 in prose has no explicit unit and is not archived as a quantified stock point']
# Add exact author/context citations without changing facts or inventing author assignment.
for row in SOURCES:
    source_records=[r for r in records if r['source_sha256']==row['sha256']]
    if not source_records:continue
    doc=read_json(ROOT/row['native_path'])
    for record in source_records:
        if record.get('author')=='潘馨天' and '潘馨天' in norm(doc['pages'][0]['text']):record['evidence'].append(ev(doc['pages'][0],'潘馨天'))
        if record.get('author')=='楼家豪、张岱玮':
            for name in ('楼家豪','张岱玮'):
                if name in norm(doc['pages'][0]['text']):record['evidence'].append(ev(doc['pages'][0],name))
            record['author_attribution']='Report signatories; no individual paragraph-level attribution inferred'
        if record['metric']=='现金成本':
            context='大全能源10月27日晚发布硅料环节首份三季报，Q3'
            if norm(context) in norm(doc['pages'][2]['text']):record['evidence'].append(ev(doc['pages'][2],context));record['dimensions']['original_source']='大全能源'
        for e in record['evidence']:
            if e['method']=='visual_readout' and record.get('value') is not None:e['exact_label']=True
        record['provenance']={'mode':'agent_assisted','extractor':'gpt-6.1-sol','model_api_called':False}
# Final complete source coverage, with genuine read/not-read distinction.
for item in coverage:
    sha=item['source_sha256'];related=[r for r in records if r['source_sha256']==sha]
    item['pages_with_records']=sorted({e['physical_page'] for r in related for e in r['evidence']});item['records']=len(related)
    if not item['open_items']:item['open_items']=['Only quoted written passages reviewed; chart-level numeric label verification remains open','Unknown statistical period/method/sample/grade retained as null']
# The 54-source shared inventory remains metadata; original PDFs remain unchanged.

# All records retain literal evidence; this script never calls a model.
import os
temporary=OUT.with_name(OUT.name+'.writing');temporary.write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in records));os.replace(temporary,OUT);write_json(ROOT/'data/agent/silicon_archive/core_coverage.json',coverage)
print(json.dumps({'records':len(records),'sources':len(coverage),'output':str(OUT.relative_to(ROOT))}))
