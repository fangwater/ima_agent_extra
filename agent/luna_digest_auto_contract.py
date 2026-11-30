"""Window extraction, exact source projection and auditable coverage contracts.

New explicit route; historical wire/review contracts are not rewritten.
"""
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timezone
import uuid
import re
import json
from decimal import Decimal

from .luna_digest_initial import _candidate, _hash
from .luna_digest_omission_delta import schema as wire_schema, NATIVE_VERSION
from .luna_digest_wire_repair import repair
from .luna_digest_empty_proofs import normalize as empty_proofs
from .luna_digest_partial_date import normalize as partial_dates
from .luna_digest_signed_change import normalize as signed_changes
from .luna_digest_source_contract import bind_existing_proofs, materialize_declared_ranges, literal_proof
from .luna_digest_scalar_carrier import materialize_point_scalars, numeric_coverage
from .luna_digest_scalar_carrier import _point_proof, QUALIFIER
from .luna_digest_source_contract import NUMBER, range_proof
from .report_digest import validate_digest, MENTION_ROLES, SOURCE_ROLES
from .report_digest_review import (review_template, validate_semantic_review, candidate_hash,
    CHECK_FIELDS, claim_hash, source_hash)
from .report_digest_coverage import coverage_schema, source_units, quote_locations

VERSION='luna-digest-auto-contract-v1.9'
CHINESE_CALENDAR_DATE=re.compile(r'(?<![0-9])([0-9]{4})[ \t]*年[ \t]*([0-9]{1,2})[ \t]*[月⽉][ \t]*([0-9]{1,2})[ \t]*[日⽇]')


def obj(properties):
    return {'type':'object','additionalProperties':False,'required':list(properties),'properties':properties}


def extraction_schema(task):
    wire=wire_schema([task],contract_version=NATIVE_VERSION)
    wire['properties']['decisions'].update(minItems=0,maxItems=0)
    wire['properties']['claims']['maxItems']=16
    wire['properties']['mentions']['items']['properties']['role']['enum']=sorted(MENTION_ROLES)
    wire['properties']['evidence']['items']['properties']['quote']['enum']=task['quotes']
    wire['properties']['evidence']['items']['properties']['page_number']['enum']=[task['page_number']]
    refs={'type':'array','items':{'type':'string'}}
    wire['properties']['sources']={'type':'array','maxItems':16,'items':obj({
        'key':{'type':'string','minLength':1},'dataset_label':{'type':['string','null']},
        'evidence_ids':deepcopy(refs),**{k:deepcopy(refs) for k in SOURCE_ROLES}})}
    wire['required'].append('sources')
    wire['properties']['claims']['items']['properties']['source_ids']=deepcopy(refs)
    return obj({'reason':{'type':'string','minLength':1},'wire':wire})


def normalize(wire, document, task):
    steps=[]
    for name,fn in [('empty_proofs',lambda w:empty_proofs(w)),
                    ('mechanical',lambda w:repair(w,document,task)),
                    ('literal_bindings',lambda w:bind_existing_proofs(w,document,[c['key'] for c in w['claims']])),
                    ('partial_dates',lambda w:partial_dates(w,document)),
                    ('ranges',lambda w:materialize_declared_ranges(w,document)),
                    ('point_scalars',lambda w:materialize_point_scalars(w,document)),
                    ('signed_changes',lambda w:signed_changes(w,document))]:
        result=fn(wire);wire=result['response'];steps.append({'step':name,**result})
    return {'wire':wire,'steps':steps}


def field_literal_proof(document, field, value, evidence):
    """Allow an exact calendar representation using the field's original references."""
    try:
        return literal_proof(document,value,evidence)
    except ValueError:
        if field!='asof' or not re.fullmatch('[0-9]{4}-[0-9]{2}-[0-9]{2}',value):
            raise
        if len({row['page_number'] for row in evidence})!=1:
            raise
        matches=[]
        for row in evidence:
            for match in CHINESE_CALENDAR_DATE.finditer(row['quote']):
                try:
                    normalized=date(*(int(part) for part in match.groups())).isoformat()
                except ValueError:
                    continue
                if normalized==value:
                    matches.append((match.group(0),row['id']))
        if len(matches)!=1:
            raise
        raw,reference=matches[0]
        proof=literal_proof(document,raw,evidence)
        if proof['evidence_ids']!=[reference]:
            raise ValueError('Calendar normalization has ambiguous source references')
        return {'kind':'bound_full_calendar_date','raw_date':raw,'asof':value,
                'evidence_ids':[reference],'original_proof':proof}


