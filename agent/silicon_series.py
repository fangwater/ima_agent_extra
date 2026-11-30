"""Reviewed, source-scoped chart offers; report snapshots never impersonate statistical dates."""
from datetime import date
from decimal import Decimal
import hashlib
import json
import re
import uuid
from urllib.parse import urlsplit
from .storage import AnalysisStore,NAMESPACE,ROOT,canonical,project_path
from .fundamentals import decimal_value

def _hash(value):return hashlib.sha256(canonical(value).encode()).hexdigest()
def _number(value):return format(decimal_value(value).normalize(),'f')

def _public_receipt(citation,definition,day,value):
    path=project_path(citation['public_snapshot_path']);raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=citation['public_snapshot_sha256']:raise ValueError('Public source snapshot version changed')
    source=json.loads(raw);url=urlsplit(source['url'])
    if url.scheme!='https' or url.hostname!='hq.smm.cn' or url.query or source['url']!=citation['source_url'] or source.get('http_status')!=200:raise ValueError('Unapproved public source evidence')
    quote=citation['quote'];visible=source['public_page_text'].split('登录后查看全文',1)[0]
    if quote not in visible:raise ValueError('Public quote is not before the login gate')
    body=re.search(r'SMM(?:统计|数据)[，,：:\s]*(?:截至|截止)?(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日',quote)
    publication=re.search(r'发布时间[：:\s]*(\d{4})-(\d{2})-(\d{2})',visible)
    if not body:body=re.search(r'(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日SMM(?:统计|数据)',quote)
    if not publication:raise ValueError('Public publication date required')
    published=date(*map(int,publication.groups()))
    if body:
        year=int(body[1]) if body[1] else published.year;expected=date(year,int(body[2]),int(body[3]))
        if not body[1] and expected>published and published.month==1 and expected.month==12:expected=date(year-1,expected.month,expected.day)
        if expected!=day or expected>published:raise ValueError('Body statistical date conflicts with publication context; preserve for review')
    elif definition.get('axis_mode')=='report_date' and citation.get('statistical_date_unknown') and day==published:pass
    else:raise ValueError('Explicit statistical day missing; only independent disclosure snapshot allowed')
    if citation.get('date_review_required'):raise ValueError('Candidate statistical date requires independent review')
    scope=definition.get('statistical_scope_literal','主要地区社会库存')
    if scope=='国内社会库存':scope_present=bool(re.search(r'国内(?:工业硅|金属硅)社会库存',quote))
    else:scope_present=scope in quote
    detected_scope=next((label for label in ('全国部分地区社会库存','主要地区社会库存','全国社会库存','三地社会库存') if label in quote),None)
    if detected_scope is None:detected_scope='国内社会库存' if re.search(r'国内(?:工业硅|金属硅)社会库存',quote) else '社会库存'
    if not scope_present or scope!=detected_scope or definition['subject'] not in quote:raise ValueError('Public source statistical scope/actual subject differs from approved series')
    if citation.get('scope_literal') and citation['scope_literal']!=scope:raise ValueError('Candidate scope differs from approved series')
    kind=definition.get('measure_kind');normalization=None
    if kind=='absolute_total':
        amount=re.search(r'社会库存(?:共计|总计|合计|总量为|总量|为|共)?\s*(\d+(?:\.\d+)?)万吨',quote)
        if not amount or decimal_value(amount[1])!=value:raise ValueError('Absolute inventory not visible in public preview')
        raw_value=amount[1]
    elif kind=='weekly_change':
        movement=re.search(r'较上周(?:环比)?(减少|增加|下降|上升|微增|微减)(\d+(?:\.\d+)?)万吨',quote)
        if movement:
            raw_value=movement[2];expected=decimal_value(raw_value)*(-1 if movement[1] in ('减少','下降','微减') else 1)
            normalization='literal '+movement[1]+' -> '+('negative' if movement[1] in ('减少','下降','微减') else 'positive')+'; v1'
        elif re.search(r'较上周(?:环比)?持平',quote):raw_value='0';expected=Decimal(0);normalization='literal 持平 -> 0; v1'
        else:raise ValueError('Explicit public weekly movement required')
        if expected!=value:raise ValueError('Signed weekly change differs from source literal')
    else:raise ValueError('Unsupported public measure kind')
    if definition['unit']!='万吨' or definition['subject'] not in ('工业硅','金属硅'):raise ValueError('Public unit or actual subject mismatch')
    return {**citation,'archive_id':None,'source_sha256':None,'physical_page':None,'raw_value':raw_value,'normalized_value':_number(value),'normalization_rule':normalization,'public_content_sha256':source['content_sha256'],'retrieved_at':source['retrieved_at'],'absolute_total_visible_in_preview':kind=='absolute_total','market_truth_verified':False}

