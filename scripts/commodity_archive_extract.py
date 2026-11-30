#!/usr/bin/env python3
"""Curated literal statements. Re-run after inventory; never infer chart points."""
import json,re
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; D=ROOT/'data/agent/commodity_archive'; inventory=json.loads((D/'inventory.json').read_text()); rows=[]
def norm(x):return re.sub(r'\s+','',x)
def emit(prefix,page,code,commodity,subject,kind,metric,quote,value=None,unit=None,period=None,source=None,**kw):
    item=next(x for x in inventory['documents'] if x['sha256'].startswith(prefix)); doc=json.loads((ROOT/item['native_path']).read_text()); p=doc['pages'][page-1]; assert norm(quote) in norm(p['text']), (prefix,quote)
    # Union intersecting source text blocks; if the quote crosses blocks, all such blocks are retained.
    q=norm(quote); blocks=[b for b in p['blocks'] if len(norm(b['text']))>=4 and (norm(b['text']) in q or q in norm(b['text']))]
    bbox=[min(b['bbox'][0] for b in blocks),min(b['bbox'][1] for b in blocks),max(b['bbox'][2] for b in blocks),max(b['bbox'][3] for b in blocks)] if blocks else [0,0,1,1]
    r={'id':f'p{page}-{code}','source_sha256':item['sha256'],'report_publisher':{'348f9de3':'国泰君安期货','d9282eae':'铜冠金源期货','f15b82ce':'东证期货','1c425f3e':'通惠期货','9869adab':'东证期货','ab43a168':'国泰君安期货'}[prefix],'report_date':{'348f9de3':'2026-11-08','d9282eae':'2026-11-02','f15b82ce':'2026-11-01','1c425f3e':'2026-11-09','9869adab':'2026-11-08','ab43a168':'2026-11-08'}[prefix],'catalog_date':item['report_date_from_catalog'],'commodity':commodity,'subject':subject,'record_type':kind,'metric':metric,'dimensions':{'region':None,'grade':None,'original_source':source,'method':None,'sample':None,'frequency':None},'evidence':[{'physical_page':page,'quote':quote,'method':'native_quote','bbox':bbox}], 'source_consistency':'needs_review','value':value,'unit':unit,'statistical_period_start':None,'statistical_period_end':None,'statistical_period_literal':period,'formation_date':None,'provenance':{'mode':'agent_assisted','extractor':'gpt-6.1-terra','model_api_called':False},'extraction_review':'Literal selected passage; remaining dimensions and complete page review pending'}
    if bbox==[0,0,1,1]:r['extraction_review']+='; whole-page bbox pending precise localization'
    r.update(kw);rows.append(r)
