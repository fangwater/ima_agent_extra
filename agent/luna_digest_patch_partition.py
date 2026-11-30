"""Isolate invalid selected field proposals without inventing replacement facts."""
from copy import deepcopy

from .luna_digest_wire_patch import make_scope, apply_wire_patch

VERSION='luna-digest-field-patch-partition-v1'


def partition(wire, document, task, scope, patch):
    """Retain valid replacement proposals; reject bad ones as host pending.

    Original responses stay untouched. This supports field edits only, never
    splits, and keeps global shape/duplicate/unused-definition errors fatal.
    The final combined patch still passes the original complete apply gate.
    """
    selected=scope['selected_claim_keys']
    if patch.get('replacements'):raise ValueError('Partition route forbids splits')
    decisions={d['claim_key']:d for d in patch['decisions']}
    rows={p['claim_key']:p for p in patch['patches']}
    if (len(decisions)!=len(patch['decisions']) or set(decisions)!=set(selected)
            or len(rows)!=len(patch['patches'])
            or set(rows)!={k for k,d in decisions.items() if d['action']=='replace'}
            or any(d['action'] not in {'replace','preserve','pending'} or d['successor_keys'] for d in decisions.values())):
        raise ValueError('Invalid global patch controls')
    mentions={m['key']:m for m in patch['mentions']};evidence={e['key']:e for e in patch['evidence']}
    if len(mentions)!=len(patch['mentions']) or len(evidence)!=len(patch['evidence']):
        raise ValueError('Duplicate new patch definition')

    def closure(row):
        mids={i for f in row['ref_updates'] if f['name']!='evidence_ids' for i in f['ids']} & mentions.keys()
        eids={i for f in row['ref_updates'] if f['name']=='evidence_ids' for i in f['ids']}
        eids.update(i for f in row['scalars']+row['proof_updates'] for i in f['evidence_ids'])
        eids.update(i for m in mids for i in mentions[m]['evidence_ids'])
        return mids,eids & evidence.keys()

    all_m=set();all_e=set()
    for row in rows.values():
        mids,eids=closure(row);all_m.update(mids);all_e.update(eids)
    if all_m!=set(mentions) or all_e!=set(evidence):raise ValueError('Unused global patch definitions')
    result=deepcopy(patch);result['patches']=[];rejected=[];keep_m=set();keep_e=set()
    for key in selected:
        if key not in rows:continue
        row=rows[key];mids,eids=closure(row)
        local={'decisions':[deepcopy(decisions[key])],'patches':[deepcopy(row)],
            'mentions':[deepcopy(m) for m in patch['mentions'] if m['key'] in mids],
            'evidence':[deepcopy(e) for e in patch['evidence'] if e['key'] in eids],'replacements':[]}
        try:
            single_scope=make_scope(wire,document,task,[key],atomicity_claim_keys=[])
            apply_wire_patch(wire,document,task,[key],single_scope,local)
        except (ValueError,KeyError,TypeError) as exc:
            rejected.append({'claim_key':key,'original_decision':deepcopy(decisions[key]),
                'original_patch':deepcopy(row),'error_type':type(exc).__name__,'reason':str(exc)})
            decision=next(d for d in result['decisions'] if d['claim_key']==key)
            decision.update(action='pending',reason='Host contract rejection; original proposal retained: '+str(exc),successor_keys=[])
        else:
            result['patches'].append(deepcopy(row));keep_m.update(mids);keep_e.update(eids)
    result['mentions']=[m for m in result['mentions'] if m['key'] in keep_m]
    result['evidence']=[e for e in result['evidence'] if e['key'] in keep_e]
    applied=apply_wire_patch(wire,document,task,selected,scope,result)
    return {'version':VERSION,'response':result,'applied':applied,'rejected':rejected,
        'model_calls':0,'database_writes':0,'admission_allowed':False}
