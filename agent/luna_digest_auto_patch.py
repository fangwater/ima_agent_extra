"""Repair redundant patch controls and exact already-selected literal bindings.

No fields, facts, roles or semantic reference selections are invented.
"""
from copy import deepcopy
from .paths import ROOT,local_path,read_json,sha256
from .luna_digest_initial import _hash

VERSION='luna-digest-auto-patch-bindings-v1.2'


def normalize(patch,wire):
    result=deepcopy(patch);changes=[]
    evidence={e['key']:e for e in wire['evidence']+result['evidence']}
    claims={c['key']:c for c in wire['claims']}
    # Some returned field-only responses carry replace+self as if it were a
    # split, and give exact new literals but omit redundant reference rows.
    # Recover only a unique SAME-FIELD original-proof mapping. Ambiguous or
    # unsupported additions stay invalid; no numeric/role choice is invented.
    existing={p['claim_key'] for p in result['patches']}
    roles={'metric':'metric_mention_ids','subject':'subject_mention_ids','attributed_author':'attribution_mention_ids'}
    assignments={}
    replace={d['claim_key'] for d in result.get('decisions',[]) if d['action']=='replace'}
    for mention in result['mentions']:
        field=roles.get(mention.get('role'));matches=[]
        if not field:continue
        for key in replace-existing:
            claim=claims.get(key)
            if claim is None:continue
            proof=next((p['evidence_ids'] for p in claim['field_proofs'] if p['name']==field),[])
            refs=set(proof)&set(claim['evidence_ids'])&set(mention['evidence_ids'])
            if refs and any(mention['literal'] in evidence[e]['quote'] for e in refs if e in evidence):matches.append((key,field,mention['key'],sorted(refs)))
        if len(matches)==1:
            key,field,mid,refs=matches[0];assignments.setdefault(key,[]).append((field,mid,refs))
    for key,rows in assignments.items():
        if len({f for f,m,e in rows})!=len(rows):continue
        result['patches'].append({'claim_key':key,'kind':None,'statement':None,'scalars':[],
            'ref_updates':[{'name':f,'ids':[m]} for f,m,e in rows],
            'proof_updates':[{'name':f,'evidence_ids':e} for f,m,e in rows]})
        changes.append({'claim_key':key,'action':'materialize_unique_model_selected_literal_reference_proposal',
            'references':rows,'requires_independent_semantic_review':True})
    if not result.get('replacements'):
        for decision in result.get('decisions',[]):
            if decision['action']=='replace' and decision['successor_keys']==[decision['claim_key']]:
                decision['successor_keys']=[]
                changes.append({'claim_key':decision['claim_key'],'action':'remove_redundant_self_successor_from_explicit_non_split_replacement'})
    for row in result['patches']:
        empty={r['name'] for r in row['ref_updates'] if not r['ids']}
        removed=[p for p in row['proof_updates'] if set(p)=={'name','evidence_ids'} and
                 p['name'] in empty & {'subject_mention_ids','metric_mention_ids','attribution_mention_ids'} and
                 isinstance(p['evidence_ids'],list) and all(isinstance(e,str) and e for e in p['evidence_ids'])]
        row['proof_updates']=[p for p in row['proof_updates'] if p not in removed]
        for proof in removed:changes.append({'claim_key':row['claim_key'],'field':proof['name'],'action':'remove_redundant_empty_proof_after_explicit_empty_reference'})
    for mention in result['mentions']:
        literal=mention['literal']
        if any(literal in evidence[e]['quote'] for e in mention['evidence_ids'] if e in evidence):continue
        supplied=set();owners=[]
        for row in result['patches']:
            claim=claims[row['claim_key']]
            fields={r['name'] for r in row['ref_updates'] if mention['key'] in r['ids'] and r['name']!='evidence_ids'}
            scoped=set(claim['evidence_ids'])|{e for r in row['ref_updates'] if r['name']=='evidence_ids' for e in r['ids']}
            for field in fields:
                proof=next((p for p in row['proof_updates'] if p['name']==field),None)
                original=next((p for p in claim['field_proofs'] if p['name']==field),{'evidence_ids':[]})
                selected=set(original['evidence_ids'])|set(proof['evidence_ids'] if proof else [])
                matches={e for e in selected if e in scoped and e in evidence and literal in evidence[e]['quote']}
                supplied.update(matches);owners.append((row['claim_key'],field,proof,matches))
        # Repeated occurrences/alternative quotes are not an unambiguous bind.
        identities={(evidence[e]['page_number'],evidence[e]['quote']) for e in supplied}
        if len(identities)==1:
            before=mention['evidence_ids'];mention['evidence_ids']=sorted(supplied)
            changes.append({'mention_key':mention['key'],'literal':literal,'before':before,
                'after':mention['evidence_ids'],'action':'bind_exact_literal_in_the_explicitly_selected_reference_field_proof'})
            for claim_key,field,proof,matches in owners:
                if proof and matches-set(proof['evidence_ids']):
                    previous=list(proof['evidence_ids']);proof['evidence_ids']=sorted(set(previous)|matches)
                    changes.append({'claim_key':claim_key,'field':field,'before':previous,'after':proof['evidence_ids'],
                        'action':'retain_original_same_field_literal_proof_for_the_model_selected_reference','requires_semantic_review':True})
    return {'version':VERSION,'response':result,'changes':changes,'model_calls':0}


def returned_stage(stage):
    """Verify an already-returned request; never retry a transport failure."""
    stage=local_path(stage,must_exist=False);result=read_json(stage/'result.json')
    if (stage/'result.sha256').read_text().strip()!=sha256(stage/'result.json') or result['status']!='returned':
        raise ValueError('Patch recovery requires an immutable returned model response')
    artifacts={str(p.relative_to(stage)):sha256(p) for p in stage.rglob('*') if p.is_file() and p.name not in {'result.json','result.sha256','.stage.lock'}}
    if artifacts!=result['artifacts']:raise ValueError('Returned patch stage artifacts changed')
    request=read_json(stage/'request.json')
    for rel,h in request['inputs'].items():
        if sha256(local_path(rel))!=h:raise ValueError('Returned patch original input changed')
    raw=read_json(stage/'response.json')
    if raw['response']!=result['response'] or _hash(raw['response'])!=raw['response_sha256']:raise ValueError('Returned patch raw response changed')
    if not request['simulation']:
        from .luna_digest_initial_recover import _audit
        _audit(result['meta'])
    return result,request