def diagnose_claim(claim,wire,document):
    """Collect independent literal/role/proof errors before a semantic patch."""
    from .report_digest import _native_mention_proof
    evidence={e['key']:{'id':e['key'],'page_number':e['page_number'],'quote':e['quote']} for e in wire['evidence']}
    mentions={m['key']:m for m in wire['mentions']};errors=[]
    for field in ['subject_mention_ids','metric_mention_ids','attribution_mention_ids']:
        for key in claim[field]:
            m=mentions.get(key)
            if m is None:
                errors.append({'field':field,'reference':key,'reason':'Undefined mention'});continue
            if field=='metric_mention_ids' and m['entity_kind']!='metric':
                errors.append({'field':field,'reference':key,'reason':'Metric reference does not identify a metric entity'})
            try:
                bound=[evidence[e] for e in m['evidence_ids']]
                if not any(m['literal'] in e['quote'] for e in bound):_native_mention_proof(document['pdf_path'],m['literal'],bound)
            except (ValueError,KeyError) as exc:
                errors.append({'field':field,'reference':key,'literal':m['literal'],'reason':str(exc)})
    for f in claim['fields']:
        if not set(f['evidence_ids'])<=set(claim['evidence_ids']):errors.append({'field':f['name'],'reason':'Field proof outside claim scope'})
    values={f['name']:f['value'] for f in claim['fields']}
    if values.get('price_direction') not in {None,'unknown'} and values.get('metric_category')!='price':
        errors.append({'field':'price_direction','reason':'A non-price metric cannot become a price signal'})
    return errors


