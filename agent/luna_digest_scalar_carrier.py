"""Archive a model-selected point literal as Decimal text, without inference."""
from copy import deepcopy
from decimal import Decimal
import re

from .luna_digest_source_contract import NUMBER, _native_proof, literal_proof
from .storage import project_path, digest_file

VERSION = "luna-digest-scalar-carrier-v1"
QUALIFIER = re.compile(r"突破|超过|高于|低于|大于|小于|以上|以下|至少|至多|不低于|不高于|上限|下限|最低|最高|不超过|约|左右|附近|接近|不足|逾|余|more than|less than|at least|about|approximately", re.I)


def _point_proof(document, raw, bound):
    proof=literal_proof(document,raw,bound)
    if proof['kind']!='verbatim_in_bound_quote':
        return proof
    # Sorted native lines can include a bullet held in another physical span.
    # For a literal already verbatim inside that original line, prove the full
    # numeric boundary there; don't require reconstructing the entire layout.
    import pymupdf
    compact=lambda s:re.sub(r'\s+','',s)
    target=compact(raw);matches={}
    with pymupdf.open(project_path(document['pdf_path'])) as pdf:
        for e in bound:
            if raw not in e['quote']:continue
            if pdf[e['page_number']-1].get_text('text',sort=True).count(e['quote'])!=1:
                raise ValueError('Point quote location is ambiguous')
            source=compact(e['quote']);start=0
            while (at:=source.find(target,start))>=0:
                left=source[at-1] if at else ''
                end=at+len(target);right=source[end] if end<len(source) else ''
                continuation=set('0123456789.,，．+−-')
                if left in continuation or (target[-1].isdigit() and right in continuation):
                    raise ValueError('Point carrier truncates a number or its sign')
                matches[(e['page_number'],e['quote'],at,end)]={'evidence_id':e['id'],
                    'original_quote':e['quote'],'compact_quote_span':[at,end],
                    'coordinate_system':'whitespace-removed original quote offsets; not image pixels'}
                start=at+1
    if len(matches)!=1:raise ValueError('Point carrier location is absent or ambiguous')
    return {**proof,'numeric_boundary_proof':next(iter(matches.values())),'unique':True}


def numeric_coverage(wire):
    """Missing structured scalars are coverage gaps, not false-source verdicts."""
    gaps = []
    for c in wire['claims']:
        values = {f['name']:f['value'] for f in c['fields']}
        raw = values.get('raw_value_text')
        if (values.get('measure_type') in {'level','absolute_change','relative_change','rate_change'}
                and values.get('value') is None and isinstance(raw,str) and re.search(r'\d',raw)):
            gaps.append({'claim_key':c['key'], 'code':'numeric_carrier_without_structured_scalar',
                'raw_value_text':raw, 'measure_type':values['measure_type'],
                'reason':'Source support does not resolve missing structured quantity; distinguish point, bound, estimate and multiple measures before filling.',
                'factual_verdict':'not_assessed'})
    return {'version':VERSION, 'gaps':gaps, 'pending_claim_keys':[x['claim_key'] for x in gaps],
            'full_document_coverage':False, 'admission_allowed':False}


def materialize_point_scalars(wire, document):
    result=deepcopy(wire);changes=[];pending=[]
    path=project_path(document['pdf_path'])
    if digest_file(path)!=document['sha256']:
        raise ValueError('Source PDF changed')
    evidence={e['key']:{**e,'id':e['key']} for e in wire['evidence']}
    for c in result['claims']:
        names=[f['name'] for f in c['fields']]
        if len(names)!=len(set(names)):
            continue
        fields={f['name']:f for f in c['fields']};values={k:f['value'] for k,f in fields.items()}
        if values.get('measure_type')!='level' or values.get('value') is not None:
            continue
        raw=values.get('raw_value_text')
        if not isinstance(raw,str) or not re.search(r'\d',raw):continue
        try:
            if 'value' in fields:
                raise ValueError('Explicit null scalar is a model decision; do not replace it mechanically')
            if values.get('value_relation') not in (None,'unknown','exact'):
                raise ValueError('Point parsing cannot replace a non-point relation')
            context=' '.join([c['statement'],raw]+[values.get(k) or '' for k in ('condition','grade_text','scope_text','method_text')])
            if QUALIFIER.search(context):
                raise ValueError('Qualifier/bound language needs a semantic quantity decision')
            unit=values.get('unit')
            if not isinstance(unit,str) or not unit.strip():
                raise ValueError('A model-selected unit is required; no unit inheritance')
            # Either one bare number or that number plus exactly the already
            # selected unit. No rounding, scaling, midpoint or sign changes.
            compact=lambda s:re.sub(r'\s+','',s)
            text=compact(raw);unit_text=compact(unit)
            match=re.fullmatch(f'(?P<number>{NUMBER})(?:{re.escape(unit_text)})?',text)
            if not match:raise ValueError('Raw carrier is not one point with its declared unit')
            literal=match.group('number');value=str(Decimal(literal.replace(',','').replace('−','-')))
            if not Decimal(value).is_finite():raise ValueError('Nonfinite scalar')
            refs=fields['raw_value_text']['evidence_ids'];unit_refs=fields['unit']['evidence_ids']
            if not refs or not unit_refs or not set(refs+unit_refs)<=set(c['evidence_ids']):
                raise ValueError('Point and unit need same-claim evidence')
            if len({evidence[e]['page_number'] for e in refs+unit_refs})!=1:
                raise ValueError('Point and unit must belong to the same page')
            proof=_point_proof(document,raw,[evidence[e] for e in refs])
            unit_proof=literal_proof(document,unit,[evidence[e] for e in unit_refs])
            added={'name':'value','value':value,'evidence_ids':list(refs)}
            c['fields'].append(added)
            changes.append({'claim_key':c['key'],'added_field':added,'original_number_literal':literal,
                'raw_proof':proof,'unit_proof':unit_proof,'unit_conversion':False,'rounding':False,
                'semantic_review_required':True})
        except (ValueError,KeyError) as exc:
            pending.append({'claim_key':c['key'],'reason':str(exc)})
    if digest_file(path)!=document['sha256']:raise ValueError('Source PDF changed while parsing point scalars')
    return {'version':VERSION,'response':result,'changes':changes,'pending':pending,'model_calls':0,'admission_allowed':False}
