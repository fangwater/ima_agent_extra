#!/usr/bin/env python3
"""Append explicitly reviewed index/category/literal/reason rows to Terra's sidecar."""
import glob, hashlib, json, sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
queue_name = 'terra_extra.queue.json' if len(sys.argv) > 2 and sys.argv[2] == 'extra' else 'terra.queue.json'
queue=Path(glob.glob(str(root/'data/report_categories/semantic-*'/queue_name))[0]); rows=json.loads(queue.read_text())['items']; output=queue.with_name(queue_name.replace('.queue.json','.decisions.jsonl'))
existing={json.loads(line)['group_id'] for line in output.read_text().splitlines()} if output.exists() else set()
add=[]
for line in Path(sys.argv[1]).read_text().splitlines():
 if not line.strip():continue
 num,cat,span,reason=line.split('|',3); r=rows[int(num)]; assert span in r['subject'],(num,span); assert r['group_id'] not in existing;existing.add(r['group_id'])
 add.append({'group_id':r['group_id'],'subject_sha256':r['subject_sha256'],'reviewed':True,'main_category':cat,'literal_span':span,'reason':reason,'confidence':'low' if cat=='unclassified' else 'medium','needs_review':True,'reviewer':'Terra'})
with output.open('a') as f:
 for item in add:f.write(json.dumps(item,ensure_ascii=False)+'\n')
print('appended',len(add),'total',len(existing))
