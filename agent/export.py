"""Readable reports with links to physical page images and evidence crops."""
import hashlib
import html
import json
import os
from pathlib import Path
from PIL import Image
from .paths import ROOT, local_path, write_json, relative
from .validation import merge_document

def export_document(prepared, analysis, output_dir=None, root=ROOT):
    root = Path(root).resolve()
    document = merge_document(prepared,analysis,root)
    fingerprint = hashlib.sha256(json.dumps(analysis,ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:12]
    directory = local_path(output_dir or f'exports/digested/{prepared["sha256"]}/{fingerprint}',root,must_exist=False)
    directory.mkdir(parents=True, exist_ok=True)
    def link(path):
        return os.path.relpath(local_path(path,root),directory)
    title = analysis['summary'].get('title') or prepared.get('reports',[{}])[0].get('title') or prepared['sha256']
    lines=[f'# {title}', '', f'状态：{analysis["status"]}；处理方式：{analysis["provenance"]["mode"]}；物理页：{prepared["page_count"]}', '',f'[原始 PDF]({link(prepared["pdf_path"])})', '']
    h=[f'<!doctype html><html lang="zh"><meta charset="utf-8"><title>{html.escape(title)}</title>', '<style>body{font:16px/1.65 system-ui;max-width:1050px;margin:32px auto;padding:0 24px;color:#24303d}img{max-width:100%;border:1px solid #ddd}article{border-top:1px solid #ddd;padding:18px 0}small{color:#566}a{color:#12619a}.warning{background:#fff3d5;padding:14px}</style>',f'<h1>{html.escape(title)}</h1><p class="warning">状态：{html.escape(analysis["status"])}；处理方式：{html.escape(analysis["provenance"]["mode"])}；{prepared["page_count"]} 个物理页。仅显示来源支持的提取，未读内容见未解决项。</p>', f'<p><a href="{html.escape(link(prepared["pdf_path"]),quote=True)}">原始 PDF</a></p>']
    evidence = {x['id']:x for x in analysis['evidence']}
    claims = {c['id']:c for c in analysis['claims']}
    def combined_refs(item):
        refs=list(item.get('evidence_ids',[]))
        for ident in item.get('claim_ids',[]):
            refs.extend(claims[ident].get('evidence_ids',[]))
        return list(dict.fromkeys(refs))
    def citations(item):
        refs=combined_refs(item)
        return ' '.join(f'[{e}](#evidence-{e})' for e in refs)
    digest=analysis['provenance'].get('summary_support',{}).get('mode')=='verified_claim_digest'
    if prepared.get('is_test'):
        lines+=['测试派生副本；不计入真实研报数量。',''];h+=['<p class="warning">测试派生副本；不计入真实研报数量。</p>']
        parent=prepared.get('parent_source',{})
        if parent.get('pdf_path'):
            parent_link=link(parent['pdf_path']);page_label=', '.join(str(x) for x in parent.get('physical_pages',[]))
            lines+=[f'[父原件物理第{page_label}页]({parent_link})','']
            h+=[f'<p><a href="{html.escape(parent_link,quote=True)}">父原件物理第{html.escape(page_label)}页</a></p>']
    if prepared.get('probe_only') or analysis['provenance'].get('probe_only'):
        lines+=['Schema验证探针：仅检查明确选定页；不替代原报告完整版本、不计为新增完整研报。',''];h+=['<p class="warning">Schema验证探针：仅检查明确选定页；不替代原报告完整版本、不计为新增完整研报。</p>']
    if digest:
        lines+=['全文摘要支持性未通过；以下为逐字保留的已核实陈述，需人工审核。',''];h+=['<p class="warning">全文摘要支持性未通过；以下为逐字保留的已核实陈述，需人工审核。</p>']
    for label,key in [('已核实要点' if digest else '摘要','points'),('风险','risks')]:
        lines += [f'## {label}', '']
        h += [f'<h2>{label}</h2><ul>']
        for item in analysis['summary'].get(key,[]):
            lines.append('- '+item['text']+' '+citations(item))
            refs=' '.join(f'<a href="#evidence-{html.escape(e,quote=True)}">[{html.escape(e)}]</a>' for e in combined_refs(item))
            h.append('<li>'+html.escape(item['text'])+' '+refs+'</li>')
        lines.append('');h.append('</ul>')
    lines += ['## 未解决项',''];h += ['<h2>未解决项</h2><ul>']
    for item in analysis['summary'].get('open_items',[]):
        lines.append('- '+str(item)); h.append('<li>'+html.escape(str(item))+'</li>')
    h.append('</ul>')
    lines += ['', '## 页覆盖','']; h += ['<h2>页覆盖</h2><ul>']
    pages={p['page_number']:p for p in prepared['pages']}
    for row in analysis['page_coverage']:
        page=pages[row['page_number']];href=link(page['image_path'])
        desc=f'第 {row["page_number"]} 页：{row["status"]}；'+'；'.join(row.get('open_items',[]))
        lines.append(f'- [{desc}]({href})');h.append(f'<li><a href="{html.escape(href,quote=True)}">{html.escape(desc)}</a></li>')
    h.append('</ul>')
    lines += ['', '## 图表',''];h += ['<h2>图表</h2>']
    for chart in analysis['charts']:
        page=pages[chart['page_number']]
        crop_name='chart-'+hashlib.sha256(chart['id'].encode()).hexdigest()[:10]+'.png'
        with Image.open(local_path(page['image_path'],root)) as im:
            b=chart['bbox'];im.crop((int(b[0]*im.width),int(b[1]*im.height),int(b[2]*im.width),int(b[3]*im.height))).save(directory/crop_name)
        lines += [f'### {chart["title"]}', '', str(chart.get('interpretation','')), '', f'数值状态：{chart["numeric_status"]}', '',f'![原图裁剪]({crop_name})', '']
        h += [f'<article><h3>{html.escape(chart["title"])}</h3><p>{html.escape(str(chart.get("interpretation","")))}</p><small>物理页 {chart["page_number"]}；数值状态 {html.escape(chart["numeric_status"])}</small><p><a href="{html.escape(link(page["image_path"]),quote=True)}"><img src="{crop_name}" alt="原图裁剪"></a></p></article>']
    lines += ['## 证据',''];h += ['<h2>证据</h2>']
    for ident,item in evidence.items():
        page=pages[item['page_number']];href=link(page['image_path'])
        lines += [f'<a id="evidence-{ident}"></a>', f'**{ident} · 物理页 {item["page_number"]} · {item["method"]}**', '', item['quote'], '',f'[页图]({href}) · bbox `{item["bbox"]}`','']
        h += [f'<article id="evidence-{html.escape(ident,quote=True)}"><b>{html.escape(ident)} · 物理页 {item["page_number"]}</b><p>{html.escape(item["quote"])}</p><small>{html.escape(item["method"])}；bbox {html.escape(str(item["bbox"]))}</small> <a href="{html.escape(href,quote=True)}">查看页图</a></article>']
    h.append('</html>')
    (directory/'report.md').write_text('\n'.join(lines)+'\n')
    (directory/'report.html').write_text('\n'.join(h)+'\n')
    write_json(directory/'analysis.json',analysis)
    write_json(directory/'document.json',document)
    write_json(directory/'export_manifest.json',{'sha256':prepared['sha256'],'analysis_fingerprint':fingerprint,'report_markdown':relative(directory/'report.md',root),'report_html':relative(directory/'report.html',root)})
    return {'directory':relative(directory,root),'markdown':relative(directory/'report.md',root),'html':relative(directory/'report.html',root)}
