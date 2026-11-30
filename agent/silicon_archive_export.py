"""Neutral tables and original-evidence links for the silicon archive."""
import csv
from decimal import Decimal
import html
import json
import os
from pathlib import Path
from urllib.parse import quote
from .storage import ROOT,canonical,project_path

TYPE_NAMES={'reported_observation':'报告所述观测','statistical_estimate':'统计估计','forecast':'未来预测','author_view':'作者判断'}
VIEW_NAMES={'state_assessment':'状态判断','trend_expectation':'趋势预期','price_expectation':'价格预期','strategy':'策略建议','risk_condition':'风险条件','unspecified':'未分类'}
from .commodities import COMMODITIES as TOPICS
HEADERS=['专题品种','实际对象/合约','指标','陈述类型','数值/范围及单位','统计期原文/起止','报告日/目录日','机构','观点类别/方向/目标','期限/条件/驱动','关键口径及可比缺口','原文证据','原PDF物理页']
def text(v): return canonical(v) if isinstance(v,(list,dict)) else '' if v is None else str(v)
def value_display(r):
    if r.get('threshold_literal') or r.get('bound_literal') or r.get('value_literal'): value=r.get('threshold_literal') or r.get('bound_literal') or r['value_literal']
    elif r.get('value') is not None:value=r['value']
    else:
        lo=r.get('range_low',r.get('value_lower'));hi=r.get('range_high',r.get('value_upper'))
        value=f'{lo} — {hi}' if lo is not None and hi is not None else ((text(r.get('bound_operator'))+' ' if r.get('bound_operator') else '单边界（关系见原文） ')+text(lo if lo is not None else hi)) if lo is not None or hi is not None else '未给数值'
    return text(value)+(' '+r['unit'] if r.get('unit') and r['unit'] not in text(value) else '')
def summary_cells(r,link_label):
    dims=r.get('dimensions',{}); names={'region':'地区','grade':'规格','original_source':'原始来源','method':'方法','sample':'样本','frequency':'频率'}
    unit_scope='；'.join(names[k]+':'+text(v) for k,v in dims.items() if v is not None and k in names)
    missing=r.get('comparability_missing',[])
    if missing:unit_scope+='\n待核:'+','.join(missing)
    view=' / '.join(filter(None,[VIEW_NAMES.get(r.get('view_kind'),'未分类') if r['record_type']=='author_view' else '',r.get('direction_literal'),r.get('target_variable')]))
    dates='报告:'+text(r.get('report_date'))+' / 目录:'+text(r.get('catalog_date'))
    if r.get('date_conflict'): dates+=' [冲突]'
    horizon='\n'.join(filter(None,[r.get('horizon_literal'),('起止:'+text(r.get('horizon_start'))+' — '+text(r.get('horizon_end'))) if r.get('horizon_start') or r.get('horizon_end') else '',r.get('conditions_literal'),r.get('drivers_literal')]))
    period=r.get('statistical_period_literal') or '未明确'
    if r.get('statistical_period_start') or r.get('statistical_period_end'):period+='\n'+text(r.get('statistical_period_start'))+' — '+text(r.get('statistical_period_end'))
    actual=text(r.get('subject'))
    contract=r.get('target_contract',r.get('contract'))
    if contract and contract not in actual:actual+=' / '+text(contract)
    return [TOPICS.get(r['commodity'],r['commodity']),actual or '未知',r['metric'],TYPE_NAMES[r['record_type']],value_display(r),period,dates,r['report_publisher'],view,horizon,unit_scope,'\n'.join(e['quote'] for e in r['evidence']),link_label]

