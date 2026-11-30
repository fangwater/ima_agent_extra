"""Finite, evidence-bound report digestion; no new numeric series or guessed source roles."""
from copy import deepcopy
from datetime import date,datetime
from decimal import Decimal,InvalidOperation
import hashlib
import json
import re
import uuid
from .storage import AnalysisStore,ROOT,NAMESPACE,canonical,project_path,digest_file
from .report_digest_measure import MEASURE_FIELDS,extend_extraction_schema,validate_payload_measure,measure_gaps,measure_identity,semantics_payload
from .report_digest_assertion_role import ASSERTION_FIELDS,extend_extraction_schema as extend_assertion_schema,validate_payload_assertion_roles,assertion_identity,assertion_semantics
from .report_digest_relation import RELATION_FIELDS,extend_extraction_schema as extend_relation_schema,validate_payload_relations,relation_identity,relation_projection,relation_semantics

CONTRACT_VERSION='report-digest-v1'
VOCABULARY_VERSION='digest-entities-v1+taxonomy-v2'
SOURCE_BINDING_COMPATIBLE_BASE_SHA256='6232e9bca666214453264f5cfb83d7a5d34a7949e07d3ab80736ffeb91d87a54'
ENTITY_KINDS={'organization','commodity','company','exchange','data_product','metric','region','person'}
MENTION_ROLES={'data_producer','intermediary','cited_source','report_publisher','subject','metric','region','exchange','data_product','attributed_author','analyst','researcher','other'}
CLAIM_KINDS={'observed','estimate','forecast','viewpoint','derived'}
FIELD_KEYS={'statement','subject_mention_ids','metric_mention_ids','source_ids','attribution_mention_ids','direction','value','unit','asof','horizon','condition','input_claim_ids','metric_category','price_direction','valuation','valuation_benchmark','period_text','statistical_period_start','statistical_period_end','horizon_start','horizon_end','raw_value_text','value_relation','attribution_kind','scope_text','grade_text','method_text','price_level'}
FIELD_KEYS |= MEASURE_FIELDS | ASSERTION_FIELDS | RELATION_FIELDS
METRIC_CATEGORIES={'price','inventory','supply','demand','production','operating_rate','cost_profit','policy','other','unknown'}
SOURCE_ROLES={'producer_mention_ids':'data_producer','intermediary_mention_ids':'intermediary','cited_source_mention_ids':'cited_source','dataset_mention_ids':'data_product'}
_LOCAL_ENTITIES=[
 ('smm','organization','上海有色网',['SMM','上海有色','上海有色网']),
 ('wind','organization','万得',['Wind','WIND','万得']),
 ('baichuan','organization','百川盈孚',['百川盈孚']),
 ('nbs','organization','国家统计局',['国家统计局']),
 ('gacc','organization','海关总署',['海关总署']),
 ('ccb_futures','organization','建信期货',['建信期货','建信期货研究发展部']),
 ('citic_futures','organization','中信期货',['中信期货']),
 ('baocheng_futures','organization','宝城期货',['宝城期货']),
 ('china','region','中国',['中国']),
]
_METRIC_ALIASES={'spot_price':['现货价格','现货价'],'settlement_price':['结算价'],'social_inventory':['社会库存','社库'],'exchange_inventory':['交易所库存'],'warehouse_receipts':['仓单','仓单数量'],'production':['产量'],'imports':['进口量'],'exports':['出口量'],'operating_rate':['开工率']}

def _require(ok,message):
    if not ok:raise ValueError(message)

def _vocabulary():
    base=json.loads((ROOT/'config/taxonomy/v2.json').read_text());entries=[]
    for item in base['entities']:
        if item['kind'] in {'commodity','exchange'}:
            aliases=[item['name'],item['id']]+[a['literal'] for a in base['aliases'] if a['entity_id']==item['id'] and a['kind']==item['kind'] and not a.get('context') and not a.get('effective_from') and not a.get('effective_to')]
            # Existing dashboard spelling is an explicit adapter, not another entity.
            if item['kind']=='commodity' and item['id']=='aluminium':aliases+=['aluminum','铝锭']
            entries.append({'entity_id':'taxonomy-v2:'+item['kind']+':'+item['id'],'kind':item['kind'],'canonical_name':item['name'],'aliases':sorted(set(aliases)),'origin':{'taxonomy_version':'2','entity_id':item['id']},'vocabulary_version':VOCABULARY_VERSION})
    for code,kind,name,aliases in _LOCAL_ENTITIES:entries.append({'entity_id':'digest-v1:'+kind+':'+code,'kind':kind,'canonical_name':name,'aliases':aliases,'origin':{'explicit_local_aliases':True},'vocabulary_version':VOCABULARY_VERSION})
    for code in base['controlled']['metrics']:entries.append({'entity_id':'taxonomy-v2:metric:'+code,'kind':'metric','canonical_name':(_METRIC_ALIASES.get(code) or [code])[0],'aliases':[code]+_METRIC_ALIASES.get(code,[]),'origin':{'taxonomy_version':'2','controlled_metric':code},'vocabulary_version':VOCABULARY_VERSION})
    return entries

def normalize_entity(literal,kind):
    _require(kind in ENTITY_KINDS and isinstance(literal,str) and literal.strip(),'Explicit literal and entity kind required')
    # No folder/title context and no fuzzy/global suffix stripping.
    matches=[e for e in _vocabulary() if e['kind']==kind and literal in e['aliases']]
    if literal=='硅' and kind=='commodity':matches=[]
    if len(matches)!=1:return {'entity_id':None,'canonical_name':None,'status':'ambiguous' if len(matches)>1 or literal=='硅' else 'unresolved','reason':'No unique reviewed exact alias; literal retained','vocabulary_version':VOCABULARY_VERSION}
    entity=matches[0];return {'entity_id':entity['entity_id'],'canonical_name':entity['canonical_name'],'status':'confirmed','reason':'Exact explicit alias in versioned vocabulary; no dataset/series equivalence granted','vocabulary_version':VOCABULARY_VERSION}

