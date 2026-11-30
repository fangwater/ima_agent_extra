"""Read-only display grouping; immutable source series and their decisions stay intact."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from .paths import ROOT
from .storage import AnalysisStore, canonical
from .silicon_series import list_series, read_series


def grouping_key(series):
    if series.get('source_kind')=='public_preview' and series.get('source',{}).get('publisher')=='SMM':
        return ('smm',series['source']['publisher'],series.get('subject'),series.get('statistical_scope_literal'),series.get('measure_kind'),series.get('axis_mode'),series.get('unit'))
    if series.get('source_kind')=='report_archive_observation':
        path=ROOT/'data/agent/commodity_archive/reviewed_chart_offers.json'
        if path.is_file():
            for offer in json.loads(path.read_text()).get('offers',[]):
                if series.get('report_publisher')==offer['publisher'] and series.get('source_sha256_literal') in offer['source_sha256'] and [series.get('subject'),series.get('metric'),series.get('unit')] in offer['identities']:
                    return ('report_offer',offer['code'],series.get('commodity'),series.get('subject'),series.get('metric'),series.get('unit'),series.get('axis_mode'))
    return ('original',series['id'])


def view_id(key):
    return 'view_'+hashlib.sha256(canonical(key).encode()).hexdigest()[:24]


def aggregate(documents, trading_dates=None):
    """Pure projection, honoring each original node's effective value and withdrawals."""
    first=documents[0]['series'];key=grouping_key(first);series=deepcopy(first)
    series.update(id=view_id(key),is_chart_view=True,source_series=[{k:d['series'].get(k) for k in ('id','code','version','label','scope_variant')} for d in documents])
    if key[0]=='smm':
        series['scope_variant']=None
        series['label']='SMM '+first['subject']+' '+first['statistical_scope_literal']+' '+('总量' if first['measure_kind']=='absolute_total' else '周环比变动')+('（披露日）' if first['axis_mode']=='report_date' else '（统计日）')
        series['scope_literal']=first['statistical_scope_literal']
        series['notice']='同来源、品名、原文字面统计范围、指标、日期轴及单位的公开披露展示聚合；交割库措辞逐点保留，不认证历史样本或方法始终一致。缺失不补值，异值不平均。'
    if key[0]=='report_offer':
        series['label']=first['report_publisher']+' '+first['subject']+' '+first['metric']+'（同模板来源视图）'
        series['scope_literal']='同机构同报告模板、原文对象/指标/单位；原始统计来源、地区、方法及样本未明确'
        series['notice']='经逐份核对的同机构同模板原文披露视图；未知口径仍保留，不代表严格标准化。相同日期重复转引仅并列引用，异值保留冲突，不增加独立观测权重。年份按报告年推定的点明确保留日期依据。'
        series['is_reviewed_source_offer']=True
    by_day={}
    for doc in documents:
        source=doc['series']
        for p in doc['points']:
            by_day.setdefault(p['date'],[]).append((source,p))
    points=[]
    for day,entries in sorted(by_day.items()):
        variants=[];lineage=[];effective=set();unresolved=False
        for source,p in entries:
            lineage.append(dict(series_id=source['id'],scope_variant=source.get('scope_variant'),**{k:p.get(k) for k in ('status','value','current_selection','correction_history')}))
            if p['value'] is not None:effective.add(Decimal(p['value']))
            unresolved|=p['status']=='conflict'
            for v in p['variants']:
                v=deepcopy(v);v['source_series_id']=source['id'];v['scope_variant']=source.get('scope_variant')
                for c in v['citations']:c.update(source_series_id=source['id'],scope_variant=source.get('scope_variant'))
                variants.append(v)
        # Equal numbers share a display variant, retaining every original ID/citation.
        merged={}
        for v in variants:
            k=(Decimal(v['value']),v['active'])
            if k not in merged:merged[k]={**v,'original_value_ids':[v['id']]}
            else:merged[k]['citations'].extend(v['citations']);merged[k]['original_value_ids'].append(v['id'])
        conflict=unresolved or len(effective)>1
        value=format(next(iter(effective)),'f') if len(effective)==1 and not conflict else None
        status='conflict' if conflict else ('selected' if any(p['status']=='selected' for _,p in entries) else 'observed') if value is not None else ('selection_without_active_evidence' if any(p['status']=='selection_without_active_evidence' for _,p in entries) else 'retracted')
        points.append(dict(date=day,value=value,status=status,variants=list(merged.values()),source_points=lineage,scope_variants=sorted({s.get('scope_variant') for s,_ in entries if s.get('scope_variant')}),current_selection=entries[0][1].get('current_selection') if len(entries)==1 else None,correction_history=[e for _,p in entries for e in p['correction_history']],break_before=any(p.get('break_before',False) for _,p in entries)))
    calendar=sorted(set(trading_dates or []))
    if first.get('source_kind')=='official_gfex_warehouse':
        series['max_gap_days']=None;series['continuity_basis']='stored_official_trading_dates'
        previous=None
        for p in points:
            missing=[d for d in calendar if previous and previous<d<p['date'] and d not in by_day]
            p['missing_trading_dates_before']=missing
            p['break_before']=p['break_before'] or bool(missing)
            previous=p['date']
    refs=[c for p in points for v in p['variants'] for c in v['citations']]
    counts=dict(points=len(points),references=len(refs),active_references=sum(c['status']=='active' for c in refs),conflicts=sum(p['status']=='conflict' for p in points),corrected_dates=sum(bool(p['correction_history']) for p in points))
    series['counts']=counts
    series['coverage']=dict(source_series_count=len(documents),offered_dates=len(points),first_date=points[0]['date'] if points else None,last_date=points[-1]['date'] if points else None,date_axis=first.get('axis_mode'),missing_policy='缺失不补零；公开披露缺周或官方交易日缺报断线',notice='仅覆盖已保存来源的可见披露，不是完整历史数据库',calendar_dates=len(calendar) if calendar else None)
    return dict(series=series,points=points,counts=counts)


def _groups(con):
    groups={}
    for s in list_series(connection=con):groups.setdefault(view_id(grouping_key(s)),[]).append(s)
    return groups


def _read(members,con):
    calendar=[]
    if members[0].get('source_kind')=='official_gfex_warehouse':
        calendar=[str(r['trade_date']) for r in con.execute('SELECT DISTINCT trade_date FROM ima_reports.analysis_gfex_contract_daily WHERE variety=%s ORDER BY trade_date',(members[0]['variety'],)).fetchall()]
    return aggregate([read_series(s['id'],connection=con) for s in members],calendar)


def list_chart_views(connection=None):
    with AnalysisStore(connection).session() as con:return [_read(m,con)['series'] for m in _groups(con).values()]


def read_chart_view(identifier,connection=None):
    with AnalysisStore(connection).session() as con:
        members=_groups(con).get(identifier)
        return _read(members,con) if members else None