def comparison_candidates(rows):
    groups={}
    for r in rows:
        if r['record_type'] not in {'author_view','forecast'}:continue
        target=r.get('target_variable') or r['metric']
        contract=r.get('target_contract',r.get('contract'))
        group=(r.get('subject') or ('unknown:'+r['archive_id']),target,contract)
        groups.setdefault(group,[]).append(r)
    output=[]
    for group,items in sorted(groups.items(),key=lambda entry:canonical(entry[0])):
        varying=[k for k in ('view_kind','unit','horizon_start','horizon_end','statistical_period_start','statistical_period_end') if len({canonical(r.get(k)) for r in items})>1]
        for r in sorted(items,key=lambda r:(r.get('report_date') or '',r.get('report_publisher') or '',r['archive_id'])):
            reasons=['待核:'+','.join(r.get('comparability_missing',[]))] if r.get('comparability_missing') else []
            if varying:reasons.append('并列字段不同:'+','.join(varying))
            output.append({'actual_subject':r.get('subject'),'target_literal':group[1],'contract':group[2],'report_date':r.get('report_date'),'publisher':r['report_publisher'],'view_kind':VIEW_NAMES.get(r.get('view_kind'),'未分类'),'direction_literal':r.get('direction_literal'),'range_or_value':value_display(r),'horizon_literal':r.get('horizon_literal'),'horizon_start':r.get('horizon_start'),'horizon_end':r.get('horizon_end'),'conditions_literal':r.get('conditions_literal'),'drivers_literal':r.get('drivers_literal'),'comparison_limitations':'；'.join(reasons) or '仅候选并列，未批准同口径','archive_id':r['archive_id'],'evidence':r['evidence'],'source_sha256':r['source_sha256']})
    return output

