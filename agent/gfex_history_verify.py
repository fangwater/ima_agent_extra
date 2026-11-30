"""Verify GFEX history bytes, request binding, row selection and coverage locally."""
import json
from collections import Counter
from .gfex_history import ROOT,BASE,digest,save,stamp

def verify():
    plan=json.loads((BASE/'plan.json').read_text());expected={(v,d) for v,ds in plan['dates'].items() for d in ds};seen=set();counts=Counter();empty=[];errors=[];ranges={};response_hashes={}
    for p in sorted((BASE/'daily').glob('*.json')):
        r=json.loads(p.read_text());key=(r['variety'],r['date']);assert key in expected and key not in seen;seen.add(key)
        if r['errors']:errors.append({'variety':key[0],'date':key[1],'errors':r['errors']});continue
        m=r['request'];raw=(ROOT/m['raw_path']).read_bytes();assert digest(raw)==m['content_sha256'];response_hashes[m['raw_path']]=m['content_sha256'];body=json.loads(raw);rows=body['data'];params=m['parameters'];assert params['gen_date']==r['date'].replace('-','') and params['variety'] in ('',r['variety'])
        if not r['candidates']:
            assert r.get('no_data_reason');assert not any(x.get('varietyOrder')==r['variety'] and str(x.get('variety','')).endswith('小计') for x in rows)
            empty.append({'variety':r['variety'],'date':r['date']});continue
        assert len(r['candidates'])==1
        c=r['candidates'][0];receipt=(ROOT/c['request_snapshot_path']).read_bytes();assert digest(receipt)==c['request_snapshot_sha256'];assert json.loads(receipt)==m
        assert c['date']==r['date'] and c['variety']==r['variety'] and c['request_params']==params
        assert c['raw_snapshot_sha256']==digest(raw) and c['raw_snapshot_path']==m['raw_path']
        selected=[(i,x) for i,x in enumerate(rows) if x.get('varietyOrder')==r['variety'] and str(x.get('variety','')).endswith('小计')];assert len(selected)==1
        idx,sub=selected[0];assert c['selected_row']==sub and c['selected_row_index']==idx and str(sub['wbillQty'])==c['value'] and c['unit']=='手'
        if params['variety']=='':
            detail=[(i,x) for i,x in enumerate(rows) if x.get('varietyOrder')==r['variety'] and not str(x.get('variety','')).endswith('小计')];assert [i for i,x in detail]==c['detail_row_indices'];assert sum(x['wbillQty'] for i,x in detail)==sub['wbillQty'];assert c['detail_sum']==c['value']
        else:
            total=[x for x in rows if x.get('variety')=='总计'];assert len(total)==1 and total[0]['wbillQty']==sub['wbillQty']
        counts[r['variety']]+=1;ranges.setdefault(r['variety'],[]).append(r['date'])
    for v,days in ranges.items():ranges[v]={'first':min(days),'last':max(days),'count':len(days)}
    for p in (BASE/'annual').glob('*.json'):
        r=json.loads(p.read_text());m=r['request'];assert digest((ROOT/m['raw_path']).read_bytes())==m['content_sha256']
    quote=json.loads((BASE/'quotes_candidates.json').read_text())['candidates'];assert len({(c['date'],c['contract']) for c in quote})==len(quote);assert max(c['date'] for c in quote)<=plan['date_cutoff']
    receipt={'verified_at':stamp(),'expected_variety_trading_days':len(expected),'observed_daily_status_files':len(seen),'missing_status_files':[{'variety':v,'date':d} for v,d in sorted(expected-seen)],'candidates_by_variety':dict(counts),'ranges':ranges,'no_data_count':len(empty),'no_data':empty,'errors':errors,'quote_candidates':len(quote),'verified_unique_response_files':len(response_hashes),'all_expected_statuses_present':seen==expected,'all_original_byte_hashes_and_request_bindings_verified':True,'database_written':False}
    save(BASE/'verification_receipt.json',receipt);return receipt
if __name__=='__main__':
    r=verify();print(json.dumps({k:v for k,v in r.items() if k not in ('no_data','missing_status_files')},ensure_ascii=False));raise SystemExit(0 if r['all_expected_statuses_present'] and not r['errors'] else 1)