def project(wire, document, task, run_id, namespace):
    """Per-claim original validation; role choices remain model proposals."""
    if set(wire)!={'claims','mentions','sources','evidence','decisions'}:raise ValueError('Unexpected auto wire shape')
    if wire['decisions']:raise ValueError('Host owns workflow controls')
    maps={};rows={}
    ns=uuid.uuid5(uuid.NAMESPACE_URL,namespace)
    for group in ['claims','mentions','sources','evidence']:
        if len({r['key'] for r in wire[group]})!=len(wire[group]):raise ValueError('Duplicate '+group+' keys')
        maps[group]={r['key']:str(uuid.uuid5(ns,group+':'+r['key'])) for r in wire[group]}
        rows[group]={r['key']:r for r in wire[group]}
    def refs(values,group):
        if len(values)!=len(set(values)):raise ValueError('Duplicate original references')
        return [maps[group][k] for k in values]
    def evidence(keys):return [{'id':maps['evidence'][k],**{f:rows['evidence'][k][f] for f in ['page_number','quote']}} for k in sorted(keys)]
    def mentions(keys):return [{'id':maps['mentions'][k],**{f:rows['mentions'][k][f] for f in ['literal','entity_kind','role']},
                                'evidence_ids':refs(rows['mentions'][k]['evidence_ids'],'evidence')} for k in sorted(keys)]
    def sources(keys):return [{'id':maps['sources'][k],'dataset_label':rows['sources'][k]['dataset_label'],
        'evidence_ids':refs(rows['sources'][k]['evidence_ids'],'evidence'),
        **{role:refs(rows['sources'][k][role],'mentions') for role in SOURCE_ROLES}} for k in sorted(keys)]
    merged=_candidate(document['sha256'],run_id);merged['provenance'].update(method=VERSION,scope='Bounded original physical-page window; pending coverage')
    pending=[];accepted=[];ids={};numeric_proofs=[];calendar_proofs=[]
    used_sources=set()
    for c in wire['claims']:
        try:
            names=[r['name'] for r in c['fields']]
            if len(names)!=len(set(names)):raise ValueError('Duplicate scalar field')
            proof_names=[r['name'] for r in c['field_proofs']]
            if len(proof_names)!=len(set(proof_names)):raise ValueError('Duplicate reference proof')
            mkeys={m for name in ['subject_mention_ids','metric_mention_ids','attribution_mention_ids'] for m in c[name]}
            skeys=set(c['source_ids']);ekeys=set(c['evidence_ids'])
            for s in skeys:
                ekeys.update(rows['sources'][s]['evidence_ids'])
                mkeys.update(m for role in SOURCE_ROLES for m in rows['sources'][s][role])
            for m in mkeys:ekeys.update(rows['mentions'][m]['evidence_ids'])
            claim={'id':maps['claims'][c['key']],'kind':c['kind'],'statement':c['statement'],
                'evidence_ids':refs(c['evidence_ids'],'evidence'),'source_ids':refs(c['source_ids'],'sources'),
                **{name:refs(c[name],'mentions') for name in ['subject_mention_ids','metric_mention_ids','attribution_mention_ids']},
                **{r['name']:r['value'] for r in c['fields']},
                'field_evidence':{r['name']:refs(r['evidence_ids'],'evidence') for r in c['field_proofs']+c['fields']}}
            # Literal fields need actual original carriers, not merely a valid ID.
            emap={e['key']:{**e,'id':e['key']} for e in wire['evidence']}
            for f in c['fields']:
                if not set(f['evidence_ids'])<=set(c['evidence_ids']):raise ValueError('Field evidence outside this claim')
                if f['value'] is not None and f['name'] in {'unit','raw_value_text','period_text','scope_text','grade_text','method_text','condition','comparison_basis_text',
                    'asof','statistical_period_start','statistical_period_end','horizon_start','horizon_end','horizon','valuation_benchmark'}:
                    proof=field_literal_proof(document,f['name'],f['value'],[emap[e] for e in f['evidence_ids']])
                    if proof['kind']=='bound_full_calendar_date':
                        calendar_proofs.append({'claim_key':c['key'],'proof':proof})
            for name,group in [('subject_mention_ids','mentions'),('metric_mention_ids','mentions'),('attribution_mention_ids','mentions'),('source_ids','sources')]:
                for key in c[name]:
                    if not set(claim['field_evidence'].get(name,[])) & set(refs(rows[group][key]['evidence_ids'],'evidence')):
                        raise ValueError('Reference proof does not overlap its original literal/source')
            fields={f['name']:f for f in c['fields']};values={k:f['value'] for k,f in fields.items()}
            if values.get('value') is not None:
                raw=values.get('raw_value_text')
                if not isinstance(raw,str):raise ValueError('Numeric scalar needs an original raw carrier')
                numbers=re.findall(NUMBER,raw)
                if len(numbers)!=1 or QUALIFIER.search(raw):raise ValueError('Ambiguous/bounded numeric carrier is not a point')
                number=Decimal(numbers[0].replace(',','').replace('−','-'));value=Decimal(values['value'])
                if number.copy_abs()!=value.copy_abs() or (numbers[0][0] in '+−-' and number!=value):
                    raise ValueError('Scalar differs from selected original carrier')
                numeric_proofs.append({'claim_key':c['key'],'proof':_point_proof(document,raw,[emap[e] for e in fields['raw_value_text']['evidence_ids']]),
                    'sign_interpretation_pending_review':not numbers[0].startswith(('+','-','−')) and value<0})
            if values.get('measure_type')=='range':
                numeric_proofs.append({'claim_key':c['key'],'proof':range_proof(document,
                    {**values,'evidence_ids':c['evidence_ids'],'field_evidence':{k:f['evidence_ids'] for k,f in fields.items()}},emap)})
            if not set(c['evidence_ids']) & {e['key'] for e in wire['evidence'] if e['quote'] in task['target_quotes']}:
                raise ValueError('Claim only cites context outside this target window')
            one={**deepcopy(merged),'evidence':evidence(ekeys),'mentions':mentions(mkeys),'sources':sources(skeys),'claims':[claim]}
            one=validate_digest(one,document)
            for group in ['evidence','mentions','sources','claims']:
                old={r['id']:r for r in merged[group]}
                for r in one[group]:
                    if r['id'] in old and old[r['id']]!=r:raise ValueError('Stable source ID collision')
                    if r['id'] not in old:merged[group].append(r);old[r['id']]=r
            accepted.append(c['key']);ids[c['key']]=claim['id'];used_sources.update(skeys)
        except (ValueError,KeyError,TypeError) as exc:
            pending.append({'claim_key':c['key'],'error_type':type(exc).__name__,'reason':str(exc),
                'diagnostics':diagnose_claim(c,wire,document),'raw_claim':deepcopy(c)})
    # Source declarations without claims are material too; never silently drop.
    detached=[]
    for s in wire['sources']:
        if s['key'] in used_sources:continue
        try:
            mkeys={m for role in SOURCE_ROLES for m in s[role]};ekeys=set(s['evidence_ids'])
            for m in mkeys:ekeys.update(rows['mentions'][m]['evidence_ids'])
            one={**deepcopy(merged),'evidence':evidence(ekeys),'mentions':mentions(mkeys),'sources':sources([s['key']]),'claims':[]}
            one=validate_digest(one,document)
            for group in ['evidence','mentions','sources']:
                existing={r['id']:r for r in merged[group]}
                for row in one[group]:
                    if row['id'] in existing and existing[row['id']]!=row:raise ValueError('Source ID conflict')
                    if row['id'] not in existing:merged[group].append(row)
        except (ValueError,KeyError,TypeError) as exc:detached.append({'raw_source':s,'reason':str(exc)})
    retained_mentions={m['id'] for m in merged['mentions']}
    for m in wire['mentions']:
        if m['role'] in set(SOURCE_ROLES.values())|{'attributed_author'} and maps['mentions'][m['key']] not in retained_mentions:
            detached.append({'raw_mention':deepcopy(m),
                'reason':'Source/attribution mention was not retained in a validated relationship; semantic review required'})
    coverage=numeric_coverage(wire)
    for c in wire['claims']:
        v={f['name']:f['value'] for f in c['fields']}
        if (isinstance(v.get('raw_value_text'),str) and re.search(r'\d',v['raw_value_text'])
                and v.get('value') is None and v.get('measure_type')!='range'
                and c['key'] not in coverage['pending_claim_keys']):
            coverage['pending_claim_keys'].append(c['key'])
            coverage['gaps'].append({'claim_key':c['key'],'code':'unstructured_numeric_carrier',
                'reason':'A selected numeric carrier is not structured; unknown/qualitative labels do not erase quantity coverage'})
    return {'candidate':merged,'accepted_claim_keys':accepted,'wire_claim_id_map':ids,
        'pending':pending,'unclaimed_sources':detached,'numeric_coverage':coverage,
        'numeric_proofs':numeric_proofs,'calendar_proofs':calendar_proofs}


