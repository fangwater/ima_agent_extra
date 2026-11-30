#!/usr/bin/env python3
"""Prepare finite acceptance jobs, adopting only exactly provable historical input."""
import json
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from agent.paths import read_json,write_json,local_path,relative
from agent.queue import JobQueue
from agent.chunks import plan_chunks
from agent.cache import adopt_extraction,adopt_source_review
q=JobQueue();q.migrate();receipts=[]
with q.store.session() as c:old_jobs=c.execute('SELECT * FROM ima_reports.analysis_jobs WHERE id IN (20,21,26) ORDER BY id').fetchall()
for old in old_jobs:
    prepared_path=local_path(old['prepared_path']);prepared=read_json(prepared_path)
    new=q.enqueue(prepared_path);output=local_path(new['output_path'],must_exist=False);old_output=local_path(old['output_path'],must_exist=False)
    chunks=plan_chunks(prepared);adoptions=[]
    for chunk in chunks:
        if len(chunks)>1:
            work=output.with_name(output.stem+'.chunks');work.mkdir(parents=True,exist_ok=True)
            old_work=old_output.with_name(old_output.stem+'.chunks')
            cp=work/(chunk['chunk']['id']+'.prepared.json');write_json(cp,chunk)
            new_stage=work/(chunk['chunk']['id']+'.analysis.json');old_stage=old_work/(chunk['chunk']['id']+'.analysis.json')
        else:cp=prepared_path;new_stage=output;old_stage=old_output
        target=new_stage.with_name(new_stage.stem+'.extraction.json')
        candidates=[old_stage.with_name(old_stage.stem+suffix) for suffix in ('.extraction.before-summary-repair.json','.extraction.json','.extraction.rejected.json')]
        available=[p for p in candidates if p.exists()]
        if not available:continue
        adopted=None
        for source in available:
            try:adopted=adopt_extraction(cp,source,target);break
            except ValueError as exc:adoptions.append({'source':relative(source),'adopted':False,'reason':str(exc)})
        if adopted:adoptions.append(adopted)
        old_receipt=old_stage.with_name(old_stage.stem+'.review.json');new_receipt=new_stage.with_name(new_stage.stem+'.review.json')
        if adopted and old_receipt.exists():
            for original in available:
                try:adoptions.append(adopt_source_review(cp,original,old_receipt,new_receipt));break
                except ValueError as exc:adoptions.append({'source_review_adopted':False,'reason':str(exc)})
    receipts.append({'old_job_id':old['id'],'job':new,'adoptions':adoptions})
write_json(ROOT/'data/agent/engineering_resume.json',receipts)
print(json.dumps(receipts,ensure_ascii=False,indent=2))
