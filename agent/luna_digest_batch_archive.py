"""Publish a verified partial candidate archive from a completed fresh batch.

No model calls or database writes. Each reused review must match the complete
claim/mention/evidence subgraph; formats and supported labels grant no admission.
"""
import argparse
from collections import Counter
from pathlib import Path

from .luna_digest_initial import ROOT, _read, _write, _sha, _rooted
from .luna_digest_native_wire import verified_run
from .luna_digest_progress import page_ledger

VERSION = 'luna-digest-batch-archive-v1'


def build(batch_dir, output_dir, *, recovery_overlays=(), repair_overlays=()):
    batch = _rooted(batch_dir); out = _rooted(output_dir, exists=False)
    # Derived artifacts live outside immutable receipts.
    if out == batch or out.is_relative_to(batch):raise ValueError('Archive must be outside the batch receipt')
    state = _read(batch/'batch.json')
    if (batch/'batch.sha256').read_text().strip()!=_sha(batch/'batch.json'):
        raise ValueError('Batch checksum mismatch')
    if state.get('status')!='finished_with_pending_admission':raise ValueError('Batch not finished')
    if state['identity']['route']!='fresh' or state['simulation']:
        raise ValueError('Archive requires a real fresh-route batch')
    overlays={}
    for value in recovery_overlays:
        folder=_rooted(value);saved=verified_run(folder,lock_name='.fresh-review.lock')
        if saved['identity'].get('simulation'):raise ValueError('Cannot mix simulated reviews')
        source=saved['result']['source']
        if source in overlays:raise ValueError('Ambiguous recovery overlay')
        overlays[source]=folder
    repairs={}
    for value in repair_overlays:
        folder=_rooted(value);saved=verified_run(folder,lock_name='.backlog.lock')
        source=saved['identity']['source']
        if saved['identity'].get('simulation') or source in repairs:raise ValueError('Invalid/ambiguous repair overlay')
        repairs[source]=folder
    reports=[];call_rows=[];tokens=Counter()
    for task in state['tasks']:
        folder=batch/task['key']
        actual={str(p.relative_to(batch)) for p in folder.rglob('*') if p.is_file()}
        if actual!=set(task.get('artifacts',{})):raise ValueError('Task artifacts changed')
        for rel,h in task.get('artifacts',{}).items():
            p=batch/rel
            if not p.resolve().is_relative_to(folder) or _sha(p)!=h:raise ValueError('Task artifact checksum mismatch')
        if _sha(ROOT/task['pdf'])!=task['sha256']:raise ValueError('Source PDF changed')
        pages=[]
        if (folder/'initial/run.json').exists():
            initial=verified_run(folder/'initial',lock_name='.initial.lock')
            for page in task['pages']:
                source=folder/'initial/pages'/f'{page:04d}'
                fresh=folder/'reviewed'/f'{page:04d}'
                overlay=overlays.pop(str(source.relative_to(ROOT)),None)
                if overlay:fresh=overlay
                if not (fresh/'run.json').exists():
                    pages.append({'page_number':page,'status':'no_fresh_receipt','claims':[],'counts':{}});continue
                saved=verified_run(fresh,lock_name='.fresh-review.lock')
                if saved['identity'].get('simulation') or saved['result']['source']!=str(source.relative_to(ROOT)):
                    raise ValueError('Fresh receipt source mismatch')
                if saved['identity']['source_run_sha256']!=_sha(folder/'initial/run.json'):
                    raise ValueError('Fresh receipt initial hash mismatch')
                repair=folder/'repaired'/f'{page:04d}'
                additional=[]
                if not overlay and (repair/'run.json').exists():
                    r=verified_run(repair,lock_name='.backlog.lock')
                    if r['identity']['source']!=str(fresh.relative_to(ROOT)) or r['identity']['source_sha256']!=_sha(fresh/'run.json'):
                        raise ValueError('Repair receipt chain mismatch')
                    additional=[repair]
                external=repairs.pop(str(fresh.relative_to(ROOT)),None)
                if external:
                    r=verified_run(external,lock_name='.backlog.lock')
                    if additional or r['identity']['source_sha256']!=_sha(fresh/'run.json'):
                        raise ValueError('Ambiguous or mismatched repair receipt chain')
                    additional=[external]
                ledger=page_ledger(source,fresh,additional_dirs=additional)
                final=additional[-1] if additional else fresh
                ledger['wire']=_read(final/'wire-final.json')
                ledger['validation_errors']=[p for p in _read(final/'projection-final.json')['partitions'] if not p['structural_valid']]
                ledger['page_number']=page
                ledger['original_initial_claim_count']=len(_read(source/'extract/response.json')['response']['claims'])
                ledger['review_gaps']=[]
                for stage in [fresh,*additional]:
                    if (stage/'review-normalized.json').exists():
                        review=_read(stage/'review-normalized.json')
                        ledger['review_gaps'].append({'artifact':str((stage/'review-normalized.json').relative_to(ROOT)),
                            **{k:review.get(k,[]) for k in ['omissions','source_gaps','visual_gaps']}})
                for row in ledger['claims']:
                    f={x['name']:x['value'] for x in row['claim']['fields']}
                    gaps=[]
                    if f.get('value') is not None and not f.get('unit'):gaps.append('numeric_unit_unknown')
                    if f.get('value') is not None and f.get('measure_type') in {None,'unknown'}:gaps.append('measure_type_unknown')
                    if not row['claim']['source_ids']:gaps.append('original_source_graph_unresolved')
                    row['comparability_gaps']=gaps;row['factor_admission_allowed']=False
                pages.append(ledger)
            physical=initial['identity']['page_count']
        else:physical=None
        reports.append({'task':task['key'],'pdf':task['pdf'],'pdf_sha256':task['sha256'],
            'physical_pages':physical,'selected_pages':task['pages'],'pages':pages,
            'counts':dict(Counter(c['status'] for p in pages for c in p['claims'])),
            'full_document_coverage':False})
    if overlays:raise ValueError('Recovery overlay is outside this batch')
    if repairs:raise ValueError('Repair overlay is outside this batch')
    roots=[batch,*[_rooted(p) for p in recovery_overlays],*[_rooted(p) for p in repair_overlays]]
    # A code-recovered patch still consumed its original model call. Follow
    # immutable reuse receipts so successful recovery cannot hide that cost.
    checked=set()
    for root in roots:
        if root in checked:continue
        checked.add(root)
        if (root/'.backlog.lock').exists():
            saved=verified_run(root,lock_name='.backlog.lock')
            reused=saved['identity'].get('reuse_patch')
            if reused:
                old=_rooted(ROOT/reused['source']);verified_run(old,lock_name='.backlog.lock')
                if _sha(old/'run.json')!=reused['run_sha256']:raise ValueError('Reused patch receipt changed')
                if old not in checked:roots.append(old)
    seen_calls=set()
    for root in roots:
        for reservation in sorted(root.rglob('reservation.json')):
            if reservation in seen_calls:continue
            seen_calls.add(reservation)
            stage=reservation.parent
            wrapper=_read(stage/'response.json') if (stage/'response.json').exists() else None
            failure=_read(stage/'failure.json') if (stage/'failure.json').exists() else None
            meta=(wrapper or {}).get('meta',{});usage=meta.get('usage')
            audit=meta.get('transport_diagnostic',{})
            if wrapper and (not audit.get('tool_audit_complete') or audit.get('tool_call_count')!=0
                            or audit.get('tool_policy_violation') or audit.get('tool_policy')!='forbid'):
                raise ValueError('Cannot publish an unaudited model response')
            if usage:
                for k,v in usage.items():
                    if isinstance(v,int):tokens[k]+=v
            req=_read(stage/'request.json')
            category='initial_extraction' if stage.name=='extract' else 'empty_recovery' if stage.name=='empty-recovery' else 'semantic_patch' if stage.name=='patch' else 'review'
            call_rows.append({'reservation':str(reservation.relative_to(ROOT)),'category':category,
                'requested_model':req.get('model'),'returned_model':meta.get('returned_model'),
                'status':'failed' if failure else 'returned' if wrapper else 'uncommitted',
                'usage':usage,'failure':failure,'complete_zero_tool_audit':bool(wrapper and audit.get('tool_audit_complete'))})
    counts=dict(Counter(c['status'] for report in reports for page in report['pages'] for c in page['claims']))
    result={'version':VERSION,'reports':len(reports),'candidates':sum(counts.values()),'counts':counts,
        'model_calls':len(call_rows),'calls_by_category':dict(Counter(c['category'] for c in call_rows)),
        'reported_tokens':dict(tokens),'usage_incomplete':any(c['usage'] is None for c in call_rows),
        'processed_physical_pages':sum(len(r['pages']) for r in reports),
        'total_physical_pages':sum(r['physical_pages'] or 0 for r in reports),
        'database_writes':0,'admission_allowed':False,'full_document_coverage':False,
        'batch_sha256':_sha(batch/'batch.json'),'development_ai_cost_included':False}
    out.mkdir(parents=True,exist_ok=True)
    _write(out/'candidate-archive.json',{'result':result,'reports':reports})
    _write(out/'result.json',result);_write(out/'call-ledger.json',{'calls':call_rows,'reported_totals':dict(tokens)})
    _write(out/'next-worklist.json',{'candidates':[{'task':r['task'],**c} for r in reports for p in r['pages'] for c in p['claims'] if c['status']!='supported'],
        'coverage':[{'task':r['task'],'selected_pages':r['selected_pages'],'physical_pages':r['physical_pages'],
            'review_gaps':[g for p in r['pages'] for g in p.get('review_gaps',[])]} for r in reports]})
    def cell(v):return str(v if v is not None else '未知').replace('|','／').replace('\n',' ')
    lines=['# 新研报结构化候选档案','','选定页面的事实、估计、预期和作者观点逐条归档；单位、来源、口径与全文覆盖缺口继续可见。',
           '',f"本批 {len(reports)} 份PDF，{result['candidates']}条候选；状态：{counts}。",'']
    for report in reports:
        lines.extend(['## '+Path(report['pdf']).stem,'',f"[原PDF]({ROOT/report['pdf']})",''])
        for page in report['pages']:
            lines.extend([f"### 原第{page['page_number']}页",'',
                f"[完整原页截图]({ROOT/page['source_page']/'page.png'})" if 'source_page' in page else '没有可发布的提取收据。','',
                '| ID | 类型 | 指标 | 值 | 单位 | 度量 | 原时段 | 状态 | 陈述 |','|---|---|---|---|---|---|---|---|---|'])
            mentions={m['key']:m['literal'] for m in page.get('wire',{}).get('mentions',[])}
            for row in page['claims']:
                c=row['claim'];f={x['name']:x['value'] for x in c['fields']}
                values=[c['key'],c['kind'],'、'.join(mentions.get(k,k) for k in c['metric_mention_ids']),f.get('value'),f.get('unit'),f.get('measure_type'),f.get('period_text'),row['status'],c['statement']]
                lines.append('| '+' | '.join(cell(v) for v in values)+' |')
            lines.append('')
    lines.extend([f"[完整字段、实体角色、原文证据及审核依据]({out/'candidate-archive.json'})",'',
        f"[待办及覆盖缺口]({out/'next-worklist.json'}) · [调用与已报告token]({out/'call-ledger.json'})",''])
    (out/'REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('batch');parser.add_argument('output');parser.add_argument('--recovery-overlay',action='append',default=[])
    parser.add_argument('--repair-overlay',action='append',default=[])
    args=parser.parse_args();print(build(args.batch,args.output,recovery_overlays=args.recovery_overlay,
        repair_overlays=args.repair_overlay))


if __name__=='__main__':main()
