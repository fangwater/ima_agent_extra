"""Bounded, resumable collection of SMM's public silicon inventory HTML pagination."""
import argparse,json,re,time
from pathlib import Path
from urllib.parse import urljoin
from .public_sources import BASE,RESEARCH,ROOT,PublicHTML,fetch,snapshot,smm_candidates,stamp,digest
from .paths import write_json
HISTORY=BASE/'smm_history'
CATALOG='https://hq.smm.cn/silicon/list/11138'

def known():
    articles={};catalogs={}
    paths=list(RESEARCH.glob('smm_inventory_article_*.json'))+sorted((BASE/'snapshots').glob('*.json'),key=lambda p:p.stat().st_mtime_ns)
    for path in paths:
        value=json.loads(path.read_text());url=value.get('url','')
        if '/silicon/content/' in url and value.get('public_page_text') and value.get('http_status')==200:articles[url]=value
        elif url.startswith(CATALOG):catalogs[url]=value
    return articles,catalogs

def parsed(raw):
    html=PublicHTML();html.feed(raw.decode('utf-8','replace'));return html

def run(max_articles=2000,delay=.5,retry_errors=False,refresh_catalog=False):
    HISTORY.mkdir(parents=True,exist_ok=True);articles,catalogs=known();state_path=HISTORY/'state.json'
    state=json.loads(state_path.read_text()) if state_path.exists() else {'pages':{},'articles':{},'errors':[],'started_at':stamp()}
    candidates=[];seen=set();page_signatures={};stats={'requested':0,'cached':0};first_page_raw=ROOT/catalogs.get(CATALOG,{}).get('raw_path','data/agent/public_sources/raw/2eed98e4ea538010cf3bc40483dc466ea3e6d039c221023160efcf37a1a94f32.bin')
    def checkpoint(done=False):
        state.update(updated_at=stamp(),complete=done,stats=stats,current_unresolved_errors=[{'url':u,**e} for u,e in state['articles'].items() if e.get('error')])
        write_json(state_path,state);write_json(HISTORY/'candidates.json',{'source':'SMM public inventory history','updated_at':stamp(),'candidates':candidates,'articles_seen':len(seen),'pages':state['pages'],'errors':state['errors'],'complete':done,'no_hidden_totals_inferred':True})
    def network(url):
        time.sleep(delay);stats['requested']+=1;return fetch(url)
    # First-page pagination is obtained from original public HTML, not an assumed count.
    if first_page_raw.is_file() and not refresh_catalog:raw=first_page_raw.read_bytes()
    else:
        raw,meta=network(CATALOG);first_page_raw=ROOT/meta['raw_path'];parser=parsed(raw);catalogs[CATALOG]={**meta,'links':parser.links};snapshot(catalogs[CATALOG])
    last=max([1]+[int(n) for n in re.findall(rb'\?page=(\d+)',raw)])
    state['advertised_last_page']=last
    if last>100:raise ValueError('Unexpected pagination bound; stop for review')
    for number in range(1,last+1):
        url=CATALOG+('' if number==1 else f'?page={number}')
        try:
            cache=catalogs.get(url)
            if cache and cache.get('links'):links=cache['links'];stats['cached']+=1;catalog_path,catalog_sha=snapshot(cache)
            elif number==1:
                parser=parsed(raw);links=parser.links
                base=catalogs.get(CATALOG) or json.loads((RESEARCH/'smm_inventory_catalog.json').read_text());catalog_path,catalog_sha=snapshot({**base,'raw_path':str(first_page_raw.relative_to(ROOT)),'links':links})
            else:
                page_raw,meta=network(url);parser=parsed(page_raw);links=parser.links;catalog_path,catalog_sha=snapshot({**meta,'links':links,'public_page_text':' '.join(parser.text)})
            catalog_source=json.loads((ROOT/catalog_path).read_text());catalog_dates={}
            catalog_raw=ROOT/catalog_source.get('raw_path','')
            if catalog_raw.is_file():
                html_text=catalog_raw.read_text(errors='replace')
                for match in re.finditer(r'<a[^>]+href="([^"]*/silicon/content/[^"]+)"[^>]*>(.*?)</a>\s*<span[^>]*class="zone-time"[^>]*>\s*(\d{4}-\d{2}-\d{2})',html_text,re.S):catalog_dates[urljoin(CATALOG,match[1])]=match[3]
            listing=[]
            for href,title in links:
                target=urljoin(CATALOG,href)
                if re.fullmatch(r'https://hq\.smm\.cn/silicon/content/[A-Za-z0-9]+',target) and target not in [x[0] for x in listing]:listing.append((target,title.strip()))
            if not listing:raise ValueError('No article links on advertised page')
            signature=digest(json.dumps([x[0] for x in listing]).encode())
            if signature in page_signatures:raise ValueError('Repeated pagination content')
            page_signatures[signature]=number
            state.setdefault('current_page_errors',{}).pop(str(number),None)
            state['pages'][str(number)]={'url':url,'articles':len(listing),'snapshot_path':catalog_path,'snapshot_sha256':catalog_sha,'signature':signature}
            for target,title in listing:
                if target in seen:continue
                if len(seen)>=max_articles:checkpoint();return
                seen.add(target)
                prior=state['articles'].get(target,{})
                if prior.get('error') and not retry_errors:continue
                try:
                    source=articles.get(target)
                    if source and source.get('raw_path'):stats['cached']+=1
                    else:
                        article_raw,meta=network(target);parser=parsed(article_raw);source={**meta,'title':title,'public_page_text':re.sub(r'\s+',' ',' '.join(parser.text)).strip()}
                    path,sha=snapshot(source);points=smm_candidates(source,path,sha)
                    for point in points:point.update(catalog_title=title,catalog_date=catalog_dates.get(target),catalog_snapshot_path=catalog_path,catalog_snapshot_sha256=catalog_sha)
                    candidates.extend(points)
                    public=re.split(r'登录后查看全文',source['public_page_text'],maxsplit=1)[0]
                    pub=re.search(r'发布时间[：:\s]*(\d{4}-\d{2}-\d{2})',public)
                    state['articles'][target]={'catalog_title':title,'catalog_date':catalog_dates.get(target),'snapshot_path':path,'snapshot_sha256':sha,'published_date':pub[1] if pub else None,'candidates':len(points),'raw_available':bool(source.get('raw_path')),'public_statistics_sentences':[m[0] for m in re.finditer(r'(?:SMM统计|据SMM[^。]*统计)[^。]*。',public)],'status':'public_candidates' if points else 'no_parseable_public_inventory_numbers'}
                except Exception as exc:
                    state['articles'][target]={'error':type(exc).__name__};state['errors'].append({'url':target,'page':number,'at':stamp(),'error':type(exc).__name__,'observations_emitted':False})
                if len(seen)%10==0:checkpoint();print(json.dumps({'page':number,'articles':len(seen),'candidates':len(candidates),'errors':len(state['errors'])}),flush=True)
            checkpoint()
        except Exception as exc:
            error={'url':url,'page':number,'at':stamp(),'error':type(exc).__name__,'boundary_failure':True};state['errors'].append(error);state.setdefault('current_page_errors',{})[str(number)]=error;checkpoint();raise
    checkpoint(True);print(json.dumps({'complete':True,'pages':last,'articles':len(seen),'candidates':len(candidates),'errors':len(state['errors'])}),flush=True)

