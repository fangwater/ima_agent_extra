"""Optional atomic measure semantics. No defaults or mutations for legacy payloads.

This validates declared structure and exact supporting text, not market truth,
semantic equivalence, original dataset identity or series comparability.
"""
from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal,InvalidOperation
import re

VERSION='report-digest-measure-v3'
PREVIOUS_VERSION='report-digest-measure-v2'
LEGACY_VERSION='report-digest-measure-v1'
MEASURE_TYPES={'level','absolute_change','relative_change','rate_change','range','qualitative_state','unknown'}
COMPARISON_KINDS={'yoy','mom','wow','dod','explicit_reference','unknown'}
MEASURE_FIELDS={'measure_type','comparison_kind','comparison_basis_text'}
MEASURE_LABELS={'level':'水平值','absolute_change':'绝对变化量','relative_change':'相对变化率','rate_change':'百分点 / 基点变化','range':'区间','qualitative_state':'定性状态','unknown':'量类型未明确'}
COMPARISON_LABELS={'yoy':'同比','mom':'月环比','wow':'周环比','dod':'日环比','explicit_reference':'明示参考基期','unknown':'比较基期未明确'}
_CHANGE_TYPES={'absolute_change','relative_change','rate_change'}
_PATTERNS_V1={'yoy':r'同比|较去年同期|year[ -]over[ -]year|\byoy\b','mom':r'月环比|月度环比|month[ -]over[ -]month|\bmom\b','wow':r'周环比|周度环比|week[ -]over[ -]week|\bwow\b','dod':r'日环比|日度环比|day[ -]over[ -]day|\bdod\b'}
_PATTERNS_V2={**_PATTERNS_V1,'wow':_PATTERNS_V1['wow']+r'|环比上周(?![一二三四五六日天])'}
_PATTERNS_V3=_PATTERNS_V2
# Keep the exported name as the current vocabulary while legacy replay selects
# its own table through measure_rules(). The target-bound wow check below never
# searches the whole evidence quote for the new phrase.
_PATTERNS=_PATTERNS_V3
_ACTIVE_RULES=ContextVar('report_digest_measure_rules',default=VERSION)
_WEEK_OVER_WEEK=r'环比上周(?![一二三四五六日天])'
_NUMBER=re.compile(r'(?<![A-Za-z0-9])[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?')

@contextmanager
def measure_rules(version):
    """Select a versioned validation rule set for deterministic replay."""
    if version not in (VERSION,PREVIOUS_VERSION,LEGACY_VERSION):
        raise ValueError('Unknown report digest measure rules version')
    token=_ACTIVE_RULES.set(version)
    try:yield version
    finally:_ACTIVE_RULES.reset(token)

def _patterns():
    version=_ACTIVE_RULES.get()
    if version==LEGACY_VERSION:return _PATTERNS_V1
    if version==PREVIOUS_VERSION:return _PATTERNS_V2
    return _PATTERNS_V3

def _require(ok,message):
    if not ok:raise ValueError(message)

def layout_text(value):
    if not isinstance(value,str):return ''
    value=re.sub(r'\s+',' ',value).strip()
    return re.sub(r'(?<=[\u4e00-\u9fff0-9])\s+(?=[\u4e00-\u9fff0-9])','',value)

def semantics_payload():
    return {'version':_ACTIVE_RULES.get(),'measure_types':[{'id':key,'label':MEASURE_LABELS[key]} for key in sorted(MEASURE_TYPES)],'comparison_kinds':[{'id':key,'label':COMPARISON_LABELS[key]} for key in sorted(COMPARISON_KINDS)],'notice':'原值、增减量、增速、百分点及区间分开；裸环比或频率不明时保持unknown。“环比上周”仅在同一claim的基期、statement和原页字段证据一致时识别为周比较；不推断上周具体日期。字段齐全不授予可比性或序列批准。'}