def digest_contract():
    return {'schema_version':CONTRACT_VERSION,'vocabulary_version':VOCABULARY_VERSION,'entity_kinds':sorted(ENTITY_KINDS),'mention_roles':sorted(MENTION_ROLES),'claim_kinds':sorted(CLAIM_KINDS),'field_evidence_keys':sorted(FIELD_KEYS),'metric_categories':sorted(METRIC_CATEGORIES),'measure_semantics':semantics_payload(),'assertion_semantics':assertion_semantics(),'relation_semantics':relation_semantics(),'directions':['up','down','flat','mixed','unknown',None],'valuation':['high','low','fair','unknown',None],'evidence_support':'Native text quotes only in v1; scanned/visual-only contents need separately validated OCR/visual support, not assumed by parser text. Validation confirms source binding and structure, not semantic truth.','notice':'Original PDF hash and physical-page quotes required. Roles are report-local. Unknowns stay null. Entity identity does not grant dataset identity or series comparability. No claim is promoted into observed series.'}

def digest_json_schema():
    ref={'type':'array','items':{'type':'string'}}
    nullable={'type':['string','null']}
    iso_date={'type':['string','null'],'pattern':r'^\d{4}-\d{2}-\d{2}$','description':'Only an explicitly supported complete calendar date YYYY-MM-DD. Partial dates such as 10月/上周/11月 belong in period_text or horizon, never fabricate year/day; unknown=null.'}
    def obj(props,required=None):return {'type':'object','additionalProperties':False,'properties':props,'required':sorted(props) if required is None else sorted(required)}
    evidence=obj({'id':{'type':'string'},'page_number':{'type':'integer','minimum':1},'quote':{'type':'string'},'analysis_evidence_id':nullable},['id','page_number','quote'])
    mention=obj({'id':{'type':'string'},'literal':{'type':'string'},'entity_kind':{'enum':sorted(ENTITY_KINDS)},'role':{'enum':sorted(MENTION_ROLES),'description':'Report-local role, not inherent organization identity. Source producer needs explicit production/origin evidence; a publisher or citation is not automatically the original producer. dataset uses data_product; a metric is not a dataset.'},'evidence_ids':ref})
    source=obj({'id':{'type':'string'},**{key:{**ref,'description':('Only explicit original data producers; mention.role=data_producer. Unknown=[]; do not substitute report publisher.' if key=='producer_mention_ids' else 'Only explicitly identified transit/republication platforms; mention.role=intermediary. Unknown=[].' if key=='intermediary_mention_ids' else 'Referenced sources with unspecified production/intermediary status; mention.role=cited_source. This does not identify an original producer.' if key=='cited_source_mention_ids' else 'Only explicitly named datasets/data products; mention.entity_kind=data_product AND role=data_product. Metrics such as inventory/price/production are not dataset names; unknown=[].')} for key in SOURCE_ROLES},'dataset_label':nullable,'evidence_ids':ref})
    claim=obj({'id':{'type':'string'},'kind':{'enum':sorted(CLAIM_KINDS)},'statement':{'type':'string'},'subject_mention_ids':ref,'metric_mention_ids':ref,'source_ids':ref,'attribution_mention_ids':ref,'direction':{'enum':['up','down','flat','mixed','unknown',None]},**{k:nullable for k in ['value','unit','asof','horizon','condition']},'evidence_ids':ref,'field_evidence':obj({key:ref for key in sorted(FIELD_KEYS)},[]),'input_claim_ids':ref,'metric_category':{'enum':sorted(METRIC_CATEGORIES)},'price_direction':{'enum':['up','down','flat','mixed','unknown',None]},'valuation':{'enum':['high','low','fair','unknown',None]},'price_level':{'enum':['high','low','middle','unknown',None]},'attribution_kind':{'enum':['author','cited_source','model_derived','unknown']},'value_relation':{'enum':['exact','range','support','resistance','target','unknown']},**{k:nullable for k in ['valuation_benchmark','period_text','statistical_period_start','statistical_period_end','horizon_start','horizon_end','raw_value_text','scope_text','grade_text','method_text']},'derivation':{'anyOf':[{'type':'null'},obj({'method':{'type':'string'},'assumptions':ref,'evidence_ids':ref})]}},None)
    for field in ['asof','statistical_period_start','statistical_period_end','horizon_start','horizon_end']:claim['properties'][field]=deepcopy(iso_date)
    return extend_relation_schema(extend_assertion_schema(extend_extraction_schema(obj({'schema_version':{'const':CONTRACT_VERSION},'report_publish_time':nullable,'publication_evidence_ids':ref,'run_id':{'type':'string'},'pdf_sha256':{'type':'string'},'evidence':{'type':'array','items':evidence},'mentions':{'type':'array','items':mention},'sources':{'type':'array','items':source},'claims':{'type':'array','items':claim},'provenance':obj({'reviewer':{'type':'string'},'method':{'type':'string'},'scope':{'type':'string'}})}))))

def _by_id(items,label):
    _require(isinstance(items,list),label+' must be a list');result={}
    for item in items:
        _require(isinstance(item,dict) and isinstance(item.get('id'),str) and item['id'].strip() and item['id'] not in result,'Missing/duplicate '+label+' id');result[item['id']]=item
    return result

def _refs(value,collection,label,required=False):
    _require(isinstance(value,list) and all(isinstance(v,str) and v in collection for v in value) and len(set(value))==len(value),'Invalid same-document '+label+' references')
    _require(not required or bool(value),'Evidence required for '+label)

