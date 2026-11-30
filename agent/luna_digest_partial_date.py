"""Preserve a literal month/day placed incorrectly in the ISO-only asof field."""
from copy import deepcopy
import calendar
import re

from .luna_digest_source_contract import literal_proof
from .storage import digest_file, project_path

VERSION='luna-digest-partial-date-v1'


def normalize(wire, document):
    path=project_path(document['pdf_path'])
    if digest_file(path)!=document['sha256']:raise ValueError('Source PDF changed')
    result=deepcopy(wire);changes=[];pending=[]
    evidence={e['key']:{**e,'id':e['key']} for e in wire['evidence']}
    for c in result['claims']:
        fields=c['fields'];names=[f['name'] for f in fields]
        if len(names)!=len(set(names)):continue
        row=next((f for f in fields if f['name']=='asof'),None)
        if not row or not isinstance(row['value'],str):continue
        raw=row['value']
        match=re.fullmatch(r'\s*(?P<month>0?[1-9]|1[0-2])\s*月\s*(?P<day>0?[1-9]|[12][0-9]|3[01])\s*日\s*',raw)
        if not match:continue
        try:
            # A leap-year envelope validates month/day without inventing a year.
            if int(match['day'])>calendar.monthrange(2000,int(match['month']))[1]:
                raise ValueError('Invalid month/day')
            if 'period_text' in names:raise ValueError('Existing period_text must not be replaced or merged')
            refs=row['evidence_ids']
            if not refs or not set(refs)<=set(c['evidence_ids']):raise ValueError('Partial date proof outside claim')
            if len({evidence[e]['page_number'] for e in refs})!=1:raise ValueError('Partial date must be on one physical page')
            proof=literal_proof(document,raw,[evidence[e] for e in refs])
            before=deepcopy(row);row['name']='period_text'
            changes.append({'claim_key':c['key'],'before':before,'after':deepcopy(row),
                'proof':proof,'year_inferred':False,'calendar_date_resolved':False,
                'reason':'Preserve the same literal month/day in the verbatim time field; asof remains unknown',
                'semantic_review_required':True})
        except (ValueError,KeyError) as exc:
            pending.append({'claim_key':c['key'],'reason':str(exc)})
    if digest_file(path)!=document['sha256']:raise ValueError('Source PDF changed during partial date normalization')
    return {'version':VERSION,'response':result,'changes':changes,'pending':pending,
        'model_calls':0,'database_writes':0,'admission_allowed':False}
