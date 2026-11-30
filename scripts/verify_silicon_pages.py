#!/usr/bin/env python3
"""Verify every original/page asset, and resolve every current archive evidence link."""
from collections import Counter
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import pymupdf
from PIL import Image
from agent.paths import read_json,write_json,local_path,sha256,relative
from agent.silicon_pages import source_list,manifest_path,crop
from agent.silicon_web import db,rows
sources={s['sha256']:s for s in source_list()};pages=0
for digest,source in sources.items():
    assert sha256(local_path(source['pdf_path']))==digest
    m=read_json(manifest_path(digest));assert m['page_count']==source['page_count'];assert len(m['pages'])==m['page_count']
    for number,page in enumerate(m['pages'],1):
        assert page['physical_page']==number
        for key in ('image_path','pdf_path'):assert sha256(local_path(page[key]))==page[key+'_sha256']
        with Image.open(local_path(page['image_path'])) as image:assert image.size==(page['image_width'],page['image_height'])
        with pymupdf.open(local_path(page['pdf_path'])) as pdf:assert len(pdf)==1
        pages+=1
with db() as con:data=rows(con,{'sort':'report_date_desc'})
links=[]
for record in data:
    for index,evidence in enumerate(record['payload']['evidence']):
        path,status=crop(sources[record['source_sha256']],evidence)
        with Image.open(path) as image:assert image.width>0 and image.height>0
        links.append({'archive_id':str(record['id']),'evidence_index':index,'source_sha256':record['source_sha256'],'physical_page':evidence['physical_page'],'crop_status':status,'crop_path':relative(path),'crop_sha256':sha256(path),'page_image_url':f'/api/reports/{record["source_sha256"]}/pages/{evidence["physical_page"]}/image','page_pdf_url':f'/api/reports/{record["source_sha256"]}/pages/{evidence["physical_page"]}/pdf','crop_url':f'/api/records/{record["id"]}/evidence/{index}/crop'})
receipt={'sources':len(sources),'physical_pages_verified':pages,'records_linked':len(data),'evidence_links':len(links),'crop_status_counts':dict(Counter(x['crop_status'] for x in links)),'all_original_sha256_verified':True,'all_generated_checksums_verified':True,'single_page_pdf_counts_verified':True,'model_calls':0,'ocr_calls':0,'links':links}
write_json(ROOT/'data/agent/silicon_archive/page_evidence_receipt.json',receipt)
print(json.dumps({k:v for k,v in receipt.items() if k!='links'}))
