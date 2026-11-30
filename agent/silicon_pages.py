"""Content-addressed physical-page assets; source bytes and evidence remain unchanged."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from PIL import Image
import pymupdf
from .paths import ROOT,local_path,relative,read_json,write_json,sha256

VERSION='silicon-pages-1';DPI=144
BASE=ROOT/'artifacts/silicon_pages'

def source_list():
    sources={r['sha256']:r for r in read_json(ROOT/'data/agent/silicon_archive/inventory.json')['documents'] if r.get('classification')=='gfex'}
    extra=ROOT/'data/agent/commodity_archive/inventory.json'
    if extra.is_file():sources.update({r['sha256']:r for r in read_json(extra)['documents']})
    return list(sources.values())

def manifest_path(digest):
    if not re.fullmatch('[a-f0-9]{64}',digest):raise ValueError('Invalid source')
    return BASE/digest/'manifest.json'

def build_source(source):
    digest=source['sha256'];path=local_path(source['pdf_path']);output=manifest_path(digest)
    if sha256(path)!=digest:raise ValueError('Original source checksum differs')
    directory=output.parent;directory.mkdir(parents=True,exist_ok=True)
    if output.exists():
        old=read_json(output)
        if old.get('renderer')=={'version':VERSION,'pymupdf':pymupdf.VersionBind,'dpi':DPI,'format':'jpeg','quality':90}:
            if all(local_path(p[k],must_exist=False).is_file() and sha256(local_path(p[k]))==p[k+'_sha256'] for p in old['pages'] for k in ('image_path','pdf_path')):return old,True
    pages=[]
    with pymupdf.open(path) as pdf:
        if pdf.needs_pass:raise ValueError('Encrypted source')
        for number,page in enumerate(pdf,1):
            image_path=directory/f'page-{number:04d}.jpg';pdf_path=directory/f'page-{number:04d}.pdf'
            pix=page.get_pixmap(dpi=DPI,alpha=False);pix.save(image_path,jpg_quality=90)
            with pymupdf.open() as split:
                split.insert_pdf(pdf,from_page=number-1,to_page=number-1);split.save(pdf_path)
            pages.append({'physical_page':number,'width':page.rect.width,'height':page.rect.height,'rotation':page.rotation,
                'image_width':pix.width,'image_height':pix.height,'image_path':relative(image_path),'image_path_sha256':sha256(image_path),
                'pdf_path':relative(pdf_path),'pdf_path_sha256':sha256(pdf_path)})
    if sha256(path)!=digest:raise ValueError('Source changed while rendering')
    manifest={'source_sha256':digest,'source_path':relative(path),'page_count':len(pages),'renderer':{'version':VERSION,'pymupdf':pymupdf.VersionBind,'dpi':DPI,'format':'jpeg','quality':90},'pages':pages}
    write_json(output,manifest);return manifest,False

def page_asset(digest,number):
    manifest=read_json(manifest_path(digest))
    if not 1<=number<=manifest['page_count']:raise ValueError('Invalid physical page')
    return manifest['pages'][number-1]

def reading_context(digest,number):
    """Reuse the complete physical page when no reviewed context region is declared.

    A numeric bbox does not establish table headers, units or row-label boundaries.
    Keeping the full page is the reliable reading context; exact crops remain separate.
    """
    asset=page_asset(digest,number)
    return {'context_image_url':f'/api/reports/{digest}/pages/{number}/image',
            'context_status':'full_page_reading_context','context_bbox':[0,0,1,1],
            'context_pixel_width':asset['image_width'],'context_pixel_height':asset['image_height'],
            'context_dpi':DPI}

def normalized(text):return re.sub(r'\s+','',text)

def evidence_region(source,evidence):
    """Use declared valid bbox or a unique native block; ambiguity keeps full page."""
    box=evidence.get('bbox')
    if isinstance(box,list) and len(box)==4 and all(isinstance(n,(int,float)) and not isinstance(n,bool) for n in box) and 0<=box[0]<box[2]<=1 and 0<=box[1]<box[3]<=1:
        return box,'declared_bbox'
    if evidence.get('method')=='native_quote':
        with pymupdf.open(local_path(source['pdf_path'])) as pdf:
            page=pdf[evidence['physical_page']-1]
            matches=[b for b in page.get_text('blocks',sort=True) if len(b)>6 and b[6]==0 for _ in range(normalized(b[4]).count(normalized(evidence['quote']))) if normalized(evidence.get('quote',''))]
            if len(matches)==1:
                from .prepare import _bbox
                return _bbox(matches[0][:4],page),'unique_native_block'
    return None,'full_page_ambiguous_or_unlocated'

def crop(source,evidence):
    number=evidence['physical_page'];asset=page_asset(source['sha256'],number);box,status=evidence_region(source,evidence)
    if box is None:return local_path(asset['image_path']),status
    key=hashlib.sha256(json.dumps({'image':asset['image_path_sha256'],'bbox':box},sort_keys=True).encode()).hexdigest()
    target=BASE/source['sha256']/'crops'/(key+'.png');target.parent.mkdir(exist_ok=True)
    if not target.exists():
        with Image.open(local_path(asset['image_path'])) as image:
            bounds=(max(0,int(box[0]*image.width)),max(0,int(box[1]*image.height)),min(image.width,__import__('math').ceil(box[2]*image.width)),min(image.height,__import__('math').ceil(box[3]*image.height)))
            piece=image.crop(bounds)
            import tempfile,os
            fd,name=tempfile.mkstemp(prefix=key+'-',suffix='.png',dir=target.parent);os.close(fd);temporary=Path(name)
            try:piece.save(temporary,format='PNG');temporary.replace(target)
            finally:temporary.unlink(missing_ok=True)
    return target,status

def build_all():
    results=[];errors=[]
    for source in source_list():
        try:
            m,reused=build_source(source);results.append({'source_sha256':source['sha256'],'pages':m['page_count'],'reused':reused})
        except (ValueError,OSError,RuntimeError) as exc:errors.append({'source_sha256':source['sha256'],'error_type':type(exc).__name__})
    receipt={'sources':len(results),'pages':sum(r['pages'] for r in results),'errors':errors,'renderer':VERSION,'dpi':DPI,'results':results,'model_calls':0,'ocr_calls':0}
    write_json(ROOT/'data/agent/silicon_archive/page_assets_receipt.json',receipt);return receipt

def main():
    p=argparse.ArgumentParser();p.add_argument('--all',action='store_true');args=p.parse_args()
    if not args.all:p.error('--all required')
    result=build_all();print(json.dumps({k:v for k,v in result.items() if k!='results'},ensure_ascii=False))
if __name__=='__main__':main()
