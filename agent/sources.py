"""Bounded CSV/JSON/World Bank XLSX refresh, preserving original content hashes."""
import calendar
import csv
from datetime import date, datetime, timezone
import hashlib
import io
import json
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import uuid
from .storage import ROOT, NAMESPACE, canonical, project_path
from .fundamentals import FundamentalsStore, decimal_value, _date, _timestamp

ALLOWED_HOSTS={'thedocs.worldbank.org','api.worldbank.org','www.worldbank.org'}
MAX_BYTES=25*1024*1024

class SourceEngine:
    def __init__(self, store=None): self.store=store or FundamentalsStore()
    def _content(self, config):
        if 'path' in config:
            path=project_path(config['path'])
            if path.stat().st_size>MAX_BYTES: raise ValueError('Local source exceeds size contract')
            return path.read_bytes()
        url=config['url']; parsed=urlsplit(url)
        if parsed.scheme!='https' or parsed.hostname not in ALLOWED_HOSTS or parsed.username or parsed.password or parsed.query:
            raise ValueError('HTTPS source must use built-in allowlist without credentials/query')
        with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0','Referer':'https://www.worldbank.org/en/research/commodity-markets'}),timeout=30) as response:
            final=urlsplit(response.url)
            if final.scheme!='https' or final.hostname not in ALLOWED_HOSTS: raise ValueError('Redirect outside allowlist')
            raw=response.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES: raise ValueError('Source exceeds bounded download size')
        return raw
    def _rows(self, raw, config):
        fmt=config['format']
        if fmt=='csv': return list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
        if fmt=='json':
            rows=json.loads(raw,parse_float=str)
            if not isinstance(rows,list): raise ValueError('JSON contract requires row list')
            return rows
        if fmt=='worldbank_xlsx':
            import openpyxl
            book=openpyxl.load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
            rows=list(book[config.get('sheet','Monthly Prices')].values)
            header=next((i for i,r in enumerate(rows) if 'Crude oil, average' in r),None)
            if header is None: raise ValueError('World Bank expected typed header not found')
            col=rows[header].index(config['column']); result=[]
            if rows[header+1][col] != config['source_unit']: raise ValueError('Official source unit differs from configured contract')
            for row in rows[header+1:]:
                label=row[0]
                if not isinstance(label,str) or len(label)!=7 or label[4]!='M': continue
                year,month=int(label[:4]),int(label[5:]); value=row[col]
                if value is None or value == '…': continue
                result.append({'period_start':date(year,month,1).isoformat(),'period_end':date(year,month,calendar.monthrange(year,month)[1]).isoformat(),'value':str(value)})
            return result
        raise ValueError('Unsupported source format')
    def refresh(self, config, *, apply=False):
        from psycopg.types.json import Jsonb
        config_hash=hashlib.sha256(canonical(config).encode()).hexdigest()
        receipt={'source_code':config['code'],'config_hash':config_hash,'fetched_at':datetime.now(timezone.utc).isoformat(),'status':'error','applied':apply}
        raw=None
        try:
            raw=self._content(config)
            if len(raw)>MAX_BYTES: raise ValueError('Source exceeds size contract')
            digest=hashlib.sha256(raw).hexdigest(); receipt['content_hash']=digest
            cache=ROOT/'data/agent/source_cache'/digest
            # Persist only validated typed sources; failed test/invalid payloads never enter the source cache.
            rows=self._rows(raw,config)
            typed=[]
            for row in rows:
                if not isinstance(row,dict): raise ValueError('Each source row must be an object')
                start,end=_date(row['period_start']),_date(row['period_end'])
                if end<start: raise ValueError('Invalid coverage period')
                value=str(decimal_value(row['value']))
                if config.get('start') and end<_date(config['start']): continue
                if config.get('end') and start>_date(config['end']): continue
                available=row.get('source_available_at')
                if available: _timestamp(available)
                typed.append({'period_start':str(start),'period_end':str(end),'value':value,'source_available_at':available})
            if not typed: raise ValueError('No valid rows in coverage window')
            cache.parent.mkdir(parents=True,exist_ok=True); cache.write_bytes(raw)
            receipt.update(status='validated',rows=len(typed),coverage_start=min(r['period_start'] for r in typed),coverage_end=max(r['period_end'] for r in typed),cache_path=str(cache.relative_to(ROOT)),results=[])
            receipt['freshness']={'latest_statistical_period':receipt['coverage_end'],'days_since_period_end':(date.today()-_date(receipt['coverage_end'])).days,'stale':(date.today()-_date(receipt['coverage_end'])).days>config.get('stale_after_days',62),'policy_days':config.get('stale_after_days',62)}
            # Atomic source registration + all typed observations, using the same immutable identity.
            if apply:
                with self.store.session() as con:
                    store=FundamentalsStore(con)
                    store.register_metric(config['metric']); series_id=store.register_series(config['series'])
                    receipt['series_id']=series_id
                    for row in typed:
                        result=store.add_observation({**row,'series_id':series_id,'raw_unit':config['series']['unit'],'origin':'source','source_reference':config.get('url',config.get('path'))+'#sha256='+digest,'context':{},'source_content_hash':digest,'source_code':config['code']})
                        receipt['results'].append(result)
                    receipt['status']='success'
        except Exception as exc:
            # URLs/HTTP bodies never appear in error receipts.
            receipt['error_type']=type(exc).__name__
            if hasattr(exc,'code') and isinstance(exc.code,int): receipt['http_status']=exc.code
            if isinstance(exc,(ValueError,KeyError)): receipt['error']=str(exc)[:250]
        with self.store.session() as con:
            ident=uuid.uuid5(NAMESPACE,'refresh:'+canonical(receipt))
            con.execute('INSERT INTO ima_reports.analysis_source_refreshes(id,source_code,config_hash,content_hash,status,receipt) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',(ident,config['code'],config_hash,receipt.get('content_hash'),receipt['status'],Jsonb(receipt)))
        return receipt

def main(argv=None):
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('config'); p.add_argument('--apply',action='store_true'); a=p.parse_args(argv)
    print(json.dumps(SourceEngine().refresh(json.loads(project_path(a.config).read_text()),apply=a.apply),ensure_ascii=False,indent=2))
if __name__=='__main__': main()