def _gfex_receipt(citation,definition,day,value):
    path=project_path(citation['raw_snapshot_path']);raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=citation['raw_snapshot_sha256']:raise ValueError('GFEX raw response checksum differs')
    meta_raw=project_path(citation['request_snapshot_path']).read_bytes()
    if hashlib.sha256(meta_raw).hexdigest()!=citation['request_snapshot_sha256']:raise ValueError('GFEX request receipt checksum differs')
    meta=json.loads(meta_raw);source_url=citation['source_url'];url=urlsplit(source_url);params=citation['request_params'];variety=definition['variety']
    if url.scheme not in ('http','https') or url.hostname!='www.gfex.com.cn' or url.path!='/u/interfacesWebTdWbillWeeklyQuotes/loadList' or url.query:raise ValueError('Unapproved GFEX warehouse source')
    if meta.get('url')!=source_url or meta.get('method')!='POST' or meta.get('parameters')!=params or meta.get('http_status')!=200 or meta.get('content_sha256')!=citation['raw_snapshot_sha256']:raise ValueError('GFEX candidate differs from immutable actual request receipt')
    if params.get('gen_date')!=day.strftime('%Y%m%d') or params.get('variety') not in ('',variety) or citation.get('variety')!=variety:raise ValueError('GFEX trading date or requested/target variety mismatch')
    subject={'si':'工业硅','ps':'多晶硅','lc':'碳酸锂','pt':'铂','pd':'钯'}[variety]
    if definition.get('measure_kind')!='warehouse_receipts' or definition['unit']!='手' or definition['subject']!=subject:raise ValueError('GFEX warehouse contracts must stay separate in lots')
    if citation.get('unit_source_raw_path'):
        unit_raw=project_path(citation['unit_source_raw_path']).read_bytes()
        if hashlib.sha256(unit_raw).hexdigest()!=citation.get('unit_source_raw_sha256') or citation.get('unit_source_url')!='http://www.gfex.com.cn/gfex/xhtml/js/hqsj_tjsj.js' or '仓单量、增减：手' not in unit_raw.decode('utf-8'):raise ValueError('Official warehouse unit evidence differs')
        if citation.get('unit')!='手' or citation.get('physical_unit_conversion_applied') is not False:raise ValueError('Official warehouse lots cannot be converted to physical inventory units')
    response=json.loads(raw,parse_float=str);rows=response.get('data')
    if str(response.get('code'))!='0' or not isinstance(rows,list) or not rows:raise ValueError('No successful GFEX rows; never convert failure to zero')
    selected=[(i,r) for i,r in enumerate(rows) if r.get('varietyOrder')==variety and str(r.get('variety','')).endswith('小计')]
    totals=[(i,r) for i,r in enumerate(rows) if r.get('variety')=='总计']
    if len(selected)!=1 or len(totals)!=1:raise ValueError('GFEX requires unique target subtotal and unique total')
    index,row=selected[0]
    if citation.get('selected_row_index')!=index or citation.get('selected_row')!=row:raise ValueError('GFEX selected row index/content mismatch')
    if decimal_value(str(row.get('wbillQty')))!=value or value<0 or value!=value.to_integral_value():raise ValueError('GFEX warehouse subtotal differs or is not a nonnegative integer')
    if params['variety']:
        if citation.get('total_row_index')!=totals[0][0] or citation.get('total_row')!=totals[0][1]:raise ValueError('GFEX filtered total row index/content mismatch')
        if any(r.get('varietyOrder') not in ('',variety) for r in rows) or decimal_value(str(totals[0][1].get('wbillQty')))!=value:raise ValueError('Filtered GFEX total and target subtotal do not agree')
    if citation.get('detail_row_indices') is not None:
        details=[(i,r) for i,r in enumerate(rows) if r.get('varietyOrder')==variety and not str(r.get('variety','')).endswith('小计')]
        summed=sum((decimal_value(str(r['wbillQty'])) for i,r in details),Decimal(0))
        if citation['detail_row_indices']!=[i for i,r in details] or summed!=value or decimal_value(citation['detail_sum'])!=value:raise ValueError('GFEX target detail cross-check differs; do not add subtotals twice')
    return {**citation,'archive_id':None,'source_sha256':None,'physical_page':None,'quote':'官方'+subject+'仓单小计 '+_number(value)+' 手（唯一品种小计；不叠加全市场总计）','date_basis':{'kind':'actual_request_trading_date','date':str(day),'request_params':params,'request_receipt_sha256':citation['request_snapshot_sha256']},'raw_value':str(row['wbillQty']),'source_version':citation['raw_snapshot_sha256'],'market_truth_verified':False}