def extend_extraction_schema(schema):
    """Return a new extraction schema. Existing schema/payload is not changed."""
    result=deepcopy(schema)
    claim=result['properties']['claims']['items'];properties=claim['properties']
    if 'value' in properties:properties['value']={**properties['value'],'description':'A single decimal scalar string or null. Numeric intervals must use value=null, measure_type=range, value_relation=range and complete original raw_value_text with both bounds and field proof; never midpoint or one endpoint.'}
    if 'raw_value_text' in properties:properties['raw_value_text']={**properties['raw_value_text'],'description':'Original unstandardized value text. For a numeric range retain BOTH reported bound literals and range wording/units, with same-claim original field proof. This is the permitted interval carrier when value=null; it grants no comparability.'}
    properties.update(measure_type={'enum':sorted(MEASURE_TYPES)+[None],'description':'One atomic quantity/state only: level, absolute change, percent relative change, percentage/basis-point rate_change, numeric range, or qualitative state. Split different products/metrics, levels and changes, and distinct comparison bases. Unknown=null/unknown; never guess parenthesized increment unit/baseline.'},comparison_kind={'enum':sorted(COMPARISON_KINDS)+[None],'description':'yoy=explicit year-over-year; mom=strict monthly change; wow=weekly, including original phrase 环比上周 only when it belongs to this claim statement and same-claim source evidence; dod=daily. Bare 环比, 较上周四 and 环比上周四 are not wow. Comparison cause/condition is not the target period.'},comparison_basis_text={'type':['string','null'],'description':'Exact original comparison phrase, e.g. 同比/环比/环比上周/较上周四. Keep one basis; unknown=null. “环比上周” is a weekly basis only when it belongs to this claim statement and its original field evidence. It does not resolve missing calendar dates.'})
    claim['required']=list(dict.fromkeys(claim.get('required',[])+sorted(MEASURE_FIELDS)))
    proof=properties['field_evidence']['properties']
    for field in MEASURE_FIELDS:proof[field]={'type':'array','items':{'type':'string'}}
    return result

def _proof(claim,evidence,field):
    ids=claim.get('field_evidence',{}).get(field,[])
    _require(isinstance(ids,list) and bool(ids) and all(isinstance(i,str) and i in evidence and i in claim.get('evidence_ids',[]) for i in ids) and len(ids)==len(set(ids)),'Measure field requires same-claim original page evidence: '+field)
    quotes=[]
    for ident in ids:
        item=evidence[ident];quote=item.get('quote');page=item.get('page_number')
        _require(isinstance(quote,str) and bool(quote.strip()) and isinstance(page,int) and not isinstance(page,bool) and page>0,'Measure proof must identify an original physical page quote')
        quotes.append(quote)
    return layout_text('\n'.join(quotes))

def _distinct_confirmed(ids,mentions):
    if not mentions:return set()
    identities=set()
    for ident in ids:
        mention=mentions.get(ident,{})
        norm=mention.get('normalization') or {}
        if norm.get('status')=='confirmed' and norm.get('entity_id'):identities.add(norm['entity_id'])
    return identities

def _parallel_subjects(ids,mentions):
    # Region/company/commodity combinations can qualify one target. Only two
    # confirmed targets of the same explicit product/company kind are a clear
    # structural conflict; unresolved identities remain an independent-review gap.
    groups={}
    for ident in ids:
        mention=(mentions or {}).get(ident,{})
        kind=mention.get('entity_kind');norm=mention.get('normalization') or {}
        if kind in {'commodity','company'} and norm.get('status')=='confirmed' and norm.get('entity_id'):
            groups.setdefault(kind,set()).add(norm['entity_id'])
    return any(len(values)>1 for values in groups.values())

def _raw_numbers(text):
    # Calendar components and contract codes are not numeric measures. No date
    # is resolved or written; this only avoids treating e.g. 11月2日 as a value.
    text=re.sub(r'\d{4}-\d{2}-\d{2}|\d{4}年|\d{1,2}月|\d{1,2}日',' ',text or '')
    return _NUMBER.findall(text)

def _basis_groups(text):
    found={key for key,pattern in _patterns().items() if re.search(pattern,text,re.I)}
    if _ACTIVE_RULES.get()==VERSION:
        if re.search(r'日变化',text):found.add('dod')
        if re.search(r'周变化',text):found.add('wow')
    # Bare 环比 is frequency-unknown, not an implicit month-over-month label.
    if '环比' in text and not found&{'mom','wow','dod'}:found.add('unspecified_sequential')
    weekdays=set(re.findall(r'(?:上周|本周|前周)[一二三四五六日天]',text))
    if len(weekdays)>1:found.update('reference:'+v for v in weekdays)
    return found

def _weekly_phrase_is_bound_to_claim(claim,evidence,basis,comparison_proof):
    """Recognize 环比上周 only when basis and claim's own source statement agree."""
    if not re.search(_WEEK_OVER_WEEK,layout_text(basis),re.I):return False
    statement=claim.get('statement')
    if not isinstance(statement,str) or not re.search(_WEEK_OVER_WEEK,layout_text(statement),re.I):return False
    if not re.search(_WEEK_OVER_WEEK,comparison_proof,re.I):return False
    try:statement_proof=_proof(claim,evidence,'statement')
    except ValueError:return False
    return bool(re.search(_WEEK_OVER_WEEK,statement_proof,re.I))

