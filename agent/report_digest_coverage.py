"""Independent document coverage beside the compatible item-review contract.

A host-enumerated source denominator makes omissions auditable. This is model
judgment about coverage, not a proof of truth or a claim of perfect extraction.
"""
from copy import deepcopy
import hashlib
import json
import re
from .report_digest_review import candidate_hash

COVERAGE_VERSION='report-digest-document-coverage-v1'
STRICT_COMPATIBLE_BASE_SHA256='ae2b6c99adc5a601d0e77e9abd4de3c33a0a75c824b52e097304f9586516ec07'
STRUCTURED_FIELDS={'value','unit','measure_type','comparison_kind','comparison_basis_text','subject_mention_ids','metric_mention_ids','period_text','asof','horizon','condition','direction','price_direction','price_level','valuation','scope_text','attribution_kind','raw_value_text','assertion_role','relation'}


def _require(ok,message):
    if not ok:raise ValueError(message)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def source_units(native_pages):
    units=[]
    for page in native_pages:
        offset=0
        for index,line in enumerate(page['text'].splitlines(),1):
            size=len(re.sub(r'\s+','',line))
            if line.strip():units.append({'unit_id':f"p{page['page_number']}-line{index}",'page_number':page['page_number'],'quote':line,'quote_sha256':hashlib.sha256(line.encode()).hexdigest(),'normalized_start':offset,'normalized_end':offset+size})
            offset+=size
    return units


def quote_locations(text,quote):
    positions=[index for index,char in enumerate(text) if not char.isspace()]
    normalized=''.join(text[index] for index in positions);needle=re.sub(r'\s+','',quote);matches=[];offset=0
    if not needle:return matches
    while True:
        start=normalized.find(needle,offset)
        if start<0:break
        end=start+len(needle);raw_start=positions[start];raw_end=positions[end-1]+1
        matches.append({'normalized_start':start,'normalized_end':end,'original_start':raw_start,'original_end':raw_end,'original_quote':text[raw_start:raw_end]});offset=start+1
    return matches


def coverage_schema(units,page_numbers,prior_omissions=None):
    def obj(props):return {'type':'object','additionalProperties':False,'required':list(props),'properties':props}
    text={'type':'string','minLength':1};texts={'type':'array','items':text}
    field_map=obj({'claim_id':text,'fields':{'type':'array','minItems':1,'items':{'enum':sorted(STRUCTURED_FIELDS)}}})
    row=obj({'unit_id':text,'disposition':{'enum':['covered','nonmaterial','omitted','unreadable']},'claim_ids':texts,'structured_fields':{'type':'array','items':field_map},'omission_ids':texts,'reason':text})
    omission=obj({'omission_id':text,'page_number':{'type':'integer'},'quotes':{'type':'array','minItems':1,'items':text},'kind':{'enum':['observed','estimate','forecast','viewpoint','derived']},'subject':text,'metric':text,'issue':text})
    visual=obj({'page_number':{'type':'integer'},'disposition':{'enum':['no_additional_content','covered','omitted','unreadable']},'claim_ids':texts,'omission_ids':texts,'reason':text})
    resolution=obj({'omission_id':text,'decision':{'enum':['accept','revise','reject']},'claim_ids':texts,'reason':text})
    return obj({'schema_version':{'const':COVERAGE_VERSION},'units':{'type':'array','items':row},'omissions':{'type':'array','items':omission},'visual_pages':{'type':'array','items':visual},'omission_resolutions':{'type':'array',**({} if prior_omissions else {'maxItems':0}),'items':resolution}})


