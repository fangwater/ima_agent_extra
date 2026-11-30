"""Resumable official GFEX annual quotes and daily warehouse history; no DB writes."""
import argparse,csv,io,json,time,re,hashlib,threading
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import date
from pathlib import Path
from .public_sources import ROOT,fetch,stamp,digest
BASE=ROOT/'data/agent/public_sources/gfex_history'
def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+'.tmp')
    temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
    temporary.replace(path)
    return path
RATE_LOCK=threading.Lock()
LAST_REQUEST=0.0
def paced_fetch(url,params):
    global LAST_REQUEST
    with RATE_LOCK:
        time.sleep(max(0,.55-(time.monotonic()-LAST_REQUEST)))
        LAST_REQUEST=time.monotonic()
    return fetch(url,params)
END='2026-11-10'
SUBJECT={'si':'工业硅','ps':'多晶硅'}
def cached_fetch(key,url,params=None):
    p=BASE/'requests'/f'{key}.json'
    if p.exists():
        m=json.loads(p.read_text());raw=(ROOT/m['raw_path']).read_bytes()
        if digest(raw)!=m['content_sha256']:raise ValueError('Raw checksum mismatch')
        return raw,m
    raw,m=paced_fetch(url,params);save(p,m);return raw,m

def annual(variety,year):
    url=f'http://www.gfex.com.cn/gfex/gfexfile/history/{variety.upper()}FUTURES{year}.csv'
    raw,m=cached_fetch(f'annual_{variety}_{year}',url)
    text=raw.decode('utf-8-sig');lines=text.splitlines();reader=csv.DictReader(lines[1:]);points=[];days=set()
    for row in reader:
        compact=row.get('交易日期','');contract=row.get('合约代码','')
        if not re.fullmatch(r'\d{8}',compact) or not re.fullmatch(variety+r'\d{4}',contract):continue
        day=f'{compact[:4]}-{compact[4:6]}-{compact[6:]}'
        if day>END:continue
        days.add(day)
        if row.get('结算价') in ('',None,'-'):continue
        points.append({'date':day,'subject':SUBJECT[variety],'variety':variety,'measure_kind':'futures_settlement','contract':contract,'value':row['结算价'],'unit':'元/吨','scope_literal':'单个期货合约结算价','source_url':url,'request_params':None,'raw_snapshot_path':m['raw_path'],'raw_snapshot_sha256':m['content_sha256'],'content_sha256':m['content_sha256'],'selected_row':row,'retrieved_at':m['retrieved_at']})
    save(BASE/'annual'/f'{variety}_{year}.json',{'request':m,'candidates':points,'trading_dates':sorted(days)})
    return points,days

def warehouse(day,variety):
    compact=day.replace('-','');params={'gen_date':compact,'variety':variety};url='http://www.gfex.com.cn/u/interfacesWebTdWbillWeeklyQuotes/loadList';key=f'warehouse_{variety}_{compact}';out=BASE/'daily'/f'{key}.json'
    if out.exists():
        result=json.loads(out.read_text())
        if result.get('candidates') and 'request_snapshot_path' not in result['candidates'][0]:
            m=result['request'];receipt=BASE/'receipts'/f'{digest(json.dumps(m,ensure_ascii=False,sort_keys=True).encode())}.json';save(receipt,m)
            for point in result['candidates']:point.update(request_snapshot_path=str(receipt.relative_to(ROOT)),request_snapshot_sha256=digest(receipt.read_bytes()))
            save(out,result)
        return result
    result={'source':'gfex','date':day,'variety':variety,'candidates':[],'errors':[],'database_written':False}
    try:
        raw,m=cached_fetch(key,url,params);body=json.loads(raw);rows=body.get('data');result['request']=m
        if body.get('code') not in (0,'0') or not isinstance(rows,list):raise ValueError('API not successful')
        totals=[(i,r) for i,r in enumerate(rows) if r.get('variety')=='总计'];subs=[(i,r) for i,r in enumerate(rows) if r.get('varietyOrder')==variety and str(r.get('variety','')).endswith('小计')]
        if len(totals)==1 and totals[0][1].get('wbillQty') is None and not subs:
            result['no_data_reason']='Official response contains only empty total; no value inferred'
        else:
            if len(totals)!=1 or len(subs)!=1:raise ValueError('Expected unique total and target subtotal')
            ti,total=totals[0];si,sub=subs[0]
            if total.get('wbillQty') is None or sub.get('wbillQty')!=total.get('wbillQty'):raise ValueError('Subtotal and total disagree/missing')
            receipt=BASE/'receipts'/f'{digest(json.dumps(m,ensure_ascii=False,sort_keys=True).encode())}.json'
            save(receipt,m)
            receipt_sha=digest(receipt.read_bytes())
            result['candidates']=[{'request_snapshot_path':str(receipt.relative_to(ROOT)),'request_snapshot_sha256':receipt_sha,'date':day,'subject':SUBJECT[variety],'variety':variety,'measure_kind':'warehouse_receipts','value':str(sub['wbillQty']),'unit':'手','scope_literal':'唯一品种小计/总计','source_url':url,'request_params':params,'raw_snapshot_path':m['raw_path'],'raw_snapshot_sha256':m['content_sha256'],'public_snapshot_path':m['raw_path'],'public_snapshot_sha256':m['content_sha256'],'content_sha256':m['content_sha256'],'selected_row':sub,'selected_row_index':si,'total_row':total,'total_row_index':ti,'selection':'unique target variety subtotal equals unique total; no row summation','retrieved_at':m['retrieved_at']}]
    except Exception as e:result['errors']=[{'error':type(e).__name__,'detail':str(e),'observations_emitted':False}]
    save(out,result);time.sleep(.45);return result