def _table_basis_phrase_is_bound_to_claim(claim,evidence,basis,comparison_proof,phrase):
    """Accept only an explicit table frequency label repeated across this claim's fields."""
    normalized_basis=layout_text(basis)
    if normalized_basis not in {'日变化','周变化'} or normalized_basis!=phrase:return False
    statement=claim.get('statement')
    if not isinstance(statement,str):return False
    normalized_statement=layout_text(statement)
    labels={label for label in ('日变化','周变化') if label in normalized_statement}
    if labels!={phrase} or not re.search(phrase,normalized_statement):return False
    if not re.search(phrase,comparison_proof):return False
    try:statement_proof=_proof(claim,evidence,'statement')
    except ValueError:return False
    return bool(re.search(phrase,statement_proof))

def measure_gaps(claim,mentions=None):
    gaps=[]
    if not any(field in claim for field in MEASURE_FIELDS):return ['measure_semantics_not_annotated']
    measure=claim.get('measure_type');comparison=claim.get('comparison_kind')
    if measure in (None,'unknown'):gaps.append('measure_type_unknown')
    if measure in _CHANGE_TYPES:
        if comparison in (None,'unknown'):gaps.append('comparison_kind_unknown')
        if not claim.get('comparison_basis_text'):gaps.append('comparison_basis_text_missing')
    if (measure not in (None,'unknown','qualitative_state') or claim.get('value') is not None) and not claim.get('unit'):gaps.append('measure_unit_unknown')
    for key in ('subject_mention_ids','metric_mention_ids'):
        ids=claim.get(key,[])
        if not ids:gaps.append(key.replace('_mention_ids','')+'_identity_missing')
        elif mentions and any((mentions.get(i,{}).get('normalization') or {}).get('status')!='confirmed' for i in ids):gaps.append(key.replace('_mention_ids','')+'_identity_unresolved')
    return gaps

