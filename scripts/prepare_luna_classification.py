#!/usr/bin/env python3
"""Prepare <=12 offline Luna tasks, or validate one explicit result. Never publish."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from agent.luna_classification import make_task,build_prompt,result_schema,validate_result,RULES_PATH,RULES_VERSION,sha,canonical
from agent.report_taxonomy import taxonomy_payload
from scripts.classify_report_catalog import latest_complete_catalog

def output_path(value):
    path=Path(value).resolve()
    if not path.is_relative_to(ROOT):raise ValueError('Output must remain on project NVMe')
    for protected in [ROOT/'data/report_categories',ROOT/'商品期货研报',ROOT/'postgresql']:
        if path.is_relative_to(protected):raise ValueError('No writes to published taxonomy, reports or database directories')
    return path

def prepare(selection,output,limit=12,iteration_note=None):
    if not 1<=limit<=12:raise ValueError('Pilot limit must be between 1 and 12')
    output=output_path(output)
    if output.exists() and any(output.iterdir()):raise ValueError('Use a new empty task directory; existing pilot artifacts are immutable')
    chosen=json.loads(Path(selection).read_text());entries=chosen if isinstance(chosen,list) else chosen.get('entries',[])
    ids=[r['public_id'] for r in entries][:limit]
    if not ids or len(ids)!=len(set(ids)):raise ValueError('Unique explicit public ids required')
    catalog_path=latest_complete_catalog();raw=catalog_path.read_bytes();catalog=json.loads(raw)['knowledge_list'];source_sha=hashlib.sha256(raw).hexdigest()
    by_id={sha('report-category:'+row['media_id'])[:32]:row for row in catalog if row.get('media_type')==1}
    user_path=ROOT/'data/report_categories/user_taxonomy.current.json';overrides=json.loads(user_path.read_text())['entries'] if user_path.exists() else []
    overrides={r['public_id']:r for r in overrides};tasks=[]
    for public_id in ids:
        row=by_id[public_id];override=overrides.get(public_id)
        if override and override['title_sha256']!=sha(row['title']):override=None
        task=make_task(public_id,row['title'],row.get('introduction',''),user_override=override,source_catalog_sha256=source_sha)
        # Validate input and prompt without importing audit expectations or old classifications.
        build_prompt(task);tasks.append(task)
    output.mkdir(parents=True,exist_ok=True);(output/'tasks').mkdir();(output/'results').mkdir()
    (output/'rules.md').write_bytes(RULES_PATH.read_bytes());(output/'result.schema.json').write_text(json.dumps(result_schema(),ensure_ascii=False,indent=2)+'\n');(output/'taxonomy.json').write_text(json.dumps(taxonomy_payload(),ensure_ascii=False,indent=2)+'\n')
    files=[]
    for i,task in enumerate(tasks,1):
        p=output/'tasks'/f'{i:02d}-{task["public_id"]}.json';p.write_text(json.dumps(task,ensure_ascii=False,indent=2)+'\n');files.append({'public_id':task['public_id'],'task_file':str(p.relative_to(output)),'task_sha256':task['task_sha256'],'source_characters':sum(len(s['text']) for s in task['sources'])})
    manifest={'created_at':datetime.now(timezone.utc).isoformat(),'execution_mode':'agent_assisted','requested_model':'gpt-6-luna','returned_model':None,'rules_version':RULES_VERSION,'rules_sha256':sha(RULES_PATH.read_text()),'source_catalog_sha256':source_sha,'task_count':len(tasks),'source_characters':sum(f['source_characters'] for f in files),'shared_rules_characters':len(RULES_PATH.read_text()),'result_schema_characters':len(canonical(result_schema())),'taxonomy_characters':len(canonical(taxonomy_payload())),'tasks':files,'notice':'Offline preparation only; no model execution, batch API, downloads, database writes or catalog publication. audit_expected and old classifications excluded.'}
    if iteration_note:
        manifest['iteration_note']=iteration_note
        manifest['evaluation_design']='Repeated same samples after rules revision; not independent new-sample accuracy'
    (output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n');return manifest

def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('prepare');p.add_argument('--selection',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--limit',type=int,default=12);p.add_argument('--iteration-note')
    p=sub.add_parser('validate');p.add_argument('--task',type=Path,required=True);p.add_argument('--result',type=Path,required=True);p.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.command=='prepare':result=prepare(args.selection,args.output,args.limit,args.iteration_note)
    else:
        result=validate_result(json.loads(args.task.read_text()),json.loads(args.result.read_text()))
        if args.output:
            output=output_path(args.output);output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
