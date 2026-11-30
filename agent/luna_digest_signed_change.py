"""Copy an already selected, explicitly signed raw change into its scalar.

No direction-to-sign inference, magnitude correction, unit conversion or new
facts. Each proposal remains subject to semantic review.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import re

from .luna_digest_scalar_carrier import _point_proof, QUALIFIER
from .luna_digest_source_contract import NUMBER, literal_proof
from .storage import project_path, digest_file

VERSION = 'luna-digest-signed-change-v1'


def normalize(wire, document):
    path=project_path(document['pdf_path'])
    if digest_file(path)!=document['sha256']:raise ValueError('Source PDF changed')
    result=deepcopy(wire);changes=[];pending=[]
    evidence={e['key']:{**e,'id':e['key']} for e in wire['evidence']}
    for c in result['claims']:
        fields={f['name']:f for f in c['fields']}
        if len(fields)!=len(c['fields']):continue
        values={k:f['value'] for k,f in fields.items()}
        if values.get('measure_type') not in {'absolute_change','relative_change'}:continue
        raw=values.get('raw_value_text');unit=values.get('unit')
        if not isinstance(raw,str) or not isinstance(unit,str) or not unit:continue
        text=re.sub(r'\s+','',raw);unit_text=re.sub(r'\s+','',unit)
        m=re.fullmatch(f'(?P<number>{NUMBER}){re.escape(unit_text)}',text)
        if not m or m['number'][0] not in '+−-':continue
        try:
            explicit=Decimal(m['number'].replace(',','').replace('−','-'))
            old=Decimal(values.get('value') or '')
            if not old.is_finite() or not explicit.is_finite():raise ValueError('Nonfinite scalar')
            if old==explicit:continue
            if old.copy_abs()!=explicit.copy_abs() or not old or not explicit:
                raise ValueError('Magnitude differs; this is not signed-literal normalization')
            if c['kind']!='observed' or values.get('condition') or values.get('horizon') or QUALIFIER.search(c['statement']):
                raise ValueError('Non-observed/qualified change needs interpretation')
            expected='up' if explicit>0 else 'down'
            if values.get('direction')!=expected:
                raise ValueError('Selected direction does not agree with explicit raw sign')
            refs=fields['raw_value_text']['evidence_ids'];u_refs=fields['unit']['evidence_ids']
            v_refs=fields['value']['evidence_ids']
            if not refs or not u_refs or not set(refs+u_refs+v_refs)<=set(c['evidence_ids']):
                raise ValueError('Numeric/unit/value evidence escapes the claim')
            if len({evidence[e]['page_number'] for e in refs+u_refs+v_refs})!=1:
                raise ValueError('Signed carrier and unit must be on one physical page')
            raw_proof=_point_proof(document,raw,[evidence[e] for e in refs])
            unit_proof=literal_proof(document,unit,[evidence[e] for e in u_refs])
            before=deepcopy(fields['value'])
            fields['value'].update(value=str(explicit),evidence_ids=list(refs))
            changes.append({'claim_key':c['key'],'before':before,'after':deepcopy(fields['value']),
                'raw_proof':raw_proof,'unit_proof':unit_proof,'semantic_review_required':True,
                'sign_inferred_from_direction':False,'unit_conversion':False,'magnitude_changed':False})
        except (ValueError,KeyError,InvalidOperation) as exc:
            pending.append({'claim_key':c['key'],'reason':str(exc)})
    if digest_file(path)!=document['sha256']:raise ValueError('Source PDF changed during signed normalization')
    return {'version':VERSION,'response':result,'changes':changes,'pending':pending,
            'model_calls':0,'database_writes':0,'admission_allowed':False}
