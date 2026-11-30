#!/usr/bin/env python3
"""Inventory title-selected commodity PDFs, preserving SHA and extraction coverage."""
import hashlib,json,re
from pathlib import Path
import pymupdf
ROOT=Path(__file__).resolve().parents[1]; OUT=ROOT/'data/agent/commodity_archive'; (OUT/'native').mkdir(parents=True,exist_ok=True)
files={}
for p in sorted((ROOT/'商品期货研报').rglob('*.pdf')):
    topics=[]
    if re.search('碳酸锂|氢氧化锂|锂矿',p.name): topics.append('lithium_carbonate')
    if '铂' in p.name: topics.append('platinum')
    if '钯' in p.name: topics.append('palladium')
    if '铝' in p.name: topics.append('aluminum')
    if '氧化铝' in p.name: topics.append('alumina')
    if not topics: continue
    sha=hashlib.sha256(p.read_bytes()).hexdigest()
    if sha not in files: files[sha]={'source_sha256':sha,'paths':[],'title_topics':[]}
    item=files[sha];item['paths'].append(p.relative_to(ROOT).as_posix());item['title_topics']=sorted(set(item['title_topics']+topics))
for sha,item in files.items():
    path=ROOT/item['paths'][0]; doc=pymupdf.open(path);pages=[]
    for i,p in enumerate(doc):
        rect=p.rect;blocks=[]
        for b in p.get_text('blocks'):
            if len(b)<5 or not b[4].strip():continue
            x0,y0,x1,y1=b[:4]
            if x0>=x1 or y0>=y1:continue
            blocks.append({'text':b[4], 'bbox':[max(0,x0/rect.width),max(0,y0/rect.height),min(1,x1/rect.width),min(1,y1/rect.height)]})
        pages.append({'page_number':i+1,'text':p.get_text(),'blocks':blocks})
    (OUT/'native'/f'{sha}.json').write_text(json.dumps({'sha256':sha,'pages':pages},ensure_ascii=False))
    item.update(page_count=len(pages),native_text_pages=sum(bool(p['text'].strip()) for p in pages),native_read_pages=[],visual_read_pages=[],pages_with_records=[],records=0,status='partial',open_items=['Title-keyword candidate only; native text extraction is not full review','Charts, tables and image-only content require verification'])
documents=[]
for x in files.values():
    first=Path(x['paths'][0]); date=re.match(r'(20\d{2})(\d{2})(\d{2})',first.name)
    x.update(sha256=x['source_sha256'],pdf_path=x['paths'][0],titles=[Path(p).name for p in x['paths']],native_pages=x['native_text_pages'],native_path=f"data/agent/commodity_archive/native/{x['source_sha256']}.json",report_date_from_catalog='-'.join(date.groups()) if date else None,classification_basis='Title keywords only, not full text review')
    documents.append(x)
(OUT/'inventory.json').write_text(json.dumps({'summary':{'unique_candidates':len(documents)},'documents':documents},ensure_ascii=False,indent=2))
print(json.dumps({'files':sum(len(x['paths']) for x in files.values()),'unique_sha':len(files),'topic_counts':{t:sum(t in x['title_topics'] for x in files.values()) for t in ('lithium_carbonate','aluminum','alumina','platinum','palladium')}},ensure_ascii=False))
