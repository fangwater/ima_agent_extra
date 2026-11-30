"""Bounded import of locally captured official history; no network or model calls."""
import argparse,copy,csv,hashlib,io,json,re,uuid,bisect
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from .storage import ROOT,canonical,project_path,AnalysisStore,NAMESPACE
from .silicon_series import SiliconSeries,_public_receipt,_gfex_receipt,_hash,_number

SCOPES={'主要地区社会库存':'major','全国社会库存':'national','全国部分地区社会库存':'national_partial','国内社会库存':'domestic','三地社会库存':'three_regions','社会库存':'unspecified'}
def definition_for(c,source):
    kind=c['measure_kind'];subject=c['subject'];axis='report_date' if c.get('axis_mode')=='report_date' or c.get('statistical_date_unknown') else 'statistical_date'
    if source=='gfex':
        variety=c['variety'];return {'code':'gfex_'+variety+'_warehouse_receipts','version':1,'label':'广期所'+subject+'仓单数量（手）','subject':subject,'commodity':{'si':'industrial_silicon','ps':'polysilicon','lc':'lithium_carbonate','pt':'platinum','pd':'palladium'}[variety],'variety':variety,'metric':'仓单数量','metric_literal':'品种仓单小计','report_publisher':'广州期货交易所','source':{'publisher':'广州期货交易所','dataset':'官方每日仓单查询：唯一目标品种小计'},'source_kind':'official_gfex_warehouse','measure_kind':'warehouse_receipts','scope_literal':'广期所唯一目标品种仓单小计，非库存吨数/非社会库存','unit':'手','axis_mode':'statistical_date','axis_label':'官方请求交易日期','frequency':'trading_daily','standardization_level':'source_scoped','comparability':'unverified','notice':'官方原始响应与实际请求参数留存；只取唯一目标品种小计，不加全市场总计。无数据/失败不生成0，合法小计0照存。仓单手数不与社会库存吨数混合。','max_gap_days':7}
    scope=c['scope_literal']
    if scope not in SCOPES:raise ValueError('Unreviewed historical scope literal')
    raw=project_path(c['public_snapshot_path']).read_bytes();s=json.loads(raw);visible=s['public_page_text'].split('登录后查看全文',1)[0]
    hints=[h for h in c.get('scope_hints',[]) if h in visible]
    explicit=any(re.search(r'其中[^。]*社会交割仓库\s*\d',h) for h in hints)
    mentioned=any('交割仓库' in h or '交割库' in h for h in hints)
    variant='delivery_components_explicit' if explicit else 'delivery_mentioned_unverified' if mentioned else 'delivery_unstated'
    if subject=='工业硅' and scope=='主要地区社会库存' and variant=='delivery_unstated' and axis=='statistical_date':
        code='smm_public_industrial_social_'+('absolute' if kind=='absolute_total' else 'change')
    else:code='smm_history_'+('industrial' if subject=='工业硅' else 'metal')+'_'+SCOPES[scope]+'_'+variant+'_'+kind+('_snapshot' if axis=='report_date' else '')
    label='SMM '+subject+' '+scope+('总量' if kind=='absolute_total' else '周环比变动')+('（原文列社会交割仓库分项）' if variant=='delivery_components_explicit' else '（提及交割库，计入范围待核）' if variant=='delivery_mentioned_unverified' else '（交割库范围未复述）')+(' [披露快照]' if axis=='report_date' else '')
    return {'code':code,'version':1,'label':label,'subject':subject,'commodity':'industrial_silicon','metric':'社会库存总量' if kind=='absolute_total' else '社会库存周环比变动','metric_literal':scope,'report_publisher':'SMM','source':{'publisher':'SMM','dataset':'硅库存官方公开文章，历史原文披露'},'source_kind':'public_preview','measure_kind':kind,'statistical_scope_literal':scope,'scope_variant':variant,'scope_literal':scope+'；'+variant+'；保留历史原名，不认证跨口径可比','unit':c['unit'],'axis_mode':axis,'axis_label':'官网发布时间（统计日未给）' if axis=='report_date' else '正文统计月日＋正文/公开发布时间年份（跨年回溯核对）','frequency':'publication_snapshot' if axis=='report_date' else 'weekly','standardization_level':'source_scoped','comparability':'unverified','notice':'历史公开披露序列，不代表完整付费数据库或方法始终一致；全国/主要地区/国内/三地及明确交割库说明分开，不拼接归一。无公开总量不倒推，缺周断线，正文与发布日期冲突留待核。','max_gap_days':10}

