"""Optional original relation structure; no inferred direction or factor score.

Literal and reference checks bind the declared relation to one original page.
They do not establish causation, relation classification, or semantic coverage.
"""
from copy import deepcopy
import re

VERSION = 'report-digest-relation-v1'
RELATION_FIELDS = {'relation'}
RELATION_TYPES = {'contribution', 'support', 'pressure', 'constraint', 'causal', 'background', 'unknown'}
MODALITIES = {'asserted', 'possible', 'conditional', 'unknown'}
PROOF_FIELDS = {'actor_mention_ids', 'target_mention_ids', 'predicate_text', 'relation_type', 'modality', 'modality_text', 'qualifier_text'}

RELATION_PROMPT = '''原文关系合同：贡献/支撑/压制/制约/因果/背景关系可用可选relation对象保存actor_mention_ids→predicate_text→target_mention_ids，不能仅塞statement、condition或raw_value_text。actor是作用/贡献来源，target是受影响对象，不按句子词序机械分配；例如“回升主要来自A”的actor是A，target是回升对应指标，predicate_text仍保留原词“来自”，独立复核须核对实际作用方向。relation_type限contribution/support/pressure/constraint/causal/background/unknown；这是作者关系分类，不推出价格涨跌或因子分数。predicate_text保留原文谓词；modality=asserted/possible/conditional/unknown，可能/有望/预计/仍/一定程度等原修饰词用modality_text或qualifier_text保留，非无条件已发生。possible/conditional须有modality_text原词。relation.field_evidence分别绑定actor_mention_ids、target_mention_ids、predicate_text、relation_type、modality、modality_text、qualifier_text；claim.field_evidence.relation涵盖内部全部proof。actor/target须引用本candidate真实mention，其自身证据也在本claim evidence_ids范围；全部关系字段证明与两端mention证明在同一物理页，原谓词与修饰词必须逐字可证。未知关系用null，不为过关猜对象或新增无用mention。关系分类和完整语义仍须独立原页复核，字段存在不等于covered或accept。'''


def relation_semantics():
    return {'version': VERSION, 'relation_types': sorted(RELATION_TYPES), 'modalities': sorted(MODALITIES),
            'notice': '作者原文关系；结构校验不证明因果、价格方向、事件发生、覆盖完整性或可比性。'}


def extend_extraction_schema(schema):
    result = deepcopy(schema)
    claim = result['properties']['claims']['items']
    refs = {'type': 'array', 'items': {'type': 'string'}}
    props = {'actor_mention_ids': {**refs, 'minItems': 1}, 'target_mention_ids': {**refs, 'minItems': 1},
             'predicate_text': {'type': 'string', 'minLength': 1, 'maxLength': 80},
             'relation_type': {'enum': sorted(RELATION_TYPES)}, 'modality': {'enum': sorted(MODALITIES)},
             'modality_text': {'type': ['string', 'null']}, 'qualifier_text': {'type': ['string', 'null']},
             'field_evidence': {'type': 'object', 'additionalProperties': False,
                                'properties': {key: deepcopy(refs) for key in sorted(PROOF_FIELDS)}, 'required': sorted(PROOF_FIELDS)}}
    claim['properties']['relation'] = {'anyOf': [{'type': 'null'}, {'type': 'object', 'additionalProperties': False,
                                        'properties': props, 'required': sorted(props)}], 'description': RELATION_PROMPT}
    claim['properties']['field_evidence']['properties']['relation'] = deepcopy(refs)
    # Optional for historical payloads. The provider's strict adapter may require null.
    return result


