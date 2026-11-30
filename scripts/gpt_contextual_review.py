"""Apply provisional GPT judgments with explicit target and other-report provenance."""
import hashlib
import json
from pathlib import Path

def sha(raw):return hashlib.sha256(raw).hexdigest()
def identifier(row):return sha(('report-category:'+row['media_id']).encode())[:32]

def apply_gpt_contextual_review(public, rows, root):
    root=Path(root);path=root/'data/report_categories/gpt_contextual.current.json'
    stats={'reviewed_refs':0,'provisional_classified_refs':0,'low_confidence_suggestions':0,'protected_classified_refs':0,'identity_mismatch_refs':0,'inactive_refs':0}
    if not path.is_file():return stats
    raw=path.read_bytes();entries=json.loads(raw)['entries'];stats['sidecar_sha256']=sha(raw)
    by_id={e['public_id']:e for e in entries}
    if len(by_id)!=len(entries):raise ValueError('Duplicate GPT contextual identity')
    current={identifier(r):r for r in rows if r.get('media_type')==1};sources={};stats['inactive_refs']=sum(k not in current for k in by_id)
    from agent.report_categories import CATEGORIES
    for item in public:
        entry=by_id.get(item['public_id'])
        if entry is None:continue
        if item['main_category']!='unclassified':stats['protected_classified_refs']+=1;continue
        row=current[item['public_id']]
        if sha(item['title'].encode())!=entry['title_sha256'] or sha(row.get('introduction','').encode())!=entry['introduction_sha256']:
            stats['identity_mismatch_refs']+=1;continue
        source=(root/entry['source_catalog_relative_path']).resolve();key=(str(source),entry['source_catalog_sha256'])
        if not source.is_relative_to(root.resolve()):raise ValueError('GPT provenance outside project')
        if key not in sources:
            source_raw=source.read_bytes()
            if sha(source_raw)!=entry['source_catalog_sha256']:raise ValueError('GPT catalog provenance mismatch')
            sources[key]={identifier(r):r for r in json.loads(source_raw)['knowledge_list'] if r.get('media_type')==1}
        frozen=sources[key];target=frozen.get(item['public_id'])
        if target is None or target['title']!=item['title'] or target.get('introduction','')!=row.get('introduction',''):raise ValueError('GPT target provenance mismatch')
        if entry.get('reviewed') is not True or entry.get('needs_review') is not True or entry.get('reviewer')!='Sol' or entry.get('confidence') not in {'medium','low'}:raise ValueError('Explicit GPT review status required')
        if entry.get('provisional_main_category') not in CATEGORIES or entry['provisional_main_category']=='unclassified' or not entry.get('reason') or not entry.get('gap'):raise ValueError('Explicit provisional judgment and limits required')
        quote=entry.get('target_quote')
        if not quote or quote not in row.get('introduction',''):raise ValueError('GPT target quote absent')
        public_samples=[]
        for sample in entry.get('context_sources',[]):
            other=frozen.get(sample['public_id'])
            if not other or other['title']!=sample['title'] or sha(other['title'].encode())!=sample['title_sha256'] or sha(other.get('introduction','').encode())!=sample['introduction_sha256'] or sample.get('source_catalog_sha256')!=entry['source_catalog_sha256']:raise ValueError('Other-report GPT source identity mismatch')
            if sample['public_id']==item['public_id'] or not sample.get('quote') or sample['quote'] not in other.get('introduction',''):raise ValueError('Other-report GPT quote mismatch')
            public_samples.append({k:sample[k] for k in ['title','quote','title_sha256','introduction_sha256','source_catalog_sha256']})
        if entry['confidence']=='medium' and not public_samples:raise ValueError('Supported GPT judgment requires contextual source')
        evidence={'target_quote':quote,'reason':entry['reason'],'gap':entry['gap'],'confidence':entry['confidence'],'reviewed':True,'reviewer':'Sol','inference_kind':'contextual_inference','context_sources':public_samples,'source_notice':'上下文样本是其他报告，不能视为本篇原文证据','source_catalog_sha256':entry['source_catalog_sha256'],'introduction_sha256':entry['introduction_sha256']}
        item['prior_catalog_intro_classification']={k:item[k] for k in ['main_category','basis','confidence','rule_ids','review_reasons','catalog_intro_evidence'] if k in item}
        item['gpt_contextual_evidence']=evidence;item['classification_status']='provisional';item['needs_review']=True
        if entry['confidence']=='medium':
            item.update(main_category=entry['provisional_main_category'],basis='gpt_contextual_inference',confidence='medium',rule_ids=['GPT_CONTEXTUAL_INFERENCE_V1'],review_reasons=[entry['reason'],entry['gap'],'GPT依据其他报告上下文暂归，未读取本篇PDF原文'])
            stats['provisional_classified_refs']+=1
        else:
            item['gpt_suggested_category']=entry['provisional_main_category'];item['gpt_suggestion_confidence']='low';item['gpt_alternative_categories']=entry.get('alternatives',[])
            stats['low_confidence_suggestions']+=1
        stats['reviewed_refs']+=1
    return stats
