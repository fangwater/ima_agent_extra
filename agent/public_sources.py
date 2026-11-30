"""Small, credential-free public SMM/GFEX collector. No database writes."""
import argparse
from datetime import datetime,timezone,date
from decimal import Decimal
import hashlib,json,re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode,urljoin,urlsplit
from urllib.request import Request,urlopen
from .paths import ROOT

BASE=ROOT/'data/agent/public_sources'
RESEARCH=ROOT/'data/agent/public_source_research'
def stamp():return datetime.now(timezone.utc).isoformat()
def digest(raw):return hashlib.sha256(raw).hexdigest()
def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');return path

def snapshot(value):
    raw=(json.dumps(value,ensure_ascii=False,sort_keys=True)+'\n').encode();path=BASE/'snapshots'/f'{digest(raw)}.json';path.parent.mkdir(parents=True,exist_ok=True)
    if not path.exists():path.write_bytes(raw)
    return str(path.relative_to(ROOT)),digest(raw)

class PublicHTML(HTMLParser):
    def __init__(self):super().__init__();self.hidden=0;self.text=[];self.links=[];self.link=None
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','noscript'):self.hidden+=1
        if tag=='a':self.link=[dict(attrs).get('href',''),'']
    def handle_endtag(self,tag):
        if tag in ('script','style','noscript'):self.hidden=max(0,self.hidden-1)
        if tag=='a' and self.link:self.links.append(self.link);self.link=None
    def handle_data(self,text):
        if not self.hidden:
            self.text.append(text)
            if self.link:self.link[1]+=text

def fetch(url,parameters=None):
    host=urlsplit(url).hostname
    if host not in ('hq.smm.cn','www.gfex.com.cn'):raise ValueError('Unsupported public host')
    request=Request(url,data=urlencode(parameters).encode() if parameters is not None else None,headers={'User-Agent':'Mozilla/5.0','Referer':'http://www.gfex.com.cn/' if host.endswith('gfex.com.cn') else 'https://hq.smm.cn/'})
    with urlopen(request,timeout=20) as response:
        if urlsplit(response.url).hostname!=host:raise ValueError('Unexpected redirected host')
        raw=response.read();status=response.status
    if status!=200:raise ValueError('Non-success HTTP response')
    path=BASE/'raw'/f'{digest(raw)}.bin';path.parent.mkdir(parents=True,exist_ok=True)
    if not path.exists():path.write_bytes(raw)
    return raw,{'url':url,'retrieved_at':stamp(),'http_status':status,'content_sha256':digest(raw),'raw_path':str(path.relative_to(ROOT)),'method':'POST' if parameters is not None else 'GET','parameters':parameters}