def validate_relation(claim, evidence, mentions, *, pdf_path=None):
    if 'relation' not in claim:
        return {'status': 'legacy_unchanged', 'annotated': False, 'comparability_granted': False}
    relation = claim['relation']
    if relation is None:
        return {'status': 'unknown', 'annotated': True, 'comparability_granted': False}
    def require(ok, message):
        if not ok: raise ValueError('Relation ' + message)
    require(isinstance(relation, dict) and set(relation) == PROOF_FIELDS | {'field_evidence'}, 'fields do not match the contract')
    if isinstance(evidence, list): evidence = {item['id']: item for item in evidence}
    if isinstance(mentions, list): mentions = {item['id']: item for item in mentions}
    require(isinstance(evidence, dict) and isinstance(mentions, dict), 'needs same-document evidence and mentions')
    scope = claim.get('evidence_ids', [])
    def refs(ids, collection, label, nonempty=True):
        require(isinstance(ids, list) and (bool(ids) or not nonempty) and all(isinstance(i, str) and i in collection for i in ids) and len(ids) == len(set(ids)), 'invalid ' + label + ' references')
    outer = claim.get('field_evidence', {}).get('relation', [])
    refs(outer, evidence, 'claim field evidence')
    require(set(outer) <= set(scope), 'field evidence must be in same-claim scope')
    proof = relation['field_evidence']
    require(isinstance(proof, dict) and set(proof) == PROOF_FIELDS, 'needs explicit per-field evidence')
    require(isinstance(relation['relation_type'], str) and relation['relation_type'] in RELATION_TYPES, 'unknown relation_type')
    require(isinstance(relation['modality'], str) and relation['modality'] in MODALITIES, 'unknown modality')
    for field in ['predicate_text', 'modality_text', 'qualifier_text']:
        value = relation[field]
        require(value is None and field != 'predicate_text' or isinstance(value, str) and bool(value.strip()) and len(value) <= (80 if field == 'predicate_text' else 160), 'requires short original ' + field)
    require(not re.search(r'[，,。；;!?！？：:]', relation['predicate_text']), 'predicate must be an original short phrase, not a whole sentence')
    require(relation['modality'] not in {'possible', 'conditional'} or relation['modality_text'] is not None, 'possible/conditional modality needs original modifier text')
    all_ids = set(outer)
    for field in sorted(PROOF_FIELDS):
        ids = proof[field]; value = relation[field]
        refs(ids, evidence, field + ' field evidence', value not in (None, 'unknown'))
        require(set(ids) <= set(outer), 'inner field proof must be covered by claim.field_evidence.relation')
        all_ids.update(ids)
    for field in ['actor_mention_ids', 'target_mention_ids']:
        refs(relation[field], mentions, field)
        for ident in relation[field]:
            ids = mentions[ident].get('evidence_ids', [])
            refs(ids, evidence, field + ' mention evidence')
            require(set(ids) <= set(scope) and set(ids) <= set(proof[field]), 'actor/target mention evidence must belong to its same-claim endpoint field proof')
            literal = mentions[ident].get('literal')
            require(isinstance(literal, str) and bool(literal.strip()), 'endpoint needs original mention literal')
            if not any(re.sub(r'\s+', '', literal) in re.sub(r'\s+', '', evidence[i].get('quote', '')) for i in ids):
                require(pdf_path is not None, 'endpoint literal absent from its bound original evidence')
                from .report_digest import _native_mention_proof
                _native_mention_proof(pdf_path, literal, [evidence[i] for i in ids])
            all_ids.update(ids)
    pages = set()
    for ident in all_ids:
        item = evidence[ident]; page = item.get('page_number'); quote = item.get('quote')
        require(isinstance(page, int) and not isinstance(page, bool) and page > 0 and isinstance(quote, str) and bool(quote.strip()), 'proof needs original physical-page text')
        pages.add(page)
    require(len(pages) == 1, 'all endpoints and fields must bind the same physical page')
    compact = lambda value: re.sub(r'\s+', '', value)
    native = {}
    for field in ['predicate_text', 'modality_text', 'qualifier_text']:
        value = relation[field]
        if value is None: continue
        if any(compact(value) in compact(evidence[i]['quote']) for i in proof[field]): continue
        require(pdf_path is not None, 'original ' + field + ' is absent from bound field evidence')
        from .report_digest import _native_mention_proof
        native[field] = _native_mention_proof(pdf_path, value, [evidence[i] for i in proof[field]])
    result = {'version': VERSION, 'status': 'source_structure_checked', 'annotated': True,
              'page_number': next(iter(pages)), 'relation_type': relation['relation_type'], 'modality': relation['modality'],
              'independent_semantic_review_required': True, 'direction_inferred': False, 'comparability_granted': False,
              'notice': 'Original relation structure only; reviewer must verify endpoint meaning, predicate, classification and modifiers on the full source page.'}
    if native: result['native_field_proofs'] = native
    return result


def validate_payload_relations(payload, *, pdf_path=None):
    return [validate_relation(claim, payload.get('evidence', []), payload.get('mentions', []), pdf_path=pdf_path) for claim in payload.get('claims', [])]


def relation_projection(claim):
    """Presence-sensitive original payload projection, including original proof IDs."""
    return {'relation': deepcopy(claim['relation'])} if 'relation' in claim else {}


def relation_identity(claim, normalized, *, unresolved_scope):
    """Use entity identities for grouping, never report-local mention/proof IDs."""
    if 'relation' not in claim: return {}
    relation = claim['relation']
    if relation is None: return {'relation': None}
    identity = {key: relation[key] for key in ['relation_type', 'predicate_text', 'modality', 'modality_text', 'qualifier_text']}
    unresolved = False
    for field, target in [('actor_mention_ids', 'actor_entities'), ('target_mention_ids', 'target_entities')]:
        ids = relation[field]
        identity[target] = normalized(ids)
        unresolved |= not ids or any(not normalized([ident]) for ident in ids)
    if unresolved: identity['unresolved_scope'] = deepcopy(unresolved_scope)
    return {'relation': identity}
