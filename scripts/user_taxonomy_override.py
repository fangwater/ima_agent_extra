"""Persistent explicit user classification takes precedence over automatic decisions."""
import copy
import hashlib
import json
from pathlib import Path

def sha(value):return hashlib.sha256(value).hexdigest()

def apply_user_taxonomy_overrides(public, root):
    path=Path(root)/'data/report_categories/user_taxonomy.current.json'
    stats={'applied_refs':0,'inactive_refs':0,'title_sha_mismatch_refs':0}
    if not path.is_file():return stats
    raw=path.read_bytes();entries=json.loads(raw)['entries'];stats['sidecar_sha256']=sha(raw);by_id={e['public_id']:e for e in entries}
    if len(by_id)!=len(entries):raise ValueError('Duplicate user taxonomy identity')
    from agent.report_categories import CATEGORIES
    present={x['public_id'] for x in public};stats['inactive_refs']=sum(k not in present for k in by_id)
    for item in public:
        entry=by_id.get(item['public_id'])
        if entry is None:continue
        if sha(item['title'].encode())!=entry.get('title_sha256'):stats['title_sha_mismatch_refs']+=1;continue
        if entry.get('main_category') not in CATEGORIES or entry.get('basis')!='user_taxonomy_override':raise ValueError('Explicit user taxonomy required')
        if not entry.get('reason') or not entry.get('source_text') or not entry.get('decided_at'):raise ValueError('User instruction provenance required')
        topics=entry.get('topics',[])
        if not isinstance(topics,list) or any(not isinstance(t,str) or not t for t in topics):raise ValueError('Explicit title topic tags required')
        if item.get('user_taxonomy_evidence',{}).get('override_id')==entry['override_id']:stats['applied_refs']+=1;continue
        keys=['main_category','secondary_categories','basis','confidence','rule_ids','review_reasons','classification_status','needs_review','title_semantic_evidence','catalog_intro_evidence','gpt_contextual_evidence','gpt_suggested_category','gpt_suggestion_confidence','gpt_alternative_categories']
        item['prior_user_taxonomy_classification']={k:copy.deepcopy(item[k]) for k in keys if k in item}
        item.update(main_category=entry['main_category'],basis='user_taxonomy_override',confidence='user_specified',classification_status='user_classified',needs_review=False,rule_ids=['USER_TAXONOMY_OVERRIDE_V1'],review_reasons=[entry['reason'],'分类依据用户明确口径；未据此声称读取原PDF'])
        item['user_taxonomy_evidence']={k:entry[k] for k in ['override_id','reason','source_text','decided_at']}
        item.setdefault('tags',{})['topics']=sorted(set(item.get('tags',{}).get('topics',[]))|set(topics))
        stats['applied_refs']+=1
    return stats
