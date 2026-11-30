"""Build a local pilot landing page from actual validated run receipts."""
import html
import os
from pathlib import Path
from .paths import ROOT,local_path,write_json

def export_pilot_index(receipt, output_dir='exports/pilot', root=ROOT):
    root=Path(root).resolve();directory=local_path(output_dir,root,must_exist=False);directory.mkdir(parents=True,exist_ok=True)
    rows=receipt.get('documents',[]);automatic=receipt.get('automated_documents',[])
    def href(path):return os.path.relpath(local_path(path,root),directory)
    md=['# 研报消化 Agent 真实试点','', '本入口链接实际产物。PDF 原件保持不变；原页与证据可回查。partial 表示仍有未提取或未核实内容，不代表整篇充分理解。','', '会话辅助结果标记 agent_assisted；非交互 Codex CLI 结果单独标记 codex_cli。模型名称是请求配置，若通道未返回实际模型则保留未知。','']
    h=['<!doctype html><html lang="zh"><meta charset="utf-8"><title>研报消化 Agent 真实试点</title><style>body{font:16px/1.7 system-ui;max-width:1100px;margin:36px auto;padding:0 24px;color:#24303d}article{border:1px solid #ddd;border-radius:8px;margin:18px 0;padding:18px}a{color:#12619a}.note{background:#fff3d5;padding:16px}small{color:#556}</style><h1>研报消化 Agent 真实试点</h1><p class="note">这里展示实际处理产物。点击每份报告可查摘要、图表裁剪、物理页图与原文证据。partial 表示未完成所有内容提取或存在未核实口径。原件字节保持不变。</p><p>会话辅助与非交互自动流程分别标记。模型名为请求配置；通道未返回实际模型时保留未知。</p>']
    for label,entries in [('会话辅助试点',rows),('非交互自动流程验证',automatic)]:
        md += ['## '+label,''];h += ['<h2>'+label+'</h2>']
        for r in entries:
            title=r['title'];ex=r['export'];counts=r['ingest']['counts'];mode=r.get('mode','agent_assisted' if label=='会话辅助试点' else 'codex_cli');status=r.get('status','partial')
            desc=f'{mode} · {status} · {counts["pages"]}页 · {counts["evidence"]}条证据 · {counts["claims"]}条陈述 · {counts["charts"]}张图表'
            md += [f'- [{title}]({href(ex["html"])}) · [Markdown]({href(ex["markdown"])})', '  '+desc]
            h += ['<article><h3>'+html.escape(title)+'</h3><p>'+html.escape(desc)+'</p><p><a href="'+html.escape(href(ex['html']),quote=True)+'">阅读消化报告</a> · <a href="'+html.escape(href(ex['markdown']),quote=True)+'">Markdown</a> · <a href="'+html.escape(href(r['analysis_path']),quote=True)+'">结构化结果</a></p><small>PDF SHA-256 '+html.escape(r['sha256'])+'</small></article>']
    if (root/'exports/fundamentals/smm_aluminium_inventory.svg').exists():
        md += ['', '## 基本面维护实物', '', '[铝库存来源限定单点图](../fundamentals/smm_aluminium_inventory.svg) · [CSV](../fundamentals/smm_aluminium_inventory.csv) · [数据](../fundamentals/smm_aluminium_inventory.series.json)', '', '2026-11-02：54.70 万吨；来源限定，具体样本/方法/频率未核实。不插值或倒推历史点。']
        h += ['<h2>基本面维护实物</h2><p><a href="../fundamentals/smm_aluminium_inventory.svg">铝库存单点图</a> · <a href="../fundamentals/smm_aluminium_inventory.csv">CSV</a> · <a href="../fundamentals/smm_aluminium_inventory.series.json">底层数据</a></p><p>2026-11-02：54.70 万吨；source_scoped，comparability unverified。样本、方法和频率待核；无插值和历史倒推点。</p>']
    rejected=root/'data/agent/automated_e2e_v2_run.json'
    if rejected.is_file():
        from .paths import read_json
        attempt=read_json(rejected)
        if attempt.get('status')=='rejected_before_publication':
            raw=href(attempt['extraction_path']); reason=href(rejected)
            md += ['', '## 最近未通过的自动尝试', '', '新schema提取一次通过，随后Sol摘要支持门槛未通过，未写入分析库、未生成发布报告，也不计入成功文档。具体逐句审查理由当次未保留；来源候选与统一拒绝原因可查看。', '', f'[未通过回执]({reason}) · [原始未审核候选]({raw})']
            h += ['<h2>最近未通过的自动尝试</h2><p class="note">新schema提取一次通过，随后Sol摘要支持门槛未通过，未写入分析库、未生成发布报告，也不计入成功文档。具体逐句审查理由当次未保留；仍保留最新通过版本供阅读。</p><p><a href="'+html.escape(reason,quote=True)+'">未通过原因与状态</a> · <a href="'+html.escape(raw,quote=True)+'">原始未审核候选</a></p>']
    md += ['', '## 当前边界','', '- 原生文字、坐标、逐页PDF和整页渲染已实现；OCR未接入。', '- 图表定性描述与精确标签分开，未从曲线虚构数值。', '- 标准序列需要明确口径与审核；完整自动源刷新、全库调度及精度评估待后续验证。','']
    h += ['<h2>当前边界</h2><p>本轮验证原生文字、坐标、逐页PDF、整页渲染、证据、部分结构化内容和入库导出。OCR、完整自动源刷新、全库调度和精度评估仍待后续验证。定性图表没有虚构曲线数值。</p></html>']
    (directory/'index.md').write_text('\n'.join(md)+'\n');(directory/'index.html').write_text('\n'.join(h)+'\n');write_json(directory/'receipt.json',receipt)
    return {'html':str((directory/'index.html').relative_to(root)),'markdown':str((directory/'index.md').relative_to(root))}