def smm_candidates(source,path,sha):
    text=re.split(r'登录后查看全文',source['public_page_text'],maxsplit=1)[0];pub=re.search(r'发布时间[：:\s]*(\d{4})-(\d{2})-(\d{2})',text)
    if not pub:return []
    text=text[pub.start():]
    points=[]
    matches=[]
    subject=r'(国内金属硅|工业硅|金属硅)(全国部分地区|主要地区|全国|三地|港口)?社会库存[^。]*?(?:。|(?= —)|$)'
    for pattern in (r'SMM(?:统计|数据)(\d{1,2})月(\d{1,2})日'+subject,r'(\d{1,2})月(\d{1,2})日SMM(?:统计|数据)'+subject,r'SMM(?:统计|数据)()()'+subject):
        for match in re.finditer(pattern,text):
            if not any(match.start()<prior.end() and match.end()>prior.start() for prior in matches):matches.append(match)
    for match in matches:
        quote=match[0];explicit_date=bool(match[1]);day=date(int(pub[1]),int(match[1] or pub[2]),int(match[2] or pub[3])).isoformat()
        measures=[]
        total=re.search(r'共计(\d+(?:\.\d+)?)万吨',quote)
        if total:measures.append(('absolute_total',total[1]))
        delta=re.search(r'较上周(?:环比)?(减少|增加|微增|微减)(\d+(?:\.\d+)?)万吨',quote)
        if delta:measures.append(('weekly_change',str(Decimal(delta[2])*(-1 if delta[1] in ('减少','微减') else 1))))
        elif re.search(r'较上周(?:环比)?持平',quote):measures.append(('weekly_change','0'))
        period=re.search(r'较(春节前|国庆节后|节前|\d{1,2}月\d{1,2}日)(?:环比)?(减少|增加)(\d+(?:\.\d+)?)万吨',quote)
        if period:measures.append(('period_change',str(Decimal(period[3])*(-1 if period[2]=='减少' else 1))))
        for kind,value in measures:
            points.append({'date':day,'measure_kind':kind,'value':value,'unit':'万吨','subject':match[3].removeprefix('国内'),'scope_literal':('国内' if match[3].startswith('国内') else '')+(match[4] or '')+'社会库存','source':'SMM公开预览','quote':quote,'source_url':source['url'],'public_snapshot_path':path,'public_snapshot_sha256':sha,'comparison_basis_literal':period[1] if kind=='period_change' else '上周' if kind=='weekly_change' else None,'raw_value':str(abs(Decimal(value))),'normalization_rule':'减少/微减→负/增加/微增→正/持平→0' if kind in ('weekly_change','period_change') else '原文绝对总量','axis_mode':'statistical_date' if explicit_date else 'report_date','statistical_date_unknown':not explicit_date,'date_basis':'explicit_month_day_publication_year' if explicit_date else 'publication_snapshot','body_month_day':f'{int(match[1])}月{int(match[2])}日' if explicit_date else None,'publication_date':f'{pub[1]}-{pub[2]}-{pub[3]}','retrieved_at':source.get('retrieved_at'),'content_sha256':source.get('content_sha256'),'year_inferred_from_publication':explicit_date,'date_review_required':day>f'{pub[1]}-{pub[2]}-{pub[3]}','date_review_reason':'body month/day falls after publication; do not auto-import' if day>f'{pub[1]}-{pub[2]}-{pub[3]}' else None,'scope_hints':[sentence.strip() for sentence in re.split(r'[。；]',text) if re.search(r'新增|新纳入|样本|统计口径|统计范围|交割|普通仓库|不含|包括',sentence)],'source_title':source.get('title'),'review_required':True})
    return points

def smm(refresh=False,limit=20):
    pointer=BASE/'smm_catalog_latest.json'
    if pointer.exists():
        reference=json.loads(pointer.read_text());catalog_path=ROOT/reference['snapshot_path'];raw=catalog_path.read_bytes()
        if digest(raw)!=reference['snapshot_sha256']:raise ValueError('Catalog snapshot checksum mismatch')
        catalog=json.loads(raw)
    else:catalog=json.loads((RESEARCH/'smm_inventory_catalog.json').read_text())
    if refresh:
        raw,meta=fetch(catalog['url']);parser=PublicHTML();parser.feed(raw.decode('utf-8','replace'));articles=[];seen=set()
        for href,title in parser.links:
            url=urljoin(catalog['url'],href)
            if re.fullmatch(r'https://hq\.smm\.cn/silicon/content/[A-Za-z0-9]+',url) and ('库存' in title) and url not in seen:articles.append({'url':url,'title':title.strip()});seen.add(url)
        if not articles:raise ValueError('No public inventory catalog links found; previous cache preserved')
        catalog={**meta,'articles':articles};catalog_path,catalog_sha=snapshot(catalog)
        save(pointer,{'snapshot_path':catalog_path,'snapshot_sha256':catalog_sha})
    cached={}
    for path in RESEARCH.glob('smm_inventory_article_*.json'):
        source=json.loads(path.read_text());cached[source['url']]=source
    for path in sorted((BASE/'snapshots').glob('*.json'),key=lambda p:p.stat().st_mtime_ns):
        source=json.loads(path.read_text())
        if source.get('public_page_text'):cached[source['url']]=source
    points=[];errors=[];sources=[]
    for item in catalog['articles'][:limit]:
        try:
            source=cached.get(item['url'])
            if refresh or source is None:
                raw,meta=fetch(item['url']);parser=PublicHTML();parser.feed(raw.decode('utf-8','replace'))
                source={**meta,'title':item['title'],'public_page_text':re.sub(r'\s+',' ',' '.join(parser.text)).strip()}
            if source.get('http_status')!=200:raise ValueError('Cached HTTP status not successful')
            path,sha=snapshot(source);sources.append({'url':source['url'],'snapshot_path':path,'snapshot_sha256':sha,'raw_available':bool(source.get('raw_path'))})
            points.extend(smm_candidates(source,path,sha))
        except Exception as exc:errors.append({'url':item['url'],'error':type(exc).__name__,'observations_emitted':False})
    return {'source':'smm','collected_at':stamp(),'refresh':refresh,'sources':sources,'candidates':points,'errors':errors,'database_written':False}