# Literal text and physical pages checked against native PDF extraction.
emit('348f9de3',2,'stock','aluminum','铝锭','reported_observation','社会库存','截至11月5日，铝锭社库较上周去库3.9万吨至46.7万吨', '46.7','万吨','截至11月5日',statistical_period_start='2026-11-05',statistical_period_end='2026-11-05')
emit('348f9de3',2,'stock-change','aluminum','铝锭','reported_observation','社会库存周变化','截至11月5日，铝锭社库较上周去库3.9万吨至46.7万吨',None,'万吨','截至11月5日',direction_literal='去库',value_literal='去库3.9万吨',normalized_change='-3.9',normalization_rule='去库表示库存减少，取负；原文字面数值不变；派生字段不可当作原文数值')
emit('348f9de3',2,'foshan-premium','aluminum','铝','reported_observation','佛山现货升水','佛山现货升水230元/吨（环比上周走强100元/吨）','230','元/吨','本周五',dimensions={'region':'佛山','grade':None,'original_source':None,'method':None,'sample':None,'frequency':None})
emit('348f9de3',2,'al-price-view','aluminum','电解铝','author_view','价格运行中枢','电解铝价格运行中枢存在缓慢下移的压力',target_variable='电解铝价格运行中枢',direction='down',direction_literal='缓慢下移',view_kind='price_expectation')
emit('348f9de3',3,'alumina-stock','alumina','氧化铝','reported_observation','全口径库存','截至本周四（11月5日），ALD全口径库存为645.0万吨，较上周增加3.4万吨','645.0','万吨','截至本周四（11月5日）','ALD',statistical_period_start='2026-11-05',statistical_period_end='2026-11-05')
emit('348f9de3',3,'alumina-au-fob','alumina','氧化铝','reported_observation','澳洲FOB远期现货报价','澳洲FOB远期现货报价为397美元/吨，较上周上涨4美元/吨','397','美元/吨',None,None,dimensions={'region':'澳洲FOB','grade':None,'original_source':None,'method':None,'sample':None,'frequency':None})
emit('348f9de3',3,'alumina-cif','alumina','氧化铝','reported_observation','鲅鱼圈CIF报价','鲅鱼圈CIF报价为434美元/吨，较上周上涨4美元/吨','434','美元/吨',dimensions={'region':'鲅鱼圈CIF','grade':None,'original_source':None,'method':None,'sample':None,'frequency':None})
emit('348f9de3',3,'alumina-view','alumina','氧化铝','author_view','价格','价格大概率维持当前区间震荡',target_variable='氧化铝价格',direction='range',direction_literal='维持当前区间震荡',view_kind='price_expectation')
emit('d9282eae',2,'capacity-built','alumina','氧化铝','reported_observation','建成产能','截至10月29日，中国氧化铝建成产能为12330万吨','12330','万吨','截至10月29日',statistical_period_start='2026-10-29',statistical_period_end='2026-10-29',dimensions={'region':'中国','grade':None,'original_source':None,'method':None,'sample':None,'frequency':None})
emit('d9282eae',2,'capacity-operating','alumina','氧化铝','reported_observation','开工产能','截至10月29日，中国氧化铝建成产能为12330万吨，开工产能为9640万吨','9640','万吨','截至10月29日',statistical_period_start='2026-10-29',statistical_period_end='2026-10-29',dimensions={'region':'中国','grade':None,'original_source':None,'method':None,'sample':None,'frequency':None})
emit('d9282eae',2,'operating-rate','alumina','氧化铝','reported_observation','开工率','截至10月29日，中国氧化铝建成产能为12330万吨，开工产能为9640万吨，开工率为78.18%','78.18','%','截至10月29日',statistical_period_start='2026-10-29',statistical_period_end='2026-10-29',dimensions={'region':'中国','grade':None,'original_source':None,'method':None,'sample':None,'frequency':None})
emit('d9282eae',1,'total-stock','alumina','氧化铝','reported_observation','总库存','总库存累积至714.1万吨，环比再增3.9万吨','714.1','万吨','上周')
emit('d9282eae',1,'cost-estimate','alumina','氧化铝','statistical_estimate','完全成本均值','10月完全成本均值降至约2767元/吨','2767','元/吨','10月',value_literal='约2767元/吨')
emit('d9282eae',1,'cost-range','alumina','氧化铝','statistical_estimate','现金成本','现金成本约2570—2670元/吨',None,'元/吨','10月',range_low='2570',range_high='2670',value_literal='约2570—2670元/吨')
emit('d9282eae',1,'price-forecast','alumina','氧化铝','forecast','主力合约价格','主力合约预计在2550—2700元/吨区间筑底震荡',None,'元/吨',range_low='2550',range_high='2700',value_literal='2550—2700元/吨',target_variable='氧化铝主力合约价格')
emit('f15b82ce',1,'ore-stock','lithium_carbonate','锂矿','reported_observation','贸易商库存','据Mysteel，本周锂矿贸易商库存24.6万吨，环比+0.9万吨','24.6','万吨','本周','Mysteel')
emit('f15b82ce',1,'ore-stock-change','lithium_carbonate','锂矿','reported_observation','贸易商库存环比变化','据Mysteel，本周锂矿贸易商库存24.6万吨，环比+0.9万吨','0.9','万吨','本周','Mysteel')
emit('f15b82ce',1,'lithium-output-forecast','lithium_carbonate','碳酸锂','forecast','排产','11月碳酸锂排产预计12.1万吨，环比+2%','12.1','万吨','11月')
emit('f15b82ce',1,'cell-output','lithium_carbonate','电芯','reported_observation','实际产量','根据SMM，10月电芯实际产量304GWh','304','GWh','10月','SMM')
emit('f15b82ce',1,'vehicle-wholesale','lithium_carbonate','新能源乘用车','reported_observation','厂家批发量','10月1-25日全国乘用车厂家新能源批发100.8万辆','100.8','万辆','10月1-25日','乘联会',statistical_period_start='2026-10-01',statistical_period_end='2026-10-25',dimensions={'region':'全国','grade':None,'original_source':'乘联会','method':None,'sample':None,'frequency':None})
emit('f15b82ce',1,'price-range','lithium_carbonate','碳酸锂','forecast','主力合约价格','短期主力合约或在8-9.5万元/吨运行',None,'万元/吨',range_low='8',range_high='9.5',value_literal='8-9.5万元/吨',target_variable='碳酸锂主力合约价格',horizon_literal='短期')
emit('1c425f3e',2,'cell-schedule','lithium_carbonate','锂电','statistical_estimate','国内排产','11月国内锂电排产约323GWh','323','GWh','11月',value_literal='约323GWh',dimensions={'region':'国内','grade':None,'original_source':None,'method':None,'sample':None,'frequency':None})
emit('9869adab',1,'chile-lithium-exports','lithium_carbonate','锂盐','reported_observation','智利锂盐出口总量','2026年10月智利锂盐总出口2.33万吨','2.33','万吨','2026年10月','智利海关',statistical_period_start='2026-10-01',statistical_period_end='2026-10-31',dimensions={'region':'智利','grade':None,'original_source':'智利海关','method':None,'sample':None,'frequency':'月'})
emit('9869adab',1,'chile-lithium-to-china','lithium_carbonate','锂盐','reported_observation','智利对中国出口量','其中对中国出口1.43万吨','1.43','万吨','2026年10月','智利海关',statistical_period_start='2026-10-01',statistical_period_end='2026-10-31',dimensions={'region':'智利对中国','grade':None,'original_source':'智利海关','method':None,'sample':None,'frequency':'月'})
emit('9869adab',1,'chile-sulfate-to-china','lithium_carbonate','硫酸锂','reported_observation','智利对中国发运量','10月智利对中国发运量1.1万吨','1.1','万吨','2026年10月','智利海关',statistical_period_start='2026-10-01',statistical_period_end='2026-10-31')
emit('9869adab',1,'price-forecast','lithium_carbonate','碳酸锂','forecast','主力合约价格','短期主力合约或在8-9.6万元/吨运行',None,'万元/吨',range_low='8',range_high='9.6',value_literal='8-9.6万元/吨',horizon_literal='短期',target_variable='碳酸锂主力合约价格')
emit('ab43a168',2,'pt-warehouse','platinum','铂','reported_observation','广期所仓单','广期所铂、钯仓单分别为2576、5214千克','2576','千克','本周','广期所',extraction_review='Page 2 text; page 3 table reports 4558 kg for 广铂 inventory, potentially different definition or inconsistency; do not merge pending review')
emit('ab43a168',2,'pd-warehouse','palladium','钯','reported_observation','广期所仓单','广期所铂、钯仓单分别为2576、5214千克','5214','千克','本周','广期所',extraction_review='Page 2 text; page 3 table reports 5613 kg for 广钯 inventory, potentially different definition or inconsistency; do not merge pending review')
emit('ab43a168',2,'pt-nymex-stock','platinum','铂金','reported_observation','NYMEX库存','NYMEX铂、钯库存分别为25.12万、24.89万盎司','25.12','万盎司','本周','NYMEX')
emit('ab43a168',2,'pd-nymex-stock','palladium','钯金','reported_observation','NYMEX库存','NYMEX铂、钯库存分别为25.12万、24.89万盎司','24.89','万盎司','本周','NYMEX')
emit('ab43a168',2,'pt-price-forecast','platinum','铂','forecast','广铂主力价格','广铂主力320-360元/克',None,'元/克',range_low='320',range_high='360',value_literal='320-360元/克',target_variable='广铂主力价格')
emit('ab43a168',2,'pd-price-forecast','palladium','钯','forecast','广钯主力价格','广钯主力210-250元/克',None,'元/克',range_low='210',range_high='250',value_literal='210-250元/克',target_variable='广钯主力价格')
# The page-2 table was visually checked: dated columns and rows align as shown.
x=next(x for x in inventory['documents'] if x['sha256'].startswith('d9282eae'))
t=json.loads((ROOT/x['native_path']).read_text())['pages'][1]['text']; table=t[t.index('上周市场重要数据'):t.index('数据来源：我的有色')+len('数据来源：我的有色、百川盈孚、iFinD，铜冠金源期货')]
for code,metric,value,day in [('exchange-warehouse-1022','交易所仓库库存','203050','2026-10-22'),('exchange-warehouse-1029','交易所仓库库存','210823','2026-10-29'),('exchange-factory-1022','交易所厂库库存','9900','2026-10-22'),('exchange-factory-1029','交易所厂库库存','9900','2026-10-29')]:
    emit('d9282eae',2,code,'alumina','氧化铝','reported_observation',metric,table,value,'吨',day.replace('-','/'),'我的有色、百川盈孚、iFinD',statistical_period_start=day,statistical_period_end=day,date_basis='Explicit dated table column',year_inferred=False,extraction_review='Native table and original page image checked for row/column alignment; attribution listed collectively, primary data source unresolved')
    # Native text order yields a short row quote plus explicit dated header; visually checked above.
    def literal(needle):
        positions=[i for i,ch in enumerate(t) if not ch.isspace()]; compact_text=''.join(t[i] for i in positions); k=compact_text.index(needle)
        return t[positions[k]:positions[k+len(needle)-1]+1]
    rowquote=literal('交易所仓库2030502108237773吨' if 'warehouse' in code else '交易所厂库990099000吨')
    header=literal('2026/10/222026/10/29涨跌单位')
    rows[-1]['evidence']=[{'physical_page':2,'quote':rowquote,'method':'native_quote','bbox':[0.20,0.27,0.90,0.32]},{'physical_page':2,'quote':header,'method':'native_quote','bbox':[0.38,0.16,0.90,0.19]}]
for r in rows:
    if r.get('statistical_period_start') and 'date_basis' not in r:
        r['date_basis']='Year inferred from report date; month/day stated in source' if '2026年' not in (r.get('statistical_period_literal') or '') else 'Year/month explicitly stated in source; calendar endpoints derived from month'
        r['year_inferred']='2026年' not in (r.get('statistical_period_literal') or '')
(D/'records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
for x in inventory['documents']:
    relevant=[r for r in rows if r['source_sha256']==x['sha256']];x['records']=len(relevant);x['pages_with_records']=sorted({e['physical_page'] for r in relevant for e in r['evidence']});x['open_items'].append('Only quoted passages reviewed; no page declared fully reviewed')
(D/'coverage.json').write_text(json.dumps(inventory,ensure_ascii=False,indent=2))
print(json.dumps({'records':len(rows),'sources':len({r['source_sha256'] for r in rows})}))