def finalize_pilot(manifest_path='data/agent/pilot_manifest.json', auto_analysis=None, root=ROOT):
    """Validate, import twice, read back current runs and rebuild the pilot index."""
    from collections import Counter
    from .paths import read_json,sha256
    from .validation import validate_analysis,merge_document
    from .storage import AnalysisStore
    from .export import export_document
    root=Path(root).resolve();manifest=read_json(local_path(manifest_path,root));store=AnalysisStore();store.migrate()
    rows=[];automatic=[];statuses=Counter();claims=Counter();counts=Counter();paths_ok=True
    for row in manifest['documents']:
        prepared=read_json(local_path(row['prepared_path'],root));digest=row['sha256']
        ap=f'artifacts/{digest}/analysis/agent-assisted-v1/analysis.json'
        if digest.startswith('c7a9ed8d'):
            options=[f'artifacts/{digest}/analysis/{version}/analysis.json' for version in ['codex-cli-e2e-v2','codex-cli-e2e-v1','codex-cli-reviewed-v2']]
            ap=auto_analysis or next((path for path in options if (root/path).is_file()),options[-1])
        analysis=read_json(local_path(ap,root));validation=validate_analysis(prepared,analysis,root)
        source=local_path(prepared['pdf_path'],root);paths_ok &= source.is_relative_to(root) and sha256(source)==digest
        document=merge_document(prepared,analysis,root);store.ingest_document(document,dry_run=True)
        first=store.ingest_document(document);second=store.ingest_document(document)
        if not second['reused'] or first['run_id']!=second['run_id']:
            raise ValueError('Repeat import failed idempotency check')
        exported=export_document(prepared,analysis,root=root)
        entry={**row,'analysis_path':ap,'mode':analysis['provenance']['mode'],'status':analysis['status'],'validation':validation,'ingest':first,'repeat_ingest':second,'export':exported}
        (automatic if analysis['provenance']['mode']=='codex_cli' else rows).append(entry)
        statuses[analysis['status']]+=1;claims.update(c['status'] for c in analysis['claims']);counts.update(first['counts'])
    current=rows+automatic;run_ids=[x['ingest']['run_id'] for x in current]
    readback={}
    with store.session() as connection:
        row=connection.execute('SELECT count(*) AS runs,count(DISTINCT sha256) AS documents FROM ima_reports.analysis_runs WHERE id=ANY(%s::uuid[])',(run_ids,)).fetchone()
        readback['runs'],readback['unique_documents']=row['runs'],row['documents']
        for name,table in [('pages','analysis_pages'),('evidence','analysis_evidence'),('claims','analysis_claims'),('charts','analysis_report_charts'),('summaries','analysis_summaries')]:
            readback[name]=connection.execute('SELECT count(*) AS value FROM ima_reports.'+table+' WHERE run_id=ANY(%s::uuid[])',(run_ids,)).fetchone()['value']
        before=connection.execute('SELECT count(*) AS value FROM ima_reports.analysis_runs').fetchone()['value']
    for row in current:
        p=read_json(local_path(row['prepared_path'],root));a=read_json(local_path(row['analysis_path'],root));store.ingest_document(merge_document(p,a,root))
    with store.session() as connection:
        after=connection.execute('SELECT count(*) AS value FROM ima_reports.analysis_runs').fetchone()['value']
    if before!=after:raise ValueError('Repeated pilot import created duplicate runs')
    summary={'unique_documents':len(current),'page_count':counts['pages'],'evidence_count':counts['evidence'],'claim_count':counts['claims'],'chart_count':counts['charts'],'status_counts':dict(statuses),'claim_status_counts':dict(claims),'agent_assisted_documents':len(rows),'codex_cli_documents':len(automatic),'source_sha_and_nvme_paths_verified':bool(paths_ok),'repeat_import_no_new_runs':before==after,'readback':readback,'historical_versions_excluded':True}
    receipt={'schema_version':'1.0','status':'completed_partial_analysis','summary':summary,'documents':rows,'automated_documents':automatic,
        'limitations':['Purposive small pilot; no accuracy percentage established.','All document analyses are partial; OCR is not implemented.','Only explicit labels/text values are numerical candidates; chart curves were not digitized.','Fundamentals single point is source_scoped/comparability unverified; external source refresh is not connected.'],
        'fundamentals_receipt':'data/agent/fundamentals_pilot_result.json','duplicate_prepare_receipt':'data/agent/duplicate_prepare_receipt.json',
        'automatic_e2e_receipt':'data/agent/automated_e2e_run.json',
        'latest_automatic_attempt_receipt':'data/agent/automated_e2e_v2_run.json',
        'saved_version_repeat_receipt':'data/agent/automated_e2e_v1_repeat.json'}
    write_json(root/'data/agent/pilot_run.json',receipt);write_json(root/'data/agent/pilot_verification.json',summary)
    receipt['index']=export_pilot_index(receipt,root=root);write_json(root/'data/agent/pilot_run.json',receipt)
    return {'summary':summary,'index':receipt['index'],'receipt':'data/agent/pilot_run.json'}