def inherit_entry(con,definition):
    """Upgrade metadata without losing any old value/reference or audited withdrawal."""
    prior=con.execute('SELECT * FROM ima_reports.analysis_silicon_chart_series WHERE code=%s ORDER BY version DESC LIMIT 1',(definition['code'],)).fetchone()
    lineage=None
    if prior:
        old=prior['definition'];definition={**definition,'version':prior['version']}
        # One-time replacement of hard-coded initial 5/20 coverage notices.
        if prior['version']==1 and definition['code'] in ('smm_public_industrial_social_absolute','smm_public_industrial_social_change'):definition['version']=2
        elif _hash(old)!=_hash(definition):definition['version']=prior['version']+1
        if definition['version']!=prior['version']:lineage=str(prior['id'])
    points=defaultdict(list)
    if lineage:
        for row in con.execute('SELECT v.axis_date,v.value,c.payload FROM ima_reports.analysis_silicon_chart_values v JOIN ima_reports.analysis_silicon_chart_citations c ON c.value_id=v.id WHERE v.series_id=%s ORDER BY v.axis_date,v.value,c.established_at',(lineage,)).fetchall():points[(str(row['axis_date']),_number(row['value']))].append(row['payload'])
    return definition,points,lineage

def carry_corrections(con,old_sid,new_sid,actor):
    if not old_sid or old_sid==new_sid:return 0
    old_events=con.execute('SELECT * FROM ima_reports.analysis_silicon_chart_corrections WHERE series_id=%s ORDER BY event_no',(old_sid,)).fetchall();store=SiliconSeries(con)
    for event in old_events:
        vid=None;cid=None
        if event['target_value_id']:
            v=con.execute('SELECT axis_date,value FROM ima_reports.analysis_silicon_chart_values WHERE id=%s',(event['target_value_id'],)).fetchone()
            vid=con.execute('SELECT id FROM ima_reports.analysis_silicon_chart_values WHERE series_id=%s AND axis_date=%s AND value=%s',(new_sid,v['axis_date'],v['value'])).fetchone()['id']
        if event['target_citation_id']:
            c=con.execute('SELECT c.*,v.axis_date,v.value FROM ima_reports.analysis_silicon_chart_citations c JOIN ima_reports.analysis_silicon_chart_values v ON v.id=c.value_id WHERE c.id=%s',(event['target_citation_id'],)).fetchone()
            options=con.execute('SELECT c.id,c.payload FROM ima_reports.analysis_silicon_chart_citations c JOIN ima_reports.analysis_silicon_chart_values v ON v.id=c.value_id WHERE v.series_id=%s AND v.axis_date=%s AND v.value=%s AND c.archive_id IS NOT DISTINCT FROM %s',(new_sid,c['axis_date'],c['value'],c['archive_id'])).fetchall()
            matches=[x for x in options if all(x['payload'].get(k)==c['payload'].get(k) for k in ('source_url','public_snapshot_sha256','quote','evidence_index'))]
            if not matches:raise ValueError('Cannot preserve retracted citation across metadata version')
            cid=matches[0]['id']
        store.correct(new_sid,str(event['axis_date']),event['action'],actor=event['actor'],reason='Carried from series '+old_sid+' event '+str(event['event_no'])+': '+event['reason'],target_value_id=vid,target_citation_id=cid,request_id=uuid.uuid5(uuid.UUID(str(new_sid)),str(event['request_id'])),apply=True)
    return len(old_events)

