#!/usr/bin/env python3
"""Read-only complete HTTP acceptance; run as python -m scripts.verify_digest_readback."""
import argparse
from datetime import datetime,timezone
import json
from urllib.request import urlopen
from .report_digest_readback import all_claims
from agent.paths import local_path,write_json

PRESERVED_FIELDS=['statement','commodity_ids','entity_ids','subjects','metrics','semantic_review','initial_semantic_review','followup_review','review_history']

def verify(base_url,baseline=None):
    def fetch(path):
        with urlopen(base_url.rstrip('/')+path,timeout=30) as response:return json.load(response)
    bootstrap=fetch('/api/digests/bootstrap');complete=all_claims(fetch);items=complete['items'];current={x['id']:x for x in items}
    if not complete['counts_complete'] or len(items)!=bootstrap['summary']['claims']:raise ValueError('Readback is not the complete bootstrap collection')
    exported=fetch('/api/digests/inputs')['claims'];exportids=[x['id'] for x in exported]
    if len(exportids)!=len(set(exportids)) or set(exportids)!=set(current):raise ValueError('Full inputs export differs from paginated claim IDs')
    flagged=sum(x.get('followup_review',{}).get('status')=='changes_required' for x in items)
    if flagged!=bootstrap['summary']['followup_changes_required']:raise ValueError('Followup count differs from complete readback')
    old=[]
    if baseline:
        saved=json.loads(local_path(baseline).read_text())
        old=saved.get('items',saved.get('claims',saved.get('claims?page_size=100',{}).get('items',[])))
        if not isinstance(old,list) or not old:raise ValueError('Baseline does not contain a complete claim snapshot')
        if 'items' in saved and 'total' in saved and len(old)!=saved['total']:raise ValueError('Baseline snapshot is incomplete')
        if 'claims?page_size=100' in saved and len(old)!=saved['claims?page_size=100']['total']:raise ValueError('Historical baseline is only one incomplete page')
        for claim in old:
            if claim['id'] not in current:raise ValueError('Baseline claim ID missing from full readback')
            for key in PRESERVED_FIELDS:
                if claim.get(key)!=current[claim['id']].get(key):raise ValueError('Baseline claim changed: '+claim['id']+'/'+key)
    return {'version':'complete-digest-http-readback-v1','checked_at':datetime.now(timezone.utc).isoformat(),'result':'passed','summary':bootstrap['summary'],'all_pages_read':True,'pages':complete['readback_pages'],'unique_claim_count':len(current),'inputs_export_same_ids':True,'followup_changes_required':flagged,'baseline_preserved_count':len(old),'model_calls':0,'database_writes':0}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--base-url',default='http://127.0.0.1:8786');parser.add_argument('--baseline');parser.add_argument('--output',required=True);args=parser.parse_args()
    receipt=verify(args.base_url,args.baseline);write_json(local_path(args.output,must_exist=False),receipt);print(json.dumps(receipt,ensure_ascii=False))

if __name__=='__main__':main()
