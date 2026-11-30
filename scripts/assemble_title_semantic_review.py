#!/usr/bin/env python3
"""Validate explicit per-group decisions and expand only exact frozen title identities."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from agent.report_categories import CATEGORIES


def assemble(directory, *, require_complete=False):
    directory=Path(directory).resolve()
    if not directory.is_relative_to(ROOT):raise ValueError('Queue outside project')
    manifest=json.loads((directory/'manifest.json').read_text());groups={x['group_id']:x for x in manifest['items']}
    decisions={};sources={}
    ownership={'sol.decisions.jsonl':'sol_retained.queue.json','sol_web.decisions.jsonl':'sol_web.queue.json',
               'terra.decisions.jsonl':'terra.queue.json','terra_extra.decisions.jsonl':'terra_extra.queue.json'}
    for filename,queue_name in ownership.items():
        path=directory/filename
        if not path.exists():continue
        raw=path.read_bytes();sources[filename]=hashlib.sha256(raw).hexdigest()
        queue=json.loads((directory/queue_name).read_text());owned={x['group_id'] for x in queue['items']}
        for line in raw.decode().splitlines():
            if not line.strip():continue
            row=json.loads(line);group=groups.get(row.get('group_id'))
            if not group or row['group_id'] in decisions:raise ValueError('Unknown or duplicate reviewed group')
            if row['group_id'] not in owned or row.get('reviewer')!=queue['assigned_reviewer']:raise ValueError('Reviewed group outside assigned partition')
            if row.get('subject_sha256')!=group['subject_sha256'] or row.get('reviewed') is not True:raise ValueError('Frozen subject identity required')
            if row.get('main_category') not in CATEGORIES or row.get('confidence') not in {'high','medium','low'}:raise ValueError('Explicit decision required')
            if not isinstance(row.get('needs_review'),bool) or row.get('reviewer') not in {'Sol','Terra'}:raise ValueError('Explicit reviewer status required')
            span,reason=row.get('literal_span'),row.get('reason')
            if not isinstance(span,str) or not span or span not in group['subject'] or not isinstance(reason,str) or len(reason.strip())<4:raise ValueError('Original title span and actual reason required')
            if any(span not in ref['title'] for ref in group['records']):raise ValueError('Evidence span must occur in every exact-title group member')
            decisions[row['group_id']]=row
    missing=sorted(set(groups)-set(decisions))
    if require_complete and missing:raise ValueError('Actual semantic review is incomplete')
    entries=[]
    for group_id,row in decisions.items():
        for ref in groups[group_id]['records']:
            if hashlib.sha256(ref['title'].encode()).hexdigest()!=ref['title_sha256']:raise ValueError('Frozen title SHA mismatch')
            entries.append({'public_id':ref['public_id'],'title_sha256':ref['title_sha256'],'main_category':row['main_category'],
                            'secondary_categories':row.get('secondary_categories',[]),'basis':'title_semantic_review',
                            'confidence':row['confidence'],'needs_review':row['needs_review'],
                            'title_semantic_evidence':{'literal_span':row['literal_span'],'reason':row['reason'],'reviewed':True,
                                                       'reviewer':row['reviewer'],'reviewer_task':row.get('reviewer_task'),
                                                       'review_id':row['group_id']}})
    if len({x['public_id'] for x in entries})!=len(entries):raise ValueError('Duplicate reviewed reference')
    output=ROOT/'data/report_categories/title_semantic.current.json'
    prior_raw=output.read_bytes() if output.is_file() else None
    prior=json.loads(prior_raw) if prior_raw else {}
    batch_raw=json.dumps(entries,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    batch_sha=hashlib.sha256(batch_raw).hexdigest()
    batch_ids={entry['public_id'] for entry in entries}
    previous_entries=prior.get('entries',[]);merged={x['public_id']:x for x in previous_entries}
    identity_keys=set(prior.get('reviewed_identity_keys',[]))
    identity_keys.update(x['public_id']+':'+x['title_sha256'] for x in previous_entries)
    for entry in entries:merged[entry['public_id']]=entry
    identity_keys.update(x['public_id']+':'+x['title_sha256'] for x in entries)
    if prior.get('queue_version')==manifest['queue_version'] and prior.get('current_batch_sha256')==batch_sha and prior.get('receipt',{}).get('decision_sources_sha256')==sources:
        return prior['receipt']
    receipt={'queue_version':manifest['queue_version'],'source_metadata_sha256':manifest['source_metadata_sha256'],
             'assigned_groups':len(groups),'reviewed_groups':len(decisions),'missing_groups':len(missing),
             'assigned_refs':manifest['pending_records'],'reviewed_refs':len(entries),
             'resolved_refs':sum(x['main_category']!='unclassified' for x in entries),
             'reviewed_unresolved_refs':sum(x['main_category']=='unclassified' for x in entries),
             'by_main_category':dict(Counter(x['main_category'] for x in entries)),
             'reviewed_by_reviewer':dict(Counter(x['title_semantic_evidence']['reviewer'] for x in entries)),
             'decision_sources_sha256':sources,'complete':not missing,
             'historical_projection_refs':len(merged),'historical_total_reference_identities':len(identity_keys),
             'retained_unaffected_refs':sum(x['public_id'] not in batch_ids for x in previous_entries),
             'scope':'Agent semantic review of the frozen title subjects only; no PDF or full-text-review claim'}
    document={'schema_version':1,'queue_version':manifest['queue_version'],'current_batch_sha256':batch_sha,
              'reviewed_identity_keys':sorted(identity_keys),'receipt':receipt,
              'entries':sorted(merged.values(),key=lambda x:x['public_id'])}
    output.parent.mkdir(parents=True,exist_ok=True)
    if prior_raw:
        history=output.parent/'semantic_history';history.mkdir(exist_ok=True)
        archive=history/('projection-'+hashlib.sha256(prior_raw).hexdigest()+'.json')
        if not archive.exists():archive.write_bytes(prior_raw)
    batch_archive=directory/('assembled-batch-'+batch_sha+'.json')
    if not batch_archive.exists():batch_archive.write_text(json.dumps({'queue_version':manifest['queue_version'],'entries':entries},ensure_ascii=False,indent=2)+'\n')
    temporary=output.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(document,ensure_ascii=False,indent=2)+'\n');temporary.replace(output)
    (directory/'assembly_receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n')
    return receipt


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('directory',type=Path);parser.add_argument('--require-complete',action='store_true');args=parser.parse_args()
    print(json.dumps(assemble(args.directory,require_complete=args.require_complete),ensure_ascii=False,indent=2))
