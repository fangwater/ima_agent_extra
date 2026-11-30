#!/usr/bin/env python3
"""Native-only local silicon inventory; no OCR, models or source modifications."""
import hashlib,json,re,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import pymupdf
from agent.paths import read_json,write_json,relative,sha256
from agent.prepare import _bbox
manifest=read_json(ROOT/'商品期货研报/manifest.json')
groups={}
for report in manifest['reports']:
    if not re.search(r'工业硅|多晶硅|双硅|硅策略|硅产业|硅铁|锰硅|硅锰',report['title']):continue
    if not report.get('sha256') or not report.get('local_path'):continue
    groups.setdefault(report['sha256'],[]).append(report)
institutions=sorted({m for r in manifest['reports'] for m in re.findall(r'([^_\s]{2,12}(?:期货|证券))',r['title'])},key=len,reverse=True)
rows=[]
for digest,reports in groups.items():
    path=Path(reports[0]['local_path']);actual=sha256(path)
    if actual!=digest:raise ValueError('Original SHA mismatch')
    directory=ROOT/'data/agent/silicon_archive/native'/digest;directory.mkdir(parents=True,exist_ok=True)
    pages=[]
    with pymupdf.open(path) as pdf:
        for number,page in enumerate(pdf,1):
            text=page.get_text('text',sort=True)
            blocks=[{'id':f'p{number}-b{i}','text':b[4],'bbox':_bbox(b[:4],page)} for i,b in enumerate(page.get_text('blocks',sort=True)) if len(b)>6 and b[6]==0]
            pages.append({'page_number':number,'text':text,'blocks':blocks,'native_chars':len(text.strip()),'native_status':'native_text' if len(text.strip())>=50 else 'visual_or_ocr_required','width':page.rect.width,'height':page.rect.height})
    title=' | '.join(r['title'] for r in reports);body='\n'.join(p['text'] for p in pages)
    industrial='工业硅' in title;poly='多晶硅' in title
    if industrial or poly:kind='gfex';focus='combined' if industrial and poly else 'industrial_silicon' if industrial else 'polysilicon'
    elif ('工业硅' in body or '多晶硅' in body) and not ('铁合金' in title):kind='gfex';focus='combined' if '工业硅' in body and '多晶硅' in body else 'industrial_silicon' if '工业硅' in body else 'polysilicon'
    elif any(k in title+body for k in ('硅铁','锰硅','硅锰','铁合金')):kind='ferroalloys_excluded';focus='ferrosilicon_manganese_silicon'
    else:kind='ambiguous_review';focus='unknown'
    date=re.search(r'20\d{6}',reports[0]['title']);date=date.group() if date else None
    date=f'{date[:4]}-{date[4:6]}-{date[6:]}' if date else None
    front='\n'.join(p['text'] for p in pages[:2]);publishers=[s for s in institutions if s in title]
    if not publishers:publishers=[s for s in institutions if s in front]
    publisher=publishers[0] if publishers else None
    existing=sorted((ROOT/'artifacts'/digest/'parse').glob('*/prepared.json'))
    row={'sha256':digest,'titles':[r['title'] for r in reports],'pdf_path':relative(path),'report_date_from_catalog':date,'publisher_candidate':publisher,'page_count':len(pages),'native_pages':sum(p['native_chars']>=50 for p in pages),'classification':kind,'focus':focus,'owner':'terra' if kind=='gfex' and focus=='industrial_silicon' else 'core' if kind=='gfex' else None,'prepared_paths':[relative(p) for p in existing],'native_path':relative(directory/'document.json'),'aliases':len(reports),'classification_basis':'Title plus native-text explicit commodity names; not a full semantic review'}
    write_json(directory/'document.json',{**row,'pages':pages});(directory/'text.txt').write_text('\n\n'.join(f'=== PHYSICAL PAGE {p["page_number"]} ===\n{p["text"]}' for p in pages));rows.append(row)
summary={'unique_candidates':len(rows),'gfex_sources':sum(r['classification']=='gfex' for r in rows),'gfex_pages':sum(r['page_count'] for r in rows if r['classification']=='gfex'),'ferroalloy_sources_excluded':sum(r['classification']=='ferroalloys_excluded' for r in rows),'ambiguous':sum(r['classification']=='ambiguous_review' for r in rows),'native_gfex_pages':sum(r['native_pages'] for r in rows if r['classification']=='gfex'),'owners':{owner:{'sources':sum(r['owner']==owner for r in rows),'pages':sum(r['page_count'] for r in rows if r['owner']==owner)} for owner in ('terra','core')}}
write_json(ROOT/'data/agent/silicon_archive/inventory.json',{'summary':summary,'documents':rows});print(json.dumps(summary,ensure_ascii=False))