def review_schema(candidate, units, prior_omissions=()):
    text={'type':'string','minLength':1};issue=obj({'field':text,'reason':text})
    def decisions(key,ids,checked=False):
        props={key:{'type':'string',**({'enum':ids} if ids else {})},'decision':{'enum':['accept','revise','reject','needs_evidence']},
            'issues':{'type':'array','items':issue},'reason':text}
        if checked:props['checked_fields']={'type':'array','minItems':len(CHECK_FIELDS),'maxItems':len(CHECK_FIELDS),'items':{'enum':list(CHECK_FIELDS)}}
        return {'type':'array','minItems':len(ids),'maxItems':len(ids),'items':obj(props)}
    # The legacy schema intentionally shares primitive dictionaries. Detach
    # EVERY occurrence before narrowing an ID; deepcopy preserves aliases and
    # would leak an enum into free-text reason/subject/metric/quote fields.
    cov=json.loads(json.dumps(coverage_schema(units,[],prior_omissions)))
    if units:
        cov['properties']['omissions']['items']['properties']['quotes']['items']['enum']=list(dict.fromkeys(
            [u['unit_id'] for u in units]+[u['quote'] for u in units]))
    cov['properties']['units']['minItems']=len(units);cov['properties']['units']['maxItems']=len(units)
    if units:cov['properties']['units']['items']['properties']['unit_id']['enum']=[u['unit_id'] for u in units]
    claim_ids=[c['id'] for c in candidate['claims']]
    for name in ['claim_ids']:
        ref=cov['properties']['units']['items']['properties'][name]
        if claim_ids:ref['items']['enum']=claim_ids
        else:ref['maxItems']=0
    field_refs=cov['properties']['units']['items']['properties']['structured_fields']
    if claim_ids:field_refs['items']['properties']['claim_id']['enum']=claim_ids
    else:field_refs['maxItems']=0
    return obj({'claims':decisions('claim_id',[c['id'] for c in candidate['claims']],True),
        'sources':decisions('source_id',[s['id'] for s in candidate['sources']]),
        'source_roles_checked':{'type':'boolean'},'units':cov['properties']['units'],
        'omissions':cov['properties']['omissions'],'omission_resolutions':cov['properties']['omission_resolutions'],
        'source_gaps':{'type':'array','items':text}})


