"""Apply explicit cached-introduction decisions to exact unresolved catalog identities."""
import hashlib
import json
from pathlib import Path


def sha(raw):return hashlib.sha256(raw).hexdigest()

def public_id(row):return sha(('report-category:'+row['media_id']).encode())[:32]


def apply_catalog_intro_review(public, catalog_rows, root):
    root=Path(root);path=root/'data/report_categories/catalog_intro.current.json'
    stats={'reviewed_refs':0,'resolved_refs':0,'reviewed_unresolved_refs':0,'inactive_refs':0,
           'already_classified_refs':0,'title_sha_mismatch_refs':0,'introduction_sha_mismatch_refs':0}
    if not path.is_file():return stats
    from agent.report_categories import CATEGORIES
    raw=path.read_bytes();entries=json.loads(raw)['entries'];stats['sidecar_sha256']=sha(raw)
    by_id={entry['public_id']:entry for entry in entries}
    if len(by_id)!=len(entries):raise ValueError('Duplicate cached introduction identity')
    current={public_id(row):row for row in catalog_rows if row.get('media_type')==1};sources={}
    stats['inactive_refs']=sum(identifier not in current for identifier in by_id)
    for item in public:
        entry=by_id.get(item['public_id'])
        if entry is None:continue
        if item['main_category']!='unclassified':stats['already_classified_refs']+=1;continue
        if sha(item['title'].encode())!=entry['title_sha256']:stats['title_sha_mismatch_refs']+=1;continue
        row=current[item['public_id']];intro=row.get('introduction','')
        if sha(intro.encode())!=entry['introduction_sha256']:stats['introduction_sha_mismatch_refs']+=1;continue
        source_path=(root/entry['source_catalog_relative_path']).resolve()
        if not source_path.is_relative_to(root.resolve()):raise ValueError('Catalog source outside project')
        cache_key=(str(source_path),entry['source_catalog_sha256'])
        if cache_key not in sources:
            source_raw=source_path.read_bytes()
            if sha(source_raw)!=entry['source_catalog_sha256']:raise ValueError('Frozen catalog provenance SHA mismatch')
            sources[cache_key]={public_id(r):r for r in json.loads(source_raw)['knowledge_list'] if r.get('media_type')==1}
        original=sources[cache_key].get(item['public_id'])
        if not original or original['title']!=item['title'] or original.get('introduction','')!=intro:raise ValueError('Frozen catalog evidence identity mismatch')
        quote=entry.get('quote');reason=entry.get('reason')
        if not isinstance(quote,str) or not quote or quote not in intro or not isinstance(reason,str) or len(reason.strip())<4:raise ValueError('Actual cached introduction quote and reason required')
        if entry.get('reviewed') is not True or entry.get('reviewer') not in {'Sol','Terra'} or entry.get('needs_review') is not True:raise ValueError('Actual introduction review status required')
        if entry.get('main_category') not in CATEGORIES or entry.get('confidence') not in {'high','medium','low'}:raise ValueError('Explicit introduction judgment required')
        item['prior_title_semantic_classification']={key:item[key] for key in ('main_category','basis','confidence','rule_ids','review_reasons','title_semantic_evidence') if key in item}
        item.update(main_category=entry['main_category'],basis='catalog_cached_introduction_evidence',confidence=entry['confidence'],
                    needs_review=True,rule_ids=['CATALOG_CACHED_INTRODUCTION_V1'],
                    secondary_categories=sorted({c for c in entry.get('secondary_categories',[]) if c in CATEGORIES and c not in {'unclassified',entry['main_category']}}),
                    review_reasons=[reason,'仅核对已缓存目录摘要，未读取原PDF'],
                    catalog_intro_evidence={'quote':quote,'reason':reason,'reviewed':True,'reviewer':entry['reviewer'],
                                            'source_catalog_sha256':entry['source_catalog_sha256'],'introduction_sha256':entry['introduction_sha256']})
        stats['reviewed_refs']+=1
        if item['main_category']=='unclassified':stats['reviewed_unresolved_refs']+=1
        else:stats['resolved_refs']+=1
    return stats