class SiliconSeries(AnalysisStore):
    def migrate(self):
        with self.session() as con:con.execute((ROOT/'db/silicon_series_schema.sql').read_text())
    def apply(self,payload,*,apply=False):
        from psycopg.types.json import Jsonb
        class Rollback(Exception):pass
        result={'series':[],'citations_created':0,'citations_reused':0,'applied':apply}
        try:
            with self.session() as con:
                for entry in payload['series']:
                    definition=entry['definition'];actor=entry['actor'];reason=entry['reason']
                    if not actor or not reason:raise ValueError('Explicit series reviewer and reason required')
                    for key in ('code','label','subject','scope_literal','source','unit','axis_mode','axis_label','notice','metric_literal','report_publisher'):
                        if not definition.get(key):raise ValueError('Explicit series '+key+' required')
                    if definition['axis_mode'] not in ('statistical_date','report_date'):raise ValueError('Unsupported date axis')
                    if definition.get('standardization_level')!='source_scoped':raise ValueError('Report chart offers must remain source_scoped')
                    if definition.get('comparability')!='unverified':raise ValueError('Report chart offers cannot assert cross-source comparability')
                    digest=_hash(definition);sid=uuid.uuid5(NAMESPACE,'silicon-chart-series:'+digest)
                    prior=con.execute('SELECT fingerprint FROM ima_reports.analysis_silicon_chart_series WHERE code=%s AND version=%s FOR UPDATE',(definition['code'],definition.get('version',1))).fetchone()
                    if prior and prior['fingerprint']!=digest:raise ValueError('Immutable chart identity; increment version')
                    con.execute('INSERT INTO ima_reports.analysis_silicon_chart_series(id,code,version,fingerprint,definition,actor,reason) VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',(sid,definition['code'],definition.get('version',1),digest,Jsonb(definition),actor,reason))
                    result['series'].append(str(sid))
                    for point in entry['points']:
                        day=date.fromisoformat(point['date']);value=decimal_value(point['value']);pid=uuid.uuid5(sid,str(day)+':'+_number(value))
                        con.execute('INSERT INTO ima_reports.analysis_silicon_chart_values(id,series_id,axis_date,value) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',(pid,sid,day,value))
                        for citation in point['citations']:
                            if definition.get('source_kind') in ('public_preview','official_gfex_warehouse'):
                                receipt=(_public_receipt if definition['source_kind']=='public_preview' else _gfex_receipt)(citation,definition,day,value)
                                cdigest=_hash({'point_id':str(pid),'receipt':receipt});cid=uuid.uuid5(NAMESPACE,'silicon-chart-citation:'+cdigest)
                                inserted=con.execute('INSERT INTO ima_reports.analysis_silicon_chart_citations(id,value_id,archive_id,fingerprint,payload,actor,reason) VALUES(%s,%s,NULL,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id',(cid,pid,cdigest,Jsonb(receipt),actor,reason)).fetchone()
                                result['citations_created' if inserted else 'citations_reused']+=1
                                continue
                            row=con.execute('SELECT source_sha256,payload FROM ima_reports.analysis_silicon_archive WHERE id=%s',(citation['archive_id'],)).fetchone()
                            if not row or row['source_sha256']!=citation['source_sha256']:raise ValueError('Chart source SHA/archived version mismatch')
                            raw=row['payload']
                            if raw['record_type']!='reported_observation' or raw.get('value') is None or decimal_value(raw['value'])!=value:raise ValueError('Chart values must equal the cited report observation, never forecasts or derived changes')
                            if raw.get('report_publisher')!=definition['report_publisher'] or raw.get('metric')!=definition['metric_literal'] or raw['dimensions'].get('original_source')!=definition.get('original_source_literal'):raise ValueError('Source publisher, literal metric/scope or original source differs from approved series identity')
                            if raw.get('unit')!=definition['unit'] or raw.get('subject')!=definition['subject']:raise ValueError('Chart unit/actual subject differs from source')
                            if definition.get('source_kind')=='report_archive_observation':
                                if definition.get('source_sha256_literal') and row['source_sha256']!=definition['source_sha256_literal']:raise ValueError('Unknown scope must remain within the declared source PDF')
                                if raw.get('commodity')!=definition.get('commodity') or raw.get('dimensions')!=definition.get('dimensions_literal') or raw.get('dimension_applicability',{})!=definition.get('dimension_applicability_literal',{}):raise ValueError('Commodity or full literal dimensions differ from scoped series identity')
                            elif not any(k in raw['metric'] for k in ('社会库存','社库')) or any(k in raw['metric'] for k in ('减少量','变化')):raise ValueError('Only literal social inventory levels may enter these scoped charts')
                            index=citation['evidence_index'];evidence=raw['evidence']
                            if isinstance(index,bool) or not isinstance(index,int) or not 0<=index<len(evidence) or evidence[index]['physical_page']!=citation['physical_page']:raise ValueError('Chart evidence must belong to same archived source page')
                            basis=citation.get('date_basis') or {}
                            if definition['axis_mode']=='report_date':
                                if str(day)!=raw.get('report_date') or basis.get('kind')!='report_disclosure':raise ValueError('Snapshot axis must equal actual report date; no statistical date promotion')
                                if citation.get('statistical_period_end') is not None:raise ValueError('Report snapshot cannot invent statistical period')
                            else:
                                if basis.get('kind') not in ('explicit_full_statistical_date','explicit_month_day_report_year') or basis.get('date')!=str(day) or not basis.get('literal'):raise ValueError('Statistical axis requires reviewed explicit date basis')
                                match=re.search(r'(?:(\d{4})[年/\-])?(\d{1,2})[月./\-](\d{1,2})日?',basis['literal'])
                                if not match or int(match[2])!=day.month or int(match[3])!=day.day or (match[1] and int(match[1])!=day.year):raise ValueError('Point date differs from its explicit source date literal')
                                raw_date_text=(raw.get('statistical_period_literal') or '')+' '.join(e['quote'] for e in evidence)
                                if basis['literal'] not in re.sub(r'\s+','',raw_date_text):raise ValueError('Date literal must be present in the archived period/evidence, never report date substitution')
                                if basis['kind']=='explicit_month_day_report_year' and (not raw.get('report_date') or int(raw['report_date'][:4])!=day.year):raise ValueError('Inferred year differs from original report context')
                                if basis['kind']=='explicit_month_day_report_year' and (not basis.get('year_evidence') or not basis.get('year_inferred') or basis.get('external_year_confirmed') is not False):raise ValueError('Report-context year inference must stay explicit and externally unconfirmed')
                            receipt={**citation,'raw_value':raw['value'],'report_date':raw.get('report_date'),'report_publisher':raw.get('report_publisher'),'series_axis_mode':definition['axis_mode']}
                            cdigest=_hash({'point_id':str(pid),'receipt':receipt});cid=uuid.uuid5(NAMESPACE,'silicon-chart-citation:'+cdigest)
                            inserted=con.execute('INSERT INTO ima_reports.analysis_silicon_chart_citations(id,value_id,archive_id,fingerprint,payload,actor,reason) VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id',(cid,pid,citation['archive_id'],cdigest,Jsonb(receipt),actor,reason)).fetchone()
                            result['citations_created' if inserted else 'citations_reused']+=1
                if not apply:raise Rollback()
        except Rollback:pass
        return result

    def correct(self,series_id,day,action,*,actor,reason,target_value_id=None,target_citation_id=None,request_id=None,apply=False):
        from psycopg.types.json import Jsonb
        if not isinstance(actor,str) or not actor.strip() or not isinstance(reason,str) or not reason.strip():raise ValueError('Correction requires actor and reason')
        if action not in {'select_value','clear_selection','retract_value','restore_value','retract_citation','restore_citation'}:raise ValueError('Unknown correction action')
        sid=uuid.UUID(str(series_id));day=date.fromisoformat(day);rid=uuid.UUID(str(request_id)) if request_id else uuid.uuid4()
        vid=uuid.UUID(str(target_value_id)) if target_value_id else None;cid=uuid.UUID(str(target_citation_id)) if target_citation_id else None
        request={'series_id':str(sid),'date':str(day),'action':action,'actor':actor,'reason':reason,'target_value_id':str(vid) if vid else None,'target_citation_id':str(cid) if cid else None};digest=_hash(request)
        class Rollback(Exception):pass
        result=None
        try:
            with self.session() as con:
                con.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',('silicon-correction:'+str(sid)+':'+str(day),))
                previous=con.execute('SELECT * FROM ima_reports.analysis_silicon_chart_corrections WHERE request_id=%s',(rid,)).fetchone()
                if previous:
                    if previous['fingerprint']!=digest:raise ValueError('Correction request ID already belongs to different immutable action')
                    return json.loads(canonical({**previous,'reused':True,'applied':apply}))
                if not con.execute('SELECT id FROM ima_reports.analysis_silicon_chart_values WHERE series_id=%s AND axis_date=%s',(sid,day)).fetchone():raise ValueError('Unknown series/date slot')
                if vid:
                    target=con.execute('SELECT id FROM ima_reports.analysis_silicon_chart_values WHERE id=%s AND series_id=%s AND axis_date=%s',(vid,sid,day)).fetchone()
                    if not target:raise ValueError('Target value is not in the same series/date')
                if cid:
                    target=con.execute('SELECT c.id FROM ima_reports.analysis_silicon_chart_citations c JOIN ima_reports.analysis_silicon_chart_values v ON v.id=c.value_id WHERE c.id=%s AND v.series_id=%s AND v.axis_date=%s',(cid,sid,day)).fetchone()
                    if not target:raise ValueError('Target citation is not in the same series/date')
                if action.endswith('_value') and (not vid or cid):raise ValueError('Value action requires exactly target_value_id')
                if action.endswith('_citation') and (not cid or vid):raise ValueError('Citation action requires exactly target_citation_id')
                if action=='clear_selection' and (vid or cid):raise ValueError('Clear selection has no target')
                old,events=_slot_state(con,sid,day);new=json.loads(canonical(old))
                if action=='select_value':
                    data=_read(sid,con);point=next(p for p in data['points'] if p['date']==str(day));variant=next(v for v in point['variants'] if v['id']==str(vid))
                    if not variant['active']:raise ValueError('Restore withdrawn source evidence before selecting it')
                    new['selected_value_id']=str(vid)
                elif action=='clear_selection':new['selected_value_id']=None
                else:
                    key='withdrawn_value_ids' if action.endswith('_value') else 'retracted_citation_ids';target=str(vid or cid);members=set(new[key])
                    if action.startswith('retract_'):members.add(target)
                    else:members.discard(target)
                    new[key]=sorted(members)
                row=con.execute('INSERT INTO ima_reports.analysis_silicon_chart_corrections(request_id,fingerprint,series_id,axis_date,action,target_value_id,target_citation_id,old_state,new_state,actor,reason) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *',(rid,digest,sid,day,action,vid,cid,Jsonb(old),Jsonb(new),actor,reason)).fetchone()
                result=json.loads(canonical({**row,'reused':False,'applied':apply}))
                if not apply:raise Rollback()
        except Rollback:pass
        return result