def _native_mention_proof(path,literal,bound_evidence):
    from .report_digest_native_mentions import verify_mention_literal
    proof=verify_mention_literal(path,literal,bound_evidence);compact=lambda value:re.sub(r'\s+','',value)
    _require(compact(''.join(part['original_text'] for part in proof['fragments']))==compact(literal),'Mention native proof cannot change literal codepoints')
    import pymupdf
    evidence={item['id']:item for item in bound_evidence}
    with pymupdf.open(path) as pdf:
        blocks=pdf[proof['page_number']-1].get_text('rawdict',sort=True)['blocks'];lines=[]
        for index,part in enumerate(proof['fragments']):
            line=blocks[part['block_index']]['lines'][part['line_index']];text=compact(''.join(char['c'] for span in line['spans'] for char in span['chars']));lines.append(line)
            allowed=[]
            for ident in part['evidence_ids']:
                quote=compact(evidence[ident]['quote'])
                if len(proof['fragments'])==1:valid=quote in text and compact(literal) in quote
                else:valid=text.endswith(quote) if index==0 else text.startswith(quote)
                if valid:allowed.append(ident)
            _require(bool(allowed),'Mention native fragment must belong to its bound physical-line quote boundary');part['evidence_ids']=allowed
        if len(lines)==2:
            first,second=[line['bbox'] for line in lines];height=max(first[3]-first[1],second[3]-second[1])
            _require(abs(first[0]-second[0])<=2.5*height and first[2]>=second[2]-2.5*height,'Mention native fragments do not establish a wrapped common column')
            _require(all(abs(line.get('dir',(1,0))[0]-1)<0.001 and abs(line.get('dir',(1,0))[1])<0.001 for line in lines),'Unsupported native mention reading direction')
    proof['strict_scope_and_codepoints_verified']=True;return proof

def native_mention_proofs(payload,document):
    evidence={item['id']:item for item in payload['evidence']};proofs=[];path=project_path(document['pdf_path'])
    for mention in payload['mentions']:
        bound=[evidence[ref] for ref in mention['evidence_ids']]
        if not any(mention['literal'] in item['quote'] for item in bound):proofs.append({'mention_id':mention['id'],'proof':_native_mention_proof(path,mention['literal'],bound)})
    return proofs