def validate_claim_measure(claim,evidence,mentions=None):
    """Validate only present optional fields; never add, rewrite or infer values."""
    if not any(field in claim for field in MEASURE_FIELDS):return {'status':'legacy_unchanged','annotated':False,'gaps':measure_gaps(claim),'comparability_granted':False}
    if isinstance(evidence,list):evidence={e['id']:e for e in evidence}
    if isinstance(mentions,list):mentions={m['id']:m for m in mentions}
    measure=claim.get('measure_type');comparison=claim.get('comparison_kind');basis=claim.get('comparison_basis_text')
    _require(measure is None or isinstance(measure,str) and measure in MEASURE_TYPES,'Unknown measure_type')
    _require(comparison is None or isinstance(comparison,str) and comparison in COMPARISON_KINDS,'Unknown comparison_kind')
    _require(basis is None or isinstance(basis,str) and bool(basis.strip()) and len(basis)<=2000,'comparison_basis_text must be original text or null')
    proof={field:_proof(claim,evidence,field) for field in MEASURE_FIELDS if claim.get(field) not in (None,'unknown')}
    if basis:_require(layout_text(basis) in proof['comparison_basis_text'],'Comparison basis text is not in its bound original quote')
    _require(not _parallel_subjects(claim.get('subject_mention_ids',[]),mentions),'Atomic measure cannot mix confirmed subjects/products')
    _require(len(_distinct_confirmed(claim.get('metric_mention_ids',[]),mentions))<=1,'Atomic measure cannot mix confirmed metrics')
    horizon=claim.get('horizon') or ''
    targets=set(re.findall(r'短期|中期|长期',horizon))
    _require(not (len(targets)>1 and re.search(r'[，,、/；;]|和|及|与',horizon)),'Atomic measure horizon explicitly contains multiple target periods')
    if basis:_require(len(_basis_groups(layout_text(basis)))<=1,'Atomic comparison basis mixes distinct references; split the claim')
    unit=(claim.get('unit') or '').replace('％','%').replace(' ','')
    if measure=='rate_change' and unit:_require(unit in {'个百分点','百分点','基点','bp','bps','percentagepoint','percentagepoints','basispoint','basispoints'},'rate_change uses explicit percentage/basis points, not percent')
    if measure=='relative_change' and unit:_require(unit in {'%','percent','percentage'},'relative_change uses percent, not level units or percentage points')
    if measure=='absolute_change' and unit:_require(unit not in {'%','percent','percentage','个百分点','百分点','基点','bp','bps'},'Absolute change cannot masquerade as a percent or rate-point change')
    if measure=='qualitative_state':_require(claim.get('value') is None,'Qualitative state cannot carry a numeric scalar value')
    if measure=='range':_require(claim.get('value_relation')=='range','Range measure requires an explicit range relation')
    elif measure is not None:
        raw=claim.get('raw_value_text') or ''
        _require(len(_raw_numbers(raw))<=1,'Atomic raw_value_text contains multiple numeric measures; split levels/changes or use an explicit range')
    if measure=='level':_require(comparison in (None,'unknown'),'Level value must not be labeled as a comparison change')
    if comparison not in (None,'unknown'):
        _require(bool(basis),'Explicit comparison kind requires original comparison_basis_text')
        patterns=_patterns()
        if comparison in patterns:
            # Preserve all prior explicit frequency markers. The new sequential
            # phrase is intentionally evaluated against the target claim's
            # exact basis and statement, not any unrelated weekly phrase in a
            # multi-metric evidence quote.
            direct=bool(re.search(_PATTERNS_V1[comparison],proof['comparison_kind'],re.I))
            if comparison=='wow' and not direct and _ACTIVE_RULES.get() in (VERSION,PREVIOUS_VERSION):
                direct=_weekly_phrase_is_bound_to_claim(claim,evidence,basis,proof['comparison_kind'])
            if not direct and _ACTIVE_RULES.get()==VERSION:
                phrase={'dod':r'日变化','wow':r'周变化'}.get(comparison)
                if phrase:direct=_table_basis_phrase_is_bound_to_claim(claim,evidence,basis,proof['comparison_kind'],phrase)
            monthly= comparison=='mom' and '环比' in proof['comparison_kind'] and bool(re.search(r'月度|\d{1,2}月|monthly',proof['comparison_kind']+' '+(claim.get('period_text') or ''),re.I))
            _require(direct or monthly,'Comparison frequency is not explicit in bound evidence; retain unknown instead of guessing '+comparison)
    # Check only a declared change's own structured direction/value. No natural
    # language inference, price-direction propagation, or legacy annotation.
    if measure in _CHANGE_TYPES and claim.get('value') is not None:
        try:signed=Decimal(claim['value'])
        except (InvalidOperation,TypeError,ValueError):raise ValueError('Signed change value must be a finite numeric scalar') from None
        _require(signed.is_finite(),'Signed change value must be a finite numeric scalar')
        direction=claim.get('direction')
        _require(not (direction=='down' and signed>0 or direction=='up' and signed<0),'Signed change value contradicts its explicit direction')
    # Naked parenthetical deltas do not inherit the unit of the preceding level.
    if measure in _CHANGE_TYPES and claim.get('value') is not None:
        bound=claim.get('field_evidence',{})
        ids=list(dict.fromkeys(bound.get('measure_type',[])+bound.get('value',[])+bound.get('unit',[])))
        text=' '.join(evidence[i]['quote'] for i in ids if i in evidence)
        try:target=abs(Decimal(claim['value']))
        except (InvalidOperation,TypeError):target=None
        for match in re.finditer(r'[（(]\s*([+−-]\s*\d+(?:\.\d+)?)\s*[）)]',text):
            if target is not None and abs(Decimal(match.group(1).replace(' ','').replace('−','-')))==target:
                _require(False,'Parenthesized increment has no explicit measure/unit; retain unknown annotations, do not inherit the level unit')
    return {'status':'structure_checked','annotated':True,'gaps':measure_gaps(claim,mentions),'comparability_granted':False,'notice':'Mechanical structure/evidence checks only; semantic review and comparability approval remain separate.'}

def validate_payload_measure(payload):
    evidence={e['id']:e for e in payload.get('evidence',[])};mentions={m['id']:m for m in payload.get('mentions',[])}
    return {'version':_ACTIVE_RULES.get(),'claims':{c['id']:validate_claim_measure(c,evidence,mentions) for c in payload.get('claims',[])},'comparability_granted':False}

def measure_identity(claim):
    """Add only existing fields to a later grouping identity, never legacy defaults."""
    return {key:claim[key] for key in sorted(MEASURE_FIELDS) if key in claim}