def _slot_state(con,series_id,day):
    events=con.execute('SELECT * FROM ima_reports.analysis_silicon_chart_corrections WHERE series_id=%s AND axis_date=%s ORDER BY event_no',(series_id,day)).fetchall()
    state={'selected_value_id':None,'withdrawn_value_ids':[],'retracted_citation_ids':[]}
    if events:state=events[-1]['new_state']
    return state,events

def _read(series_id,con):
    row=con.execute('SELECT * FROM ima_reports.analysis_silicon_chart_series WHERE id=%s',(series_id,)).fetchone()
    if not row:return None
    current_version=con.execute('SELECT max(version) AS n FROM ima_reports.analysis_silicon_chart_series WHERE code=%s',(row['code'],)).fetchone()['n']
    series={**row['definition'],'is_current_version':row['version']==current_version and row['definition'].get('status')!='superseded','current_version':current_version,'id':str(row['id']),'reviewed_at':row['reviewed_at'],'reviewer':row['actor'],'review_reason':row['reason']}
    values=con.execute('SELECT * FROM ima_reports.analysis_silicon_chart_values WHERE series_id=%s ORDER BY axis_date,value',(series_id,)).fetchall();grouped={};refs=0;active_refs=0
    citation_rows=con.execute('SELECT c.* FROM ima_reports.analysis_silicon_chart_citations c JOIN ima_reports.analysis_silicon_chart_values v ON v.id=c.value_id WHERE v.series_id=%s ORDER BY c.established_at,c.id',(series_id,)).fetchall()
    by_value={}
    for citation in citation_rows:by_value.setdefault(citation['value_id'],[]).append(citation)
    events_by_day={}
    for event in con.execute('SELECT * FROM ima_reports.analysis_silicon_chart_corrections WHERE series_id=%s ORDER BY event_no',(series_id,)).fetchall():events_by_day.setdefault(str(event['axis_date']),[]).append(event)
    def slot_state(day):
        events=events_by_day.get(str(day),[])
        return (events[-1]['new_state'] if events else {'selected_value_id':None,'withdrawn_value_ids':[],'retracted_citation_ids':[]}),events
    for value in values:
        state,events=slot_state(value['axis_date'])
        withdrawn=str(value['id']) in state['withdrawn_value_ids']
        citations=by_value.get(value['id'],[])
        if not citations:continue
        entries=[]
        for c in citations:
            status='value_withdrawn' if withdrawn else 'retracted' if str(c['id']) in state['retracted_citation_ids'] else 'active'
            entries.append({**c['payload'],'citation_id':str(c['id']),'status':status,'established_at':c['established_at'],'reviewer':c['actor'],'review_reason':c['reason']})
            active_refs+=status=='active'
        refs+=len(entries)
        grouped.setdefault(str(value['axis_date']),[]).append({'id':str(value['id']),'value':_number(value['value']),'active':any(c['status']=='active' for c in entries),'known_at':value['known_at'],'citations':entries})
    points=[]
    for day,variants in sorted(grouped.items()):
        state,events=slot_state(day);selected=state['selected_value_id'];active=[v for v in variants if v['active']];choice=None
        if selected:
            target=next(v for v in variants if v['id']==selected)
            event=next(e for e in reversed(events) if e['action']=='select_value')
            choice={'value_id':selected,'value':target['value'],'active':target['active'],'actor':event['actor'],'reason':event['reason'],'created_at':event['created_at']}
            status='selected' if target['active'] else 'selection_without_active_evidence';current=target['value'] if target['active'] else None
        else:
            status='observed' if len(active)==1 else 'conflict' if len(active)>1 else 'retracted';current=active[0]['value'] if len(active)==1 else None
        points.append({'break_before':any(c.get('break_before',False) for v in variants for c in v['citations'] if c['status']=='active'),'date':day,'value':current,'status':status,'variants':variants,'current_selection':choice,'correction_history':events})
    return json.loads(canonical({'series':series,'points':points,'counts':{'points':len(points),'references':refs,'active_references':active_refs,'conflicts':sum(p['status']=='conflict' for p in points),'corrected_dates':sum(bool(p['correction_history']) for p in points)}}))