def validate_digest(payload,document):
    """Reopen exact original PDF; semantic interpretation remains review_required."""
    data=deepcopy(payload);_require(data.get('schema_version')==CONTRACT_VERSION,'Unknown digest contract version')
    uuid.UUID(data['run_id']);_require(data.get('pdf_sha256')==document.get('sha256'),'Digest PDF hash differs from original analysis')
    path=project_path(document.get('pdf_path'));_require(digest_file(path)==data['pdf_sha256'],'Original PDF SHA mismatch')
    provenance=data.get('provenance',{});_require(all(isinstance(provenance.get(k),str) and provenance[k].strip() for k in ['reviewer','method','scope']),'Actual digest provenance required')
    evidence=_by_id(data.get('evidence',[]),'evidence');mentions=_by_id(data.get('mentions',[]),'mention');sources=_by_id(data.get('sources',[]),'source');claims=_by_id(data.get('claims',[]),'claim')
    import pymupdf
    with pymupdf.open(path) as pdf:
        _require(not pdf.needs_pass and len(pdf)==document.get('page_count'),'PDF physical page count mismatch')
        for e in evidence.values():
            page=e.get('page_number');quote=e.get('quote');_require(isinstance(page,int) and not isinstance(page,bool) and 1<=page<=len(pdf),'Invalid PDF physical page')
            _require(isinstance(quote,str) and quote.strip() and quote in pdf[page-1].get_text('text',sort=True),'Digest quote must be exact native original-page text (evidence '+str(e.get('id'))+', physical page '+str(page)+')')
            e['pdf_sha256']=data['pdf_sha256'];e['quote_sha256']=hashlib.sha256(quote.encode()).hexdigest()
    data.setdefault('report_publish_time',None);data.setdefault('publication_evidence_ids',[])
    _refs(data['publication_evidence_ids'],evidence,'publication evidence',data['report_publish_time'] is not None)
    if data['report_publish_time'] is not None:datetime.fromisoformat(data['report_publish_time'])
    for mention in mentions.values():
        _require(mention.get('entity_kind') in ENTITY_KINDS and mention.get('role') in MENTION_ROLES,'Unknown mention kind or role');_refs(mention.get('evidence_ids',[]),evidence,'mention evidence',True)
        literal=mention.get('literal');_require(isinstance(literal,str) and literal.strip(),'Mention literal required')
        if not any(literal in evidence[e]['quote'] for e in mention['evidence_ids']):
            try:_native_mention_proof(path,literal,[evidence[ref] for ref in mention['evidence_ids']])
            except ValueError as exc:raise ValueError('Mention literal absent from its exact evidence (mention '+mention['id']+'): '+str(exc)) from None
        mention['normalization']=normalize_entity(literal,mention['entity_kind'])
    for source in sources.values():
        _refs(source.get('evidence_ids',[]),evidence,'source evidence',True)
        for key,role in SOURCE_ROLES.items():
            source.setdefault(key,[]);_refs(source[key],mentions,'source mention')
            _require(all(mentions[mid]['role']==role for mid in source[key]),'Source role differs from the explicit report-local mention role')
        label=source.get('dataset_label');_require(label is None or isinstance(label,str) and label.strip() and any(label in evidence[e]['quote'] for e in source['evidence_ids']),'Dataset label needs literal source evidence')
        source['comparability']={'comparable':False,'reason':'Source entity/citation is not a complete dataset, scope, unit, method and statistical-period identity'}
    for claim in claims.values():
        _require(claim.get('kind') in CLAIM_KINDS and isinstance(claim.get('statement'),str) and claim['statement'].strip(),'Explicit claim statement/kind required');_refs(claim.get('evidence_ids',[]),evidence,'claim evidence',True)
        for field,collection in [('subject_mention_ids',mentions),('metric_mention_ids',mentions),('source_ids',sources),('attribution_mention_ids',mentions),('input_claim_ids',claims)]:claim.setdefault(field,[]);_refs(claim[field],collection,field)
        _require(all(mentions[mid]['entity_kind']=='metric' for mid in claim['metric_mention_ids']),'Metric references must identify metric mentions')
        if claim.get('direction')=='stable':claim['direction']='flat'
        _require(claim.get('direction') in {None,'up','down','flat','mixed','unknown'},'Unknown claim direction')
        claim.setdefault('metric_category','unknown');_require(claim['metric_category'] in METRIC_CATEGORIES,'Unknown metric category')
        claim.setdefault('price_direction',None);_require(claim['price_direction'] in {None,'up','down','flat','mixed','unknown'},'Unknown price direction')
        if claim['price_direction'] not in {None,'unknown'}:_require(claim['metric_category']=='price','Non-price metric direction cannot become a price signal')
        claim.setdefault('price_level',None);_require(claim['price_level'] in {None,'high','low','middle','unknown'},'Unknown price level')
        claim.setdefault('direction',None);claim.setdefault('derivation',None)
        claim.setdefault('valuation',None);_require(claim['valuation'] in {None,'high','low','fair','unknown'},'Unknown valuation')
        claim.setdefault('value_relation','unknown');_require(claim['value_relation'] in {'exact','range','support','resistance','target','unknown'},'Unknown numeric relation')
        claim.setdefault('attribution_kind','model_derived' if claim['kind']=='derived' else 'unknown');_require(claim['attribution_kind'] in {'author','cited_source','model_derived','unknown'},'Unknown claim attribution')
        if claim['kind']=='derived':_require(claim['attribution_kind']=='model_derived','Model inference must not be attributed to the report author')
        for field in ['value','unit','asof','horizon','condition','valuation_benchmark','period_text','statistical_period_start','statistical_period_end','horizon_start','horizon_end','raw_value_text','scope_text','grade_text','method_text']:claim.setdefault(field,None);_require(claim[field] is None or isinstance(claim[field],str) and bool(claim[field].strip()),'Claim '+field+' must be explicit string/null')
        if claim['value'] is not None:
            try:value=Decimal(claim['value']);_require(value.is_finite(),'Nonfinite claim value')
            except InvalidOperation:raise ValueError('Invalid decimal claim value')
        for field in ['asof','statistical_period_start','statistical_period_end','horizon_start','horizon_end']:
            if claim[field] is not None:date.fromisoformat(claim[field])
        if claim['kind']=='observed':_require(claim['horizon'] is None and claim['horizon_start'] is None and claim['horizon_end'] is None and claim['condition'] is None,'Observed claim cannot contain forecast horizon/condition')
        field_evidence=claim.get('field_evidence',{});_require(isinstance(field_evidence,dict) and set(field_evidence)<=FIELD_KEYS,'Unknown structured claim field evidence')
        for field in FIELD_KEYS:
            value=claim.get(field)
            if value is not None and value!=[] and value!='unknown':
                _refs(field_evidence.get(field,[]),evidence,field+' field evidence',True)
                _require(set(field_evidence[field])<=set(claim['evidence_ids']),'Field evidence must be in claim evidence scope')
        _require(claim['id'] not in claim['input_claim_ids'],'Derived claim cannot reference itself')
        if claim['kind']=='derived':
            d=claim.get('derivation');_require(bool(claim['input_claim_ids']) and isinstance(d,dict) and bool(d.get('method')) and isinstance(d.get('assumptions'),list),'Derived claim needs local input claims and explicit method/assumptions');_refs(d.get('evidence_ids',[]),evidence,'derivation evidence',True)
        else:_require(not claim['input_claim_ids'],'Only derived claims link input claims')
        claim['status']='review_required';claim['series_promotion']='not_promoted'
    def visit(key,seen):
        _require(key not in seen,'Derived claim reference cycle')
        for parent in claims[key]['input_claim_ids']:visit(parent,seen|{key})
    for key in claims:visit(key,set())
    data['vocabulary_version']=VOCABULARY_VERSION;data['needs_review']=True
    validate_payload_measure(data);validate_payload_assertion_roles(data);validate_payload_relations(data,pdf_path=path)
    canonical(data);return data