def bind_review(response, candidate, units, native_pages, *, execution_identity, stamp=None, prior_omissions=()):
    """Bind host-owned hashes; validate semantic decisions and every source unit."""
    response=deepcopy(response);control_bindings=[];source_by_id={u['unit_id']:u for u in units}
    for omission in response['omissions']:
        for i,quote in enumerate(omission['quotes']):
            if quote in source_by_id:
                source=source_by_id[quote]
                if source['page_number']!=omission['page_number']:raise ValueError('Unit reference belongs to another physical page')
                omission['quotes'][i]=source['quote']
                control_bindings.append({'omission_id':omission['omission_id'],'unit_id':quote,
                    'page_number':source['page_number'],'original_quote':source['quote'],'quote_sha256':source['quote_sha256'],
                    'reason':'Resolve an explicitly selected host unit reference; no quote search or semantic rewrite'})
    record=review_template(candidate,identity=execution_identity,name='gpt-6-luna',method='configured_cli_pdf_review')
    record['reviewer'].update(independent=True,reviewed_at=stamp or datetime.now(timezone.utc).isoformat(),
        independence_note='Separate Luna review execution; same model, not an independent model or original data source')
    record['review_scope'].update(source_roles_checked=response['source_roles_checked'],all_claims_checked=True)
    blocking=[]
    for group,key,hashfn in [('claims','claim_id',claim_hash),('sources','source_id',source_hash)]:
        raw={r[key]:r for r in response[group]}
        if len(raw)!=len(response[group]) or set(raw)!={r['id'] for r in candidate[group]}:raise ValueError('Review identity coverage mismatch')
        for row in record[group]:
            decision=raw[row[key]];issues=[{'field':i['field'],'code':'semantic_issue','severity':'blocking','reason':i['reason']} for i in decision['issues']]
            if decision['decision']!='accept' and not issues:raise ValueError('Nonaccepted decision needs a concrete issue')
            if issues or decision['decision']!='accept':blocking.append(row[key])
            row.update(decision=decision['decision'],issues=issues)
            if group=='claims':
                if set(decision['checked_fields'])!=set(CHECK_FIELDS) or len(decision['checked_fields'])!=len(CHECK_FIELDS):raise ValueError('Incomplete semantic field review')
                row['checked_fields']=decision['checked_fields']
    if not response['source_roles_checked']:blocking.append('source_roles_not_checked')
    record['document_issues']=[]
    record['overall'].update(decision='changes_required' if blocking else 'pass',reason='Bounded source/claim review',
        limitations=['Separate context, same Luna model; no independent source or series-comparability claim'])
    if candidate['claims']:validate_semantic_review(candidate,record)
    wanted={u['unit_id']:u for u in units};seen=set();omissions={o['omission_id']:o for o in response['omissions']}
    if len(omissions)!=len(response['omissions']):raise ValueError('Duplicate omission ID')
    from .report_digest_review_repair import mapping_source_units
    allowed={u['unit_id']:{r['claim_id']:set(r['fields']) for r in u['allowed_claim_fields']} for u in mapping_source_units(candidate,native_pages)}
    page_text={p['page_number']:p['text'] for p in native_pages}
    diagnostics=[]; invalid_omissions=set()
    for key,o in omissions.items():
        if o['page_number'] not in page_text or not o['quotes'] or any(not quote_locations(page_text[o['page_number']],q) for q in o['quotes']):
            invalid_omissions.add(key)
    def check_unit(row):
        key=row['unit_id']
        tokens=set(wanted)|{c['id'] for c in candidate['claims']}|{s['id'] for s in candidate['sources']}
        if row['reason'] in tokens:raise ValueError('Substantive coverage rationale is a control ID')
        if set(row['omission_ids']) & invalid_omissions:raise ValueError('Omission does not identify original page text')
        if any(omissions[o].get(field) in tokens for o in row['omission_ids'] if o in omissions for field in ['subject','metric','issue']):
            raise ValueError('Omission semantic descriptor is a control ID')
        if len(row['claim_ids'])!=len(set(row['claim_ids'])) or len(row['omission_ids'])!=len(set(row['omission_ids'])):raise ValueError('Duplicate coverage reference')
        if not set(row['claim_ids'])<={c['id'] for c in candidate['claims']} or not set(row['omission_ids'])<=set(omissions):raise ValueError('Unknown coverage reference')
        if row['disposition']=='covered':
            mapped=set()
            for f in row['structured_fields']:
                if not f['fields'] or not set(f['fields'])<=allowed.get(key,{}).get(f['claim_id'],set()) or f['claim_id'] in mapped:
                    raise ValueError('Covered field has no overlapping original proof')
                mapped.add(f['claim_id'])
            if not mapped or mapped!=set(row['claim_ids']) or row['omission_ids']:raise ValueError('Covered unit is incomplete')
        elif row['disposition']=='nonmaterial':
            if row['claim_ids'] or row['omission_ids'] or row['structured_fields']:raise ValueError('Nonmaterial cannot conceal claims/omissions')
            accepted_ids={r['claim_id'] for r in record['claims'] if r['decision']=='accept' and not r['issues']}
            if any(cid in accepted_ids and fields & {'value','raw_value_text','direction','price_direction','relation'}
                   for cid,fields in allowed.get(key,{}).items()):
                raise ValueError('Nonmaterial contradicts accepted structured source evidence')
        elif row['disposition']=='omitted':
            if not row['omission_ids']:raise ValueError('Omitted unit needs concrete omission')
        elif row['disposition']!='unreadable':raise ValueError('Invalid coverage disposition')
    for index,row in enumerate(response['units']):
        key=row['unit_id']
        if key not in wanted or key in seen:raise ValueError('Unknown/duplicate coverage unit')
        seen.add(key)
        original=deepcopy(row);aliases={}
        for f in row['structured_fields']:
            if f['claim_id']==key and f['fields']:
                choices=[cid for cid,fields in allowed.get(key,{}).items() if set(f['fields'])<=fields]
                if len(choices)==1:aliases[key]=choices[0]
        if aliases:
            row['claim_ids']=[aliases.get(k,k) for k in row['claim_ids']]
            for f in row['structured_fields']:f['claim_id']=aliases.get(f['claim_id'],f['claim_id'])
            control_bindings.append({'unit_id':key,'claim_id_aliases':aliases,'reason':'Exact requested field set has one host-proof-qualified claim; no semantic choice'})
        try:check_unit(row)
        except ValueError as exc:
            diagnostics.append({'unit_id':key,'reason':str(exc),'original_row':original})
            response['units'][index]={'unit_id':key,'disposition':'unreadable','claim_ids':[],
                'structured_fields':[],'omission_ids':[o for o in row['omission_ids'] if o in omissions and o not in invalid_omissions],
                'reason':'Host could not bind coverage decision: '+str(exc)}
    if seen!=set(wanted):raise ValueError('Review misses original target units')
    response['omissions']=[o for o in response['omissions'] if o['omission_id'] not in invalid_omissions]
    omissions={o['omission_id']:o for o in response['omissions']}
    referred={k for r in response['units'] for k in r['omission_ids']}
    for key in set(omissions)-referred:
        omission=omissions[key]
        matches=[row for row in response['units'] if wanted[row['unit_id']]['page_number']==omission['page_number'] and
            any(re.sub(r'\s+','',quote)==re.sub(r'\s+','',wanted[row['unit_id']]['quote']) for quote in omission['quotes'])]
        if len(matches)!=1:raise ValueError('Unlinked omission has no unique exact original target unit')
        row=matches[0];row['omission_ids'].append(key);row['disposition']='omitted';row['structured_fields']=[]
        row['reason']='Original reviewer explicitly reported an omission on this exact source unit: '+omission['issue']
        control_bindings.append({'omission_id':key,'unit_id':row['unit_id'],
            'reason':'Bind an existing explicit omission to its unique exact original line; only strengthen coverage blocking'})
    prior={o['omission_id']:o for o in prior_omissions};seen_resolutions=set();resolution_diagnostics=[]
    for row in response['omission_resolutions']:
        key=row['omission_id']
        if key not in prior or key in seen_resolutions:raise ValueError('Unknown/duplicate prior omission resolution')
        seen_resolutions.add(key)
        if not row['claim_ids'] or not set(row['claim_ids'])<={c['id'] for c in candidate['claims']}:
            resolution_diagnostics.append({'omission_id':key,'reason':'Omission successor missing','original_row':deepcopy(row)})
            blocking.append('omission:'+key)
        if row['decision']!='accept':blocking.append('omission:'+key)
    if seen_resolutions!=set(prior):raise ValueError('Prior omission silently disappeared')
    if resolution_diagnostics:record['overall']['decision']='changes_required'
    # Model-local labels such as o1 recur in independent windows. The host
    # scopes current omissions to the actual review execution; prior omission
    # references are a separate namespace and must retain their parent IDs.
    omission_ids={key:'omission-'+_hash({'pdf':candidate['pdf_sha256'],
        'review_execution':execution_identity,'page':o['page_number'],'local_id':key})
        for key,o in omissions.items()}
    for o in response['omissions']:
        old=o['omission_id'];o['omission_id']=omission_ids[old]
        control_bindings.append({'local_omission_id':old,'omission_id':omission_ids[old],
            'reason':'Host-scoped identity; original semantic decision and raw response retained'})
    for row in response['units']:
        row['omission_ids']=[omission_ids[k] for k in row['omission_ids']]
    return {'record':record,'units':response['units'],'omissions':response['omissions'],
        'omission_resolutions':response['omission_resolutions'],'prior_omissions':list(prior_omissions),
        'source_gaps':response['source_gaps'],'blocking_claim_ids':blocking,'candidate_sha256':candidate_hash(candidate),
        'control_bindings':control_bindings,'coverage_diagnostics':diagnostics,'resolution_diagnostics':resolution_diagnostics}