def read_series(series_id,connection=None):
    ident=uuid.UUID(str(series_id))
    with AnalysisStore(connection).session() as con:return _read(ident,con)

def list_series(connection=None):
    with AnalysisStore(connection).session() as con:
        rows=con.execute("SELECT DISTINCT ON(code) id,definition FROM ima_reports.analysis_silicon_chart_series ORDER BY code,version DESC").fetchall();output=[]
        for row in rows:
            if row['definition'].get('status')=='superseded':continue
            data=_read(row['id'],con);output.append({**data['series'],'counts':data['counts']})
    return output

def main(argv=None):
    import argparse,sys
    argv=list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0]=='correct':
        p=argparse.ArgumentParser();p.add_argument('series_id');p.add_argument('date');p.add_argument('--action',required=True,choices=['select_value','clear_selection','retract_value','restore_value','retract_citation','restore_citation']);p.add_argument('--value-id');p.add_argument('--citation-id');p.add_argument('--actor',required=True);p.add_argument('--reason',required=True);p.add_argument('--request-id');p.add_argument('--apply',action='store_true');args=p.parse_args(argv[1:])
        store=SiliconSeries();store.migrate();result=store.correct(args.series_id,args.date,args.action,actor=args.actor,reason=args.reason,target_value_id=args.value_id,target_citation_id=args.citation_id,request_id=args.request_id,apply=args.apply)
    else:
        p=argparse.ArgumentParser();p.add_argument('input');p.add_argument('--apply',action='store_true');args=p.parse_args(argv)
        store=SiliconSeries();store.migrate();result=store.apply(json.loads(project_path(args.input).read_text()),apply=args.apply)
    print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':main()
