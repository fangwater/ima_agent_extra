#!/usr/bin/env python3
"""Persist explicit 198-item cached-introduction judgments with identity history."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def sha(raw):return hashlib.sha256(raw).hexdigest()

def assemble(directory):
    directory=Path(directory).resolve()
    if not directory.is_relative_to(ROOT):raise ValueError('Review outside project')
    frozen=json.loads((directory/'frozen.json').read_text());subjects=json.loads((directory/'catalog-introductions.json').read_text())
    if len(subjects)!=198 or len(frozen['items'])!=198:raise ValueError('Frozen 198 required')
    entries=[];sources={};seen=set();catalogs={}
    from agent.report_categories import CATEGORIES
    for name,reviewer,indices in [('sol.intro.decisions.jsonl','Sol',set(range(99))),('terra.intro.decisions.jsonl','Terra',set(range(99,198)))]:
        raw=(directory/name).read_bytes();sources[name]=sha(raw)
        for line in raw.decode().splitlines():
            row=json.loads(line);index=row['index']
            if index not in indices or index in seen or row.get('reviewer')!=reviewer:raise ValueError('Wrong ownership or duplicate introduction judgment')
            seen.add(index);subject=subjects[index]
            if row['public_id']!=subject['public_id'] or row['title_sha256']!=sha(subject['title'].encode()) or row['introduction_sha256']!=sha(subject['introduction'].encode()):raise ValueError('Frozen introduction identity mismatch')
            if row.get('reviewed') is not True or row.get('needs_review') is not True or row.get('main_category') not in CATEGORIES or row.get('confidence') not in {'high','medium','low'}:raise ValueError('Actual explicit review status required')
            if not row.get('quote') or row['quote'] not in subject['introduction'] or len(row.get('reason','').strip())<4:raise ValueError('Actual quote and reason required')
            source=(ROOT/row['source_catalog_relative_path']).resolve()
            if not source.is_relative_to(ROOT):raise ValueError('Catalog outside project')
            key=(str(source),row['source_catalog_sha256'])
            if key not in catalogs:
                source_raw=source.read_bytes()
                if sha(source_raw)!=row['source_catalog_sha256']:raise ValueError('Catalog provenance SHA mismatch')
                catalogs[key]={sha(('report-category:'+x['media_id']).encode())[:32]:x for x in json.loads(source_raw)['knowledge_list']}
            original=catalogs[key].get(row['public_id'])
            if not original or original['title']!=subject['title'] or original.get('introduction','')!=subject['introduction']:raise ValueError('Catalog source identity mismatch')
            entries.append(row)
    if seen!=set(range(198)):raise ValueError('Incomplete introduction review')
    output=ROOT/'data/report_categories/catalog_intro.current.json';prior_raw=output.read_bytes() if output.is_file() else None;prior=json.loads(prior_raw) if prior_raw else {}
    batch_sha=sha(json.dumps(entries,ensure_ascii=False,sort_keys=True).encode())
    if prior.get('batch_sha256')==batch_sha and prior.get('receipt',{}).get('decision_sources_sha256')==sources:return prior['receipt']
    merged={x['public_id']:x for x in prior.get('entries',[])};identities=set(prior.get('reviewed_identity_keys',[]))
    for row in entries:merged[row['public_id']]=row;identities.add(':'.join(row[k] for k in ['public_id','title_sha256','introduction_sha256']))
    receipt={'reviewed_refs':len(entries),'resolved_refs':sum(x['main_category']!='unclassified' for x in entries),'reviewed_unresolved_refs':sum(x['main_category']=='unclassified' for x in entries),'by_main_category':dict(Counter(x['main_category'] for x in entries)),'decision_sources_sha256':sources,'historical_projection_refs':len(merged),'historical_identity_count':len(identities),'scope':'Agent review of cached catalog introductions; no PDF page/full-text claim'}
    document={'schema_version':1,'batch_sha256':batch_sha,'entries':sorted(merged.values(),key=lambda x:x['public_id']),'reviewed_identity_keys':sorted(identities),'receipt':receipt}
    if prior_raw:
        history=output.parent/'catalog_intro_history';history.mkdir(exist_ok=True);archive=history/('projection-'+sha(prior_raw)+'.json')
        if not archive.exists():archive.write_bytes(prior_raw)
    archive=directory/('assembled-intro-'+batch_sha+'.json')
    if not archive.exists():archive.write_text(json.dumps(document,ensure_ascii=False,indent=2)+'\n')
    temp=output.with_suffix('.json.tmp');temp.write_text(json.dumps(document,ensure_ascii=False,indent=2)+'\n');temp.replace(output)
    (directory/'intro_assembly_receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n');return receipt

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);args=p.parse_args();print(json.dumps(assemble(args.directory),ensure_ascii=False,indent=2))