def reparse():
    """Rebuild numeric candidates from immutable evidence, without network requests."""
    state=json.loads((HISTORY/'state.json').read_text());listing={}
    for page in state['pages'].values():
        source=json.loads((ROOT/page['snapshot_path']).read_text());raw_path=source.get('raw_path')
        if not raw_path:continue
        html=(ROOT/raw_path).read_text(errors='replace')
        for match in re.finditer(r'<a[^>]+href="([^"]*/silicon/content/[^"]+)"[^>]*>(.*?)</a>\s*<span[^>]*class="zone-time"[^>]*>\s*(\d{4}-\d{2}-\d{2})',html,re.S):
            title=re.sub(r'<[^>]+>','',match[2]);listing[urljoin(CATALOG,match[1])]={'catalog_title':' '.join(title.split()),'catalog_date':match[3],'catalog_snapshot_path':page['snapshot_path'],'catalog_snapshot_sha256':page['snapshot_sha256']}
    candidates=[];unparsed=[];date_flags=[];raw_verified=0;raw_missing=[]
    for url,entry in state['articles'].items():
        if not entry.get('snapshot_path'):continue
        path=ROOT/entry['snapshot_path'];raw=path.read_bytes()
        if digest(raw)!=entry['snapshot_sha256']:raise ValueError('Article snapshot checksum mismatch')
        source=json.loads(raw)
        if source.get('raw_path'):
            if digest((ROOT/source['raw_path']).read_bytes())!=source['content_sha256']:raise ValueError('Article raw HTML checksum mismatch')
            raw_verified+=1
        else:raw_missing.append(url)
        points=smm_candidates(source,entry['snapshot_path'],entry['snapshot_sha256'])
        for point in points:
            point.update(listing.get(url,{}));candidates.append(point)
            if point['date_review_required']:date_flags.append(point)
        public=source['public_page_text'].split('登录后查看全文')[0]
        public=public[public.find('发布时间'):] if '发布时间' in public else public
        # Save all unparsed public numeric inventory wording for explicit inspection.
        snippets=[sentence.strip() for sentence in re.split(r'[。；]',public) if re.search(r'库存|统计',sentence) and re.search(r'\d+(?:\.\d+)?\s*(?:万吨|吨)',sentence)]
        if not points:unparsed.append({'url':url,'publication_date':entry.get('published_date'),'inventory_numeric_snippets':snippets,'snapshot_path':entry['snapshot_path'],'status':'unparsed_public_numbers' if snippets else 'no_public_numeric_inventory_sentence'})
        entry.update(candidates=len(points),**listing.get(url,{}))
    current_errors=[{'url':url,**entry} for url,entry in state['articles'].items() if entry.get('error')]+list(state.get('current_page_errors',{}).values())
    result={'source':'SMM public inventory history','updated_at':stamp(),'candidates':candidates,'articles_seen':len(state['articles']),'pages':state['pages'],'complete':state.get('complete',False),'unresolved_errors':current_errors,'historical_errors':state['errors'],'date_review_required':len(date_flags),'raw_html_verified':raw_verified,'raw_html_missing_urls':raw_missing,'unparsed_articles':unparsed,'no_hidden_totals_inferred':True}
    write_json(HISTORY/'candidates.json',result);state['current_unresolved_errors']=current_errors;write_json(HISTORY/'state.json',state)
    print(json.dumps({'reparsed':True,'articles':len(state['articles']),'candidates':len(candidates),'unparsed_numeric':sum(bool(x['inventory_numeric_snippets']) for x in unparsed),'date_flags':len(date_flags),'unresolved_errors':len(current_errors)}),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--max-articles',type=int,default=2000);p.add_argument('--delay',type=float,default=.5);p.add_argument('--retry-errors',action='store_true');p.add_argument('--reparse-only',action='store_true');p.add_argument('--refresh-catalog',action='store_true');args=p.parse_args()
    if not 1<=args.max_articles<=2000 or args.delay<.3:p.error('max-articles 1..2000; delay >=0.3 seconds')
    if args.reparse_only:reparse()
    else:run(args.max_articles,args.delay,args.retry_errors,args.refresh_catalog);reparse()
if __name__=='__main__':main()