def validate_document_coverage(candidate,native_pages,record,*,review_id,reviewer,repair_context=None,repair_only=False,pdf_path=None):
    _require(isinstance(record,dict) and record.get('schema_version')==COVERAGE_VERSION,'Document coverage sidecar is missing or has an unsupported contract')
    _require(set(record)=={'schema_version','units','omissions','visual_pages','omission_resolutions'},'Document coverage sidecar fields do not match the contract')
    for field in ['units','omissions','visual_pages','omission_resolutions']:_require(isinstance(record[field],list) and all(isinstance(row,dict) for row in record[field]),'Document coverage requires object arrays')
    units=source_units(native_pages);known={unit['unit_id']:unit for unit in units};pages={page['page_number']:page['text'] for page in native_pages};claims={claim['id'] for claim in candidate['claims']}
    omissions={};quote_bindings=[];norm=lambda value:re.sub(r'\s+','',value)
    for item in record.get('omissions',[]):
        key=item.get('omission_id');_require(isinstance(key,str) and key.strip() and key not in omissions,'Unknown/duplicate omission identity')
        page=item.get('page_number');quotes=item.get('quotes');_require(page in pages and isinstance(quotes,list) and quotes,'Omission needs original physical page and exact quotes')
        _require(all(isinstance(quote,str) and norm(quote) and norm(quote) in norm(pages[page]) for quote in quotes),'Omission quote is not present on its original physical page')
        quote_bindings.append({'omission_id':key,'page_number':page,'quotes':[{'requested_quote':quote,'locations':quote_locations(pages[page],quote)} for quote in quotes]})
        _require(item.get('kind') in {'observed','estimate','forecast','viewpoint','derived'} and all(isinstance(item.get(field),str) and item[field].strip() for field in ['subject','metric','issue']),'Omission needs kind, subject, metric and concrete blocking issue')
        omissions[key]=item
    seen=set();referenced=set();blocking=[];unit_bindings=[];raw_states=[];raw_ranges=[];assertion_roles=[];relations=[]
    if pdf_path is not None:
        from .storage import digest_file,project_path
        pdf_path=project_path(pdf_path)
        _require(digest_file(pdf_path)==candidate['pdf_sha256'],'Coverage native proof PDF hash differs from candidate')
    claim_items={claim['id']:claim for claim in candidate['claims']};evidence={item['id']:item for item in candidate['evidence']}
    def refs(row):
        claim_ids=row.get('claim_ids');omission_ids=row.get('omission_ids')
        _require(isinstance(claim_ids,list) and len(claim_ids)==len(set(claim_ids)) and set(claim_ids)<=claims,'Coverage cites an unknown/duplicate candidate claim')
        _require(isinstance(omission_ids,list) and len(omission_ids)==len(set(omission_ids)) and set(omission_ids)<=set(omissions),'Coverage cites an unknown/duplicate omission')
        _require(isinstance(row.get('reason'),str) and row['reason'].strip(),'Coverage disposition needs a concrete reason')
        referenced.update(omission_ids)
        return claim_ids,omission_ids
    for row in record.get('units',[]):
        key=row.get('unit_id');_require(key in known and key not in seen,'Unknown/duplicate source coverage unit');seen.add(key)
        claim_ids,omission_ids=refs(row);status=row.get('disposition')
        _require(status in {'covered','nonmaterial','omitted','unreadable'},'Unknown source coverage disposition')
        field_rows=row.get('structured_fields');_require(isinstance(field_rows,list),'Source units need explicit structured field coverage, not statement/evidence text alone')
        mapped=set()
        for item in field_rows:
            ident=item.get('claim_id');fields=item.get('fields')
            _require(ident in claim_ids and ident not in mapped and isinstance(fields,list) and bool(fields) and len(fields)==len(set(fields)) and set(fields)<=STRUCTURED_FIELDS,'Invalid/duplicate structured field coverage mapping');mapped.add(ident)
            for field in fields:
                claim=claim_items[ident];value=claim.get(field)
                if field=='raw_value_text':
                    from .report_digest_raw_state import raw_state_carrier,numeric_range_carrier
                    carrier=raw_state_carrier(claim,evidence,pdf_path=pdf_path)
                    if carrier['eligible']:raw_states.append({'unit_id':key,'claim_id':ident,**carrier})
                    else:
                        interval=numeric_range_carrier(claim,evidence);_require(interval['eligible'],'Raw state or numeric range coverage is not structurally eligible: '+carrier['reason']+'; '+interval['reason']);raw_ranges.append({'unit_id':key,'claim_id':ident,**interval})
                if field=='assertion_role':
                    from .report_digest_assertion_role import validate_assertion_role
                    role=validate_assertion_role(claim,evidence);_require(role.get('role') in {'monitoring','risk_factor'},'Covered assertion role must be explicit monitoring/risk relationship');assertion_roles.append({'unit_id':key,'claim_id':ident,**role})
                if field=='relation':
                    from .report_digest_relation import validate_relation
                    relation=validate_relation(claim,evidence,candidate.get('mentions',[]),pdf_path=pdf_path)
                    _require(relation.get('status')=='source_structure_checked','Covered relation needs explicit original relation structure')
                    relations.append({'unit_id':key,'claim_id':ident,**relation})
                _require(value is not None and value!=[] and value!='unknown','Covered structured field has no explicit supported value')
                proof_ids=claim.get('field_evidence',{}).get(field,[])
                spans=[location for ref in proof_ids if ref in evidence and evidence[ref]['page_number']==known[key]['page_number'] for location in quote_locations(pages[known[key]['page_number']],evidence[ref].get('quote',''))]
                _require(any(span['normalized_start']<known[key]['normalized_end'] and span['normalized_end']>known[key]['normalized_start'] for span in spans),'Structured field coverage needs overlapping same-page field evidence')
        # Historical repair-only receipts retain their unresolved mapping diagnostic.
        # Omitted/unreadable references in a fresh strict review need no field map.
        if mapped!=set(claim_ids) and repair_only:
            blocking.append({'kind':'incomplete_structured_field_map','unit_id':key,'claim_ids_missing_fields':sorted(set(claim_ids)-mapped),'severity':'blocking','reason':'Returned review mapping remains invalid; retained only as non-admitting repair input.'})
        elif status=='covered':_require(mapped==set(claim_ids),'Every covered claim must identify actual structured fields; statement/evidence presence is insufficient')
        if status=='covered':
            _require(bool(claim_ids) and not omission_ids,'Covered source unit requires candidate claims and no unresolved omission')
            matches=[];unit=known[key]
            for claim_id in claim_ids:
                for evidence_id in claim_items[claim_id]['evidence_ids']:
                    entry=evidence.get(evidence_id)
                    if not entry or entry.get('page_number')!=unit['page_number']:continue
                    for location in quote_locations(pages[unit['page_number']],entry.get('quote','')):
                        if location['normalized_start']<unit['normalized_end'] and location['normalized_end']>unit['normalized_start']:matches.append({'claim_id':claim_id,'evidence_id':evidence_id,'location':location})
            _require(bool(matches),'Covered source unit has no overlapping bound quote on the same physical page')
            unit_bindings.append({'unit_id':key,'bindings':matches})
        if status=='nonmaterial':_require(not claim_ids and not omission_ids,'Nonmaterial source unit cannot conceal claim/omission assignments')
        if status=='omitted':
            _require(bool(omission_ids),'Omitted source unit requires explicit omission IDs')
            for ident in omission_ids:_require(omissions[ident]['page_number']==known[key]['page_number'],'Omission is bound to another physical page')
        if status in {'omitted','unreadable'}:blocking.append({'kind':'source_unit','unit_id':key,'disposition':status})
    _require(seen==set(known),'Document coverage misses original PDF text units')
    seen_pages=set()
    for row in record.get('visual_pages',[]):
        page=row.get('page_number');_require(page in pages and page not in seen_pages,'Unknown/duplicate visual coverage page');seen_pages.add(page)
        claim_ids,omission_ids=refs(row);status=row.get('disposition');_require(status in {'no_additional_content','covered','omitted','unreadable'},'Unknown visual coverage disposition')
        if status=='covered':_require(bool(claim_ids) and not omission_ids,'Covered visual page needs candidate claims')
        if status=='no_additional_content':_require(not omission_ids,'Visual page cannot deny additional content while declaring omissions')
        if status=='omitted':
            _require(bool(omission_ids),'Visual omissions need explicit original-page omissions')
            for ident in omission_ids:_require(omissions[ident]['page_number']==page,'Visual omission cites another page')
        if status in {'omitted','unreadable'}:blocking.append({'kind':'visual_page','page_number':page,'disposition':status})
    _require(seen_pages==set(pages),'Document coverage misses original PDF visual pages')
    _require(referenced==set(omissions),'An omission is not linked to its source unit or visual page')
    prior={item['omission_id']:item for item in (repair_context or {}).get('document_omissions',[])}
    mapping={item['omission_id']:set(item['result_claim_ids']) for item in (repair_context or {}).get('omission_lineage',[])};resolved=set()
    for row in record.get('omission_resolutions',[]):
        key=row.get('omission_id');_require(key in prior and key not in resolved,'Unknown/duplicate prior omission resolution');resolved.add(key)
        _require(row.get('decision') in {'accept','revise','reject'} and isinstance(row.get('reason'),str) and row['reason'].strip(),'Omission resolution needs an independent decision and reason')
        ids=row.get('claim_ids');_require(isinstance(ids,list) and len(ids)==len(set(ids)) and bool(ids) and set(ids)==mapping.get(key) and set(ids)<=claims,'Omission resolution must verify the actual repair successors')
        if row['decision']!='accept':blocking.append({'kind':'omission_resolution','omission_id':key,'decision':row['decision']})
    _require(resolved==set(prior),'Re-review misses a prior independent omission')
    for key in omissions:blocking.append({'kind':'document_omission','omission_id':key})
    from .report_digest_measure import measure_gaps
    structure_issues=[]
    for claim in candidate['claims']:
        if 'measure_semantics_not_annotated' in measure_gaps(claim):
            structure_issues.append({'claim_id':claim['id'],'code':'measure_semantics_not_annotated','severity':'blocking','reason':'Declare atomic measure_type/comparison_kind/comparison_basis_text with original evidence; unsupported semantics must remain unknown/null, never inferred.'})
    blocking.extend(structure_issues)
    if repair_only:blocking.append({'kind':'repair_only_input','severity':'blocking','reason':'This returned review cannot authorize import; a later complete independent review must satisfy all strict mapping and semantic gates.'})
    omission_context={key:deepcopy((repair_context or {}).get(key,[])) for key in ['document_omissions','omission_lineage']}
    body={'schema_version':COVERAGE_VERSION,'candidate_content_sha256':candidate_hash(candidate),'pdf_sha256':candidate['pdf_sha256'],'source_units_sha256':fingerprint(units),'review_id':review_id,'reviewer':deepcopy(reviewer),'record':deepcopy(record),'source_units':units,'covered_unit_bindings':unit_bindings,'omission_quote_bindings':quote_bindings,'candidate_structure_issues':structure_issues,'repair_omission_context':omission_context,'blocking_issues':blocking,'admission_allowed':not blocking,'status':'passed' if not blocking else 'changes_required','notice':'Independent model coverage judgments over all registered native text lines and physical page images. Quotes match after whitespace normalization; original source spans are retained. Nonmaterial decisions remain model judgments. Local binding checks are not a proof of semantic completeness or data truth.'}
    if repair_only:body['validation_mode']='repair_only'
    if raw_states:body['raw_state_carriers']=raw_states
    if raw_ranges:body['numeric_range_carriers']=raw_ranges
    if assertion_roles:body['assertion_roles']=assertion_roles
    if relations:body['relations']=relations
    body['coverage_id']=fingerprint(body);return body


def verify_coverage_summary(candidate,native_pages,summary,*,review_id,reviewer,pdf_path=None):
    _require(summary.get('coverage_id')==fingerprint({key:value for key,value in summary.items() if key!='coverage_id'}),'Document coverage receipt content changed')
    expected=validate_document_coverage(candidate,native_pages,summary['record'],review_id=review_id,reviewer=reviewer,repair_context=summary.get('repair_omission_context'),repair_only=summary.get('validation_mode')=='repair_only',pdf_path=pdf_path)
    _require(summary==expected,'Document coverage does not bind this exact candidate, independent review and original PDF')
    return expected