def research_subgraph(candidate, ident, group='claims'):
    """Complete evidence/mention/source dependencies for zero-call review reuse."""
    row=next(r for r in candidate[group] if r['id']==ident)
    sources={s['id']:s for s in candidate['sources']};mentions={m['id']:m for m in candidate['mentions']}
    selected_sources=[sources[k] for k in row.get('source_ids',[])] if group=='claims' else [row]
    mids={m for s in selected_sources for role in SOURCE_ROLES for m in s[role]}
    if group=='claims':mids.update(m for field in ['subject_mention_ids','metric_mention_ids','attribution_mention_ids'] for m in row[field])
    eids=set(row['evidence_ids'])
    for r in selected_sources+[mentions[m] for m in mids]:eids.update(r['evidence_ids'])
    return {'row':row,'sources':sorted(selected_sources,key=lambda r:r['id']),
        'mentions':[mentions[m] for m in sorted(mids)],
        'evidence':sorted([e for e in candidate['evidence'] if e['id'] in eids],key=lambda r:r['id'])}


def merge_candidates(candidates, document, run_id):
    result=_candidate(document['sha256'],run_id)
    result['provenance'].update(method=VERSION,scope='All queued original physical pages; separate coverage gate required')
    for group in ['evidence','mentions','sources','claims']:
        by_id={}
        for candidate in candidates:
            for row in candidate[group]:
                if row['id'] in by_id and row!=by_id[row['id']]:raise ValueError('Candidate ID collision')
                by_id[row['id']]=row
        result[group]=list(by_id.values())
    return validate_digest(result,document)
