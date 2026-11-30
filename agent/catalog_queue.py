"""Lazy catalog enqueue: SHA/path only, no PDF parsing or model invocation."""
import argparse
import json
import re
from .paths import ROOT,local_path,relative,read_json,sha256
from .queue import JobQueue,config_hash


def lazy_identity(digest):
    return {'sha256':digest,'pages':[],'parse_key':'lazy-source-v1'}

class CatalogQueue(JobQueue):
    def enqueue_pdf(self,pdf_path,expected_sha256=None,*,dry_run=False):
        path=local_path(pdf_path)
        digest=expected_sha256 or sha256(path)
        if not re.fullmatch('[0-9a-f]{64}',digest):raise ValueError('Invalid source SHA')
        cfg=config_hash(lazy_identity(digest))
        values={'sha256':digest,'config_hash':cfg,'prepared_path':relative(path),'output_path':f'data/agent/jobs/{digest}/lazy-{cfg}/analysis.json'}
        if dry_run:return {**values,'stage':'pdf_document','dry_run':True,'model_calls':0,'parse_calls':0}
        with self.store.session() as c:
            row=c.execute("""INSERT INTO ima_reports.analysis_jobs(sha256,config_hash,stage,prepared_path,output_path)
                VALUES(%(sha256)s,%(config_hash)s,'pdf_document',%(prepared_path)s,%(output_path)s)
                ON CONFLICT(sha256,config_hash,stage) DO UPDATE SET prepared_path=EXCLUDED.prepared_path
                RETURNING id,status,attempts""",values).fetchone()
        return {**values,**row,'stage':'pdf_document','model_calls':0,'parse_calls':0}
    def enqueue_catalog(self,catalog='商品期货研报/manifest.json',*,dry_run=False,limit=None):
        manifest=read_json(local_path(catalog));seen=set();results=[];missing=[];duplicates=0
        for report in manifest['reports']:
            digest=report.get('sha256')
            if not digest:missing.append({'title':report.get('title'),'reason':'Source SHA unavailable; existing catalog record preserved'});continue
            if digest in seen:duplicates+=1;continue
            seen.add(digest)
            value=report.get('local_path') or str(local_path(catalog).parent/report['relative_path'])
            try:path=local_path(value)
            except ValueError:missing.append({'sha256':digest,'reason':'Local source unavailable; existing catalog record preserved'});continue
            if limit is not None and len(results)>=limit:continue
            results.append(self.enqueue_pdf(path,digest,dry_run=dry_run))
        return {'dry_run':dry_run,'queued_or_selected':len(results),'duplicate_sources_skipped':duplicates,'missing_sources':missing,'model_calls':0,'parse_calls':0,'jobs':results}

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--catalog',default='商品期货研报/manifest.json');parser.add_argument('--dry-run',action='store_true');parser.add_argument('--limit',type=int);parser.add_argument('--output')
    args=parser.parse_args();q=CatalogQueue();q.migrate();result=q.enqueue_catalog(args.catalog,dry_run=args.dry_run,limit=args.limit)
    if args.output:
        from .paths import write_json
        write_json(local_path(args.output,must_exist=False),result)
    print(json.dumps({**{k:v for k,v in result.items() if k not in ('jobs','missing_sources')},'missing_source_count':len(result['missing_sources'])},ensure_ascii=False,indent=2))
if __name__=='__main__':main()
