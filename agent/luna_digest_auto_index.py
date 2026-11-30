"""Non-destructive entity/source/fact identities and bounded semantic questions.

Research IDs and reviews are immutable. This index groups references, never
changes a source role or grants series comparability from a shared entity.
"""
from collections import defaultdict
from copy import deepcopy
import re

from .luna_digest_initial import _hash
from .report_digest import normalize_entity, SOURCE_ROLES

VERSION = 'luna-digest-reference-index-v1'


def compact_text(value):
    return re.sub(r'\s+', '', value)


def mention_identity(mention):
    normal = normalize_entity(mention['literal'], mention['entity_kind'])
    return {'kind': mention['entity_kind'], 'role': mention['role'],
            'entity': normal['entity_id'] or {'exact_literal': mention['literal']},
            'normalization_status': normal['status']}


def build(candidates, *, pending_sources=()):
    entities = {}; sources = {}; facts = {}; potential = defaultdict(list)
    questions = []; raw_mentions = {}
    for candidate in candidates:
        pdf = candidate['pdf_sha256']
        evidence = {e['id']: e for e in candidate['evidence']}
        mentions = {m['id']: m for m in candidate['mentions']}
        source_ids = {}
        for mention in mentions.values():
            identity = mention_identity(mention); key = 'entity-' + _hash(identity)
            group = entities.setdefault(key, {'id': key, 'identity': identity, 'references': []})
            reference = {'pdf_sha256': pdf, 'mention_id': mention['id'], 'literal': mention['literal']}
            if reference not in group['references']: group['references'].append(reference)
        for source in candidate['sources']:
            identity = {'roles': {role: sorted((_hash(mention_identity(mentions[m])) for m in source[role]))
                                  for role in SOURCE_ROLES}, 'dataset_label': source.get('dataset_label')}
            if not identity['dataset_label'] and not any(identity['roles'].values()):
                identity['unresolved_original_binding']={'pdf':pdf,'evidence':sorted(_hash(evidence[e]) for e in source['evidence_ids'])}
            key = 'source-' + _hash(identity); source_ids[source['id']] = key
            group = sources.setdefault(key, {'id': key, 'identity': identity, 'references': [],
                'comparable': False, 'independent_original_source_count': None,
                'notice': 'Shared citation/role profile; not proof of a common original dataset or independence'})
            ref = {'pdf_sha256': pdf, 'source_id': source['id'],
                   'evidence': [deepcopy(evidence[e]) for e in source['evidence_ids']]}
            if ref not in group['references']: group['references'].append(ref)
        for claim in candidate['claims']:
            # Keep statement, scope, attribution and every scalar in identity.
            # Only exact native evidence and reviewed aliases permit zero-call
            # grouping; different periods/signs/conditions stay distinct.
            identity = {k: deepcopy(v) for k, v in claim.items()
                        if k not in {'id', 'field_evidence', 'evidence_ids', 'subject_mention_ids',
                                     'metric_mention_ids', 'attribution_mention_ids', 'source_ids'}}
            identity.update(pdf_sha256=pdf,
                mentions={f: [mention_identity(mentions[m]) for m in claim[f]]
                          for f in ['subject_mention_ids', 'metric_mention_ids', 'attribution_mention_ids']},
                sources=sorted(source_ids[s] for s in claim['source_ids']),
                native_proofs=sorted(_hash({'page': evidence[e]['page_number'], 'quote': evidence[e]['quote']})
                                     for e in claim['evidence_ids']))
            key = 'fact-' + _hash(identity)
            group = facts.setdefault(key, {'id': key, 'identity': identity, 'references': []})
            reference = {'pdf_sha256': pdf, 'claim_id': claim['id']}
            if reference not in group['references']: group['references'].append(reference)
            semantic = {k: v for k, v in identity.items() if k not in {'statement', 'native_proofs'}}
            potential[_hash(semantic)].append({'fact_id': key, 'claim_id': claim['id'],
                'statement': claim['statement'], 'evidence': [deepcopy(evidence[e]) for e in claim['evidence_ids']]})
    for rows in potential.values():
        unique = {r['fact_id']: r for r in rows}
        if len(unique) > 1:
            rows = sorted(unique.values(), key=lambda r: r['fact_id'])
            # A star uses bounded pairs and avoids quadratic pair explosion.
            for other in rows[1:]:
                q = {'kind': 'fact_equivalence', 'left': rows[0], 'right': other}
                q['id'] = 'question-' + _hash(q); questions.append(q)
    for item in pending_sources:
        if 'raw_mention' not in item: continue
        mention = item['raw_mention']; key = 'raw-role-' + _hash(item)
        raw_mentions[key] = deepcopy(item)
        q = {'kind': 'unlinked_source_role', 'raw_role_id': key, 'proposal': deepcopy(item)}
        q['id'] = 'question-' + _hash(q); questions.append(q)
    for collection in (entities, sources, facts):
        for group in collection.values():
            group['ref_count'] = len(group['references'])
            group['document_ref_count'] = len({r['pdf_sha256'] for r in group['references']})
    return {'version': VERSION, 'entities': list(entities.values()), 'sources': list(sources.values()),
            'facts': list(facts.values()), 'semantic_questions': questions, 'raw_source_roles': raw_mentions,
            'claims_count': sum(g['ref_count'] for g in facts.values()),
            'exact_fact_groups': len(facts), 'source_profiles': len(sources),
            'independent_original_source_count': None, 'model_calls': 0}


def resolution_schema(questions):
    from .luna_digest_auto_contract import obj
    ids = [q['id'] for q in questions]
    return obj({'decisions': {'type': 'array', 'minItems': len(ids), 'maxItems': len(ids),
        'items': obj({'question_id': {'type': 'string', **({'enum': ids} if ids else {})},
            'decision': {'enum': ['equivalent', 'distinct', 'reject_role_assignment', 'unresolved']},
            'reason': {'type': 'string', 'minLength': 1}})}})


def apply_resolutions(index, response, *, execution_identity):
    result = deepcopy(index); known = {q['id']: q for q in index['semantic_questions']}
    seen = set(); decisions = []; equivalent = []; dismissed = []
    for row in response['decisions']:
        key = row['question_id']
        if key not in known or key in seen: raise ValueError('Unknown/duplicate semantic index question')
        seen.add(key); q = known[key]; decision = row['decision']
        allowed = {'equivalent', 'distinct', 'unresolved'} if q['kind'] == 'fact_equivalence' else {'reject_role_assignment', 'unresolved'}
        if decision not in allowed or not row['reason'].strip(): raise ValueError('Invalid index semantic decision')
        if decision == 'equivalent': equivalent.append([q['left']['fact_id'], q['right']['fact_id']])
        if decision == 'reject_role_assignment': dismissed.append(q['raw_role_id'])
        decisions.append({**row, 'execution_identity': execution_identity, 'question_sha256': _hash(q)})
    result.update(semantic_decisions=decisions, semantic_equivalence_edges=equivalent,
        dismissed_raw_roles=dismissed,
        unresolved_questions=[q for q in index['semantic_questions'] if q['id'] not in seen or
                              next(r['decision'] for r in decisions if r['question_id'] == q['id']) == 'unresolved'])
    return result