def gfex(day,variety,kind,refresh=False):
    date.fromisoformat(day);compact=day.replace('-','');endpoint='interfacesWebTdWbillWeeklyQuotes' if kind=='warehouse' else 'interfacesWebTiDayQuotes'
    params={'gen_date':compact,'variety':variety} if kind=='warehouse' else {'trade_date':compact,'trade_type':'0','variety':variety}
    url='http://www.gfex.com.cn/u/'+endpoint+'/loadList';cached=ROOT/f'tmp/gfex_public_check/{kind}_{compact}_{variety}.txt'
    cache=BASE/'gfex'/f'{kind}_{compact}_{variety}.json'
    try:
        if not refresh and cache.exists():return json.loads(cache.read_text())
        if not refresh and cached.exists():
            raw=cached.read_bytes();body=json.loads(raw);meta={'url':url,'retrieved_at':None,'http_status':200,'content_sha256':digest(raw),'raw_path':str(cached.relative_to(ROOT)),'method':'POST','parameters':params,'retrieval_time_unrecorded':True}
        else:raw,meta=fetch(url,params);body=json.loads(raw)
        if body.get('code') not in (0,'0') or not isinstance(body.get('data'),list) or not body['data']:raise ValueError('No successful public data')
        rows=body['data'];path,sha=snapshot({**meta,'response':body});points=[]
        if kind=='warehouse':
            totals=[r for r in rows if r.get('variety')=='总计'];subtotals=[r for r in rows if r.get('varietyOrder')==variety and str(r.get('variety','')).endswith('小计')]
            if len(totals)!=1 or len(subtotals)!=1:raise ValueError('Expected unique total and target variety subtotal')
            total=totals[0]
            if any(r.get('wbillQty')!=total.get('wbillQty') for r in subtotals):raise ValueError('Total and variety subtotal disagree')
            if total.get('wbillQty') is None:raise ValueError('Missing warehouse total')
            points=[{'date':day,'measure_kind':'warehouse_receipts','value':str(total['wbillQty']),'unit':'手','variety':variety,'selection':'exact total row; no row summation','source_url':url,'public_snapshot_path':path,'public_snapshot_sha256':sha}]
        else:
            for row in rows:
                if row.get('varietyOrder')==variety and re.fullmatch(r'\d{4}',str(row.get('delivMonth',''))) and row.get('clearPrice') is not None:points.append({'date':day,'measure_kind':'futures_settlement','contract':variety+row['delivMonth'],'value':str(row['clearPrice']),'unit':'元/吨','source_url':url,'public_snapshot_path':path,'public_snapshot_sha256':sha})
        result={'source':'gfex','collected_at':stamp(),'request':meta,'raw_rows':len(rows),'candidates':points,'errors':[],'database_written':False};save(cache,result);return result
    except Exception as exc:return {'source':'gfex','date':day,'variety':variety,'kind':kind,'candidates':[],'errors':[{'error':type(exc).__name__,'observations_emitted':False}],'database_written':False}

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='source',required=True)
    s=sub.add_parser('smm');s.add_argument('--limit',type=int,default=20);s.add_argument('--refresh',action='store_true')
    g=sub.add_parser('gfex');g.add_argument('--date',required=True);g.add_argument('--variety',choices=['si','ps'],required=True);g.add_argument('--kind',choices=['warehouse','quotes'],required=True);g.add_argument('--refresh',action='store_true')
    args=p.parse_args()
    if args.source=='smm':
        if not 1<=args.limit<=20:p.error('limit must be 1..20')
        result=smm(args.refresh,args.limit)
    else:result=gfex(args.date,args.variety,args.kind,args.refresh)
    output=save(BASE/(args.source+'_latest.json'),result)
    print(json.dumps({'output':str(output.relative_to(ROOT)),'candidates':len(result['candidates']),'errors':result['errors']},ensure_ascii=False))
    if result['errors']:raise SystemExit(1)
if __name__=='__main__':main()