class DigestStore(AnalysisStore):
    def migrate(self):
        with self.session() as con:
            con.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest.schema'))");con.execute((ROOT/'db/digest_schema.sql').read_text())
        return {'schema_version':CONTRACT_VERSION}
    def template(self,run_id):
        run=self.read_run(run_id)
        if not run:raise ValueError('Unknown original analysis run')
        return {'schema_version':CONTRACT_VERSION,'run_id':str(run['id']),'pdf_sha256':run['sha256'],'evidence':[],'mentions':[],'sources':[],'claims':[],'provenance':{'reviewer':'','method':'','scope':''}}
    def ingest_digest(self,payload,*,dry_run=False,semantic_review=None):
        from psycopg.types.json import Jsonb
        with self.session() as con:
            run=con.execute('SELECT * FROM ima_reports.analysis_runs WHERE id=%s',(payload['run_id'],)).fetchone()
            if not run:raise ValueError('Unknown original analysis run')
            data=validate_digest(payload,run['payload']);_require(data['pdf_sha256']==run['sha256'],'Stored PDF identity mismatch')
            for evidence in data['evidence']:
                if evidence.get('analysis_evidence_id'):
                    old=con.execute('SELECT run_id,page_number,quote FROM ima_reports.analysis_evidence WHERE id=%s',(evidence['analysis_evidence_id'],)).fetchone()
                    _require(old and str(old['run_id'])==str(run['id']) and old['page_number']==evidence['page_number'] and old['quote']==evidence['quote'],'Existing analysis evidence binding differs')
            from .report_digest_review import review_admission,stored_review_projection,REVIEW_METADATA_KEY
            def identity(value):
                fingerprint=hashlib.sha256(canonical(value).encode()).hexdigest()
                return fingerprint,uuid.uuid5(NAMESPACE,'digest:'+str(run['id'])+':'+fingerprint)
            def existing(ident):
                exists=con.execute("SELECT to_regclass('ima_reports.analysis_digest_runs') AS table_name").fetchone()['table_name']
                return con.execute('SELECT payload FROM ima_reports.analysis_digest_runs WHERE id=%s',(ident,)).fetchone() if exists else None
            fingerprint,ident=identity(data);previous=existing(ident)
            if previous:
                _require(previous['payload']==data,'Immutable digest fingerprint collision')
                prior_admission=stored_review_projection(data,fingerprint=fingerprint,digest_id=str(ident),page_count=run['payload'].get('page_count'))
                if prior_admission['admission_allowed']:
                    return {'digest_id':str(ident),'run_id':str(run['id']),'pdf_sha256':run['sha256'],'fingerprint':fingerprint,'counts':{key:len(data[key]) for key in ['evidence','mentions','sources','claims']},'dry_run':dry_run,'observations_promoted':0,'reused':True,'semantic_review':prior_admission}
            # Self-filled candidate provenance/metadata cannot grant admission.
            data.pop(REVIEW_METADATA_KEY,None)
            admission=review_admission(data,semantic_review,page_count=run['payload'].get('page_count'))
            if admission['admission_allowed']:data[REVIEW_METADATA_KEY]={**admission,'record':deepcopy(semantic_review)}
            fingerprint,ident=identity(data)
            receipt={'digest_id':str(ident),'run_id':str(run['id']),'pdf_sha256':run['sha256'],'fingerprint':fingerprint,'counts':{key:len(data[key]) for key in ['evidence','mentions','sources','claims']},'dry_run':dry_run,'observations_promoted':0,'semantic_review':admission}
            if dry_run:return receipt
            _require(admission['admission_allowed'],'New digest apply blocked by semantic review: '+admission.get('reason',admission['status']))
            con.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(fingerprint,))
            previous=existing(ident)
            if previous:
                _require(previous['payload']==data,'Immutable digest fingerprint collision');return {**receipt,'reused':True}
            con.execute('INSERT INTO ima_reports.analysis_digest_runs(id,run_id,pdf_sha256,fingerprint,contract_version,vocabulary_version,payload) VALUES(%s,%s,%s,%s,%s,%s,%s)',(ident,run['id'],run['sha256'],fingerprint,CONTRACT_VERSION,VOCABULARY_VERSION,Jsonb(data)))
            ids={key:{x['id']:uuid.uuid5(ident,key+':'+x['id']) for x in data[key]} for key in ['evidence','mentions','sources','claims']}
            entities={e['entity_id']:e for e in _vocabulary()}
            for evidence in data['evidence']:con.execute('INSERT INTO ima_reports.analysis_digest_evidence(id,digest_id,run_id,external_id,page_number,quote,analysis_evidence_id,payload) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(ids['evidence'][evidence['id']],ident,run['id'],evidence['id'],evidence['page_number'],evidence['quote'],evidence.get('analysis_evidence_id'),Jsonb(evidence)))
            for mention in data['mentions']:
                norm=mention['normalization'];eid=norm['entity_id']
                if eid:
                    entity=entities[eid];con.execute('INSERT INTO ima_reports.analysis_digest_entities(id,kind,canonical_name,vocabulary_version,payload) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',(eid,entity['kind'],entity['canonical_name'],VOCABULARY_VERSION,Jsonb(entity)))
                    _require(con.execute('SELECT payload FROM ima_reports.analysis_digest_entities WHERE id=%s',(eid,)).fetchone()['payload']==entity,'Vocabulary entity changed without version increment')
                con.execute('INSERT INTO ima_reports.analysis_digest_mentions(id,digest_id,external_id,literal,entity_kind,role,entity_id,normalization_status,payload) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)',(ids['mentions'][mention['id']],ident,mention['id'],mention['literal'],mention['entity_kind'],mention['role'],eid,norm['status'],Jsonb(mention)))
            for source in data['sources']:
                con.execute('INSERT INTO ima_reports.analysis_digest_sources(id,digest_id,external_id,dataset_label,payload) VALUES(%s,%s,%s,%s,%s)',(ids['sources'][source['id']],ident,source['id'],source.get('dataset_label'),Jsonb(source)))
                for relation in SOURCE_ROLES:
                    for mid in source[relation]:con.execute('INSERT INTO ima_reports.analysis_digest_source_mentions(source_id,mention_id,digest_id,relation) VALUES(%s,%s,%s,%s)',(ids['sources'][source['id']],ids['mentions'][mid],ident,relation))
            for claim in data['claims']:con.execute("INSERT INTO ima_reports.analysis_digest_claims(id,digest_id,external_id,kind,statement,status,payload) VALUES(%s,%s,%s,%s,%s,'review_required',%s)",(ids['claims'][claim['id']],ident,claim['id'],claim['kind'],claim['statement'],Jsonb(claim)))
            for claim in data['claims']:
                for relation in ['subject_mention_ids','metric_mention_ids','attribution_mention_ids']:
                    for mid in claim[relation]:con.execute('INSERT INTO ima_reports.analysis_digest_claim_mentions(claim_id,mention_id,digest_id,relation) VALUES(%s,%s,%s,%s)',(ids['claims'][claim['id']],ids['mentions'][mid],ident,relation))
                for sid in claim['source_ids']:con.execute('INSERT INTO ima_reports.analysis_digest_claim_sources(claim_id,source_id,digest_id) VALUES(%s,%s,%s)',(ids['claims'][claim['id']],ids['sources'][sid],ident))
            return {**receipt,'reused':False}
    @staticmethod
    def _read_row(row):
        doc=row['document'];meta=doc.get('metadata',{});reports=doc.get('reports') or []
        title=meta.get('title') or (reports[0].get('title') if reports and isinstance(reports[0],dict) else None)
        from .report_digest_review import stored_review_projection
        review=stored_review_projection(row['payload'],fingerprint=row['fingerprint'],digest_id=str(row['id']),page_count=doc.get('page_count'))
        return {'semantic_review':review,'digest_id':str(row['id']),'run_id':str(row['run_id']),'pdf_sha256':row['pdf_sha256'],'payload':row['payload'],'known_at':row['created_at'].isoformat(),'report':{'title':title,'publisher':meta.get('institution') or next((m['literal'] for m in row['payload']['mentions'] if m['role']=='report_publisher'),None),'date':row['payload'].get('report_publish_time'),'page_count':doc.get('page_count')}}
    def read_digest(self,digest_id):
        with self.session() as con:row=con.execute('SELECT d.*,r.payload AS document FROM ima_reports.analysis_digest_runs d JOIN ima_reports.analysis_runs r ON r.id=d.run_id WHERE d.id=%s',(digest_id,)).fetchone()
        return self._read_row(row) if row else None
    def list_digests(self,limit=30,kind=None,entity=None):
        _require(isinstance(limit,int) and not isinstance(limit,bool) and 1<=limit<=300,'limit must be 1..300');_require(kind is None or kind in CLAIM_KINDS,'Unknown claim kind')
        with self.session() as con:rows=con.execute('WITH latest AS (SELECT DISTINCT ON(pdf_sha256) * FROM ima_reports.analysis_digest_runs ORDER BY pdf_sha256,created_at DESC,id DESC) SELECT d.*,r.payload AS document FROM latest d JOIN ima_reports.analysis_runs r ON r.id=d.run_id WHERE (%s::text IS NULL OR EXISTS(SELECT 1 FROM ima_reports.analysis_digest_claims c WHERE c.digest_id=d.id AND c.kind=%s)) AND (%s::text IS NULL OR EXISTS(SELECT 1 FROM ima_reports.analysis_digest_mentions m WHERE m.digest_id=d.id AND m.entity_id=%s)) ORDER BY d.created_at DESC,d.id LIMIT %s',(kind,kind,entity,entity,limit)).fetchall()
        return [self._read_row(row) for row in rows]

def current_digests(digests):
    """One current version per original PDF, independent of catalog aliases/runs."""
    result={}
    for item in digests:
        key=item['pdf_sha256'];rank=(item.get('known_at') or '',item['digest_id'])
        if key not in result or rank>(result[key].get('known_at') or '',result[key]['digest_id']):result[key]=item
    return list(result.values())

def aggregate_entities(digests):
    """Record counts, never guessed literal occurrence frequency or consensus."""
    groups={}
    for item in current_digests(digests):
        data=item['payload'];pdf=item['pdf_sha256']
        for mention in data['mentions']:
            norm=mention['normalization'];eid=norm['entity_id'];key=eid or item['digest_id']+':'+mention['id']
            group=groups.setdefault(key,{'entity_id':eid,'canonical_name':norm['canonical_name'],'entity_kind':mention['entity_kind'],'normalization_status':norm['status'],'literals':set(),'pdfs':set(),'mentions':set(),'claims':set(),'source_citations':set(),'roles':{},'citations':[]})
            group['literals'].add(mention['literal']);group['pdfs'].add(pdf);group['mentions'].add((pdf,mention['id']))
            role=group['roles'].setdefault(mention['role'],{'pdfs':set(),'mentions':set(),'source_citations':set()});role['pdfs'].add(pdf);role['mentions'].add((pdf,mention['id']))
            source_ids={source['id'] for source in data['sources'] if any(mention['id'] in source.get(relation,[]) for relation in SOURCE_ROLES)}
            for source in data['sources']:
                for relation in SOURCE_ROLES:
                    if mention['id'] in source.get(relation,[]):
                        link=(pdf,source['id'],mention['id'],relation);group['source_citations'].add(link);role['source_citations'].add(link)
            for claim in data['claims']:
                if any(mention['id'] in claim.get(field,[]) for field in ['subject_mention_ids','metric_mention_ids','attribution_mention_ids']) or source_ids & set(claim.get('source_ids',[])):group['claims'].add((pdf,claim['id']))
            group['citations'].append({'digest_id':item['digest_id'],'run_id':item['run_id'],'pdf_sha256':pdf,'mention_id':mention['id'],'literal':mention['literal'],'role':mention['role'],'evidence_ids':mention['evidence_ids']})
    output=[]
    for group in groups.values():
        roles=group.pop('roles');group.update(ref_count=len(group.pop('pdfs')),mention_count=len(group.pop('mentions')),claim_ref_count=len(group.pop('claims')),source_citation_count=len(group.pop('source_citations')),role_counts={role:{'ref_count':len(value['pdfs']),'mention_count':len(value['mentions']),'source_citation_count':len(value['source_citations'])} for role,value in roles.items()});group['literals']=sorted(group['literals'])
        group['known_source_count']=int(bool(group['entity_id']) and bool(set(roles)&{'data_producer','intermediary','cited_source'}));group['identified_cited_source_count']=int(bool(group['entity_id']) and 'cited_source' in roles);group['independent_source_count']=1 if group['entity_id'] and 'data_producer' in roles else None
        group['count_notice']='ref_count counts distinct original PDF SHA; mention_count counts extracted mention records, not literal PDF occurrences; source_citation_count counts extracted source-to-mention relationship records; only current digest per PDF'
        output.append(group)
    return sorted(output,key=lambda x:(-x['ref_count'],x['canonical_name'] or x['literals'][0]))

def group_claims(digests):
    groups={}
    for item in current_digests(digests):
        data=item['payload'];mentions={m['id']:m for m in data['mentions']};sources={s['id']:s for s in data['sources']}
        def normalized(ids):return sorted({mentions[mid]['normalization']['entity_id'] for mid in ids if mentions[mid]['normalization']['status']=='confirmed'})
        for claim in data['claims']:
            subject=normalized(claim['subject_mention_ids']);metric=normalized(claim['metric_mention_ids']);source_entities=set();producers=set();cited=set();unknown_producer=False
            for sid in claim['source_ids']:
                source=sources[sid];producer=normalized(source['producer_mention_ids']);producers.update(producer);cited.update(normalized(source['cited_source_mention_ids']));unknown_producer|=not bool(producer)
                for relation in SOURCE_ROLES:
                    if relation!='dataset_mention_ids':source_entities.update(normalized(source[relation]))
            role_sources={role:sorted({eid for sid in claim['source_ids'] for eid in normalized(sources[sid][role])}) for role in SOURCE_ROLES}
            identity={'subjects':subject,'metrics':metric,'source_entities_by_role':role_sources,'dataset_labels':sorted({sources[sid]['dataset_label'] for sid in claim['source_ids'] if sources[sid].get('dataset_label')}),'attribution_entities':normalized(claim['attribution_mention_ids']),**{key:claim.get(key) for key in ['kind','metric_category','value','raw_value_text','unit','period_text','asof','horizon','direction','price_direction','scope_text','grade_text','method_text','condition','valuation','price_level','valuation_benchmark','value_relation','statistical_period_start','statistical_period_end','horizon_start','horizon_end','attribution_kind']}}
            identity.update(measure_identity(claim));identity.update(assertion_identity(claim));identity.update(relation_identity(claim,normalized,unresolved_scope={'digest_id':item['digest_id'],'claim_id':claim['id']}))
            # Layout whitespace only: retain original claim/quote strings unchanged.
            # Chinese dates/numbers split across PDF lines are not new semantics;
            # preserve English word boundaries and every scope/condition value.
            for field in ['raw_value_text','period_text','horizon']:
                if isinstance(identity.get(field),str):
                    text=re.sub(r'\s+',' ',identity[field]).strip()
                    identity[field]=re.sub(r'(?<=[\u4e00-\u9fff0-9])\s+(?=[\u4e00-\u9fff0-9])','',text)
            key=hashlib.sha256(canonical(identity if subject and metric else {'digest_id':item['digest_id'],'claim_id':claim['id']}).encode()).hexdigest()
            group=groups.setdefault(key,{'group_id':key,'identity':identity,'citations':[],'pdfs':set(),'producers':set(),'cited':set(),'sources':set(),'unknown_producer':False})
            group['pdfs'].add(item['pdf_sha256']);group['producers'].update(producers);group['cited'].update(cited);group['sources'].update(source_entities);group['unknown_producer']|=unknown_producer or not claim['source_ids']
            group['citations'].append({'digest_id':item['digest_id'],'run_id':item['run_id'],'pdf_sha256':item['pdf_sha256'],'claim_id':claim['id'],'statement':claim['statement'],'evidence_ids':claim['evidence_ids']})
    result=[]
    for group in groups.values():
        group.update(report_ref_count=len(group.pop('pdfs')),claim_ref_count=len(group['citations']),known_source_count=len(group.pop('sources')),identified_original_source_count=len(group['producers']),identified_cited_source_count=len(group.pop('cited')),independent_source_count=None if group.pop('unknown_producer') else len(group['producers']))
        group.pop('producers');ident=group['identity'];complete=bool(ident.get('subjects') and ident.get('metrics') and ident.get('source_entities_by_role',{}).get('producer_mention_ids') and ident.get('dataset_labels') and ident.get('scope_text') and ident.get('method_text') and ident.get('unit') and (ident.get('asof') or ident.get('statistical_period_start') and ident.get('statistical_period_end') or ident.get('horizon_start') and ident.get('horizon_end')))
        group['potential_related']=group['report_ref_count']>1;group['potential_duplicate']=group['potential_related'] and complete;group['deduplication_status']='candidate_same_statement' if group['potential_duplicate'] else 'potential_related' if group['potential_related'] else 'single_citation';group['comparable']=False;group['reason']='Related reported claims only; dataset, statistical scope/method and period identity are not independently approved. Repeated citations are not independent consensus or merged numeric observations.';result.append(group)
    return result

def factor_candidates(digests):
    """Transparent direction encoding only; not an alpha, backtest or promotion."""
    result=[]
    for item in current_digests(digests):
        for claim in item['payload']['claims']:
            assertion_role=claim.get('assertion_role')
            if assertion_role is not None and (not isinstance(assertion_role,str) or assertion_role not in {'monitoring','risk_factor','unknown'}):continue
            if assertion_role in {'monitoring','risk_factor'} or claim['kind']!='forecast' or claim.get('metric_category')!='price' or claim.get('price_direction') not in {'up','down','flat'}:continue
            if claim.get('attribution_kind') not in {'author','cited_source'} or not claim.get('attribution_mention_ids'):continue
            result.append({'digest_id':item['digest_id'],'run_id':item['run_id'],'pdf_sha256':item['pdf_sha256'],'claim_id':claim['id'],'direction_code':{'up':1,'down':-1,'flat':0}[claim['price_direction']],'subject_mention_ids':claim['subject_mention_ids'],'metric_mention_ids':claim['metric_mention_ids'],'report_publish_time':item['payload'].get('report_publish_time'),'known_at':item.get('known_at'),'period_text':claim.get('period_text'),'horizon':claim['horizon'],'horizon_start':claim.get('horizon_start'),'horizon_end':claim.get('horizon_end'),'condition':claim['condition'],'valuation':claim.get('valuation'),'price_level':claim.get('price_level'),'valuation_benchmark':claim.get('valuation_benchmark'),'source_ids':claim['source_ids'],'attribution_mention_ids':claim['attribution_mention_ids'],'evidence_ids':claim['field_evidence'].get('price_direction',[]),'status':'research_input_candidate','comparable':False,'backtest_ready':False,'notice':'Explicit attributed forecast price direction only; viewpoints lack a reviewed temporal role and are not automatically selected. Inventory/supply direction and valuation are not converted into price signals. No score, consensus or return calculation.'})
    return result

def research_inputs(digests):
    """Loss-preserving research inputs for all claims, with no invented factor score."""
    current=current_digests(digests);groups=group_claims(current)
    grouped={(c['digest_id'],c['claim_id']):group for group in groups for c in group['citations']};result=[]
    for item in current:
        data=item['payload'];mentions={m['id']:m for m in data['mentions']};sources={s['id']:s for s in data['sources']};evidence={e['id']:e for e in data['evidence']}
        def mention(mid):
            m=mentions[mid];return {'mention_id':mid,'literal':m['literal'],'entity_kind':m['entity_kind'],'role':m['role'],'entity_id':m['normalization']['entity_id'],'canonical_name':m['normalization']['canonical_name'],'normalization_status':m['normalization']['status'],'evidence_ids':m['evidence_ids']}
        for claim in data['claims']:
            kind=claim['kind'];raw=claim.get('raw_value_text');value=claim.get('value');is_range=claim.get('value_relation')=='range' or isinstance(raw,str) and bool(re.search(r'\d\s*[-—~～至]\s*\d',raw))
            if kind=='observed':input_type='reported_numeric' if value is not None else 'reported_state'
            elif kind=='estimate':input_type='estimate_numeric' if value is not None else 'estimate_state'
            elif kind=='forecast':input_type='forecast_numeric' if value is not None else 'forecast_range' if is_range else 'view_state'
            elif kind=='derived':input_type='derived_numeric' if value is not None else 'derived_state'
            else:input_type='view_state'
            related=grouped[(item['digest_id'],claim['id'])];linked_sources=[]
            for sid in claim['source_ids']:
                source=sources[sid];linked_sources.append({'source_id':sid,'dataset_label':source.get('dataset_label'),'roles':{role:[mention(mid) for mid in source.get(role,[])] for role in SOURCE_ROLES},'evidence_ids':source['evidence_ids'],'comparability':source.get('comparability')})
            gaps=measure_gaps(claim,mentions)
            for field in ['unit','scope_text','method_text']:
                if not claim.get(field):gaps.append('missing_'+field)
            if not claim.get('asof') and not (claim.get('statistical_period_start') and claim.get('statistical_period_end')) and not (claim.get('horizon_start') and claim.get('horizon_end')):gaps.append('unresolved_calendar_period')
            if not any(s.get('dataset_label') for s in linked_sources):gaps.append('unknown_dataset_identity')
            if any(m['normalization_status']!='confirmed' for m in [mention(mid) for mid in claim['subject_mention_ids']+claim['metric_mention_ids']]) or not claim['subject_mention_ids'] or not claim['metric_mention_ids']:gaps.append('unresolved_subject_or_metric_identity')
            if related['independent_source_count'] is None:gaps.append('original_data_producer_not_identified')
            qualifiers=' '.join(v for v in [raw,claim.get('statement')] if isinstance(v,str))
            precision='as_reported_approximate' if re.search(r'约|大约|左右|附近|\babout\b|\bapproximately\b',qualifiers,re.I) else 'as_reported_range' if is_range else 'unspecified'
            fields=['metric_category','direction','price_direction','price_level','valuation','valuation_benchmark','value','raw_value_text','value_relation','unit','asof','period_text','statistical_period_start','statistical_period_end','horizon','horizon_start','horizon_end','condition','scope_text','grade_text','method_text','attribution_kind','measure_type','comparison_kind','comparison_basis_text','assertion_role']
            result.append({'input_id':item['digest_id']+':'+claim['id'],'digest_id':item['digest_id'],'run_id':item['run_id'],'pdf_sha256':item['pdf_sha256'],'claim_id':claim['id'],'input_type':input_type,'layer':'reported_data' if kind in {'observed','estimate'} else 'expectation_or_view','kind':kind,'statement':claim['statement'],'subjects':[mention(mid) for mid in claim['subject_mention_ids']],'metrics':[mention(mid) for mid in claim['metric_mention_ids']],**{field:claim.get(field) for field in fields},**relation_projection(claim),'numeric_precision':precision,'attribution_mentions':[mention(mid) for mid in claim['attribution_mention_ids']],'sources':linked_sources,'source_citation_count':sum(len(mids) for source in linked_sources for mids in source['roles'].values()),'report_publish_time':data.get('report_publish_time'),'known_at':item.get('known_at'),'related_group':{key:related[key] for key in ['group_id','report_ref_count','claim_ref_count','known_source_count','identified_original_source_count','identified_cited_source_count','independent_source_count','potential_related','potential_duplicate','deduplication_status']},'evidence':[evidence[eid] for eid in claim['evidence_ids']],'field_evidence':claim['field_evidence'],'comparison_eligibility':{'eligible':False,'gaps':gaps,'reason':'No independently approved series/dataset comparability; grouped references are not merged observations or independent consensus'},'backtest_ready':False,'status':'research_input_candidate','notice':'Reported numbers, estimates, forecasts, ranges and view states remain separate. No missing values converted to zero; no generated alpha or automatic price-direction conversion.'})
    return result

def research_inputs_csv(digests):
    """UTF-8 CSV text; nested evidence/roles stay JSON cells, nulls stay empty."""
    import csv
    import io
    rows=research_inputs(digests);stream=io.StringIO(newline='')
    if not rows:return ''
    writer=csv.DictWriter(stream,fieldnames=list(rows[0]),lineterminator='\n');writer.writeheader()
    for row in rows:writer.writerow({key:canonical(value) if isinstance(value,(dict,list)) else value for key,value in row.items()})
    return stream.getvalue()
