"""Same official workbook, expanding a backfill window; not a new release."""
import copy
import json
from pathlib import Path
from agent.sources import SourceEngine
from agent.fundamentals import FundamentalsStore
from agent.storage import ROOT

def main():
    existing=ROOT/'data/agent/official_incremental_receipt.json'
    if existing.exists():
        saved=json.loads(existing.read_text())
        print(json.dumps({k:saved[k] for k in ('before_versions','after_versions','added_periods','same_content_hash','different_config_hash')},ensure_ascii=False)); return
    cfg=json.loads((ROOT/'fundamentals/wb_crude_oil_monthly.json').read_text())
    cfg['code']='wb_brent_monthly'; cfg['column']='Crude oil, Brent'
    cfg['metric']={'code':'wb_brent_monthly','name':'World Bank Brent monthly nominal USD','definition':'World Bank Pink Sheet Brent crude monthly spot benchmark','standard_unit':'美元/桶'}
    cfg['series']['metric_code']='wb_brent_monthly'; cfg['series']['dimensions'].update(grade='Brent',scope='World Bank Brent crude monthly spot benchmark',method='Monthly Brent spot price benchmark')
    cfg['series']['source']['dataset']='Pink Sheet Monthly Prices Crude oil, Brent'
    # Use the verified official local bytes, so the two phases cannot differ by a remote revision.
    previous=json.loads((ROOT/'data/agent/public_source_refresh.json').read_text())[0]
    cfg.pop('url'); cfg['path']=previous['cache_path']; cfg['format']='worldbank_xlsx'
    cfg['start']='2026-01-01'; cfg['end']='2026-09-30'
    engine=SourceEngine(); store=FundamentalsStore()
    first=engine.refresh(cfg,apply=True); before=store.export_series(first['series_id'])
    cfg['end']='2026-10-31'; second=engine.refresh(cfg,apply=True); after=store.export_series(second['series_id'])
    repeat=engine.refresh(cfg,apply=True)
    receipt={'notice':'Same official snapshot, backfill window expansion; no claim of observing a newly published release','first':first,'expanded':second,'repeat':repeat,'before_versions':len(before['observations']),'after_versions':len(after['observations']),'added_periods':sorted(set(p['period_end'] for p in after['observations'])-set(p['period_end'] for p in before['observations'])),'same_content_hash':first['content_hash']==second['content_hash'],'different_config_hash':first['config_hash']!=second['config_hash']}
    (ROOT/'data/agent/official_incremental_receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2))
    (ROOT/'fundamentals/wb_brent_local.json').write_text(json.dumps(cfg,ensure_ascii=False,indent=2))
    print(json.dumps({k:receipt[k] for k in ('before_versions','after_versions','added_periods','same_content_hash','different_config_hash')},ensure_ascii=False))
if __name__=='__main__': main()