def warehouse_all(day,varieties):
    """One official all-market response; only emit targets with actual trading dates."""
    compact=day.replace('-','');url='http://www.gfex.com.cn/u/interfacesWebTdWbillWeeklyQuotes/loadList';params={'gen_date':compact,'variety':''}
    missing=[v for v in varieties if not (BASE/'daily'/f'warehouse_{v}_{compact}.json').exists()]
    if not missing:return
    try:
        raw,m=cached_fetch('warehouse_all_'+compact,url,params);body=json.loads(raw);rows=body.get('data')
        if body.get('code') not in (0,'0') or not isinstance(rows,list):raise ValueError('API not successful')
        receipt=BASE/'receipts'/f'{digest(json.dumps(m,ensure_ascii=False,sort_keys=True).encode())}.json';save(receipt,m)
        totals=[(i,r) for i,r in enumerate(rows) if r.get('variety')=='总计']
        for v in missing:
            result={'source':'gfex','date':day,'variety':v,'request':m,'candidates':[],'errors':[],'database_written':False}
            subs=[(i,r) for i,r in enumerate(rows) if r.get('varietyOrder')==v and str(r.get('variety','')).endswith('小计')]
            if not subs:result['no_data_reason']='Official all-market response has no target variety subtotal; no value inferred'
            elif len(subs)!=1 or subs[0][1].get('wbillQty') is None:result['errors']=[{'error':'InvalidTargetSubtotal','observations_emitted':False}]
            else:
                idx,sub=subs[0];details=[(i,r) for i,r in enumerate(rows) if r.get('varietyOrder')==v and not str(r.get('variety','')).endswith('小计')]
                if not details or any(r.get('wbillQty') is None for _,r in details) or sum(r['wbillQty'] for _,r in details)!=sub['wbillQty']:
                    result['errors']=[{'error':'TargetDetailSumMismatch','observations_emitted':False}]
                else:
                    result['candidates']=[{'date':day,'subject':SUBJECT[v],'variety':v,'measure_kind':'warehouse_receipts','value':str(sub['wbillQty']),'unit':'手','scope_literal':'全市场响应中唯一目标品种小计','source_url':url,'request_params':params,'raw_snapshot_path':m['raw_path'],'raw_snapshot_sha256':m['content_sha256'],'content_sha256':m['content_sha256'],'request_snapshot_path':str(receipt.relative_to(ROOT)),'request_snapshot_sha256':digest(receipt.read_bytes()),'selected_row':sub,'selected_row_index':idx,'detail_row_indices':[i for i,_ in details],'detail_sum':str(sum(r['wbillQty'] for _,r in details)),'all_market_total_row':totals[0][1] if len(totals)==1 else None,'selection':'unique target variety subtotal from all-market response','retrieved_at':m['retrieved_at']}]
            save(BASE/'daily'/f'warehouse_{v}_{compact}.json',result)
    except Exception as e:
        for v in missing:save(BASE/'daily'/f'warehouse_{v}_{compact}.json',{'source':'gfex','date':day,'variety':v,'candidates':[],'errors':[{'error':type(e).__name__,'detail':str(e),'observations_emitted':False}],'database_written':False})


def aggregate():
    candidates=[];errors=[];empty=[];by={}
    for p in sorted((BASE/'daily').glob('*.json')):
        r=json.loads(p.read_text());candidates+=r['candidates'];errors += [{'date':r['date'],'variety':r['variety'],**e} for e in r['errors']]
        if r.get('no_data_reason'):empty.append({'date':r['date'],'variety':r['variety'],'reason':r['no_data_reason']})
    for v in SUBJECT:
        pts=[x for x in candidates if x['variety']==v];by[v]={'count':len(pts),'first':min((x['date'] for x in pts),default=None),'last':max((x['date'] for x in pts),default=None)}
    save(BASE/'warehouse_candidates.json',{'source':'gfex','collected_at':stamp(),'candidates':candidates,'errors':errors,'no_data':empty,'coverage':by,'database_written':False})
    return by,len(errors),len(empty)

def main():
    p=argparse.ArgumentParser();p.add_argument('--quotes-only',action='store_true');p.add_argument('--aggregate-only',action='store_true');a=p.parse_args()
    if a.aggregate_only:print(aggregate());return
    allpoints=[];jobs=[]
    for v,start in [('si',2022),('ps',2024)]:
        for y in range(start,2027):
            pts,days=annual(v,y);allpoints+=pts;jobs += [(d,v) for d in sorted(days)]
    save(BASE/'quotes_candidates.json',{'source':'gfex','collected_at':stamp(),'candidates':allpoints,'errors':[],'database_written':False})
    save(BASE/'plan.json',{'date_cutoff':END,'warehouse_requests':len(jobs),'calendar_basis':'actual official annual CSV contract observations; weekends not assumed','dates':{v:sorted(d for d,w in jobs if w==v) for v in SUBJECT}})
    print(json.dumps({'quote_candidates':len(allpoints),'warehouse_jobs':len(jobs)}),flush=True)
    if a.quotes_only:return
    with ThreadPoolExecutor(max_workers=4) as ex:
        by_day={}
        for d,v in jobs:by_day.setdefault(d,[]).append(v)
        fut=[ex.submit(warehouse_all,d,vs) for d,vs in sorted(by_day.items())]
        for n,f in enumerate(as_completed(fut),1):
            f.result()
            if n%50==0:print(json.dumps({'processed':n,'coverage':aggregate()}),flush=True)
    print(json.dumps({'complete':True,'coverage':aggregate()}),flush=True)
if __name__=='__main__':main()
