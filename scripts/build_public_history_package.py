#!/usr/bin/env python3
"""Build the fixed public download from complete immutable collection receipts."""
import csv,hashlib,io,json,sys,zipfile
from datetime import datetime,timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
BASE=ROOT/'data/agent/public_sources';OUT=ROOT/'exports/silicon';NAME='silicon-public-history-20261111'
def sha(raw):return hashlib.sha256(raw).hexdigest()
def read(path):return json.loads(path.read_text())
def encoded(value):return (json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode()
def csv_bytes(rows):
    names=sorted({key for row in rows for key in row});stream=io.StringIO(newline='');writer=csv.DictWriter(stream,fieldnames=names);writer.writeheader()
    for row in rows:writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in row.items()})
    return stream.getvalue().encode('utf-8-sig')
def main():
    smm_receipt=read(BASE/'smm_history/final_receipt.json');smm_path=ROOT/smm_receipt['batch_path'];smm_raw=smm_path.read_bytes();assert sha(smm_raw)==smm_receipt['batch_sha256'];smm=json.loads(smm_raw)
    assert smm['complete'] and smm['raw_html_verified']==328 and not smm['unresolved_errors']
    gfex=BASE/'gfex_history';warehouse=read(gfex/'warehouse_candidates.json');quotes=read(gfex/'quotes_candidates.json');summary=read(gfex/'summary.json');annual=read(gfex/'annual_csv/manifest.json')
    assert len(annual)==8 and len(warehouse['candidates'])==1209 and len(quotes['candidates'])==14982 and not warehouse['errors']
    members={'smm/candidates.json':smm_raw,'smm/candidates.csv':csv_bytes(smm['candidates']),'smm/collection_receipt.json':encoded(smm_receipt),'smm/pagination_boundary_receipt.json':(BASE/'smm_history/boundary_receipt.json').read_bytes(),'gfex/warehouse_candidates.json':encoded(warehouse),'gfex/warehouse_candidates.csv':csv_bytes(warehouse['candidates']),'gfex/contract_settlement_candidates.json':encoded(quotes),'gfex/contract_settlement_candidates.csv':csv_bytes(quotes['candidates']),'gfex/collection_summary.json':encoded(summary),'gfex/verification_receipt.json':(gfex/'verification_receipt.json').read_bytes(),'gfex/annual_csv/manifest.json':encoded(annual)}
    sources=[];seen=set()
    def reference(path,expected=None,**meta):
        if path in seen:return
        raw=(ROOT/path).read_bytes();actual=sha(raw)
        if expected:assert actual==expected,(path,expected,actual)
        seen.add(path);sources.append({'project_relative_path':path,'sha256':actual,'bytes':len(raw),**meta})
    state=read(BASE/'smm_history/state.json')
    for url,entry in state['articles'].items():
        source=read(ROOT/entry['snapshot_path']);reference(entry['snapshot_path'],entry['snapshot_sha256'],source_url=url,retrieved_at=source.get('retrieved_at'),kind='smm_clean_snapshot');reference(source['raw_path'],source['content_sha256'],source_url=url,retrieved_at=source.get('retrieved_at'),kind='smm_original_html')
    for page in state['pages'].values():
        source=read(ROOT/page['snapshot_path']);reference(page['snapshot_path'],page['snapshot_sha256'],source_url=page['url'],kind='smm_catalog_snapshot')
        if source.get('raw_path'):reference(source['raw_path'],source.get('content_sha256'),source_url=page['url'],kind='smm_catalog_original_html')
    for point in warehouse['candidates']+quotes['candidates']:
        reference(point['raw_snapshot_path'],point['raw_snapshot_sha256'],source_url=point['source_url'],retrieved_at=point.get('retrieved_at'),kind='gfex_raw_response')
        if point.get('request_snapshot_path'):reference(point['request_snapshot_path'],point['request_snapshot_sha256'],source_url=point['source_url'],kind='gfex_request_receipt')
    for item in annual:
        raw=(ROOT/item['path']).read_bytes();assert sha(raw)==item['sha256'];members['gfex/annual_csv/'+item['filename']]=raw
    members['source_manifest.json']=encoded({'root':'NVMe project root; paths are provenance references, not public file server routes','sources':sources})
    members['README.txt']='''公开历史采集包（2026-11-11）\n\nSMM官网17页328文章（目录2020-01-17至2026-11-05）：406候选，125绝对总量/272周度净变化/9非周度基准变化。统计日325条、披露日快照81条；1条日期异常待核。全国、主要地区、三地等范围及金属硅/工业硅原称分别保留，不宣称跨年口径已统一；不推算登录后隐藏总量。原文统计日与发布日期不一致时不改写来源日期。\n\nGFEX原始8年度CSV与14982单合约结算候选、1209仓单候选（si820/ps389）；1391日期品种状态中182无数据、0采集错误。仓单单位为手，与社会库存吨数分开。官方空洞保留缺失，不补0。不构造主连。\n\n包内CSV/JSON是可复核采集候选，不代表每个值均已人工审核或统一标准。部分来源点已按独立版本入库，最终审核/有效状态以网页只读数据库为准；本包不触发导入，也不替代数据库订正审计。\n\nCSV为UTF-8 BOM，嵌套证据字段为JSON字符串。annual_csv下8文件保持官方原字节；manifest记录SHA和URL。source_manifest.json列出全部引用证据的项目相对路径/原始内容SHA/抓取时间，原始HTML/接口响应仍在NVMe项目data/agent/public_sources/，未全部塞进下载包。可由source_url查看公开来源，API POST参数见候选与请求凭据。\n'''.encode()
    generated=datetime.now(timezone.utc).isoformat();manifest={'generated_at':generated,'download_url':'/api/history/download','file_name':NAME+'.zip','classification':'public collection candidates; database review status remains authoritative','smm':smm_receipt,'gfex':summary,'members':[{'path':name,'sha256':sha(raw),'bytes':len(raw)} for name,raw in members.items()]}
    members['manifest.json']=encoded(manifest);OUT.mkdir(parents=True,exist_ok=True);target=OUT/(NAME+'.zip');temporary=OUT/(NAME+'.zip.tmp')
    with zipfile.ZipFile(temporary,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for name,raw in members.items():archive.writestr(name,raw)
    with zipfile.ZipFile(temporary) as archive:
        assert archive.testzip() is None
        for name,raw in members.items():assert sha(archive.read(name))==sha(raw)
    temporary.replace(target);manifest.update(package_sha256=sha(target.read_bytes()),package_bytes=target.stat().st_size,members_verified=True);(OUT/(NAME+'.manifest.json')).write_bytes(encoded(manifest));print(json.dumps({'path':str(target.relative_to(ROOT)),'bytes':target.stat().st_size,'sha256':manifest['package_sha256'],'members':len(members),'sources':len(sources)}))
if __name__=='__main__':main()