def import_history(path,source,*,apply=False,connection=None):
    raw=project_path(path).read_bytes();data=json.loads(raw);candidates=data['candidates'];groups={};excluded=[]
    breaks={}
    if source=='gfex':
        for variety in ('si','ps','lc','pt','pd'):
            days=sorted({c['date'] for c in candidates if c.get('variety')==variety})
            if not days:continue
            for missing in data.get('no_data',[]):
                if missing.get('variety')!=variety or not days[0]<missing['date']<days[-1]:continue
                index=bisect.bisect_right(days,missing['date'])
                if index<len(days):breaks.setdefault((variety,days[index]),[]).append(missing)
    for c in candidates:
        try:
            if c.get('measure_kind')=='period_change':raise ValueError('Non-week comparison basis retained in immutable source bundle; not graphed as weekly change')
            if c.get('date_review_required'):raise ValueError(c.get('date_review_reason') or 'Date review required')
            definition=definition_for(c,source);day=date.fromisoformat(c['date']);value=Decimal(str(c['value']))
            citation={**c,'archive_id':None,'source_sha256':None,'physical_page':None,'date_basis':{'kind':'publication_snapshot' if definition['axis_mode']=='report_date' else 'official_historical_body_date','date':c['date'],'publication_date':c.get('publication_date'),'body_month_day':c.get('body_month_day'),'year_inferred':c.get('year_inferred_from_publication',False)},'offer_role':'official_public_history_not_unique_market_truth'}
            if source=='gfex' and (c['variety'],c['date']) in breaks:citation.update(break_before=True,missing_trading_days_before=breaks[(c['variety'],c['date'])],break_reason='官方交易日有仓单空响应，不填0、不跨缺口连线')
            if source=='gfex':citation['source_page_url']='http://www.gfex.com.cn/gfex/tsgtsj/hqsj.shtml';citation['quote']='官方唯一'+c['subject']+'仓单小计 '+str(c['value'])+' 手'
            receipt=(_public_receipt if source=='smm' else _gfex_receipt)(citation,definition,day,value)
            group=groups.setdefault(definition['code'],{'definition':definition,'points':defaultdict(list)})
            group['points'][(c['date'],_number(value))].append(citation)
        except (ValueError,KeyError,TypeError) as exc:excluded.append({'date':c.get('date'),'source_url':c.get('source_url'),'quote':c.get('quote'),'reason':str(exc),'measure_kind':c.get('measure_kind')})
    store=SiliconSeries(connection);store.migrate();result={'source':source,'input_path':str(project_path(path).relative_to(ROOT)),'input_sha256':hashlib.sha256(raw).hexdigest(),'candidates':len(candidates),'accepted':len(candidates)-len(excluded),'excluded':excluded,'series':[],'applied':apply}
    class Rollback(Exception):pass
    try:
        with store.session() as con:
            for group in groups.values():
                definition,points,lineage=inherit_entry(con,group['definition'])
                for key,values in group['points'].items():points[key].extend(values)
                entry={'definition':definition,'actor':'sol-domain-history-review','reason':'Validate original public snapshot, exact date/scope/unit, unique official subtotal; preserve prior source versions and audit decisions.','points':[{'date':day,'value':value,'citations':cites} for (day,value),cites in sorted(points.items())]}
                imported=SiliconSeries(con).apply({'series':[entry]},apply=True);sid=imported['series'][0]
                imported['corrections_carried']=carry_corrections(con,lineage,sid,'sol-domain-history-review');result['series'].append(imported)
            if source=='smm':
                legacy=con.execute("SELECT DISTINCT ON(code) * FROM ima_reports.analysis_silicon_chart_series WHERE code LIKE 'smm_history_%delivery_included%' ORDER BY code,version DESC").fetchall()
                for old in legacy:
                    if old['definition'].get('status')=='superseded':continue
                    if con.execute('SELECT event_no FROM ima_reports.analysis_silicon_chart_corrections WHERE series_id=%s LIMIT 1',(old['id'],)).fetchone():raise ValueError('Existing correction on scope-reclassified legacy series requires explicit manual migration')
                    definition={**old['definition'],'version':old['version']+1,'status':'superseded','label':'历史口径分组原型（提及交割库不等于计入，已退役）','notice':'旧分组将标题提及误当计入，当前已退役；新分组只按逐篇公开原文列分项/提及待核重建，不承认旧组统计口径。'}
                    retired=SiliconSeries(con).apply({'series':[{'definition':definition,'actor':'sol-domain-history-review','reason':'Retire overbroad delivery-warehouse label; preserve original version and rebuild from each source candidate.','points':[]}]},apply=True)
                    result.setdefault('retired_scope_prototypes',[]).extend(retired['series'])
            if not apply:raise Rollback()
    except Rollback:pass
    return result

def main(argv=None):
    p=argparse.ArgumentParser();p.add_argument('source',choices=['smm','gfex','quotes']);p.add_argument('input');p.add_argument('--apply',action='store_true');p.add_argument('--receipt');args=p.parse_args(argv)
    result=import_quotes(args.input,apply=args.apply) if args.source=='quotes' else import_history(args.input,args.source,apply=args.apply)
    if args.receipt:project_path(args.receipt,must_exist=False).write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(json.dumps({k:v for k,v in result.items() if k!='excluded'},ensure_ascii=False));print('excluded',len(result.get('excluded',[])))

