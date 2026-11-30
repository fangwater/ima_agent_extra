#!/usr/bin/env python3
"""Record explicitly supplied agent title decisions; contains no classification rules."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
CODES = {'C':'commodity_futures','I':'industry_research','E':'equity_research','M':'macro_research',
         'R':'comprehensive_research','B':'fixed_income','D':'financial_derivatives',
         'F':'funds_asset_management','U':'unclassified'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('queue',type=Path);parser.add_argument('--start',type=int,required=True)
    parser.add_argument('--reviewer',choices=['Sol','Terra'],required=True)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args();queue=args.queue.resolve()
    if not queue.is_relative_to(ROOT):raise ValueError('Queue outside project')
    document=json.loads(queue.read_text());groups=document['items'];lines=[x.strip() for x in sys.stdin.read().splitlines() if x.strip()]
    output=(args.output or queue.with_name(args.reviewer.lower()+'.decisions.jsonl')).resolve();old=[]
    if output.parent != queue.parent:raise ValueError('Decision output must stay beside queue')
    if output.exists():old=[json.loads(line) for line in output.read_text().splitlines() if line]
    seen={x['group_id'] for x in old};records=[]
    for index,line in enumerate(lines,args.start):
        code,reason=line.split('|',1);code=code.strip();reason=reason.strip();confidence='high' if code.endswith('!') else 'medium'
        code=code.rstrip('!');secondary=[]
        if '+' in code:
            primary,*secondary_codes=code.split('+');code=primary;secondary=[CODES[x] for x in secondary_codes]
        if code not in CODES or len(reason)<6:raise ValueError('Explicit category and actual reason required')
        group=groups[index]
        if group['group_id'] in seen:raise ValueError('Group already reviewed')
        records.append({'group_id':group['group_id'],'subject_sha256':group['subject_sha256'],
                        'reviewed':True,'main_category':CODES[code],'secondary_categories':secondary,
                        'literal_span':group['subject'],'reason':reason,'confidence':'low' if code=='U' else confidence,
                        'needs_review':True,'reviewer':args.reviewer,'queue_index':group.get('source_queue_index',index),
                        'reviewer_task':document.get('assigned_task',args.reviewer),
                        'review_method':'explicit_agent_title_decision','reviewed_at':datetime.now(timezone.utc).isoformat()})
    with output.open('a') as stream:
        for row in records:stream.write(json.dumps(row,ensure_ascii=False)+'\n')
    print(json.dumps({'recorded_groups':len(records),'range':[args.start,args.start+len(records)-1],
                      'reviewed_total':len(old)+len(records),'assigned_total':len(groups),'output':str(output.relative_to(ROOT))}))


if __name__=='__main__':main()