def export_archive(store,directory,*,commodity=None,record_type=None):
    output=project_path(directory,must_exist=False);output.mkdir(parents=True,exist_ok=True)
    records=store.records(commodity=commodity,record_type=record_type)
    rows=[{**e['payload'],'archive_id':e['id'],'version':e['version'],'comparability_status':e['comparability_status'],'comparability_key':e['comparability_key']} for e in records]
    with store.session() as con:
        sources={r['sha256']:r['file_path'] for r in con.execute('SELECT DISTINCT sha256,file_path FROM ima_reports.catalog WHERE file_path IS NOT NULL').fetchall()}
    def evidence_link(r,e):
        p=sources[r['source_sha256']];return quote(os.path.relpath(p,output),safe='/')+'#page='+str(e['physical_page'])
    counts={t:sum(r['record_type']==t for r in rows) for t in TYPE_NAMES}
    numeric_records=sum(r.get('value') is not None or any(r.get(k) is not None for k in ('range_low','range_high','value_lower','value_upper')) for r in rows)
    null_numeric_candidates=sum(r['record_type']!='author_view' and r.get('value') is None and not any(r.get(k) is not None for k in ('range_low','range_high','value_lower','value_upper')) for r in rows)
    consistency={status:sum(r['source_consistency']==status for r in rows) for status in ('report_consistent','needs_review')}
    comparability={status:sum(r['comparability_status']==status for r in rows) for status in ('compatible_identity','review_required')}
    candidate_causes={'layout_notes':sum(bool(r.get('layout_issue')) for r in rows),'layout_review_pending':sum(bool(r.get('layout_issue')) and not any(e.get('method')=='visual_readout' and e.get('exact_label') for e in r['evidence']) for r in rows),'date_conflict':sum(bool(r.get('date_conflict')) for r in rows),'comparability_review':comparability['review_required']}

    candidates=comparison_candidates(rows)
    (output/'comparison_candidates.json').write_text(json.dumps(candidates,ensure_ascii=False,indent=2))
    (output/'records.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2))
    fields=sorted({k for r in rows for k in r})
    with (output/'records.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.writer(f);w.writerow(fields);w.writerows([text(r.get(k)) for k in fields] for r in rows)
    coverage={}
    inventory=ROOT/'data/agent/silicon_archive/inventory.json'
    if inventory.exists():
        for d in json.loads(inventory.read_text())['documents']:
            if d['classification']!='gfex':continue
            coverage[d['sha256']]={'source_sha256':d['sha256'],'title':' / '.join(d['titles']),'page_count':d['page_count'],'native_extracted_pages':d.get('native_pages'),'native_read_pages':None,'pages_with_records':[],'records':0,'status':'partial','open_items':['有原生文本不代表已阅读或完整提取；图表/扫描表格可能仍待核']}
    for path in sorted((ROOT/'data/agent/silicon_archive').glob('*coverage.json')):
        data=json.loads(path.read_text());data=data if isinstance(data,list) else data.get('documents',data.get('sources',[]))
        for d in data:
            sha=d.get('source_sha256',d.get('sha256'))
            if sha not in coverage:continue
            item=coverage[sha]
            for k in ('native_read_pages','open_items','unreviewed_or_incomplete_pages','status'):
                if k in d:item[k]=d[k]
    for r in rows:
        item=coverage.setdefault(r['source_sha256'],{'source_sha256':r['source_sha256'],'title':'','page_count':None,'native_extracted_pages':None,'native_read_pages':None,'pages_with_records':[],'records':0,'status':'partial','open_items':[]})
        item['records']+=1;item['pages_with_records']=sorted(set(item['pages_with_records'])|{e['physical_page'] for e in r['evidence']})
    gaps=list(coverage.values())
    for item in gaps:
        item['extractor_unreviewed_pages']=item.get('unreviewed_or_incomplete_pages')
        # No source currently certifies complete archival of any whole physical page.
        item['unreviewed_or_incomplete_pages']=[page for page in range(1,(item.get('page_count') or 0)+1) if page not in item.get('fully_archived_pages',[])]
    stats={'records':len(rows),'numeric_or_range_records':numeric_records,'null_numeric_candidates':null_numeric_candidates,'source_consistency_counts':consistency,'comparability_counts':comparability,'candidate_cause_counts':candidate_causes,'by_type':counts,'source_inventory':len(gaps),'sources_with_records':sum(x['records']>0 for x in gaps),'pages_with_records':sum(len(x['pages_with_records']) for x in gaps),'coverage':gaps,'notice':'与报告一致不代表市场真实性；有记录不代表页或全文完成。'}
    (output/'coverage.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2))
    import openpyxl
    from openpyxl.styles import Alignment,Font
    wb=openpyxl.Workbook();wb.remove(wb.active)
    def sheet(name,headers,data):
        ws=wb.create_sheet(name);ws.append(headers)
        for line in data:ws.append([text(v) if isinstance(v,(dict,list)) else v for v in line])
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for cell in ws[1]:cell.font=Font(bold=True)
        for col in ws.columns:ws.column_dimensions[col[0].column_letter].width=22
        for line in ws.iter_rows(min_row=2):
            for cell in line:cell.alignment=Alignment(wrap_text=True,vertical='top')
        return ws
    def excel_number(value):
        if value is None:return None
        number=Decimal(str(value))
        return number if len(number.as_tuple().digits)<=15 else str(value)+' [超过Excel15位精度，保留文本]'
    for kind,name in TYPE_NAMES.items():
        selected=[r for r in rows if r['record_type']==kind]
        excel_headers=HEADERS[:5]+['单值（数值排序）','下限（数值排序）','上限（数值排序）']+HEADERS[5:]
        excel_rows=[]
        for r in selected:
            cells=summary_cells(r,'物理页'+','.join(str(e['physical_page']) for e in r['evidence']))
            excel_rows.append(cells[:5]+[excel_number(r.get('value')),excel_number(r.get('range_low',r.get('value_lower'))),excel_number(r.get('range_high',r.get('value_upper')))]+cells[5:])
        ws=sheet(name,excel_headers,excel_rows)
        ws.column_dimensions['O'].width=65;ws.column_dimensions['N'].width=45
        for i,r in enumerate(selected,2):ws.cell(i,16).hyperlink=evidence_link(r,r['evidence'][0]);ws.cell(i,16).style='Hyperlink'
    candidate_keys=['actual_subject','target_literal','contract','report_date','publisher','view_kind','direction_literal','range_or_value','horizon_literal','horizon_start','horizon_end','conditions_literal','drivers_literal','comparison_limitations','evidence']
    candidate_headers=['实际对象','目标原文','明确合约','报告日','机构','观点类别','方向原文','数值/上下限','期限原文','期限起','期限止','条件原文','驱动原文','不能直接比较的差异/缺口','原文证据']
    sheet('观点候选对照',candidate_headers,[[r.get(k) for k in candidate_keys] for r in candidates])
    sheet('可比组',['记录ID','专题','实际对象','指标','状态','独立分组键','待核原因'],[[r['archive_id'],TOPICS[r['commodity']],r.get('subject'),r['metric'],r['comparability_status'],r['comparability_key'],r.get('comparability_missing')] for r in rows])
    coverage_headers=['原PDF SHA','报告名','总页数','原生文本提取页数','确认原生已读页','有归档条目页','未确认完整归档物理页','记录数','覆盖状态','未完成说明']
    coverage_keys=['source_sha256','title','page_count','native_extracted_pages','native_read_pages','pages_with_records','unreviewed_or_incomplete_pages','records','status','open_items']
    sheet('覆盖缺口',coverage_headers,[[d.get(k) for k in coverage_keys] for d in gaps])
    numeric_keys={'value','range_low','range_high','value_lower','value_upper'}
    sheet('完整机器字段',fields,[[excel_number(r.get(k)) if k in numeric_keys else text(r.get(k)) for k in fields] for r in rows]);wb.save(output/'archive.xlsx')
    esc=lambda x:html.escape(text(x),quote=True)
    body=['<!doctype html><meta charset="utf-8"><title>硅专题数据归档</title><style>body{font:14px sans-serif;padding:20px;color:#233}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd;padding:8px;vertical-align:top;min-width:90px}th{background:#edf2f7;position:sticky;top:0}td{max-width:300px;white-space:pre-wrap}details{max-width:500px}input,select{padding:7px;margin:10px}</style><h1>硅专题数据归档</h1><p>与原报告一致 ≠ 市场真实性认证。观测、估计、预测、作者判断分列；未知口径不合并。未提炼市场结论。</p>',f'<p>当前 {len(rows)} 条档案；有明确数值/区间 {numeric_records} 条，作者判断 {counts["author_view"]} 条，仅文字/未读数数值候选 {null_numeric_candidates} 条。与报告一致 {consistency["report_consistent"]} 条、来源待核 {consistency["needs_review"]} 条；口径待核 {comparability["review_required"]} 条。布局待核 {candidate_causes["layout_review_pending"]} 条、日期冲突 {candidate_causes["date_conflict"]} 条（类别可重叠）。</p><p>有条目 {stats["sources_with_records"]}/{len(gaps)} 份原PDF；{stats["pages_with_records"]} 个物理页有条目。全部覆盖状态为 partial；有条目不代表整页完成。</p>','<a href="archive.xlsx">下载Excel</a> · <a href="records.csv">CSV</a> · <a href="records.json">JSON</a><br><label>类型<select id="type"><option value="">全部</option>'+''.join('<option value="'+k+'">'+v+'</option>' for k,v in TYPE_NAMES.items())+'</select></label><label>检索对象/指标/原文<input id="query"></label><div style="overflow:auto"><table><thead><tr>'+''.join('<th>'+h+'</th>' for h in HEADERS)+'</tr></thead><tbody>']
    for r in rows:
        cells=summary_cells(r,'');body.append('<tr data-type="'+r['record_type']+'">')
        for i,v in enumerate(cells):
            if i==12:
                links=' '.join('<a href="'+esc(evidence_link(r,e))+'">原PDF第'+str(e['physical_page'])+'页</a>' for e in r['evidence'])
                vhtml=links+'<details><summary>SHA与完整字段</summary><pre>'+esc(json.dumps(r,ensure_ascii=False,indent=2))+'</pre></details>'
            elif i==11:vhtml='<details open><summary>逐字证据</summary>'+esc(v)+'</details>'
            else:vhtml=esc(v)
            body.append('<td>'+vhtml+'</td>')
        body.append('</tr>')
    body.append('</tbody></table></div><h2>观点与预测候选对照</h2><p>只按明确实际对象、目标原文字段或明确合约并列。不批准同口径、不合并、不求平均；缺口和字段差异逐条保留。</p><div style="overflow:auto"><table><tr>'+''.join('<th>'+h+'</th>' for h in candidate_headers)+'</tr>')
    for r in candidates:body.append('<tr>'+''.join('<td>'+esc(r.get(k))+'</td>' for k in candidate_keys)+'</tr>')
    body.append('</table></div><details><summary>全部原PDF覆盖与缺口（含0记录来源）</summary><table><tr>'+''.join('<th>'+h+'</th>' for h in coverage_headers)+'</tr>')
    for d in gaps:body.append('<tr>'+''.join('<td>'+esc(d.get(k))+'</td>' for k in coverage_keys)+'</tr>')
    body.append('</table></details><script>function filter(){let t=document.querySelector("#type").value,q=document.querySelector("#query").value.toLowerCase();document.querySelectorAll("tbody tr[data-type]").forEach(r=>r.hidden=!!((t&&r.dataset.type!==t)||(q&&!r.textContent.toLowerCase().includes(q))))}document.querySelector("#type").onchange=filter;document.querySelector("#query").oninput=filter</script>')
    (output/'index.html').write_text('\n'.join(body))
    return {k:stats[k] for k in ('records','numeric_or_range_records','null_numeric_candidates','by_type','source_consistency_counts','comparability_counts','candidate_cause_counts','source_inventory','sources_with_records','pages_with_records')}