# Official annual contract-day tables remain separate from the chart-series menu.
def import_quotes(path,*,apply=False,connection=None):
    from psycopg.types.json import Jsonb
    raw=project_path(path).read_bytes();data=json.loads(raw);points=data['candidates'];cache={};prepared=[];unit_cache={}
    for c in points:
        key=(c['raw_snapshot_path'],c['raw_snapshot_sha256'])
        if key not in cache:
            body=project_path(key[0]).read_bytes()
            if hashlib.sha256(body).hexdigest()!=key[1]:raise ValueError('Annual CSV SHA mismatch')
            parsed=list(csv.DictReader(body.decode('utf-8-sig').splitlines()[1:]));cache[key]={(r.get('交易日期'),r.get('合约代码')):r for r in parsed}
        day=date.fromisoformat(c['date']);contract=c['contract'];row=c['selected_row'];source_row=cache[key].get((day.strftime('%Y%m%d'),contract))
        if source_row!=row or not re.fullmatch(c['variety']+r'\d{4}',contract):raise ValueError('Annual contract/date/raw row mismatch')
        subjects={'si':'工业硅','ps':'多晶硅','lc':'碳酸锂','pt':'铂','pd':'钯'}
        units={'si':'元/吨','ps':'元/吨','lc':'元/吨','pt':'元/克','pd':'元/克'}
        if c['variety'] not in subjects or c['subject']!=subjects[c['variety']] or c['unit']!=units[c['variety']] or row.get('品种名称')!=subjects[c['variety']] or not re.fullmatch(r'http[s]?://www\.gfex\.com\.cn/gfex/gfexfile/history/'+c['variety'].upper()+r'FUTURES'+str(day.year)+r'\.csv',c['source_url']):raise ValueError('Annual source variety/year/unit mismatch')
        if c['variety'] in ('lc','pt','pd'):
            evidence_key=(c.get('unit_source_raw_path'),c.get('unit_source_raw_sha256'))
            if not all(evidence_key):raise ValueError('Official quotation unit evidence required')
            if evidence_key not in unit_cache:
                evidence=project_path(evidence_key[0]).read_bytes()
                if hashlib.sha256(evidence).hexdigest()!=evidence_key[1]:raise ValueError('Official quotation unit evidence checksum mismatch')
                unit_cache[evidence_key]=''.join(evidence.decode('utf-8').split())
            expected='元（人民币）/吨' if c['variety']=='lc' else '元（人民币）/克'
            product_path={'lc':'tsl','pt':'sspzb','pd':'sspzp'}[c['variety']]
            if expected not in unit_cache[evidence_key] or not re.fullmatch(r'http[s]?://www\.gfex\.com\.cn/gfex/'+product_path+r'/sspz\.shtml',c.get('unit_source_url','')):raise ValueError('Official quotation unit evidence mismatch')
        def number(name):
            value=row.get(name)
            if value is None or str(value).strip() in ('','-','--','—'):return None
            result=Decimal(str(value).replace(',',''))
            if not result.is_finite():raise ValueError('Nonfinite annual numeric field')
            return result
        settlement=number('结算价')
        if settlement is None or settlement!=Decimal(c['value']):raise ValueError('Annual settlement differs from literal source')
        digest=_hash(c);ident=uuid.uuid5(NAMESPACE,'gfex-contract-day:'+digest)
        prepared.append((ident,digest,day,c['variety'],c['subject'],contract,settlement,number('开盘价'),number('最高价'),number('最低价'),number('收盘价'),number('前结算价'),number('成交量'),number('持仓量'),number('成交额'),c['unit'],c['source_url'],c['raw_snapshot_path'],c['raw_snapshot_sha256'],Jsonb(c)))
    store=AnalysisStore(connection)
    class Rollback(Exception):pass
    created=0
    try:
        with store.session() as con:
            con.execute((ROOT/'db/silicon_quotes_schema.sql').read_text())
            before=con.execute('SELECT count(*) AS n FROM ima_reports.analysis_gfex_contract_daily').fetchone()['n']
            with con.cursor() as cur:cur.executemany('''INSERT INTO ima_reports.analysis_gfex_contract_daily(id,fingerprint,trade_date,variety,subject,contract,settlement_price,open_price,high_price,low_price,close_price,previous_settlement,volume,open_interest,turnover,unit,source_url,raw_snapshot_path,raw_snapshot_sha256,payload) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',prepared)
            created=con.execute('SELECT count(*) AS n FROM ima_reports.analysis_gfex_contract_daily').fetchone()['n']-before
            if not apply:raise Rollback()
    except Rollback:pass
    return {'input':str(project_path(path).relative_to(ROOT)),'input_sha256':hashlib.sha256(raw).hexdigest(),'candidates':len(points),'raw_csv_files_checked_once':len(cache),'unit_evidence_files_checked_once':len(unit_cache),'created':created,'reused':len(points)-created,'applied':apply,'contracts_kept_separate':True,'no_continuous_contract_created':True}

def contract_daily(contract,*,date_from=None,date_to=None,connection=None):
    if not re.fullmatch(r'(?:si|ps|lc|pt|pd)\d{4}',contract):raise ValueError('Explicit listed contract required')
    with AnalysisStore(connection).session() as con:
        return json.loads(canonical(con.execute('''WITH r AS(SELECT *,row_number() OVER(PARTITION BY trade_date,contract ORDER BY known_at DESC,id) rank FROM ima_reports.analysis_gfex_contract_daily) SELECT * FROM r WHERE rank=1 AND contract=%s AND (%s::date IS NULL OR trade_date>=%s) AND (%s::date IS NULL OR trade_date<=%s) ORDER BY trade_date''',(contract,date_from,date_from,date_to,date_to)).fetchall()))

if __name__=="__main__":main()
